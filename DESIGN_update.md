# Book Recommender — Data Update / Ingestion Design (addendum)

> Addendum to [`DESIGN.md`](DESIGN.md). Captures the incremental KB + DB update
> feature discussed after the initial build. Open items are tracked in
> [`OPEN_QUESTIONS.md`](OPEN_QUESTIONS.md). Nothing here is implemented yet.

---

## 1. Goal

Move from the **one-time migration** (`db/build_catalog_from_kb.py`, which builds
the catalog from the existing KB) to **incremental updates** that add new books
to both the Knowledge Base and the database over time, from **two sources** that
feed **one shared pipeline**:

1. **Scheduled feed — the NYT Books API** (`/lists/*`, bestseller / notable lists).
   Free self-serve API key; each list entry carries a short editorial blurb
   (the review text) plus `primary_isbn13` / `primary_isbn10`. Curated, not
   comprehensive — which suits a test project. Pulled on a schedule (no push).
2. **Upload endpoint** — admin uploads a doc/PDF with a book description (also
   covers the "load data in docs/PDF format" requirement). The endpoint does **not**
   process synchronously: it **drops the file into S3 `book-data-source/`**, and the
   worker picks it up on its next scheduled pass. So the S3 folder is the durable
   hand-off between the API (producer) and the worker (consumer).

Both sources funnel into the same core; they differ only in how they produce the
raw text.

Test project: licensing / corpus comprehensiveness are explicitly **out of scope**
(content strategy = famous editions' "about the book" sections enriched via the
Open Library API).

---

## 2. Core data flow — one extraction, two renderers

```
[NYT Books API]   ─┐
                   ├─► raw text ─► extract+validate ─► enrich/resolve ISBN ─► dedup ─► write ─┐
[S3 book-data-src]─┘      (skip)          (skip)              (skip)          (skip)           │
                                                                                              ▼
                                                      (after the whole batch) one Bedrock StartIngestionJob,
                                                      wait for COMPLETE, then advance the watermark
```

The pipeline is a per-record pass over both sources, run entirely inside the
single-job lock (§5). Each step can **skip** the current book and continue the
batch — there is **no quarantine store**; a skip is just logged with its reason.

1. **Collect** inputs newer than the watermark (§6): NYT lists in the date window;
   S3 `book-data-source/` objects by `LastModified`.
2. **Normalize + extract → validate.** PDFs/docs are normalized to text first
   (pypdf / python-docx). An LLM turns messy text into the canonical schema — the
   genuine structured-extraction step (AI-workflow pillar); NYT entries are already
   structured, so there it mostly maps fields and normalizes the blurb. Output is
   validated (pydantic). **Invalid → skip + log.**
3. **Enrich + resolve ISBN** via Open Library (the *canonicalizer*: pages, year,
   subjects→genres, cover). When the ISBN is missing, resolve by **exact title +
   author(s)**: exactly **one** matching Open Library *work* ⇒ adopt that work's
   canonical/primary-edition ISBN-13; **zero or multiple works ⇒ skip + log**.
4. **Dedup by ISBN** against Postgres. **Existing ISBN ⇒ skip** (v1 is skip-only;
   it does not refresh an existing book's review). A new ISBN proceeds.
5. **Write** the new record: upsert the Postgres row **and** render the KB document
   (`book-data/<isbn>.txt` + `.metadata.json`) to S3. The **canonical record is the
   single source of truth**; both the DB row and the KB doc are renderings of it, so
   the two descriptions can never drift. We **never** let Bedrock ingest raw PDFs —
   that would lack the ISBN sidecar and break catalog resolution (§7).
6. **Update the KB — last step.** After the whole batch, fire **one**
   `StartIngestionJob` (fencing re-check first, §5), **poll `GetIngestionJob` until
   `COMPLETE`**, then advance the watermark (§6). Advancing only after the
   ingestion completes keeps the watermark honest — if Bedrock ingestion fails, the
   books aren't marked done and are retried next run. The 1h lock cap covers it.
7. **No archiving needed.** Processed `book-data-source/` files are left in place;
   the `LastModified` watermark (§6) is what prevents reprocessing, so there is no
   move/processed-folder step.

The worker's extraction/enrichment runs on **LangChain / LangGraph**, traced with
**LangSmith** (consistent with the rest of the agent's observability).

---

## 3. Deployment — a separate worker container

- The pipeline runs in a **dedicated worker container** (on the same EC2, via
  compose), **not** inside the FastAPI app, so a 1h LLM batch never competes with
  request serving and an API restart never kills a running sync.
- The ingestion **core logic is a shared Python package** imported by both the
  worker (executes it) and the API's upload endpoint (reuses validation/types).
  No duplicated logic.
- **No RPC between API and worker.** The hand-off is durable storage the worker
  polls on its schedule: **S3 `book-data-source/`** for uploads and the **NYT API**
  for the feed, both bounded by the single `last_sync` watermark (§6). The API never
  calls the worker; it just drops a file in S3 and returns.

---

## 4. Trigger — schedule (queue idea dropped)

- The worker runs an **internal schedule loop**: wake on its cadence → try to
  acquire the single-job lock → if it wins, pull both sources since the watermark
  (§6), process, update the KB, advance the watermark → release → sleep.
- **Cadence: daily** by default (NYT lists refresh weekly, so daily is ample);
  stored in the settings table (§6) so it's tunable without a redeploy.
- A message-queue trigger (Postgres `LISTEN/NOTIFY`, or AWS SQS) was considered
  and **dropped** for simplicity. The durable `incomplete`-records table plus the
  schedule is sufficient.
- *(Optional, for testing)* an admin "run sync now" endpoint that acquires the
  lock and runs immediately — nice-to-have, not required.

---

## 5. Single-job concurrency control

Only one sync may run at a time (Bedrock also allows only one ingestion job per
data source). Enforced structurally, with run history kept.

**Jobs table (history + lock in one):**
```
jobs(job_id uuid, name text, status text,     -- InProgress | Completed | Failed | TimedOut
     submit_time timestamptz, start_time timestamptz, end_time timestamptz)

-- At most one in-progress row ever; everything else accumulates as history.
CREATE UNIQUE INDEX one_inprogress ON jobs ((true)) WHERE status = 'InProgress';
```

- **Acquire:** `INSERT` a new `InProgress` row. If one already runs, the partial
  unique index rejects it → that node lost. The **index is the real guard**, not
  app logic — no check-then-insert race.
- **Release:** `UPDATE` that row to `Completed` / `Failed`, set `end_time`
  (row stays as history).
- **Reclaim a dead job:** a stale `InProgress` row blocks new inserts, so sweep it
  first, then insert:
  ```
  UPDATE jobs SET status='TimedOut', end_time=now()
   WHERE status='InProgress' AND start_time < now() - interval '70 minutes';
  ```
  Race-safe because even if two nodes both sweep and insert, the unique index lets
  only one `InProgress` insert win.

**Dead-job policy:** the BE **hard-caps the operation at 1h** and must truly abort
the worker at that point (not just log). Reclaim threshold is set **above** 1h
(~70 min) so a job finishing at the limit isn't stolen; because no live job can
exceed 1h, a timeout reclaim can never steal from a living job.

**Fencing (remaining zombie guard):**
- Right before `StartIngestionJob`, **re-check lock ownership** (the row is still
  `InProgress` with this `job_id`); if a reclaim happened, abort.
- Also check Bedrock `ListIngestionJobs` for an in-progress job — the Bedrock job
  can outlive the aborted worker; the DB lock doesn't know Bedrock's state.
- **Idempotency by ISBN** makes a reclaimed/reprocessed batch safe (upsert, not
  duplicate).

---

## 6. Settings table (sync watermark + config)

Generic key/value bag (new table — nothing existing to reuse):
```
settings(setting_name text primary key,
         value text,                         -- text, not nvarchar
         modified_date timestamptz not null default now())
```
Upsert via `INSERT … ON CONFLICT (setting_name) DO UPDATE`.

**`last_sync` watermark — a single shared value (not per source):**
One `last_sync` key drives both sources. This deliberately reverses an earlier
"advance from each service's own timestamps, per source" idea — the two sources
keep time on different clocks (NYT `published_date` is a weekly *list* date, often
dated ahead to the upcoming Sunday; S3 `LastModified` is upload wall-clock), and a
single value taking the max of both would let a future-dated NYT date poison the
S3 filter and silently skip uploads. A worker-clock watermark + overlap avoids that
and is simpler.

- **One key:** `setting_name = "last_sync"` (worker-clock timestamp of the last
  successful run).
- **Both sources read a look-back window** `[last_sync − epsilon, now]`: NYT = the
  list date(s) in that window; S3 = objects with `LastModified >= last_sync − epsilon`.
- **Advance only on success, at the very end** — after the ingestion job reports
  `COMPLETE` (§2 step 6) — never at job start; a partial failure must not move the
  watermark past unprocessed records.
- **Clamp the stored value to `≤ now()`** so no future NYT list date can poison it.
- **Idempotency by ISBN** (§7) makes the overlap free — anything re-seen is skipped
  at the dedup step; the watermark is an optimization, not the dedup mechanism.
- **First run:** NULL / epoch ⇒ fetch everything, then self-advance.
- Also holds other config: batch size, cadence, reclaim threshold.

---

## 7. Invariants to keep (or the KB/DB silently corrupts)

- **Idempotency by ISBN** on both sources — existing ISBN ⇒ skip (v1); a different
  ISBN (new edition) ⇒ separate record. No duplicate S3 docs or rows.
- **Metadata sidecar** (`isbn`/`isbn13`/`title`/…) in the *exact* existing format,
  or `find_similar` can't resolve hits to the catalog.
- **Batch one `StartIngestionJob`** per run — never one per book — and wait for it
  to report `COMPLETE` before advancing the watermark (§2 step 6).
- **Skip + log, no quarantine store.** A record that fails validation or can't
  resolve an ISBN is skipped and logged (reason + count to CloudWatch, §8); it is
  not retained for reprocessing. Keeps the vector store clean without extra storage.
- **`kb_catalog.json` = initial seed only**; the DB is authoritative after
  incremental runs; don't run the full-rebuild script over a live incremental DB.

---

## 8. AWS additions (beyond the base deployment)

- **Worker container** on EC2 (alongside API + Postgres).
- **S3** for new KB docs (`book-data/<isbn>.txt` + sidecar) — note this reintroduces
  the S3 dependency that stage 1 deferred (now needed for the KB data path).
- **Bedrock** ingestion (`StartIngestionJob` / `ListIngestionJobs`).
- **IAM** for the worker: S3 put, `bedrock:StartIngestionJob`/`ListIngestionJobs`,
  RDS access.
- **Secrets Manager** for the **NYT Books API key**, the LLM key, and the
  **LangSmith API key**.
- **CloudWatch** logs + a per-run audit record (ingested / skipped counts, with the
  skip reason per record).
- **LangSmith** tracing for the worker's LangGraph extraction/enrichment (same
  observability as the agent's tools).

---

## 9. Postgres vs T-SQL note

Several ideas were sketched in SQL Server terms; the project is **Postgres**:
- `nvarchar(n)` → `text` (or `varchar(n)`).
- `GETUTCDATE()` → `now()` (store `timestamptz`; use UTC).
- Queue claiming → `SELECT … FOR UPDATE SKIP LOCKED`.
- Singleton lock → **unique partial index**, as in §5.

---

## 10. New open questions (see OPEN_QUESTIONS.md)

Resolved during design:
- **Feed source** — **NYT Books API** (`/lists/*`), free key in Secrets Manager (§1, §8).
- **Cadence** — **daily**, stored in the settings table (§4, §6).
- **Validation/ISBN failures** — **skip + log**, no quarantine store (§2, §7).
- **Watermark** — **single `last_sync`** (worker clock + overlap), not per source (§6).
- **KB update** — one batch `StartIngestionJob`, **wait for `COMPLETE`** before
  advancing the watermark (§2 step 6).

Still open:
- **Open Library ISBN resolution confidence** — "exactly one *work* by exact title +
  author" is the rule (§2); tune what counts as an exact match in implementation.
- **Admin "run sync now" endpoint** — add for testing? (optional)
- **SQS / managed queue** — deferred; schedule + the S3/DB hand-off is enough, SQS
  only if we want a managed queue on the architecture diagram.
