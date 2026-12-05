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

1. **Scheduled service feed** — a service that publishes new-book info / reviews.
2. **Upload endpoint** — admin uploads a doc/PDF with a book description (also
   covers the "load data in docs/PDF format" requirement).

Both sources funnel into the same core; they differ only in how they produce the
raw text.

Test project: licensing / corpus comprehensiveness are explicitly **out of scope**
(content strategy = famous editions' "about the book" sections enriched via the
Open Library API).

---

## 2. Core data flow — one extraction, two renderers

```
[scheduled feed]  ─┐
                   ├─►  raw text  ─►  LLM extract  ─►  ONE validated
[upload (pdf/doc)]─┘                                    canonical record
                                                            ├─ render KB doc (.txt + .metadata.json) ─► S3
                                                            └─ render DB row ─► Postgres upsert
                                               (after the batch) ─► Bedrock StartIngestionJob
```

- The **canonical record is the single source of truth**; the KB document and the
  DB row are both renderings of it, so the two descriptions can never drift.
- **LLM extraction** turns messy feed/review/PDF text into the canonical schema —
  a genuine structured-extraction step (AI-workflow pillar). Output is validated
  (e.g. pydantic); invalid records are **quarantined**, not ingested.
- **Open Library** is the *canonicalizer*: resolve/confirm the ISBN and enrich
  metadata (pages, year, subjects→genres, cover).
- **PDF/doc uploads are normalized** (pypdf / python-docx → text) through the same
  core into the standard `.txt + .metadata.json` format. We do **not** let Bedrock
  ingest raw PDFs — that would lack the ISBN sidecar and break catalog resolution.

---

## 3. Deployment — a separate worker container

- The pipeline runs in a **dedicated worker container** (on the same EC2, via
  compose), **not** inside the FastAPI app, so a 1h LLM batch never competes with
  request serving and an API restart never kills a running sync.
- The ingestion **core logic is a shared Python package** imported by both the
  worker (executes it) and the API's upload endpoint (reuses validation/types).
  No duplicated logic.
- **Coordination is through Postgres — the DB is the queue.** The API/feed write
  `incomplete` records; the worker claims and processes them. No RPC between the
  two services.

---

## 4. Trigger — schedule (queue idea dropped)

- The worker runs an **internal schedule loop**: wake every N minutes → try to
  acquire the single-job lock → if it wins, process all `incomplete` records →
  release → sleep.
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

**`last_sync` watermark — semantics that matter:**
- **Per source:** `setting_name = "last_sync:<source>"` (uploads need none; a
  second feed would get its own). 
- **Advance from the service's timestamps, not the worker clock** — set it to the
  max published/updated time of records actually ingested (avoids clock skew /
  missed records).
- **Advance only on success, at the end** — never at job start; a partial failure
  must not move the watermark past unprocessed records.
- **Fetch with a small overlap** (`published >= last_sync - epsilon`), not a strict
  `>`; idempotency-by-ISBN makes the re-fetch harmless.
- **First run:** NULL / epoch ⇒ fetch everything, then self-advance.
- Also holds other config: batch size, cadence, reclaim threshold.

---

## 7. Invariants to keep (or the KB/DB silently corrupts)

- **Idempotency by ISBN** on both sources — existing ISBN ⇒ skip (v1); a different
  ISBN (new edition) ⇒ separate record. No duplicate S3 docs or rows.
- **Metadata sidecar** (`isbn`/`isbn13`/`title`/…) in the *exact* existing format,
  or `find_similar` can't resolve hits to the catalog.
- **Batch one `StartIngestionJob`** per run — never one per book.
- **Validation gate → quarantine** bad records so the vector store stays clean.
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
- **Secrets Manager** for the feed API key + the LLM key.
- **CloudWatch** logs + a per-run audit record (ingested / quarantined counts).

---

## 9. Postgres vs T-SQL note

Several ideas were sketched in SQL Server terms; the project is **Postgres**:
- `nvarchar(n)` → `text` (or `varchar(n)`).
- `GETUTCDATE()` → `now()` (store `timestamptz`; use UTC).
- Queue claiming → `SELECT … FOR UPDATE SKIP LOCKED`.
- Singleton lock → **unique partial index**, as in §5.

---

## 10. New open questions (see OPEN_QUESTIONS.md)

- **Concrete feed source** — still unchosen (the only external unknown).
- **Cadence** — schedule interval (daily is a sensible default).
- **Admin "run sync now" endpoint** — add for testing? (optional)
- **SQS / managed queue** — deferred; LISTEN/NOTIFY + schedule is enough, SQS only
  if we want a managed queue on the architecture diagram.
