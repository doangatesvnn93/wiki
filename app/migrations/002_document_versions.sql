-- Lịch sử phiên bản tài liệu: để xem lại, so sánh, khôi phục và gộp file chỉ chứa phần sửa đổi.
CREATE TABLE document_versions (
  document_id bigint NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  version int NOT NULL,
  action text NOT NULL CHECK (action IN ('upload','overwrite','merge','restore')),
  filename text,                       -- file đã tải lên; NULL với Confluence
  file_path text,
  merged boolean NOT NULL DEFAULT false, -- nội dung là kết quả gộp, không nằm trọn trong file nào
  blocks jsonb,                        -- NULL: bản có trước khi có lịch sử, đọc lại từ file khi cần
  warnings jsonb NOT NULL DEFAULT '[]',
  note text NOT NULL DEFAULT '',
  created_by text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (document_id, version)
);
CREATE INDEX document_versions_filename ON document_versions (filename);
INSERT INTO document_versions (document_id, version, action, filename, file_path, warnings, created_by, created_at)
SELECT id, version, 'upload', CASE WHEN source_type <> 'confluence' THEN source_ref END, file_path, warnings, uploaded_by, updated_at
FROM documents;
