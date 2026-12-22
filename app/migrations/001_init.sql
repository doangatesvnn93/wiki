CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE documents (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  title text NOT NULL,
  source_type text NOT NULL,           -- docx | pdf | confluence
  source_ref text NOT NULL,            -- tên file hoặc id trang Confluence
  source_url text,
  file_path text,
  content_hash text NOT NULL,
  version int NOT NULL DEFAULT 1,
  warnings jsonb NOT NULL DEFAULT '[]',
  uploaded_by text NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (source_type, source_ref)
);

-- Một đoạn của tài liệu gốc; mọi trích dẫn đều trỏ về đây.
CREATE TABLE chunks (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  document_id bigint NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  ord int NOT NULL,
  heading text NOT NULL,
  page int,
  text text NOT NULL,
  hash text NOT NULL,
  -- new: chưa phân trang; assigned: đã vào wiki; skipped: mục lục, bìa...;
  -- uncovered: model bỏ sót cả sau khi hỏi lại
  state text NOT NULL DEFAULT 'new' CHECK (state IN ('new','assigned','skipped','uncovered')),
  skip_reason text,
  fts tsvector NOT NULL,               -- chữ đã bỏ dấu, do app/search.py tạo
  embedding vector(1024),
  embed_model text                     -- đổi model thì vector cũ được tính lại
);
CREATE INDEX chunks_doc ON chunks (document_id, ord);
CREATE INDEX chunks_fts ON chunks USING gin (fts);
CREATE INDEX chunks_embedding ON chunks USING hnsw (embedding vector_cosine_ops);

CREATE TABLE pages (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  slug text NOT NULL UNIQUE,
  title text NOT NULL,
  category text NOT NULL,
  summary text NOT NULL,
  body text NOT NULL DEFAULT '',
  -- pending: chưa viết; published: đạt kiểm tra; review: cần BA duyệt
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','published','review')),
  issues jsonb NOT NULL DEFAULT '[]',
  dirty boolean NOT NULL DEFAULT true,   -- nguồn đã đổi, cần viết lại
  locked boolean NOT NULL DEFAULT false, -- BA đã sửa tay, harness không ghi đè
  updated_at timestamptz NOT NULL DEFAULT now(),
  fts tsvector NOT NULL DEFAULT ''       -- rỗng khi trang chưa xuất bản
);
CREATE INDEX pages_fts ON pages USING gin (fts);

CREATE TABLE page_sources (
  page_id bigint NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
  chunk_id bigint NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
  PRIMARY KEY (page_id, chunk_id)
);
CREATE INDEX page_sources_chunk ON page_sources (chunk_id);

CREATE TABLE revisions (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  page_id bigint NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
  body text NOT NULL,
  author text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE jobs (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind text NOT NULL,                  -- confluence | build
  payload jsonb NOT NULL DEFAULT '{}',
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','done','failed')),
  log text NOT NULL DEFAULT '',
  created_by text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz
);

CREATE TABLE questions (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  conversation text NOT NULL,
  user_id text NOT NULL,               -- "sub" trong token Keycloak
  username text NOT NULL,
  question text NOT NULL,
  answer text NOT NULL,
  citations jsonb NOT NULL,
  answered boolean NOT NULL,
  feedback smallint CHECK (feedback IN (-1, 1)),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX questions_conv ON questions (conversation, user_id, id);
