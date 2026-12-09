-- Schema created by the code before P7 (user_version 1): pseudonymous, non-content
-- tables only. Idempotent so that a database created by that code migrates unchanged.
CREATE TABLE IF NOT EXISTS user_settings (
    user_key      TEXT PRIMARY KEY CHECK (length(user_key) = 64),
    settings_json TEXT NOT NULL CHECK (length(settings_json) <= 1024),
    created_day   TEXT NOT NULL,
    last_seen_day TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS user_daily_usage (
    user_key TEXT NOT NULL CHECK (length(user_key) = 64),
    day      TEXT NOT NULL,
    images   INTEGER NOT NULL DEFAULT 0,
    total_ms INTEGER NOT NULL DEFAULT 0,
    errors   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_key, day)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY,
    ts          INTEGER NOT NULL,
    user_key    TEXT NOT NULL CHECK (length(user_key) = 64),
    duration_ms INTEGER NOT NULL,
    status      TEXT NOT NULL,
    error_code  TEXT
);
CREATE INDEX IF NOT EXISTS events_ts ON events (ts);
CREATE INDEX IF NOT EXISTS events_user ON events (user_key);
CREATE TABLE IF NOT EXISTS global_daily_stats (
    day                TEXT PRIMARY KEY,
    images             INTEGER NOT NULL DEFAULT 0,
    errors             INTEGER NOT NULL DEFAULT 0,
    total_ms           INTEGER NOT NULL DEFAULT 0,
    class_counts_json  TEXT NOT NULL DEFAULT '{}',
    status_counts_json TEXT NOT NULL DEFAULT '{}'
) WITHOUT ROWID;
