-- P8: queue, limits and cost controls (Plan §19, §20).
-- requests: jobs whose provider stage started (the unit of the daily/monthly image limits).
-- cost_reserved_micro: worst-case reservations of requests whose usage stayed unknown;
-- counted for limits (conservative), never displayed as a cost (Plan §20).
ALTER TABLE user_daily_usage ADD COLUMN requests INTEGER NOT NULL DEFAULT 0;
ALTER TABLE user_daily_usage ADD COLUMN cost_reserved_micro INTEGER NOT NULL DEFAULT 0;
ALTER TABLE global_daily_stats ADD COLUMN requests INTEGER NOT NULL DEFAULT 0;
ALTER TABLE global_daily_stats ADD COLUMN cost_reserved_micro INTEGER NOT NULL DEFAULT 0;

-- Per-job intake facts needed by the queue; no content, no Telegram identifiers.
ALTER TABLE processing_jobs ADD COLUMN content_hmac TEXT;
ALTER TABLE processing_jobs ADD COLUMN reused_from TEXT;
CREATE INDEX processing_jobs_stage ON processing_jobs (stage);
CREATE INDEX images_content ON images (user_key, content_hmac) WHERE content_hmac IS NOT NULL;
