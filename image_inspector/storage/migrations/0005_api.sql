-- P11: Mini App API (Plan §11, §12.4, §14.1).
-- requested_by: who asked for a job. The API process never sends a request to the
-- processor; a retry it records ('api') is picked up and run by the bot.
ALTER TABLE processing_jobs ADD COLUMN requested_by TEXT NOT NULL DEFAULT 'bot'
    CHECK (requested_by IN ('bot', 'api'));
CREATE INDEX processing_jobs_api ON processing_jobs (stage) WHERE requested_by = 'api';
CREATE INDEX processing_jobs_cancel ON processing_jobs (stage) WHERE cancel_requested = 1;
CREATE INDEX processing_jobs_user ON processing_jobs (user_key, queued_at);

-- List and filter indexes for the API (every query is scoped by user_key).
CREATE INDEX records_image ON records (user_key, image_id);
CREATE INDEX extracted_fields_record ON extracted_fields (record_id);
CREATE INDEX classifications_subject ON classifications (subject_id, dimension);
CREATE INDEX classifications_image ON classifications (user_key, image_id, dimension);
CREATE INDEX token_usage_user ON token_usage (user_key, created_at);
CREATE INDEX validation_findings_field ON validation_findings (field_id);
