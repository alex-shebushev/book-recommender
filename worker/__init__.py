"""Book Recommender — data-update / ingestion worker.

A separate application (its own container) that incrementally extends the
Bedrock Knowledge Base and the Postgres catalog from two sources — the NYT Books
API and PDF/doc uploads in S3 `book-data-source/` — through one pipeline. See
../DESIGN_update.md. Reuses the app's config/db/isbn/observability code via
`_app_path`.
"""
