"""Tìm kiếm kết hợp: từ khoá không phân biệt dấu (PostgreSQL FTS) và ngữ nghĩa (pgvector)."""
import logging
import re
import threading
import unicodedata
from collections import defaultdict
from typing import Protocol

from .db import Database
from .trace import span

logger = logging.getLogger(__name__)

STOPWORDS = set("la va cua cho cac nhung mot co khong duoc trong khi thi ma nay do voi tu den o ve bi nhu the nao "
                "gi ai sao toi ban minh hay hoac se da dang can phai neu bao nhieu lam".split())
DIMENSIONS = 1024  # bge-m3; đổi sang model khác số chiều cần migration cho cột embedding
EMBED_BATCH = 32


class Embedder(Protocol):
    name: str

    def documents(self, texts: list[str]) -> list[list[float]]: ...

    def query(self, text: str) -> list[float]: ...


class OllamaEmbedder:
    def __init__(self, model: str, base_url: str, keep_alive: int = 1800):
        from langchain_ollama import OllamaEmbeddings
        self.name = model
        self._client = OllamaEmbeddings(model=model, base_url=base_url, keep_alive=keep_alive, client_kwargs={"timeout": 120})

    def documents(self, texts):
        with span("embed", self.name, {"count": len(texts), "first": texts[0] if texts else ""}):
            return self._client.embed_documents(texts)

    def query(self, text):
        with span("embed", self.name, text):
            return self._client.embed_query(text)


def fold(text: str) -> str:
    """Bỏ dấu, viết thường, chỉ giữ chữ và số: 'Hạn mức Đỏ 5.000' -> 'han muc do 5 000'."""
    text = unicodedata.normalize("NFD", text.lower()).replace("đ", "d")
    return " ".join(re.findall(r"[a-z0-9]+", "".join(c for c in text if not unicodedata.combining(c))))


def without_urls(text: str) -> str:
    """Giữ chữ của link, bỏ địa chỉ: địa chỉ chỉ để bấm, đưa vào tìm kiếm thì thành nhiễu."""
    return re.sub(r"https?://\S+", "", re.sub(r"\]\(https?://[^)\s]*\)", "]", text))


def slugify(text: str) -> str:
    return fold(text).replace(" ", "-")[:80].strip("-") or "trang"


def terms(query: str) -> list[str]:
    """Tiếng Việt tách theo âm tiết, nên thêm cụm hai âm tiết ("han <-> muc") để tăng độ chính xác."""
    words = fold(query).split()
    singles = {w for w in words if w not in STOPWORDS and (len(w) > 1 or w.isdigit())}
    pairs = {f"{a} <-> {b}" for a, b in zip(words, words[1:]) if not (a in STOPWORDS and b in STOPWORDS)}
    return sorted(singles | pairs)


def keyword_search(con, table: str, query: str, limit: int) -> list[tuple[int, float]]:
    """Xếp theo tổng độ hiếm (IDF) của các từ khớp, giảm nhẹ theo độ dài. PostgreSQL không có sẵn IDF trong ts_rank.

    Trả về (id, độ phủ): phần độ hiếm của câu hỏi mà mục đó khớp, từ 0 đến 1. Mã "TS-07" khớp trọn thì gần 1,
    còn câu dài chỉ trùng vài âm tiết phổ biến thì gần 0."""
    assert table in ("chunks", "pages")
    wanted = terms(query)
    if not wanted:
        return []
    rows = con.execute(f"""
        WITH hits AS MATERIALIZED (
          SELECT t.term, c.id, length(c.fts) AS len FROM unnest(%s::text[]) AS t(term)
          JOIN {table} c ON c.fts @@ to_tsquery('simple', t.term)),
        idf AS (SELECT t.term, ln(1 + (SELECT count(*) FROM {table})::float / greatest(count(h.id), 1)) AS w
                FROM unnest(%s::text[]) AS t(term) LEFT JOIN hits h USING (term) GROUP BY t.term)
        SELECT id, sum(w) / (SELECT sum(w) FROM idf) AS coverage FROM hits JOIN idf USING (term) GROUP BY id, len
        ORDER BY sum(w) / (1 + ln(1 + len / 100.0)) DESC, id LIMIT %s""", (wanted, wanted, limit))
    return [(r["id"], float(r["coverage"])) for r in rows]


class Search:
    def __init__(self, db: Database, embedder: Embedder | None):
        self.db, self.embedder = db, embedder
        self._lock = threading.Lock()

    def index_missing(self) -> int:
        """Tính vector cho các đoạn chưa có, hoặc có từ model cũ. Trả về số đoạn đã tính."""
        if not self.embedder:
            return 0
        done = 0
        with self._lock:
            while True:
                with self.db.connect() as con:
                    rows = con.execute("""SELECT id, heading, text FROM chunks WHERE embed_model IS DISTINCT FROM %s
                                          ORDER BY id LIMIT %s""", (self.embedder.name, EMBED_BATCH)).fetchall()
                if not rows:
                    return done
                vectors = self.embedder.documents([f"{r['heading']}\n{without_urls(r['text'])}" for r in rows])
                if any(len(v) != DIMENSIONS for v in vectors):
                    raise ValueError(f"Model embedding {self.embedder.name} không trả về {DIMENSIONS} chiều.")
                with self.db.connect() as con:
                    con.cursor().executemany("UPDATE chunks SET embedding=%s::vector, embed_model=%s WHERE id=%s",
                                             [(str(v), self.embedder.name, r["id"]) for v, r in zip(vectors, rows)])
                done += len(rows)

    def _semantic(self, con, vector: list[float], limit: int) -> list[int]:
        rows = con.execute("""SELECT id FROM chunks WHERE embed_model=%s
                              ORDER BY embedding <=> %s::vector LIMIT %s""", (self.embedder.name, str(vector), limit))
        return [r["id"] for r in rows]

    def chunks(self, queries: list[str], limit: int) -> list[int]:
        """Gộp thứ hạng của mọi truy vấn và cả hai cách tìm."""
        with span("search", "Tìm đoạn tài liệu", {"queries": queries, "limit": limit}) as step:
            rankings, labels = self._rankings(queries, limit)
            result = fuse(rankings, limit)
            if step:
                step.output = {"chosen": result, "rankings": [
                    {**label, "weight": round(weight, 2), "ids": [i for i, _ in ranking], "confidence": [round(c, 2) for _, c in ranking]}
                    for label, (weight, ranking) in zip(labels, rankings)]}
        return result

    def _rankings(self, queries: list[str], limit: int):
        vectors = []
        if self.embedder:
            try:
                vectors = [self.embedder.query(q) for q in queries]
            except Exception as exc:  # embedding hỏng thì vẫn trả lời được bằng từ khoá
                logger.warning("Không tính được embedding cho câu hỏi: %s", exc)
        with self.db.connect() as con:
            rankings = [(w, keyword_search(con, "chunks", q, limit * 2)) for q, w in zip(queries, _weights(queries))]
            rankings += [(w, [(i, 1.0) for i in self._semantic(con, v, limit * 2)])
                         for v, w in zip(vectors, _weights(queries))]
        return rankings, [{"by": "từ khoá", "query": q} for q in queries] + [{"by": "ngữ nghĩa", "query": q} for q in queries[:len(vectors)]]

    def pages(self, queries: list[str], limit: int) -> list[int]:
        with span("search", "Tìm trang wiki", {"queries": queries, "limit": limit}) as step:
            with self.db.connect() as con:
                result = fuse([(w, keyword_search(con, "pages", q, limit * 2))
                               for q, w in zip(queries, _weights(queries))], limit)
            if step:
                step.output = {"chosen": result}
        return result


def _weights(queries: list[str]) -> list[float]:
    """Câu hỏi gốc đứng đầu danh sách và nặng bằng tất cả truy vấn do model viết thêm cộng lại."""
    return [1.0] + [1 / (len(queries) - 1)] * (len(queries) - 1) if len(queries) > 1 else [1.0] * len(queries)


def fuse(rankings: list[tuple[float, list[tuple[int, float]]]], limit: int) -> list[int]:
    """Reciprocal rank fusion có trọng số. Mỗi danh sách là (trọng số, [(id, độ tin cậy)]) theo thứ tự.

    Hằng số 10 thay vì 60 quen dùng: danh sách ở đây ngắn, với 60 thì đứng thứ 10 ở hai danh sách thắng đứng đầu một."""
    scores: dict[int, float] = defaultdict(float)
    for weight, ranking in rankings:
        for rank, (item, confidence) in enumerate(ranking):
            scores[item] += weight * confidence / (10 + rank)
    return sorted(scores, key=lambda i: (-scores[i], i))[:limit]


def index_page(con, page_id: int) -> None:
    """Chỉ trang đã xuất bản mới tìm được."""
    page = con.execute("SELECT * FROM pages WHERE id=%s", (page_id,)).fetchone()
    if page:
        text = fold(f"{page['title']}\n{page['summary']}\n{page['body']}") if page["status"] == "published" else ""
        con.execute("UPDATE pages SET fts=to_tsvector('simple', %s) WHERE id=%s", (text, page_id))
