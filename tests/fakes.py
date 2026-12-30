"""LLM, embedding và máy chủ đăng nhập giả: đủ để chạy toàn bộ luồng mà không cần dịch vụ ngoài."""
import re

from app.changes import Found, FoundChanges
from app.harness import Draft, Plan, PlannedPage, SkippedChunk
from app.llm import Citation, Text
from app.qa import Queries
from app.search import DIMENSIONS, fold, slugify

DOAN = re.compile(r'<doan id="(\d+)" muc="([^"]*)">\n(.*?)\n</doan>', re.S)


class FakeLLM:
    """Mỗi mục cấp 1 thành một trang; thân trang chép lại đoạn nguồn kèm trích dẫn."""

    max_chars = 200_000
    small = False
    links = True
    max_chunks = 12

    def __init__(self):
        self.calls = []
        self.forget: set[int] = set()   # chunk cố tình bỏ sót khi phân trang
        self.corrupt = 0                # số bản nháp đầu bị chèn số bịa

    def structured(self, system, prompt, schema, effort):
        self.calls.append((schema.__name__, prompt))
        if schema is Queries:
            return Queries(queries=[prompt.split("Câu hỏi: ")[-1]])
        if schema is FoundChanges:
            return self._changes(prompt)
        chunks = [(int(i), h, t) for i, h, t in DOAN.findall(prompt)]
        if schema is Plan:
            groups, skipped = {}, []
            for i, heading, text in chunks:
                if i in self.forget:
                    continue
                parts = heading.split(" > ")
                if len(parts) == 1:
                    skipped.append(SkippedChunk(chunk_id=i, reason="Trang bìa"))
                    continue
                groups.setdefault(re.sub(r"^[\d.]+\s*", "", parts[1]), []).append(i)
            return Plan(skipped=skipped, pages=[PlannedPage(
                slug=slugify(t), title=t, category="Quy định", summary=f"Thông tin về {t}", chunk_ids=ids)
                for t, ids in groups.items()])
        body = "\n\n".join(self._cite(text, i) for i, _, text in chunks)
        if self.corrupt:
            self.corrupt -= 1
            body += f"\n\nPhí là 987654 đồng [#{chunks[0][0]}]."
        return Draft(body="## Nội dung\n\n" + body)

    @staticmethod
    def _changes(prompt):
        """Ghép dòng hiện trạng với dòng sửa thành theo thứ tự xuất hiện."""
        def numbers(pattern):
            return [int(n) for n in re.findall(rf"^\[(\d+)\] {pattern}", prompt, re.M | re.I)]
        old = numbers(r"(?:\(cột hiện trạng\) |hiện trạng:)")
        new = numbers(r"(?:\(cột sửa thành\) |sửa thành:)")
        steps = re.findall(r"Bước \d+", prompt)
        return FoundChanges(changes=[
            *(Found(step=s, kind="replace", current=[a], new=[b], current_part="", new_part="") for a, b, s in zip(old, new, steps)),
            *(Found(step="", kind="add", current=[], new=[n], current_part="", new_part="") for n in numbers("Bổ sung:"))])

    @staticmethod
    def _cite(text, i):
        out = []
        for part in text.split("\n\n"):
            if part.startswith("|"):
                lines = part.split("\n")
                out.append("\n".join(lines[:2] + [l[:-2] + f" [#{i}] |" for l in lines[2:]]))
            else:
                out.append(f"{part} [#{i}]")
        return "\n\n".join(out)

    def answer(self, system, history, sources, question, effort):
        self.calls.append(("answer", question))
        if "thời tiết" in question:
            yield Text("Tài liệu chưa có thông tin này.")
            return
        index = next((i for i, s in enumerate(sources) if not s.title.startswith("Wiki:")), 0)
        yield Text("Theo tài liệu: ")
        yield Text(sources[index].text)
        yield Citation(index, sources[index].text[:80])
        yield Text("\n\nXem thêm trên wiki.")
        yield Citation(len(sources) - 1, sources[-1].text[:80])


class FakeEmbedder:
    """Vector đếm từ; thêm một từ đồng nghĩa để phân biệt được với tìm theo từ khoá."""
    name = "fake"
    synonyms = {"tran": "han"}

    def documents(self, texts):
        return [self.query(t) for t in texts]

    def query(self, text):
        vector = [0.0] * DIMENSIONS
        for word in fold(text).split():
            vector[sum(map(ord, self.synonyms.get(word, word))) * 31 % DIMENSIONS] += 1
        return vector
