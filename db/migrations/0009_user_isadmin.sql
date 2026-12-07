-- 0009_user_isadmin.sql
-- Admin flag on users. Default false (regular reader); the seeded base account
-- (admin@bookshelf.com) becomes the first admin. Admins get the admin page in
-- the web app (upload book-data-source files to S3, see last ingestion sync).
--
-- The runner (migrate.py) wraps this file in one transaction; do NOT add BEGIN/COMMIT.

ALTER TABLE users ADD COLUMN is_admin boolean NOT NULL DEFAULT false;

UPDATE users SET is_admin = true WHERE email = 'admin@bookshelf.com';
