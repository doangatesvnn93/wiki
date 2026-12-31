"""Lấy trang Confluence (Cloud hoặc Server/Data Center) và đổi storage format sang Block."""
import base64
import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, unquote_plus, urljoin, urlparse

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
    space: str = ""  # Cloud: id của không gian; Server: mã không gian


class ConfluenceClient:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        if not settings.confluence_ready:
            raise ParseError("Chưa cấu hình Confluence (CONFLUENCE_BASE_URL và CONFLUENCE_TOKEN).")
        self.cloud = settings.confluence_type == "cloud"
        self.base = settings.confluence_base_url
        if self.cloud and not self.base.endswith("/wiki"):
            self.base += "/wiki"
        self.max_pages = settings.confluence_max_pages
        auth, headers = None, {"Accept": "application/json"}
        if self.cloud:
            auth = (settings.confluence_email, settings.confluence_token)
        elif not settings.confluence_token:  # Server trước 7.9 chưa có personal access token
            auth = (settings.confluence_username, settings.confluence_password)
        else:
            headers["Authorization"] = f"Bearer {settings.confluence_token}"
        self.http = httpx.Client(auth=auth, headers=headers, timeout=30, transport=transport)
        self._links: dict[tuple[str, str], str | None] = {}

    def _get(self, path: str, **params) -> dict:
        url = path if path.startswith("http") else self.base + path
        # Token chỉ được gửi tới đúng máy chủ đã cấu hình.
        if urlparse(url).netloc != urlparse(self.base).netloc:
            raise ParseError("Đường dẫn không thuộc máy chủ Confluence đã cấu hình.")
        try:
            r = self.http.get(url, params=params or None)
        except httpx.HTTPError as exc:
            if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                raise ParseError("Chứng chỉ HTTPS của Confluence do nội bộ công ty cấp nên portal chưa tin cậy được.") from exc
            raise ParseError(f"Không kết nối được Confluence: {exc.__class__.__name__}. Kiểm tra VPN và CONFLUENCE_BASE_URL.") from exc
        if "AUTHENTICATION_DENIED" in r.headers.get("X-Seraph-LoginReason", ""):
            raise ParseError("Confluence đang bắt nhập CAPTCHA vì đăng nhập sai nhiều lần. Hãy đăng nhập lại bằng trình duyệt rồi thử lại.")
        if r.is_redirect:
            raise ParseError("Confluence chuyển sang trang đăng nhập (SSO) thay vì trả dữ liệu. Kiểm tra CONFLUENCE_BASE_URL và "
                             "cách đăng nhập; có thể máy chủ không cho gọi API.")
        if r.status_code in (401, 403):
            raise ParseError("Confluence từ chối truy cập. Kiểm tra token và quyền xem trang.")
        if r.status_code == 404:
            raise ParseError("Không tìm thấy trang Confluence, hoặc token không có quyền xem.")
        if r.status_code >= 400:
            raise ParseError(f"Confluence trả về lỗi {r.status_code}.")
        try:
            return r.json()
        except ValueError as exc:
            raise ParseError("Địa chỉ này không trả về dữ liệu của Confluence. Kiểm tra CONFLUENCE_BASE_URL, kể cả phần "
                             "đường dẫn phía sau tên miền; bản trước 5.5 không có API này.") from exc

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
        query = parse_qs(parsed.query)
        if page_id := query.get("pageId"):
            return page_id[0]
        if not self.cloud:
            if m := re.search(r"/x/([\w-]+)/?$", parsed.path):  # link rút gọn ở nút Share
                code = m[1].replace("-", "/").replace("_", "+")
                return str(int.from_bytes(base64.b64decode(code.ljust(11, "A") + "="), "little"))
            if m := re.search(r"/display/([^/]+)/([^/]+)", parsed.path):
                found = self._get("/rest/api/content", spaceKey=unquote_plus(m[1]), title=unquote_plus(m[2]))
                if found.get("results"):
                    return str(found["results"][0]["id"])
                raise ParseError("Không tìm thấy trang này, hoặc tài khoản không có quyền xem.")
            space = re.search(r"/(?:display|spaces)/([^/]+)(?:/overview)?/?$", parsed.path)
            key = query.get("key", [""])[0] or (unquote_plus(space[1]) if space and "." not in space[1] else "")
            if key:  # link của cả không gian: bắt đầu từ trang chủ
                home = self._get(f"/rest/api/space/{quote(key, safe='~')}", expand="homepage").get("homepage")
                if home:
                    return str(home["id"])
                raise ParseError("Không gian này không có trang chủ. Hãy dán link của trang cha.")
        raise ParseError("Không nhận ra link. Hãy mở trang Confluence và chép link đầy đủ có số id trang.")

    def page(self, page_id: str) -> ConfluencePage:
        if self.cloud:
            data = self._get(f"/api/v2/pages/{page_id}", **{"body-format": "storage"})
        else:
            data = self._get(f"/rest/api/content/{page_id}", expand="body.storage,space")
        return ConfluencePage(str(data["id"]), data["title"],
                              self.base + data.get("_links", {}).get("webui", ""),
                              data["body"]["storage"]["value"],
                              str(data.get("spaceId") or data.get("space", {}).get("key") or ""))

    def find_page(self, title: str, space_key: str, page: ConfluencePage) -> str | None:
        """Địa chỉ của trang được nhắc tới trong `page`. Confluence chỉ lưu tên trang và mã không gian trong link."""
        key = (space_key or page.space, title)
        if key not in self._links:
            try:
                self._links[key] = self._find_page(title, space_key, page.space)
            except (ParseError, KeyError, ValueError):  # không tra được link thì vẫn phải lấy được trang
                self._links[key] = None
        return self._links[key]

    def _find_page(self, title: str, space_key: str, space: str) -> str | None:
        if self.cloud:
            if space_key:
                space = next((str(s["id"]) for s in self._get("/api/v2/spaces", keys=space_key)["results"]), "")
            found = self._get("/api/v2/pages", **{"space-id": space, "title": title})["results"] if space else []
        else:
            found = self._get("/rest/api/content", spaceKey=space_key or space, title=title)["results"]
        if not found:
            return None
        path = found[0]["_links"]["webui"]
        short = re.match(r"/spaces/[^/]+/pages/\d+", path)  # phần tên trang phía sau id không cần thiết
        return self.base + (short[0] if short else path)

    def children(self, page_id: str) -> list[str]:
        path = f"/api/v2/pages/{page_id}/children" if self.cloud else f"/rest/api/content/{page_id}/child/page"
        ids, data = [], self._get(path, limit=100)
        while True:
            ids += [str(p["id"]) for p in data["results"]]
            following = data.get("_links", {}).get("next")
            if not following:
                return ids
            # Cloud trả về đường dẫn đã gồm /wiki; Server trả về đường dẫn sau context path.
            context = urlparse(self.base).path
            if not self.cloud and context and following.startswith(context + "/"):
                following = following[len(context):]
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


def _date(value: str) -> str:
    match = re.match(r"(\d{4})-(\d{2})-(\d{2})", value)
    return f"{match[3]}/{match[2]}/{match[1]}" if match else value


def _link(text: str, url: str | None) -> str:
    """Link markdown; giao diện hiển thị thành link bấm được. Chỉ nhận http(s) vì nội dung trang không đáng tin."""
    text = " ".join(text.split())
    if not url or not re.match(r"https?://", url, re.I):
        return text
    url = quote(url, safe=":/?#@!$&'*+,;=%~-._")
    return f"[{text.translate(str.maketrans('[]', '()'))}]({url})" if text and text != url else url


def _inline(soup: BeautifulSoup, find_page: Callable[[str, str], str | None]) -> None:
    """Đổi các thẻ mà lấy chữ thuần sẽ mất thông tin (ngày, link, khung ghi chú) thành chữ."""
    for panel in soup.find_all("ac:adf-extension"):  # khung ghi chú kiểu mới chứa hai bản của cùng nội dung
        if panel.find("ac:adf-content"):
            for copy in panel.find_all("ac:adf-fallback"):
                copy.decompose()
    for attribute in soup.find_all("ac:adf-attribute"):
        attribute.decompose()
    for time in soup.find_all("time"):
        time.replace_with(_date(time.get("datetime", "")) or time.get_text())
    for link in soup.find_all("ac:link"):
        body = link.find(["ac:link-body", "ac:plain-text-link-body"])
        text = body.get_text(" ") if body else ""
        page, file = link.find("ri:page"), link.find("ri:attachment")
        if page and (title := page.get("ri:content-title")):
            url = find_page(title, page.get("ri:space-key", ""))
            text = text.strip() or title
            if not url and text != title:
                text = f"{text} (trang “{title}”)"
            link.replace_with(_link(text, url))
        else:
            link.replace_with(text or (file.get("ri:filename", "") if file else ""))
    for link in soup.find_all("a"):
        link.replace_with(_link(link.get_text(" "), link.get("href")))
    soup.smooth()


BLOCK_TAGS = {"p", "ul", "ol", "pre", "blockquote", "table", "h1", "h2", "h3", "h4", "h5", "h6"}
BLOCKS = list(BLOCK_TAGS)

# Macro chỉ để trình bày hoặc điều hướng, không mang nội dung nghiệp vụ.
DECORATIVE = {"toc", "toc-zone", "anchor", "children", "pagetree", "pagetreesearch", "livesearch", "recently-updated", "contributors",
              "index", "space-details", "profile", "profile-picture", "change-history", "status", "jira"}


def _macros(soup: BeautifulSoup) -> list[str]:
    """Giữ chữ nằm trong tham số của macro; trả về tên các macro mà nội dung nằm ở nơi khác nên không đọc được."""
    unread = []
    for macro in soup.find_all(["ac:structured-macro", "ac:macro"]):
        name = macro.get("ac:name", "")
        values = {p.get("ac:name"): p.get_text() for p in macro.find_all("ac:parameter", recursive=False)}
        if name == "status":
            macro.replace_with(f" {values.get('title', '')} ")
        elif name == "jira" and values.get("key"):
            macro.replace_with(f" {values['key']} ")
        elif name not in DECORATIVE and not macro.find(["ac:rich-text-body", "ac:plain-text-body"]):
            unread.append(name)
        elif name == "jira":
            unread.append(name)
    for number in soup.find_all(["ac:task-id", "ac:task-uuid"]):
        number.decompose()
    for state in soup.find_all("ac:task-status"):
        state.replace_with("[x] " if state.get_text(strip=True) == "complete" else "[ ] ")
    soup.smooth()
    return unread


def _plain(text: str) -> str:
    return "".join(c for c in text.lower() if c.isalnum())


def _drop_copied_toc(soup: BeautifulSoup) -> int:
    """Mục lục chép tay: danh sách mà dòng nào cũng là link tới đúng một tiêu đề của trang. Trả về số dòng đã bỏ."""
    headings = {_plain(h.get_text()) for h in soup.find_all(re.compile(r"^h[1-6]$"))}
    dropped = 0
    for lst in soup.find_all(["ul", "ol"]):
        if lst.decomposed or lst.find_parent(["ul", "ol", "td", "th"]):
            continue
        links = lst.find_all("a")
        inside = _plain("".join(a.get_text() for a in links))
        if len(links) >= 3 and inside == _plain(lst.get_text()) and all(
                "#" in a.get("href", "") and _plain(a.get_text()) in headings for a in links):
            dropped += len(links)
            lst.decompose()
    return dropped


def _untitled(rows: list[Tag]) -> bool:
    """Hàng đầu trống mà hàng kế không phải tiêu đề: tên cột đã mất, không được lấy dữ liệu thay vào."""
    filled = [r for r in rows if r.get_text(strip=True)]
    if not filled or filled[0] is rows[0]:
        return False
    cells = [c for c in filled[0].find_all(["td", "th"], recursive=False) if c.get_text(strip=True)]
    return len(filled[0].find_all(["td", "th"], recursive=False)) > 1 and not all(
        c.name == "th" or _plain("".join(b.get_text() for b in c.find_all(["strong", "b"]))) == _plain(c.get_text()) for c in cells)


def _table(rows: list[Tag], text_of: Callable[[Tag], str]) -> list[list[str]]:
    """Trải ô gộp ra mọi hàng và cột mà nó phủ, để mỗi hàng tự đủ nghĩa; gộp các hàng tiêu đề thành một."""
    def span(cell: Tag, name: str) -> int:
        value = cell.get(name, "1")
        return min(max(int(value), 1), 100) if value.isdecimal() else 1

    grid: list[dict[int, str]] = [{} for _ in rows]
    header = 0
    for i, row in enumerate(rows):
        cells = row.find_all(["td", "th"], recursive=False)
        if header == i and cells and all(c.name == "th" for c in cells):
            header = i + 1
        column = 0
        for cell in cells:
            while column in grid[i]:
                column += 1
            for below in grid[i:i + span(cell, "rowspan")]:
                below.update({column + k: text_of(cell) for k in range(span(cell, "colspan"))})
            column += span(cell, "colspan")
    table = [[row.get(k, "") for k in range(max(row, default=-1) + 1)] for row in grid]
    if 1 < header < len(table):
        width = max(map(len, table[:header]))
        columns = [[row[k] for row in table[:header] if k < len(row) and row[k]] for k in range(width)]
        table[:header] = [[" - ".join(dict.fromkeys(column)) for column in columns]]
    keep = [row for row in table if any(row)]
    return [[""] * max(map(len, keep))] + keep if _untitled(rows) else keep


def parse_storage(page: ConfluencePage, find_page: Callable[[str, str], str | None] = lambda title, space: None) -> Parsed:
    soup = BeautifulSoup(page.storage, "html.parser")
    warnings = []
    if lines := _drop_copied_toc(soup):
        warnings.append(f"Đã bỏ mục lục chép tay ({lines} dòng) vì trùng với tiêu đề của trang.")
    _inline(soup, find_page)
    if images := soup.find_all("ac:image"):
        above = [i.find_previous(re.compile(r"^h[1-6]$")) for i in images]
        places = ", ".join(dict.fromkeys(f"“{' '.join(h.get_text().split())}”" for h in above if h))
        warnings.append(f"Có {len(images)} hình chưa được đọc; nội dung trong hình không vào wiki."
                        + (f" Hình nằm ở mục {places}." if places else ""))
    if unread := _macros(soup):
        names = ", ".join(sorted(set(filter(None, unread)))) or "không rõ tên"
        warnings.append(f"Có {len(unread)} macro chưa được đọc ({names}); nội dung trong đó không vào wiki.")
    for junk in soup.find_all(["ac:parameter", "ac:image", "ri:attachment", "script", "style"]):
        junk.decompose()
    blocks: list[Block] = []
    untitled: list[str] = []
    chapter = 0  # cấp của tiêu đề đánh số La Mã đầu tiên

    def text_of(node) -> str:
        return " ".join(node.get_text(" ").split())

    def cell_text(cell) -> str:
        """Ô có danh sách hoặc nhiều đoạn thì mỗi ý một dòng, để không dính thành một câu."""
        lines: list[str] = []

        def visit(node):
            inline = ""
            for child in node.children:
                if isinstance(child, NavigableString):
                    inline += str(child)
                elif child.name in BLOCK_TAGS or child.find(BLOCKS):
                    lines.append(inline)
                    inline = ""
                    if child.name in ("ul", "ol"):
                        lines.extend(re.sub(r"^((?:  )*)- ", lambda m: "◦ " if m[1] else "• ", line) for line in items(child, 0))
                    elif child.name not in BLOCK_TAGS or child.find(BLOCKS):
                        visit(child)
                    else:
                        lines.append(text_of(child))
                else:
                    inline += " " + child.get_text(" ")
            lines.append(inline)

        if not cell.find(BLOCKS):
            return text_of(cell)
        visit(cell)
        return "\n".join(filter(None, (" ".join(line.split()) for line in lines)))

    def add_table(table: Tag, parent: str = ""):
        """Bảng nằm trong ô được tách ra ngay sau bảng ngoài và mang tên hàng chứa nó."""
        rows = [tr for tr in table.find_all("tr") if tr.find_parent("table") is table]
        cells = [c for tr in rows for c in tr.find_all(["td", "th"], recursive=False)]
        if len(cells) == 1 and cells[0].find("table"):  # bảng một ô chỉ là khung bao
            walk(cells[0])
            return
        inner = []
        for tr in rows:
            row = tr.find_all(["td", "th"], recursive=False)
            for cell in row:
                nested = [t for t in cell.find_all("table") if t.find_parent("table") is table]
                if not nested:
                    continue
                labels = [t for c in row if not c.find("table") and (t := text_of(c))]
                named = [t for t in labels if re.search(r"[^\W\d_]{2}", t)] or labels
                name = " > ".join(filter(None, [parent, named[0][:120] if named else "Bảng trong ô"]))
                for t in nested:
                    inner.append((name, t))
                    t.replace_with(f"(xem bảng của “{named[0][:120]}”)" if named else "(xem bảng ở dưới)")
        data = _table(rows, cell_text)
        if data:
            if not any(data[0]):
                section = next((b.text for b in reversed(blocks) if b.kind == "heading"), "")
                untitled.append(parent or section or "đầu trang")
            blocks.append(Block("table", rows=data, caption=parent))
        for name, t in inner:
            add_table(t, name)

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
        nonlocal chapter
        for child in list(node.children):
            if isinstance(child, NavigableString):
                add_text(" ".join(str(child).split()))
            elif re.fullmatch(r"h[1-6]", child.name):
                if text := text_of(child):
                    level = int(child.name[1])
                    if re.match(r"[IVX]+\.\s*\S", text):  # phần I, II, III luôn ngang cấp dù trang đặt nhầm cỡ chữ
                        chapter = level = min(chapter or level, level)
                    blocks.append(Block("heading", text, level=level))
            elif child.name in ("ul", "ol"):
                add_text("\n".join(items(child, 0)))
            elif child.name == "table":
                add_table(child)
            elif child.name in ("p", "pre", "blockquote", "ac:plain-text-body"):
                add_text(text_of(child))
            elif child.find(["p", "table", "ul", "ol", "pre", re.compile(r"h[1-6]"), "ac:plain-text-body"]):
                walk(child)
            else:
                add_text(text_of(child))

    walk(soup)
    if untitled:
        names = ", ".join(f"“{n}”" for n in dict.fromkeys(untitled))
        warnings.append(f"Có {len(untitled)} bảng bị trống hàng tên cột, ở {names}. Hãy điền lại trên Confluence rồi lấy lại trang.")
    return Parsed(page.title, blocks, warnings)
