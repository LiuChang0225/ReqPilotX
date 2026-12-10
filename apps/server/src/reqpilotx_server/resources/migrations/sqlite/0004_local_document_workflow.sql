ALTER TABLE projects ADD COLUMN knowledge_base_version INTEGER NOT NULL DEFAULT 0;
ALTER TABLE sor_documents ADD COLUMN storage_key TEXT NOT NULL DEFAULT '';
ALTER TABLE sor_documents ADD COLUMN workflow_stage TEXT NOT NULL DEFAULT 'UPLOADED';
ALTER TABLE sor_documents ADD COLUMN requirement_set_version INTEGER NOT NULL DEFAULT 0;
ALTER TABLE sor_documents ADD COLUMN extraction_locked_at TEXT NOT NULL DEFAULT '';
ALTER TABLE sor_documents ADD COLUMN ai_status TEXT NOT NULL DEFAULT 'NOT_RUN';
ALTER TABLE sor_documents ADD COLUMN ai_assessed_at TEXT NOT NULL DEFAULT '';
ALTER TABLE sor_documents ADD COLUMN ai_requirement_set_version INTEGER NOT NULL DEFAULT 0;
ALTER TABLE sor_documents ADD COLUMN ai_knowledge_base_version INTEGER NOT NULL DEFAULT 0;
ALTER TABLE sor_documents ADD COLUMN preview_status TEXT NOT NULL DEFAULT 'NOT_READY';
ALTER TABLE sor_documents ADD COLUMN preview_generated_at TEXT NOT NULL DEFAULT '';
ALTER TABLE sor_documents ADD COLUMN preview_file_mtime TEXT NOT NULL DEFAULT '';
ALTER TABLE sor_documents ADD COLUMN preview_error TEXT NOT NULL DEFAULT '';
ALTER TABLE sor_documents ADD COLUMN preview_generation_id TEXT NOT NULL DEFAULT '';
ALTER TABLE sor_documents ADD COLUMN active_requirement_set_id TEXT NOT NULL DEFAULT '';
ALTER TABLE sor_documents ADD COLUMN updated_at TEXT NOT NULL DEFAULT '';
ALTER TABLE sor_documents ADD COLUMN publication_currentness_generation INTEGER NOT NULL DEFAULT 0
    CHECK (publication_currentness_generation >= 0);

CREATE TRIGGER trg_table_projection_publication_currentness
AFTER INSERT ON table_projection_revisions
BEGIN
    UPDATE sor_documents SET publication_currentness_generation = publication_currentness_generation + 1
    WHERE id = NEW.sor_document_id;
END;

CREATE TRIGGER trg_extraction_result_publication_currentness
AFTER UPDATE OF result ON runtime_jobs
WHEN NEW.kind = 'document.extract' AND NEW.aggregate_type = 'sor-document' AND NEW.result IS NOT OLD.result
BEGIN
    UPDATE sor_documents SET publication_currentness_generation = publication_currentness_generation + 1
    WHERE id = NEW.aggregate_id;
END;
