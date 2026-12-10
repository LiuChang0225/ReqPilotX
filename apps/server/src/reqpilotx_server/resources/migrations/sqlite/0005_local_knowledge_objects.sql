ALTER TABLE knowledge_documents ADD COLUMN storage_key TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_document_syncs ADD COLUMN payload_storage_key TEXT NOT NULL DEFAULT '';

CREATE INDEX idx_knowledge_documents_storage_key ON knowledge_documents(storage_key)
    WHERE storage_key <> '';
CREATE INDEX idx_knowledge_document_syncs_payload_storage_key ON knowledge_document_syncs(payload_storage_key)
    WHERE payload_storage_key <> '';
