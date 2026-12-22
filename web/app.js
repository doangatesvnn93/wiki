const $ = (sel, root = document) => root.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const app = $("#app");
let me = null;
let timer = null; // vòng cập nhật của màn hình hiện tại
let chat = { id: crypto.randomUUID?.() ?? String(Math.random()).slice(2) + Date.now(), turns: [] };

const ROLE = { viewer: "Người dùng", editor: "BA / Nghiệp vụ", admin: "Quản trị" };
const rank = (role) => ["viewer", "editor", "admin"].indexOf(role);
const can = (role) => me && rank(me.role) >= rank(role);
const when = (s) => (s ? new Date(s.replace(" ", "T") + "Z").toLocaleString("vi-VN", { dateStyle: "short", timeStyle: "short" }) : "");

async function api(path, { method = "GET", json, body } = {}) {
  const r = await fetch(path, {
    method, body: json ? JSON.stringify(json) : body,
    headers: json ? { "Content-Type": "application/json" } : undefined,
  });
  if (r.ok) return r.json();
  if (r.status === 401 && path !== "/api/login") { me = null; login(); }
  const detail = (await r.json().catch(() => ({}))).detail;
  throw new Error(typeof detail === "string" ? detail : r.status === 422 ? "Dữ liệu nhập chưa hợp lệ." : `Lỗi máy chủ (${r.status}).`);
}

let toastTimer;
function toast(text) {
  $("#toast").textContent = text;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("#toast").textContent = ""), 6000);
}

/** Chạy một thao tác, khoá nút trong lúc chờ và báo lỗi nếu có. */
async function act(button, fn) {
  if (button) button.disabled = true;
  try { await fn(); } catch (e) { toast(e.message); } finally { if (button) button.disabled = false; }
}

function markdown(src) {
  const html = DOMPurify.sanitize(marked.parse(src, { gfm: true }), { FORBID_TAGS: ["img", "style", "form", "input"] });
  return html.replaceAll("<table>", '<div class="table"><table>').replaceAll("</table>", "</table></div>");
}
/** Rút gọn đoạn trích thành một dòng chữ thường: bỏ ký hiệu tiêu đề, bảng, xuống dòng. */
const plain = (s) => String(s).replace(/^#+\s*/gm, "").replace(/\|[\s:|-]*(?=\n|$)|\|/g, " ").replace(/\s+/g, " ").trim();
// Chèn vào giữa markdown nên không được chứa xuống dòng hoặc dấu |.
const citeLink = (n, href, title) => `<a class="cite" href="${esc(href)}" title="${esc(plain(title))}">${n}</a>`;
const chunkHref = (c) => `#/tai-lieu/${c.document_id}/${c.id}`;
const place = (c) => c.heading.split(" > ").slice(1).join(" › ") + (c.page ? `${c.heading.includes(" > ") ? ", " : ""}trang ${c.page}` : "");

// --- Khung ---

const NAV = [
  ["hoi", "Hỏi đáp", "viewer"], ["wiki", "Wiki", "viewer"], ["tai-lieu", "Tài liệu", "viewer"],
  ["tien-trinh", "Tiến trình", "editor"], ["con-thieu", "Còn thiếu", "editor"], ["nguoi-dung", "Người dùng", "admin"],
];

function frame(active) {
  app.innerHTML = `<div class="shell"><nav class="side"><div class="brand">Wiki nghiệp vụ</div>
    ${NAV.filter((n) => can(n[2])).map(([id, label]) => `<a href="#/${id}" ${id === active ? 'aria-current="page"' : ""}>${label}</a>`).join("")}
    <div class="who small"><a href="#/tai-khoan">${esc(me.username)}</a> <span class="muted">${ROLE[me.role]}</span></div>
    </nav><main></main></div>`;
  return $("main");
}

function login() {
  clearInterval(timer);
  app.innerHTML = `<div class="login"><h1>Wiki nghiệp vụ</h1><p class="muted">Đăng nhập để tra cứu và hỏi đáp.</p>
    <form><label>Tên đăng nhập<input name="username" autocomplete="username" required autofocus></label>
    <label>Mật khẩu<input name="password" type="password" autocomplete="current-password" required></label>
    <button class="btn">Đăng nhập</button></form></div>`;
  $("form").onsubmit = (e) => {
    e.preventDefault();
    act($("button"), async () => {
      me = await api("/api/login", { method: "POST", json: Object.fromEntries(new FormData(e.target)) });
      route();
    });
  };
}

// --- Hỏi đáp ---

function answerHtml(turn) {
  // Đặt số trích dẫn ngay sau câu được trích, trước khoảng trắng cuối câu.
  let src = "", last = "";
  for (const part of turn.parts) {
    if (part.type === "text") { src += part.text; if (part.text.trim()) last = ""; continue; }
    if (last.includes(`|${part.n}|`)) continue;
    last += `|${part.n}|`;
    const tail = src.match(/[\s|]*$/)[0];
    src = src.slice(0, src.length - tail.length) + citeLink(part.n, hrefOf(part), part.quote) + tail;
  }
  const cited = [...new Map(turn.parts.filter((p) => p.type === "cite").map((c) => [c.n, c])).values()];
  const sources = cited.length ? `<div class="sources"><strong>Nguồn</strong><ol>${cited.map((c) =>
    `<li>${c.n}. <a href="${esc(hrefOf(c))}">${esc(c.source === "page" ? `Wiki: ${c.title}` : c.title)}</a>
     ${c.source === "chunk" ? `<span class="muted">${esc(place(c))}</span>` : ""}<q>${esc(plain(c.quote).slice(0, 280))}</q></li>`).join("")}</ol></div>` : "";
  const status = turn.error ? `<div class="notice">${esc(turn.error)}</div>`
    : !turn.done && !src ? '<p class="muted">Đang tìm trong tài liệu…</p>'
    : turn.done && !turn.answered ? '<div class="notice">Câu trả lời này không dẫn được nguồn nào. Câu hỏi đã được chuyển cho BA để bổ sung tài liệu.</div>' : "";
  const rate = turn.done && turn.id ? `<div class="row small"><span class="muted">Câu trả lời có đúng không?</span>
    <button class="btn ghost small" data-rate="1" aria-pressed="${turn.rated === 1}">${turn.rated === 1 ? "✓ " : ""}Đúng</button>
    <button class="btn ghost small" data-rate="-1" aria-pressed="${turn.rated === -1}">${turn.rated === -1 ? "✓ " : ""}Chưa đúng</button></div>` : "";
  return `<div class="prose">${markdown(src)}</div>${status}${turn.done ? sources + rate : ""}`;
}
const hrefOf = (c) => (c.source === "page" ? `#/wiki/${c.slug}` : chunkHref(c));

function viewAsk() {
  const main = frame("hoi");
  main.innerHTML = `<div class="chat"><div class="row between"><div><h1>Hỏi đáp nghiệp vụ</h1>
    <p class="muted">Câu trả lời lấy từ tài liệu đã tải lên, kèm nguồn để bạn đối chiếu.</p></div>
    <button class="btn ghost" id="new">Cuộc hỏi mới</button></div>
    <div class="turns"></div>
    <form class="composer"><textarea rows="2" aria-label="Câu hỏi" placeholder="Ví dụ: Hạn mức chuyển khoản của khách hàng cá nhân là bao nhiêu?"></textarea>
    <button class="btn">Gửi</button></form></div>`;
  const box = $(".turns"), input = $("textarea");
  const draw = (turn) => {
    turn.el ??= document.createElement("section");
    if (!turn.el.isConnected) box.append(turn.el);
    turn.el.innerHTML = `<div class="asked">${esc(turn.question)}</div><div class="panel">${answerHtml(turn)}</div>`;
    turn.el.querySelectorAll("[data-rate]").forEach((b) => (b.onclick = () => act(b, async () => {
      await api(`/api/questions/${turn.id}/feedback`, { method: "POST", json: { value: +b.dataset.rate } });
      turn.rated = +b.dataset.rate; draw(turn);
    })));
  };
  chat.turns.forEach(draw);
  $("#new").onclick = () => { chat = { id: crypto.randomUUID?.() ?? String(Date.now()) + Math.random(), turns: [] }; viewAsk(); };
  input.onkeydown = (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("form").requestSubmit(); } };
  input.focus();
  $("form").onsubmit = (e) => {
    e.preventDefault();
    const question = input.value.trim();
    if (question.length < 2 || $(".composer .btn").disabled) return;
    input.value = "";
    const turn = { question, parts: [], done: false };
    chat.turns.push(turn); draw(turn); turn.el.scrollIntoView({ block: "start" });
    act($(".composer .btn"), async () => {
      try { await stream(question, chat.id, (event) => {
        if (event.type === "done") Object.assign(turn, { done: true, id: event.id, answered: event.answered });
        else if (event.type === "error") turn.error = event.message;
        else turn.parts.push(event);
        draw(turn);
      }); } catch (err) { turn.error = err.message; }
      if (!turn.done && !turn.error) turn.error = "Kết nối bị ngắt giữa chừng. Hãy hỏi lại.";
      draw(turn);
    });
  };
}

async function stream(question, conversation, onEvent) {
  const r = await fetch("/api/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question, conversation }) });
  if (r.status === 401) { me = null; login(); }
  if (!r.ok) throw new Error("Không gửi được câu hỏi. Hãy thử lại.");
  const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return;
    buffer += value;
    const lines = buffer.split("\n");
    buffer = lines.pop();
    lines.filter(Boolean).forEach((l) => onEvent(JSON.parse(l)));
  }
}

// --- Wiki ---

const pageTags = (p) => (p.status === "review" ? '<span class="tag warn">Cần duyệt</span> ' : p.status === "pending" ? '<span class="tag warn">Chưa viết</span> ' : "")
  + (p.locked ? '<span class="tag">BA đã sửa</span> ' : "") + (p.dirty && p.locked ? '<span class="tag warn">Nguồn đã đổi</span>' : "");

async function viewWiki() {
  const main = frame("wiki");
  main.innerHTML = `<h1>Wiki</h1><form class="row" role="search"><input class="grow" type="search" aria-label="Tìm trang" placeholder="Tìm trang, gõ có dấu hoặc không dấu"></form><div id="out"></div>`;
  const input = $("input");
  const load = async () => {
    const q = input.value.trim();
    const pages = await api(`/api/pages?q=${encodeURIComponent(q)}`);
    if (q !== input.value.trim()) return;
    const groups = q ? { "Kết quả": pages } : Object.groupBy(pages, (p) => p.category);
    $("#out").innerHTML = pages.length ? Object.entries(groups).map(([name, list]) => `<h2>${esc(name)}</h2><ul class="list">${list.map((p) =>
      `<li><a class="title" href="#/wiki/${esc(p.slug)}">${esc(p.title)}</a> ${pageTags(p)}<div class="muted small">${esc(p.summary)}</div></li>`).join("")}</ul>`).join("")
      : `<p class="muted">${q ? "Không có trang nào khớp." : can("editor") ? 'Chưa có trang nào. <a href="#/tai-lieu">Tải tài liệu lên</a> để bắt đầu.' : "Chưa có trang nào."}</p>`;
  };
  let wait;
  input.oninput = () => { clearTimeout(wait); wait = setTimeout(() => load().catch((e) => toast(e.message)), 250); };
  $("form").onsubmit = (e) => e.preventDefault();
  await load();
}

async function viewPage(slug) {
  const main = frame("wiki");
  const p = await api(`/api/pages/${encodeURIComponent(slug)}`);
  const number = new Map(p.sources.map((s, i) => [s.id, i + 1]));
  const byId = new Map(p.sources.map((s) => [s.id, s]));
  const known = new Set(p.slugs);
  const src = p.body
    .replace(/\s*\[#(\d+)\]/g, (_, id) => (byId.has(+id) ? citeLink(number.get(+id), chunkHref(byId.get(+id)), `${byId.get(+id).title} ${place(byId.get(+id))}`) : ""))
    .replace(/\[\[([a-z0-9-]+)(?:\|([^\]]+))?\]\]/g, (_, s, label) => (known.has(s) ? `<a href="#/wiki/${s}">${esc(label ?? s)}</a>` : esc(label ?? s)));
  main.innerHTML = `<div class="small"><a href="#/wiki">Wiki</a> <span class="muted">› ${esc(p.category)}</span></div>
    <div class="row between"><h1>${esc(p.title)}</h1><div class="row">${pageTags(p)}</div></div>
    <p class="muted">${esc(p.summary)}</p>
    ${p.issues.length ? `<div class="notice"><strong>Trang chưa qua kiểm tra tự động nên chưa hiện cho người dùng.</strong><ul>${p.issues.map((i) => `<li>${esc(i)}</li>`).join("")}</ul></div>` : ""}
    ${can("editor") ? `<div class="row"><button class="btn ghost" id="edit">Sửa trang</button>
      ${p.status === "review" ? '<button class="btn" id="approve">Duyệt và xuất bản</button>' : ""}
      ${p.locked ? '<button class="btn ghost" id="unlock">Bỏ bản sửa, viết lại từ tài liệu</button>' : ""}</div>` : ""}
    <article class="panel prose">${markdown(src) || '<p class="muted">Trang chưa được viết.</p>'}
    ${p.sources.length ? `<div class="sources"><strong>Nguồn</strong><ol>${p.sources.map((s) =>
      `<li>${number.get(s.id)}. <a href="${chunkHref(s)}">${esc(s.title)}</a> <span class="muted">${esc(place(s))}</span></li>`).join("")}</ol></div>` : ""}</article>
    <p class="muted small">Cập nhật ${when(p.updated_at)}</p>`;
  if (!can("editor")) return;
  const action = (name) => (e) => act(e.target, async () => {
    await api(`/api/pages/${slug}/action`, { method: "POST", json: { action: name } });
    toast(name === "approve" ? "Đã xuất bản." : "Đang viết lại trang từ tài liệu.");
    viewPage(slug).catch((err) => toast(err.message));
  });
  if ($("#approve")) $("#approve").onclick = action("approve");
  if ($("#unlock")) $("#unlock").onclick = action("unlock");
  $("#edit").onclick = () => {
    $("article").innerHTML = `<p class="small muted">Giữ các mã [#số] để trang vẫn dẫn được nguồn. Sau khi lưu, hệ thống không tự ghi đè trang này nữa.</p>
      <textarea class="editor" aria-label="Nội dung trang">${esc(p.body)}</textarea>
      <div class="row"><button class="btn" id="save">Lưu</button><button class="btn ghost" id="cancel">Huỷ</button></div>`;
    $("#cancel").onclick = () => viewPage(slug);
    $("#save").onclick = (e) => act(e.target, async () => {
      await api(`/api/pages/${slug}`, { method: "PUT", json: { body: $(".editor").value } });
      toast("Đã lưu."); await viewPage(slug);
    });
  };
}

// --- Tài liệu ---

async function viewDocs() {
  const main = frame("tai-lieu");
  main.innerHTML = `<h1>Tài liệu</h1><p class="muted">Tải lại file cùng tên để cập nhật bản mới; chỉ phần thay đổi được viết lại.</p>
    ${can("editor") ? `<div class="panel drop"><div class="row between"><div><strong>Kéo thả file DOCX hoặc PDF vào đây</strong><div class="muted small">Có thể chọn nhiều file.</div></div>
      <button class="btn" id="pick">Chọn file</button><input type="file" id="file" accept=".docx,.pdf" multiple hidden></div><div id="results"></div></div>
      <form class="panel row" id="conf"><input class="grow" name="url" required placeholder="Link trang Confluence" aria-label="Link trang Confluence">
      <label class="check"><input type="checkbox" name="children"> Lấy cả trang con</label><button class="btn">Lấy về</button></form>` : ""}
    <div id="out"></div>`;
  const load = async () => {
    const docs = await api("/api/documents");
    if (!$("#out")) return;
    $("#out").innerHTML = docs.length ? `<ul class="list">${docs.map((d) => `<li><div class="row between"><div>
      <a class="title" href="#/tai-lieu/${d.id}">${esc(d.title)}</a> <span class="tag">${{ docx: "DOCX", pdf: "PDF", confluence: "Confluence" }[d.source_type]}</span>
      ${d.new ? '<span class="tag warn">Đang chờ dựng wiki</span>' : ""}${d.uncovered ? `<span class="tag warn">${d.uncovered} đoạn chưa vào wiki</span>` : ""}
      <div class="muted small">Bản ${d.version}, ${esc(d.uploaded_by)} cập nhật ${when(d.updated_at)}. ${d.assigned}/${d.chunks} đoạn đã vào wiki${d.skipped ? `, ${d.skipped} đoạn bỏ qua (bìa, mục lục...)` : ""}.</div>
      ${d.warnings.map((w) => `<div class="small">⚠ ${esc(w)}</div>`).join("")}</div>
      ${can("editor") ? `<button class="btn danger" data-del="${d.id}">Xoá</button>` : ""}</div></li>`).join("")}</ul>` : '<p class="muted">Chưa có tài liệu nào.</p>';
    document.querySelectorAll("[data-del]").forEach((b) => (b.onclick = () => {
      // Bấm lần hai mới xoá, thay cho hộp thoại chặn trang.
      if (!b.dataset.sure) { b.dataset.sure = 1; b.textContent = "Bấm lần nữa để xoá"; setTimeout(() => { delete b.dataset.sure; b.textContent = "Xoá"; }, 4000); return; }
      act(b, async () => { await api(`/api/documents/${b.dataset.del}`, { method: "DELETE" }); toast("Đã xoá. Wiki đang được cập nhật."); await load(); });
    }));
  };
  if (can("editor")) {
    const drop = $(".drop"), input = $("#file");
    const send = async (files) => {
      for (const file of files) {
        const line = document.createElement("div");
        line.className = "small"; line.textContent = `${file.name}: đang tải lên…`; $("#results")?.append(line);
        const body = new FormData(); body.append("file", file);
        try {
          const r = await api("/api/documents", { method: "POST", body });
          line.textContent = `${file.name}: ${r.job ? (r.updated ? `đã cập nhật, ${r.added} đoạn mới, ${r.removed} đoạn bỏ` : `đã đọc ${r.added} đoạn`) + ", đang dựng wiki" : "nội dung không đổi"}.`;
        } catch (e) { line.textContent = `${file.name}: ${e.message}`; }
      }
      await load().catch((e) => toast(e.message));
    };
    $("#pick").onclick = () => input.click();
    input.onchange = () => { send([...input.files]); input.value = ""; };
    drop.ondragover = (e) => { e.preventDefault(); drop.classList.add("over"); };
    drop.ondragleave = () => drop.classList.remove("over");
    drop.ondrop = (e) => { e.preventDefault(); drop.classList.remove("over"); send([...e.dataTransfer.files]); };
    $("#conf").onsubmit = (e) => {
      e.preventDefault();
      act($("#conf button"), async () => {
        await api("/api/confluence", { method: "POST", json: { url: e.target.url.value, children: e.target.children.checked } });
        location.hash = "#/tien-trinh";
      });
    };
  }
  await load();
}

async function viewDoc(id, chunkId) {
  const main = frame("tai-lieu");
  const d = await api(`/api/documents/${id}`);
  main.innerHTML = `<div class="small"><a href="#/tai-lieu">Tài liệu</a></div><h1>${esc(d.title)}</h1>
    <p class="muted">Bản ${d.version}, cập nhật ${when(d.updated_at)}.
    ${d.has_file ? `<a href="/api/documents/${d.id}/file">Tải file gốc</a>` : ""}
    ${/^https?:/.test(d.source_url ?? "") ? `<a href="${esc(d.source_url)}" target="_blank" rel="noopener">Mở trên Confluence</a>` : ""}</p>
    ${d.warnings.map((w) => `<div class="notice">${esc(w)}</div>`).join("")}
    <div class="panel">${d.chunks.map((c) => `<section class="chunk ${c.id === +chunkId ? "hit" : ""}" id="c${c.id}">
      <div class="muted small">${esc(place(c))} ${c.state === "skipped" ? `<span class="tag">Bỏ qua: ${esc(c.skip_reason)}</span>` : c.state === "uncovered" ? '<span class="tag warn">Chưa vào wiki</span>' : ""}</div>
      <div class="prose">${markdown(c.text)}</div></section>`).join("")}</div>`;
  $(`#c${+chunkId}`)?.scrollIntoView({ block: "center" });
  if (chunkId && !$(`#c${+chunkId}`)) toast("Đoạn được trích đã thay đổi trong bản mới của tài liệu.");
}

// --- Tiến trình, câu hỏi còn thiếu, người dùng, tài khoản ---

async function viewJobs() {
  const main = frame("tien-trinh");
  main.innerHTML = `<div class="row between"><div><h1>Tiến trình</h1><p class="muted">Các lần lấy Confluence và dựng wiki gần đây.</p></div><button class="btn" id="build">Dựng wiki ngay</button></div><div id="out"></div>`;
  const label = { queued: ["Đang chờ", ""], running: ["Đang chạy", ""], done: ["Xong", ""], failed: ["Có lỗi", "bad"] };
  const load = async () => {
    const jobs = await api("/api/jobs");
    if (!$("#build")) return;
    $("#out").innerHTML = jobs.length ? `<ul class="list">${jobs.map((j) => `<li><strong>${j.kind === "build" ? "Dựng wiki" : "Lấy từ Confluence"}</strong>
      <span class="tag ${label[j.status][1]}">${label[j.status][0]}</span> <span class="muted small">${esc(j.created_by)}, ${when(j.created_at)}</span>
      <pre class="log">${esc(j.log.trim())}</pre></li>`).join("")}</ul>` : '<p class="muted">Chưa có tiến trình nào.</p>';
  };
  $("#build").onclick = (e) => act(e.target, async () => { await api("/api/build", { method: "POST" }); await load(); });
  await load();
  timer = setInterval(() => load().catch(() => {}), 2500);
}

async function viewGaps() {
  const main = frame("con-thieu");
  const items = await api("/api/gaps");
  main.innerHTML = `<h1>Còn thiếu</h1><p class="muted">Câu hỏi mà tài liệu chưa trả lời được, hoặc người dùng báo chưa đúng. Đây là danh sách nên bổ sung tài liệu.</p>
    ${items.length ? `<ul class="list">${items.map((q) => `<li><strong>${esc(q.question)}</strong> <span class="tag warn">${q.answered ? "Bị báo chưa đúng" : "Chưa có tài liệu"}</span>
    <div class="muted small">${esc(q.username)}, ${when(q.created_at)}</div><details class="small"><summary>Câu trả lời đã đưa</summary><div class="prose">${markdown(q.answer)}</div></details></li>`).join("")}</ul>` : '<p class="muted">Chưa có câu hỏi nào.</p>'}`;
}

async function viewUsers() {
  const main = frame("nguoi-dung");
  const users = await api("/api/users");
  main.innerHTML = `<h1>Người dùng</h1><form class="panel row"><input class="grow" name="username" required minlength="2" placeholder="Tên đăng nhập" aria-label="Tên đăng nhập" autocomplete="off">
    <input class="grow" name="password" type="password" required minlength="8" placeholder="Mật khẩu, ít nhất 8 ký tự" aria-label="Mật khẩu" autocomplete="new-password">
    <select name="role" aria-label="Vai trò">${Object.entries(ROLE).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}</select><button class="btn">Thêm</button></form>
    <ul class="list">${users.map((u) => `<li class="row between"><span><strong>${esc(u.username)}</strong> <span class="muted">${ROLE[u.role]}</span></span>
    ${u.id !== me.id ? `<button class="btn danger" data-id="${u.id}">Xoá</button>` : ""}</li>`).join("")}</ul>`;
  $("form").onsubmit = (e) => { e.preventDefault(); act($("form button"), async () => { await api("/api/users", { method: "POST", json: Object.fromEntries(new FormData(e.target)) }); await viewUsers(); }); };
  document.querySelectorAll("[data-id]").forEach((b) => (b.onclick = () => {
    if (!b.dataset.sure) { b.dataset.sure = 1; b.textContent = "Bấm lần nữa để xoá"; return; }
    act(b, async () => { await api(`/api/users/${b.dataset.id}`, { method: "DELETE" }); await viewUsers(); });
  }));
}

function viewAccount() {
  const main = frame("");
  main.innerHTML = `<h1>${esc(me.username)}</h1><p class="muted">${ROLE[me.role]}</p>
    <form class="panel row"><input class="grow" name="password" type="password" minlength="8" required placeholder="Mật khẩu mới, ít nhất 8 ký tự" aria-label="Mật khẩu mới" autocomplete="new-password"><button class="btn">Đổi mật khẩu</button></form>
    <button class="btn ghost" id="out">Đăng xuất</button>`;
  $("form").onsubmit = (e) => { e.preventDefault(); act($("form button"), async () => { await api("/api/me/password", { method: "POST", json: { password: e.target.password.value } }); e.target.reset(); toast("Đã đổi mật khẩu."); }); };
  $("#out").onclick = (e) => act(e.target, async () => { await api("/api/logout", { method: "POST" }); me = null; chat.turns = []; login(); });
}

const VIEWS = {
  hoi: viewAsk, wiki: (slug) => (slug ? viewPage(slug) : viewWiki()), "tai-lieu": (id, chunk) => (id ? viewDoc(+id, chunk) : viewDocs()),
  "tien-trinh": viewJobs, "con-thieu": viewGaps, "nguoi-dung": viewUsers, "tai-khoan": viewAccount,
};
async function route() {
  clearInterval(timer);
  if (!me) return login();
  const [name, ...args] = location.hash.replace(/^#\//, "").split("/").map(decodeURIComponent);
  const allowed = NAV.find((n) => n[0] === name)?.[2] ?? "viewer";
  window.scrollTo(0, 0);
  try { await (VIEWS[name] && can(allowed) ? VIEWS[name] : viewAsk)(...args); }
  catch (e) { if (me && $("main")) $("main").innerHTML = `<div class="notice">${esc(e.message)}</div>`; }
}
window.addEventListener("hashchange", route);
api("/api/me").then((u) => { me = u; route(); }).catch(login);
