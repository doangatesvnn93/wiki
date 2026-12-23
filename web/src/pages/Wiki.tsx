import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { useDeferredValue, useState } from "react";
import { Link, useParams } from "react-router";
import { get, send, type WikiPage, type WikiPageDetail } from "../api";
import { useCanEdit } from "../App";
import { Action, chunkPath, citeLink, Failure, place, Prose, Tag, when } from "../ui";

const Tags = ({ page }: { page: WikiPage }) => <>
  {page.status === "review" && <Tag tone="warn">Cần duyệt</Tag>} {page.status === "pending" && <Tag tone="warn">Chưa viết</Tag>}{" "}
  {page.locked && <Tag>BA đã sửa</Tag>} {page.dirty && page.status !== "pending" && <Tag tone="warn">{page.locked ? "Nguồn đã đổi" : "Đang chờ viết lại"}</Tag>}</>;

export function WikiList() {
  const [text, setText] = useState("");
  const query = useDeferredValue(text.trim());
  const canEdit = useCanEdit();
  const { data, error } = useQuery({
    queryKey: ["pages", query], queryFn: () => get<WikiPage[]>(`/api/pages?q=${encodeURIComponent(query)}`), placeholderData: keepPreviousData,
  });
  const groups: [string, WikiPage[]][] = query ? [["Kết quả", data ?? []]]
    : Object.entries(Object.groupBy(data ?? [], (p) => p.category)) as [string, WikiPage[]][];
  return <>
    <h1>Wiki</h1>
    <input type="search" className="wide" aria-label="Tìm trang" placeholder="Tìm trang, gõ có dấu hoặc không dấu" value={text} onChange={(e) => setText(e.target.value)} />
    {error && <Failure error={error} />}
    {data?.length === 0 && <p className="muted">{query ? "Không có trang nào khớp." : canEdit
      ? <>Chưa có trang nào. <Link to="/tai-lieu">Tải tài liệu lên</Link> để bắt đầu.</> : "Chưa có trang nào."}</p>}
    {data && data.length > 0 && groups.map(([name, pages]) => (
      <section key={name}><h2>{name}</h2><ul className="list">{pages.map((p) => (
        <li key={p.id}><Link className="title" to={`/wiki/${p.slug}`}>{p.title}</Link> <Tags page={p} />
          <div className="muted small">{p.summary}</div></li>))}</ul></section>))}
  </>;
}

function render(page: WikiPageDetail): string {
  const sources = new Map(page.sources.map((s, i) => [s.id, { n: i + 1, path: chunkPath(s) }]));
  const slugs = new Set(page.slugs);
  return page.body
    .replace(/\s*\[#(\d+)\]/g, (_, id) => { const s = sources.get(+id); return s ? citeLink(s.n, s.path) : ""; })
    .replace(/\[\[([^\]|]+)(?:\|([^\]]+))?\]\]/g, (_, slug, label) => (slugs.has(slug) ? `[${label ?? slug}](/wiki/${slug})` : label ?? slug));
}

export function WikiView() {
  const { slug = "" } = useParams();
  const canEdit = useCanEdit();
  const client = useQueryClient();
  const [draft, setDraft] = useState<{ slug: string; body: string } | null>(null);
  const { data: page, error } = useQuery({ queryKey: ["page", slug], queryFn: () => get<WikiPageDetail>(`/api/pages/${slug}`) });
  if (error) return <Failure error={error} />;
  if (!page) return null;
  const refresh = () => Promise.all([client.invalidateQueries({ queryKey: ["page"] }), client.invalidateQueries({ queryKey: ["pages"] })]);
  const act = (action: string) => () => send("POST", `/api/pages/${slug}/action`, { action }).then(refresh);
  const editing = draft?.slug === slug;
  return <>
    <div className="small"><Link to="/wiki">Wiki</Link> <span className="muted">› {page.category}</span></div>
    <div className="row between"><h1>{page.title}</h1><div><Tags page={page} /></div></div>
    <p className="muted">{page.summary}</p>
    {page.issues.length > 0 && <div className="notice"><strong>Trang chưa qua kiểm tra tự động nên chưa hiện cho người dùng.</strong>
      <ul>{page.issues.map((issue) => <li key={issue}>{issue}</li>)}</ul></div>}
    {page.dirty && page.body && <div className="notice">Tài liệu nguồn vừa đổi nên trang này có thể còn nội dung cũ. Hỏi đáp tạm không dùng trang này
      {page.locked ? " cho tới khi BA sửa và lưu lại, hoặc bỏ bản sửa." : " cho tới khi trang được viết lại."}</div>}
    {canEdit && !editing && <div className="row">
      <button className="btn ghost" onClick={() => setDraft({ slug, body: page.body })}>Sửa trang</button>
      {page.status === "review" && page.body && <Action run={act("approve")}>Duyệt và xuất bản</Action>}
      {page.locked && <Action className="btn ghost" confirm="Bấm lần nữa để bỏ bản sửa" run={act("unlock")}>Bỏ bản sửa, viết lại từ tài liệu</Action>}
    </div>}
    <article className="panel">
      {editing ? <>
        <p className="small muted">Giữ các mã [#số] để trang vẫn dẫn được nguồn. Sau khi lưu, hệ thống không tự ghi đè trang này nữa.</p>
        <textarea className="editor" aria-label="Nội dung trang" value={draft.body} onChange={(e) => setDraft({ slug, body: e.target.value })} />
        <div className="row">
          <Action disabled={!draft.body.trim()} run={async () => { await send("PUT", `/api/pages/${slug}`, { body: draft.body }); await refresh(); setDraft(null); }}>Lưu</Action>
          <button className="btn ghost" onClick={() => setDraft(null)}>Huỷ</button></div>
      </> : page.body ? <Prose>{render(page)}</Prose> : <p className="muted">Trang chưa được viết.</p>}
      {!editing && page.sources.length > 0 && <div className="sources"><strong>Nguồn</strong><ol>{page.sources.map((s, i) => (
        <li key={s.id}>{i + 1}. <Link to={chunkPath(s)}>{s.title}</Link> <span className="muted">{place(s)}</span></li>))}</ol></div>}
    </article>
    <p className="muted small">Cập nhật {when(page.updated_at)}</p>
  </>;
}
