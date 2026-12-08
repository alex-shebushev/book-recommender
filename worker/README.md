# Ingestion worker

Incrementally extends the Bedrock Knowledge Base **and** the Postgres catalog from
two sources through one pipeline (see [`../DESIGN.md`](../DESIGN.md)):

1. **NYT Books API** — the scheduled feed (bestseller list; blurb + ISBNs).
2. **S3 `book-data-source/`** — PDF/doc uploads the worker consumes on its schedule.

Pipeline (one run, inside a single-job lock): collect → extract (LangGraph) →
enrich / resolve ISBN (Open Library) → upsert by ISBN → write (Postgres row + KB
`.txt`+`.metadata.json` to S3) → **one** Bedrock `StartIngestionJob` (wait for
`COMPLETE`) → advance the single `last_sync` watermark. A new ISBN is inserted; an
**existing ISBN is updated in place** (the KB doc is rewritten and re-embedded), so
replacing a document changes the answer. Anything that fails validation or can't
resolve an ISBN is **skipped and logged** — there is no quarantine store.

This is a **separate application** but lives in the repo and reuses `app/` code
(`config`, `db`, `isbn`, `observability`, `models`, `tools.get_book_details`) via
[`_app_path.py`](_app_path.py) — the same `sys.path` trick as
`db/build_catalog_from_kb.py`.

## Run

```bash
# 1. Apply the migration (adds the jobs + settings tables) and refresh init SQL.
cd "Book Recommender/db" && python migrate.py && python build_init_sql.py

# 2. From the repo's Book Recommender/ dir, with app/.env filled in:
cd "Book Recommender"
python -m worker --once     # a single sync run (good for testing / cron)
python -m worker            # the schedule loop (default cadence: daily)
```

In Docker (local dev stack):

```bash
docker compose up -d worker                         # schedule loop
docker compose run --rm worker python -m worker --once   # one run
```

## Configuration

All via env (shares `app/.env`; see [`app/.env.example`](../app/.env.example)):
`NYT_BOOKS_API_KEY`, `NYT_LIST`, `KB_S3_BUCKET`, `BEDROCK_DATA_SOURCE_ID`,
`BEDROCK_KB_ID`, `AWS_REGION`, and the `INGEST_*` knobs (cadence, overlap, batch
size, lock cap/reclaim, ingestion poll). If a source's config is missing
(`NYT_BOOKS_API_KEY` / `KB_S3_BUCKET`), that source is skipped rather than
erroring, so a partial setup still runs.

## AWS / IAM

The worker needs: `s3:PutObject` + `s3:GetObject`/`s3:ListBucket` on the KB bucket,
`bedrock:StartIngestionJob` / `ListIngestionJobs` / `GetIngestionJob` /
`ListDataSources`, and RDS/Postgres access. The NYT key and (optionally) a
LangSmith key belong in Secrets Manager in production.

## Caveats

- **ISBN-10 key.** `books.isbn` is the ISBN-10 natural key, so a 979-prefixed
  book (no ISBN-10 form) can't be stored and is skipped. Changing that is a
  schema decision, not a worker one.
- **Metadata sidecar format.** `kb_render` writes the flat
  `{"metadataAttributes": {...}}` shape that `db/build_catalog_from_kb.py` reads.
  Bedrock's native sidecars can use a typed `{"value":{"type":…}}` form — confirm
  against a real `book-data/*.metadata.json` in the bucket before relying on
  ingestion metadata.
- **Tests are minimal** (offline smoke only): `python -m unittest worker.tests.test_smoke`
  from the `Book Recommender/` dir. The DB/AWS paths are exercised by running the
  worker against the local compose stack.
