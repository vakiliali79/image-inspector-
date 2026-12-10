-- P10: manual editing, review marks and the audit trail (Plan §21, §10).
-- SQLite cannot change a CHECK constraint, so the two tables whose value lists grow are
-- rebuilt with their rows copied unchanged. No other table references them.

-- audit_events: field edits, version restores, the "uncertain" mark and visibility edits.
CREATE TABLE audit_events_v4 (
    id           INTEGER PRIMARY KEY,
    user_key     TEXT NOT NULL,
    image_id     TEXT NOT NULL,
    subject_type TEXT NOT NULL CHECK (subject_type IN ('image', 'record', 'field')),
    subject_id   TEXT NOT NULL,
    action       TEXT NOT NULL CHECK (action IN ('correct_category', 'correct_type',
                     'change_role', 'correct_kind', 'correct_visibility', 'edit_field',
                     'restore_version', 'mark_reviewed', 'flag_incorrect', 'mark_uncertain',
                     'mark_unreadable', 'restore_ai', 'delete', 'restore',
                     'permanent_delete', 'empty_trash')),
    old_value    BLOB,
    new_value    BLOB,
    at           REAL NOT NULL,
    FOREIGN KEY (image_id, user_key) REFERENCES images (id, user_key) ON DELETE CASCADE
);
INSERT INTO audit_events_v4 (id, user_key, image_id, subject_type, subject_id, action,
                             old_value, new_value, at)
    SELECT id, user_key, image_id, subject_type, subject_id, action, old_value, new_value, at
    FROM audit_events;
DROP TABLE audit_events;
ALTER TABLE audit_events_v4 RENAME TO audit_events;
CREATE INDEX audit_events_image ON audit_events (user_key, image_id, id);
CREATE TRIGGER audit_events_append_only BEFORE UPDATE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;

-- review_states: adds the "uncertain" mark.
CREATE TABLE review_states_v4 (
    subject_type           TEXT NOT NULL CHECK (subject_type IN ('image', 'record', 'field')),
    subject_id             TEXT NOT NULL,
    user_key               TEXT NOT NULL,
    image_id               TEXT NOT NULL,
    state                  TEXT NOT NULL CHECK (state IN ('unreviewed', 'reviewed',
                               'flagged_incorrect', 'marked_uncertain', 'marked_unreadable')),
    manual_review_required INTEGER NOT NULL DEFAULT 0 CHECK (manual_review_required IN (0, 1)),
    updated_at             REAL NOT NULL,
    PRIMARY KEY (subject_type, subject_id),
    FOREIGN KEY (image_id, user_key) REFERENCES images (id, user_key) ON DELETE CASCADE
);
INSERT INTO review_states_v4 SELECT subject_type, subject_id, user_key, image_id, state,
    manual_review_required, updated_at FROM review_states;
DROP TABLE review_states;
ALTER TABLE review_states_v4 RENAME TO review_states;
CREATE INDEX review_states_image ON review_states (user_key, image_id);

-- field_versions: a version is never deleted except by the purge of its image.
CREATE INDEX field_versions_field ON field_versions (field_id, user_key, version);
