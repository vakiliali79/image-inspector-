-- P7: encrypted per-user storage, key hierarchy, deletion lifecycle (Plan §7, §8, §9, §10).
-- Every content column is a BLOB holding AES-256-GCM ciphertext (crypto/aead.py); no
-- plaintext content column exists. Child tables reference parents through composite
-- foreign keys (parent_id, user_key), so a cross-user reference is impossible.

CREATE TABLE users (
    user_key       TEXT PRIMARY KEY CHECK (length(user_key) = 64),
    account_id     TEXT NOT NULL UNIQUE CHECK (length(account_id) = 32),
    created_at     REAL NOT NULL,
    deletion_state TEXT NOT NULL DEFAULT 'active' CHECK (deletion_state IN ('active', 'deleting'))
) WITHOUT ROWID;

-- Epoch keys wrapped by their KMS version. Exactly one 'current' row (Plan §7.3).
CREATE TABLE epoch_keys (
    epoch         INTEGER PRIMARY KEY,
    key_ref       TEXT NOT NULL,
    wrapped_key   BLOB NOT NULL,
    key_check     TEXT NOT NULL CHECK (length(key_check) = 32),
    planned_start REAL NOT NULL,
    state         TEXT NOT NULL CHECK (state IN ('current', 'pool')),
    created_at    REAL NOT NULL
);
CREATE UNIQUE INDEX epoch_keys_one_current ON epoch_keys (state) WHERE state = 'current';

-- The only place where per-user, per-image and per-export keys are stored (wrapped).
-- user scope: wrapped by the epoch key (through the key holder); image/export scope:
-- wrapped by the user's key of the same generation. generation = epoch (one per roll).
CREATE TABLE key_store (
    scope       TEXT NOT NULL CHECK (scope IN ('user', 'image', 'export')),
    owner_id    TEXT NOT NULL,
    user_key    TEXT NOT NULL REFERENCES users (user_key),
    wrapped_key BLOB NOT NULL,
    generation  INTEGER NOT NULL,
    epoch       INTEGER NOT NULL CHECK (epoch = generation),
    created_at  REAL NOT NULL,
    PRIMARY KEY (scope, owner_id, generation)
) WITHOUT ROWID;
CREATE INDEX key_store_user ON key_store (user_key, scope);
CREATE INDEX key_store_generation ON key_store (generation);

-- Database-side ledger header: head (sequence, MAC) and the ledger MAC key wrapped by the
-- current epoch key (re-wrapped inside every roll transaction; docs/phases/PHASE_7.md P7-5).
CREATE TABLE ledger_head (
    id              INTEGER PRIMARY KEY CHECK (id = 1),
    seq             INTEGER NOT NULL,
    mac             TEXT NOT NULL,
    wrapped_mac_key BLOB NOT NULL,
    epoch           INTEGER NOT NULL
);

CREATE TABLE images (
    id             TEXT PRIMARY KEY CHECK (length(id) = 32),
    user_key       TEXT NOT NULL REFERENCES users (user_key),
    received_at    REAL NOT NULL,
    source         TEXT NOT NULL CHECK (source IN ('photo', 'document')),
    format         TEXT,
    width          INTEGER,
    height         INTEGER,
    original_bytes INTEGER NOT NULL,
    prepared_bytes INTEGER NOT NULL,
    thumb_bytes    INTEGER NOT NULL,
    stored_bytes   INTEGER NOT NULL,
    content_hmac   TEXT,
    blob_original  TEXT NOT NULL CHECK (length(blob_original) = 32),
    blob_prepared  TEXT NOT NULL CHECK (length(blob_prepared) = 32),
    blob_thumb     TEXT NOT NULL CHECK (length(blob_thumb) = 32),
    deleted_at     REAL,
    purge_after    REAL,
    UNIQUE (id, user_key),
    CHECK ((deleted_at IS NULL) = (purge_after IS NULL))
);
CREATE INDEX images_user ON images (user_key, received_at);
CREATE INDEX images_purge ON images (purge_after) WHERE purge_after IS NOT NULL;

CREATE TABLE processing_jobs (
    id               TEXT PRIMARY KEY CHECK (length(id) = 32),
    user_key         TEXT NOT NULL,
    image_id         TEXT NOT NULL,
    stage            TEXT NOT NULL,
    queued_at        REAL NOT NULL,
    started_at       REAL,
    finished_at      REAL,
    status           TEXT NOT NULL,
    technical_reason TEXT,
    pass1_state      TEXT NOT NULL DEFAULT 'pending',
    pass2_state      TEXT NOT NULL DEFAULT 'not_started',
    cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK (cancel_requested IN (0, 1)),
    UNIQUE (id, user_key),
    FOREIGN KEY (image_id, user_key) REFERENCES images (id, user_key) ON DELETE CASCADE
);
CREATE INDEX processing_jobs_image ON processing_jobs (image_id);

-- Pass-1 text exactly as received (Plan §3.3). Immutable.
CREATE TABLE extraction_texts (
    job_id      TEXT PRIMARY KEY,
    user_key    TEXT NOT NULL,
    raw_text    BLOB NOT NULL,
    received_at REAL NOT NULL,
    FOREIGN KEY (job_id, user_key) REFERENCES processing_jobs (id, user_key) ON DELETE CASCADE
);
CREATE TRIGGER extraction_texts_immutable BEFORE UPDATE ON extraction_texts
BEGIN SELECT RAISE(ABORT, 'extraction_texts is immutable'); END;

CREATE TABLE correction_results (
    job_id           TEXT PRIMARY KEY,
    user_key         TEXT NOT NULL,
    corrected_text   BLOB NOT NULL,
    corrections_json BLOB NOT NULL,
    uncertain_json   BLOB NOT NULL,
    suspicious_json  BLOB NOT NULL,
    prompt_version   TEXT NOT NULL,
    status           TEXT NOT NULL CHECK (status IN ('ok', 'failed', 'unusable')),
    FOREIGN KEY (job_id, user_key) REFERENCES processing_jobs (id, user_key) ON DELETE CASCADE
);
CREATE TRIGGER correction_results_immutable BEFORE UPDATE ON correction_results
BEGIN SELECT RAISE(ABORT, 'correction_results is immutable'); END;

CREATE TABLE records (
    id         TEXT PRIMARY KEY CHECK (length(id) = 32),
    user_key   TEXT NOT NULL,
    image_id   TEXT NOT NULL,
    job_id     TEXT NOT NULL,
    kind       TEXT NOT NULL CHECK (kind IN ('receipt', 'transaction', 'card', 'account')),
    ordinal    INTEGER NOT NULL,
    deleted_at REAL,
    UNIQUE (id, user_key),
    FOREIGN KEY (image_id, user_key) REFERENCES images (id, user_key) ON DELETE CASCADE,
    FOREIGN KEY (job_id, user_key) REFERENCES processing_jobs (id, user_key) ON DELETE CASCADE
);
CREATE TABLE receipts (
    record_id TEXT PRIMARY KEY,
    user_key  TEXT NOT NULL,
    FOREIGN KEY (record_id, user_key) REFERENCES records (id, user_key) ON DELETE CASCADE
);
CREATE TABLE transactions (
    record_id  TEXT PRIMARY KEY,
    user_key   TEXT NOT NULL,
    receipt_id TEXT,
    FOREIGN KEY (record_id, user_key) REFERENCES records (id, user_key) ON DELETE CASCADE,
    FOREIGN KEY (receipt_id, user_key) REFERENCES records (id, user_key) ON DELETE CASCADE
);
CREATE TABLE cards (
    record_id      TEXT PRIMARY KEY,
    user_key       TEXT NOT NULL,
    card_number    BLOB,
    receipt_id     TEXT,
    transaction_id TEXT,
    FOREIGN KEY (record_id, user_key) REFERENCES records (id, user_key) ON DELETE CASCADE,
    FOREIGN KEY (receipt_id, user_key) REFERENCES records (id, user_key) ON DELETE CASCADE,
    FOREIGN KEY (transaction_id, user_key) REFERENCES records (id, user_key) ON DELETE CASCADE
);
CREATE TABLE accounts (
    record_id      TEXT PRIMARY KEY,
    user_key       TEXT NOT NULL,
    account_number BLOB,
    iban           BLOB,
    receipt_id     TEXT,
    transaction_id TEXT,
    FOREIGN KEY (record_id, user_key) REFERENCES records (id, user_key) ON DELETE CASCADE,
    FOREIGN KEY (receipt_id, user_key) REFERENCES records (id, user_key) ON DELETE CASCADE,
    FOREIGN KEY (transaction_id, user_key) REFERENCES records (id, user_key) ON DELETE CASCADE
);
CREATE TABLE extracted_fields (
    id               TEXT PRIMARY KEY CHECK (length(id) = 32),
    user_key         TEXT NOT NULL,
    record_id        TEXT NOT NULL,
    name             TEXT NOT NULL,
    raw_value        BLOB,
    normalized_value BLOB,
    field_status     TEXT NOT NULL,
    source_check     TEXT,
    evidence         BLOB,
    UNIQUE (id, user_key),
    FOREIGN KEY (record_id, user_key) REFERENCES records (id, user_key) ON DELETE CASCADE
);
CREATE TABLE field_versions (
    field_id           TEXT NOT NULL,
    user_key           TEXT NOT NULL,
    version            INTEGER NOT NULL,
    value              BLOB,
    source             TEXT NOT NULL CHECK (source IN ('ai_pass2', 'validation', 'user')),
    actor              TEXT NOT NULL,
    created_at         REAL NOT NULL,
    supersedes_version INTEGER,
    restores_version   INTEGER,
    PRIMARY KEY (field_id, version),
    FOREIGN KEY (field_id, user_key) REFERENCES extracted_fields (id, user_key) ON DELETE CASCADE
);
CREATE TRIGGER field_versions_append_only BEFORE UPDATE ON field_versions
BEGIN SELECT RAISE(ABORT, 'field_versions is append-only'); END;
CREATE TABLE classifications (
    id              TEXT PRIMARY KEY CHECK (length(id) = 32),
    user_key        TEXT NOT NULL,
    image_id        TEXT NOT NULL,
    subject_type    TEXT NOT NULL CHECK (subject_type IN ('image', 'record')),
    subject_id      TEXT NOT NULL,
    dimension       TEXT NOT NULL,
    value           TEXT NOT NULL,
    source          TEXT NOT NULL,
    confidence      REAL,
    confidence_kind TEXT,
    is_current      INTEGER NOT NULL CHECK (is_current IN (0, 1)),
    supersedes_id   TEXT,
    created_at      REAL NOT NULL,
    FOREIGN KEY (image_id, user_key) REFERENCES images (id, user_key) ON DELETE CASCADE
);
CREATE TABLE quality_assessments (
    job_id            TEXT PRIMARY KEY,
    user_key          TEXT NOT NULL,
    processing_status TEXT NOT NULL,
    technical_reason  TEXT,
    FOREIGN KEY (job_id, user_key) REFERENCES processing_jobs (id, user_key) ON DELETE CASCADE
);
CREATE TABLE quality_issues (
    job_id   TEXT NOT NULL,
    user_key TEXT NOT NULL,
    issue    TEXT NOT NULL,
    source   TEXT NOT NULL,
    PRIMARY KEY (job_id, issue),
    FOREIGN KEY (job_id, user_key) REFERENCES processing_jobs (id, user_key) ON DELETE CASCADE
);
CREATE TABLE validation_findings (
    id        TEXT PRIMARY KEY CHECK (length(id) = 32),
    user_key  TEXT NOT NULL,
    record_id TEXT NOT NULL,
    field_id  TEXT,
    kind      TEXT NOT NULL,
    FOREIGN KEY (record_id, user_key) REFERENCES records (id, user_key) ON DELETE CASCADE
);
CREATE TABLE review_states (
    subject_type           TEXT NOT NULL CHECK (subject_type IN ('image', 'record', 'field')),
    subject_id             TEXT NOT NULL,
    user_key               TEXT NOT NULL,
    image_id               TEXT NOT NULL,
    state                  TEXT NOT NULL CHECK (state IN
                               ('unreviewed', 'reviewed', 'flagged_incorrect', 'marked_unreadable')),
    manual_review_required INTEGER NOT NULL DEFAULT 0 CHECK (manual_review_required IN (0, 1)),
    updated_at             REAL NOT NULL,
    PRIMARY KEY (subject_type, subject_id),
    FOREIGN KEY (image_id, user_key) REFERENCES images (id, user_key) ON DELETE CASCADE
);
-- Append-only (UPDATE forbidden; DELETE only by purge, which deletes the whole image).
CREATE TABLE audit_events (
    id           INTEGER PRIMARY KEY,
    user_key     TEXT NOT NULL,
    image_id     TEXT NOT NULL,
    subject_type TEXT NOT NULL,
    subject_id   TEXT NOT NULL,
    action       TEXT NOT NULL CHECK (action IN ('correct_category', 'correct_type',
                     'change_role', 'correct_kind', 'mark_reviewed', 'flag_incorrect',
                     'mark_unreadable', 'restore_ai', 'delete', 'restore',
                     'permanent_delete', 'empty_trash')),
    old_value    BLOB,
    new_value    BLOB,
    at           REAL NOT NULL,
    FOREIGN KEY (image_id, user_key) REFERENCES images (id, user_key) ON DELETE CASCADE
);
CREATE TRIGGER audit_events_append_only BEFORE UPDATE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;

-- Prices entered by the owner from the official source (Plan §9.2). Never edited.
CREATE TABLE pricing_versions (
    id                      INTEGER PRIMARY KEY,
    model                   TEXT NOT NULL,
    currency                TEXT NOT NULL CHECK (currency = 'USD'),
    valid_from              REAL NOT NULL,
    valid_to                REAL,
    input_hit_per_m_micro   INTEGER NOT NULL CHECK (input_hit_per_m_micro >= 0),
    input_miss_per_m_micro  INTEGER NOT NULL CHECK (input_miss_per_m_micro >= 0),
    output_per_m_micro      INTEGER NOT NULL CHECK (output_per_m_micro >= 0),
    offpeak_start_minute    INTEGER CHECK (offpeak_start_minute BETWEEN 0 AND 1439),
    offpeak_end_minute      INTEGER CHECK (offpeak_end_minute BETWEEN 0 AND 1439),
    offpeak_input_hit_per_m_micro  INTEGER,
    offpeak_input_miss_per_m_micro INTEGER,
    offpeak_output_per_m_micro     INTEGER,
    source                  TEXT NOT NULL,
    checked_on              TEXT NOT NULL,
    created_at              REAL NOT NULL
);
CREATE TRIGGER pricing_versions_immutable BEFORE UPDATE ON pricing_versions
BEGIN SELECT RAISE(ABORT, 'pricing_versions are never edited'); END;
CREATE TRIGGER pricing_versions_no_delete BEFORE DELETE ON pricing_versions
BEGIN SELECT RAISE(ABORT, 'pricing_versions are never deleted'); END;

-- One row per request attempt (Plan §9.1). Missing usage is NULL with usage_available = 0.
CREATE TABLE token_usage (
    id                   TEXT PRIMARY KEY CHECK (length(id) = 32),
    user_key             TEXT NOT NULL,
    job_id               TEXT NOT NULL,
    pass                 TEXT NOT NULL CHECK (pass IN ('extraction', 'correction')),
    attempt              INTEGER NOT NULL CHECK (attempt >= 1),
    model                TEXT NOT NULL,
    prompt_version       TEXT NOT NULL,
    outcome              TEXT NOT NULL,
    duration_ms          INTEGER NOT NULL,
    input_tokens         INTEGER,
    output_tokens        INTEGER,
    total_tokens         INTEGER,
    cache_hit_tokens     INTEGER,
    cache_miss_tokens    INTEGER,
    reasoning_tokens     INTEGER,
    usage_available      INTEGER NOT NULL CHECK (usage_available IN (0, 1)),
    pricing_version_id   INTEGER REFERENCES pricing_versions (id),
    estimated_cost_micro INTEGER,
    currency             TEXT,
    created_at           REAL NOT NULL,
    CHECK (usage_available = 1 OR (input_tokens IS NULL AND output_tokens IS NULL
                                   AND total_tokens IS NULL AND estimated_cost_micro IS NULL)),
    FOREIGN KEY (job_id, user_key) REFERENCES processing_jobs (id, user_key) ON DELETE CASCADE
);

CREATE TABLE exports (
    id             TEXT PRIMARY KEY CHECK (length(id) = 32),
    user_key       TEXT NOT NULL REFERENCES users (user_key),
    created_at     REAL NOT NULL,
    filters_json   TEXT NOT NULL,
    parts          INTEGER NOT NULL,
    status         TEXT NOT NULL,
    item_count     INTEGER NOT NULL,
    size           INTEGER NOT NULL,
    file_id        TEXT,
    expires_at     REAL NOT NULL,
    downloads_left INTEGER NOT NULL
);
CREATE TABLE queue_state (
    name  TEXT PRIMARY KEY,
    value TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE job_sources (
    source_hash TEXT PRIMARY KEY,
    user_key    TEXT NOT NULL,
    job_id      TEXT NOT NULL,
    FOREIGN KEY (job_id, user_key) REFERENCES processing_jobs (id, user_key) ON DELETE CASCADE
) WITHOUT ROWID;

-- Aggregates (Plan §8.8): counts and totals only, never content.
ALTER TABLE user_daily_usage ADD COLUMN input_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE user_daily_usage ADD COLUMN output_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE user_daily_usage ADD COLUMN cost_micro INTEGER NOT NULL DEFAULT 0;
ALTER TABLE user_daily_usage ADD COLUMN cost_unknown INTEGER NOT NULL DEFAULT 0;
ALTER TABLE global_daily_stats ADD COLUMN input_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE global_daily_stats ADD COLUMN output_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE global_daily_stats ADD COLUMN cost_micro INTEGER NOT NULL DEFAULT 0;
ALTER TABLE global_daily_stats ADD COLUMN cost_unknown INTEGER NOT NULL DEFAULT 0;
