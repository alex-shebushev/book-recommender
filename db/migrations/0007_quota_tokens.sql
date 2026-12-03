-- The agent quota now meters model tokens (input + output) per UTC day, not
-- requests. The table and columns are unchanged — `request_quota.counter` simply
-- holds tokens from here on. Defaults: 1,000,000 tokens per user per day and
-- 1,000,000,000 across all users (config.QuotaConfig; env
-- QUOTA_PER_USER_DAILY_TOKENS / QUOTA_GLOBAL_DAILY_TOKENS).
--
-- `integer` holds the per-user cap comfortably (max ~2.1e9) and SUM(counter) is
-- promoted to bigint, so no type change is needed. Any counter left from the
-- request era is a small request count; it is read as a (tiny) token count until
-- the row rolls over at the next UTC day, so it self-heals with no data reset.
COMMENT ON COLUMN request_quota.counter IS
    'Model tokens (input + output) spent on the date in `date`, per UTC day.';
