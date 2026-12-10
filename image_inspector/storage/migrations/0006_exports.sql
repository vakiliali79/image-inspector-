-- P12: data export (Plan §22).
-- The export history row (no content): selection description without free text, parts,
-- counts, status and a failure code. The per-export key and the download token are never
-- stored: they live only in the API process's memory.
ALTER TABLE exports ADD COLUMN full_numbers INTEGER NOT NULL DEFAULT 0
    CHECK (full_numbers IN (0, 1));
ALTER TABLE exports ADD COLUMN finished_at REAL;
ALTER TABLE exports ADD COLUMN failure TEXT
    CHECK (failure IS NULL OR failure IN ('too_large', 'disk_full', 'storage', 'internal',
                                         'restart', 'items_changed'));
ALTER TABLE exports ADD COLUMN link_expires_at REAL;
CREATE INDEX exports_user ON exports (user_key, created_at);
CREATE INDEX exports_status ON exports (status);

-- The images an open export contains: when any of them is deleted, the export file goes.
-- Rows are removed when the export reaches a final state and at delete-all.
CREATE TABLE export_items (
    export_id TEXT NOT NULL CHECK (length(export_id) = 32),
    user_key  TEXT NOT NULL,
    image_id  TEXT NOT NULL,
    PRIMARY KEY (export_id, image_id)
) WITHOUT ROWID;
CREATE INDEX export_items_image ON export_items (image_id);
