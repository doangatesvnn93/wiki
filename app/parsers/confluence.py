"""Lấy trang Confluence (Cloud hoặc Server/Data Center) và đổi storage format sang Block."""
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, unquote_plus, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup, NavigableString, Tag

from ..config import Settings
from . import Block, Parsed, ParseError


@dataclass
class ConfluencePage:
    id: str
    title: str
    url: str
    storage: str


class ConfluenceClient:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        if not settings.confluence_base_url or not settings.confluence_token:
            raise ParseError("Chưa cấu hình Confluence (CONFLUENCE_BASE_URL và CONFLUENCE_TOKEN).")
        self.cloud = settings.confluence_type == "cloud"
        self.base = settings.confluence_base_url
        if self.cloud and not self.base.endswith("/wiki"):
            self.base += "/wiki"
        self.max_pages = settings.confluence_max_pages
        auth, headers = None, {"Accept": "application/json"}
        if self.cloud:
            auth = (settings.confluence_email, settings.confluence_token)
        else:
            headers["Authorization"] = f"Bearer {settings.confluence_token}"
        self.http = httpx.Client(auth=auth, headers=headers, timeout=30, transport=transport)

    def _get(self, path: str, **params) -> dict:
        url = path if path.startswith("http") else self.base + path
        # Token chỉ được gửi tới đúng máy chủ đã cấu hình.
        if urlparse(url).netloc != urlparse(self.base).netloc:
            raise ParseError("Đường dẫn không thuộc máy chủ Confluence đã cấu hình.")
        try:
            r = self.http.get(url, params=params or None)
        except httpx.HTTPError as exc:
            raise ParseError(f"Không kết nối được Confluence: {exc.__class__.__name__}.") from exc
        if r.status_code in (401, 403):
            raise ParseError("Confluence từ chối truy cập. Kiểm tra token và quyền xem trang.")
        if r.status_code == 404:
            raise ParseError("Không tìm thấy trang Confluence, hoặc token không có quyền xem.")
        if r.status_code >= 400:
            raise ParseError(f"Confluence trả về lỗi {r.status_code}.")
        return r.json()

    def resolve(self, url: str) -> str:
        """URL trang -> id trang."""
        url = url.strip()
        if url.isdigit():
            return url
        parsed = urlparse(url)
        if parsed.netloc != urlparse(self.base).netloc:
            raise ParseError(f"Link phải thuộc {self.base}.")
        if m := re.search(r"/pages/(?:edit-v2/)?(\d+)", parsed.path):
            return m.group(1)
        if page_id := parse_qs(parsed.query).get("pageId"):
            return page_id[0]
        if not self.cloud and (m := re.search(r"/display/([^/]+)/([^/]+)", parsed.path)):
            found = self._get("/rest/api/content", spaceKey=unquote_plus(m[1]), title=unquote_plus(m[2]))
            if found.get("results"):
                return found["results"][0]["id"]
        raise ParseError("Không nhận ra link. Hãy mở trang Confluence và chép link đầy đủ có số id trang.")

    def page(self, page_id: str) -> ConfluencePage:
        if self.cloud:
            data = self._get(f"/api/v2/pages/{page_id}", **{"body-format": "storage"})
        else:
            data = self._get(f"/rest/api/content/{page_id}", expand="body.storage")
        return ConfluencePage(str(data["id"]), data["title"],
                              self.base + data.get("_links", {}).get("webui", ""),
                              data["body"]["storage"]["value"])

    def children(self, page_id: str) -> list[str]:
        path = f"/api/v2/pages/{page_id}/children" if self.cloud else f"/rest/api/content/{page_id}/child/page"
        ids, data = [], self._get(path, limit=100)
        while True:
            ids += [str(p["id"]) for p in data["results"]]
            following = data.get("_links", {}).get("next")
            if not following:
                return ids
            # Cloud trả về đường dẫn đã gồm /wiki; Server trả về đường dẫn sau context path.
            data = self._get(urljoin(self.base, following) if self.cloud else following)

    def tree(self, page_id: str, include_children: bool):
        """Sinh lần lượt các trang; dừng ở giới hạn max_pages."""
        queue, seen = [page_id], set()
        while queue:
            current = queue.pop(0)
            if current in seen:
                continue
            if len(seen) >= self.max_pages:
                raise ParseError(f"Cây trang vượt giới hạn {self.max_pages} trang (CONFLUENCE_MAX_PAGES).")
            seen.add(current)
            yield self.page(current)
            if include_children:
                queue += self.children(current)


def parse_storage(page: ConfluencePage) -> Parsed:
    soup = BeautifulSoup(page.storage, "html.parser")
    warnings = []
    images = len(soup.find_all(["ac:image"]))
    if images:
        warnings.append(f"Có {images} hình chưa được đọc; nội dung trong hình không vào wiki.")
    for junk in soup.find_all(["ac:parameter", "ac:image", "ri:attachment", "script", "style"]):
        junk.decompose()
    blocks: list[Block] = []

    def text_of(node) -> str:
        return " ".join(node.get_text(" ").split())

    def add_text(text: str):
        if text:
            blocks.append(Block("text", text))

    def items(lst: Tag, depth: int) -> list[str]:
        out = []
        for li in lst.find_all("li", recursive=False):
            nested = [n.extract() for n in li.find_all(["ul", "ol"]) if n.find_parent("li") is li]
            out.append("  " * depth + "- " + text_of(li))
            for n in nested:
                out += items(n, depth + 1)
        return out

    def walk(node):
        for child in list(node.children):
            if isinstance(child, NavigableString):
                add_text(" ".join(str(child).split()))
            elif re.fullmatch(r"h[1-6]", child.name):
                if text_of(child):
                    blocks.append(Block("heading", text_of(child), level=int(child.name[1])))
            elif child.name in ("ul", "ol"):
                add_text("\n".join(items(child, 0)))
            elif child.name == "table":
                rows = [[text_of(c) for c in tr.find_all(["td", "th"], recursive=False)]
                        for tr in child.find_all("tr") if tr.find_parent("table") is child]
                rows = [r for r in rows if any(r)]
                if rows:
                    blocks.append(Block("table", rows=rows))
            elif child.name in ("p", "pre", "blockquote", "ac:plain-text-body"):
                add_text(text_of(child))
            elif child.find(["p", "table", "ul", "ol", "pre", re.compile(r"h[1-6]"), "ac:plain-text-body"]):
                walk(child)
            else:
                add_text(text_of(child))

    walk(soup)
    return Parsed(page.title, blocks, warnings)
