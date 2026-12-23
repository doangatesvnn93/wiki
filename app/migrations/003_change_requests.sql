-- BRD dạng yêu cầu thay đổi (hiện trạng, sửa thành): AI tách, BA duyệt, rồi áp dụng vào tài liệu gốc.
ALTER TABLE document_versions DROP CONSTRAINT document_versions_action_check;
ALTER TABLE document_versions ADD CONSTRAINT document_versions_action_check
  CHECK (action IN ('upload','overwrite','merge','change','restore'));

CREATE TABLE change_requests (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  document_id bigint NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  base_version int NOT NULL,           -- bản mà các vị trí trong changes và decisions trỏ vào
  filename text NOT NULL,
  file_path text NOT NULL,
  blocks jsonb NOT NULL,
  warnings jsonb NOT NULL DEFAULT '[]',
  -- queued: chờ AI đọc; ready: chờ BA duyệt; scheduled: đã duyệt, chờ tới ngày hiệu lực
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','ready','failed','scheduled','applied','cancelled')),
  error text NOT NULL DEFAULT '',
  changes jsonb NOT NULL DEFAULT '[]',   -- AI tách ra, chữ nguyên văn từ file
  unused jsonb NOT NULL DEFAULT '[]',    -- dòng của file không nằm trong thay đổi nào
  decisions jsonb NOT NULL DEFAULT '[]', -- lựa chọn của BA
  effective_date date,
  created_by text NOT NULL,
  approved_by text,
  applied_version int,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX change_requests_doc ON change_requests (document_id);
