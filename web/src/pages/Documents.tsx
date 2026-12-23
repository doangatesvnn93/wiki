import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { download, get, send, upload, type Doc, type DocDetail } from "../api";
import { useCanEdit } from "../App";
import { Action, Failure, place, Prose, Tag, when } from "../ui";
import { OpenChangeList } from "./Changes";

const KIND = { docx: "DOCX", pdf: "PDF", confluence: "Confluence" };

export function DocumentList() {
  const canEdit = useCanEdit();
  const client = useQueryClient();
  const { data, error } = useQuery({
    queryKey: ["documents"], queryFn: () => get<Doc[]>("/api/documents"),
    refetchInterval: (q) => (q.state.data?.some((d) => d.new) ? 4000 : false), // còn đoạn đang chờ dựng wiki
  });
  const refresh = () => client.invalidateQueries({ queryKey: ["documents"] });
  return <>
    <h1>Tài liệu</h1>
    {canEdit && <p className="muted">Khi tài liệu có bản mới, bấm “Cập nhật phiên bản” ở tài liệu đó. Chỉ phần thay đổi được viết lại.</p>}
    {canEdit && <><Upload onDone={refresh} /><Confluence /></>}
    {error && <Failure error={error} />}
    {data?.length === 0 && <p className="muted">Chưa có tài liệu nào.</p>}
    {data && data.length > 0 && <ul className="list">{data.map((d) => (
      <li key={d.id} className="row between"><div>
        <Link className="title" to={`/tai-lieu/${d.id}`}>{d.title}</Link> <Tag>{KIND[d.source_type]}</Tag>{" "}
        {d.new > 0 && <Tag tone="warn">Đang chờ dựng wiki</Tag>} {d.uncovered > 0 && <Tag tone="warn">{d.uncovered} đoạn chưa vào wiki</Tag>}
        <div className="muted small">Bản {d.version}, {d.uploaded_by} cập nhật {when(d.updated_at)}. {d.assigned}/{d.chunks} đoạn đã vào wiki
          {d.skipped > 0 && `, ${d.skipped} đoạn bỏ qua (bìa, mục lục...)`}.</div>
        {d.warnings.map((w) => <div key={w} className="small">⚠ {w}</div>)}</div>
        {canEdit && <div className="row">{d.source_type !== "confluence" && <Link className="btn ghost" to={`/tai-lieu/${d.id}/cap-nhat`}>Cập nhật phiên bản</Link>}
          <Action className="btn danger" confirm="Bấm lần nữa để xoá" run={async () => { await send("DELETE", `/api/documents/${d.id}`); await refresh(); }}>Xoá</Action></div>}
      </li>))}</ul>}
  </>;
}

function Upload({ onDone }: { onDone: () => void }) {
  const [over, setOver] = useState(false);
  const [lines, setLines] = useState<Record<string, string>>({});
  const input = useRef<HTMLInputElement>(null);
  const add = async (files: File[]) => {
    for (const { name } of files) setLines((l) => ({ ...l, [name]: "đang chờ…" }));
    for (const file of files) {
      const note = (text: string) => setLines((l) => ({ ...l, [file.name]: text }));
      note("đang tải lên và đọc…");
      try {
        const r = await upload(file);
        note(!r.job ? "nội dung không đổi." : r.updated ? `đã cập nhật, ${r.added} đoạn mới, ${r.removed} đoạn bỏ. Đang dựng wiki.` : `đã đọc ${r.added} đoạn. Đang dựng wiki.`);
      } catch (e) { note((e as Error).message); }
      onDone();
    }
  };
  return (
    <div className={`panel drop ${over ? "over" : ""}`} onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
      onDrop={(e) => { e.preventDefault(); setOver(false); add([...e.dataTransfer.files]); }}>
      <div className="row between">
        <div><strong>Kéo thả file DOCX hoặc PDF vào đây</strong><div className="muted small">Có thể chọn nhiều file.</div></div>
        <button className="btn" onClick={() => input.current!.click()}>Chọn file</button>
        <input ref={input} type="file" accept=".docx,.pdf" multiple hidden onChange={(e) => { add([...e.target.files!]); e.target.value = ""; }} />
      </div>
      <div role="status">{Object.entries(lines).map(([name, text]) => <div key={name} className="small">{name}: {text}</div>)}</div>
    </div>
  );
}

function Confluence() {
  const [url, setUrl] = useState("");
  const [children, setChildren] = useState(false);
  const navigate = useNavigate();
  return (
    <div className="panel row">
      <input className="grow" placeholder="Link trang Confluence" aria-label="Link trang Confluence" value={url} onChange={(e) => setUrl(e.target.value)} />
      <label className="check"><input type="checkbox" checked={children} onChange={(e) => setChildren(e.target.checked)} /> Lấy cả trang con</label>
      <Action disabled={!url.trim()} run={async () => { await send("POST", "/api/confluence", { url: url.trim(), children }); navigate("/tien-trinh"); }}>Lấy về</Action>
    </div>
  );
}

export function DocumentView() {
  const canEdit = useCanEdit();
  const { id } = useParams();
  const wanted = Number(useSearchParams()[0].get("doan"));
  const { data: doc, error } = useQuery({ queryKey: ["document", id], queryFn: () => get<DocDetail>(`/api/documents/${id}`) });
  const hit = useRef<HTMLElement>(null);
  useEffect(() => { hit.current?.scrollIntoView({ block: "center" }); }, [doc, wanted]);
  if (error) return <Failure error={error} />;
  if (!doc) return null;
  return <>
    <div className="small"><Link to="/tai-lieu">Tài liệu</Link></div>
    <h1>{doc.title}</h1>
    <div className="row muted">Bản {doc.version}, cập nhật {when(doc.updated_at)}.
      {doc.has_file && <Action className="link" run={() => download(`/api/documents/${doc.id}/file`, doc.merged ? `${doc.title} - bản ${doc.version}.docx` : doc.filename!)}>
        {doc.merged ? "Tải bản đã gộp (DOCX)" : "Tải file gốc"}</Action>}
      {canEdit && <Link to={`/tai-lieu/${doc.id}/phien-ban`}>Lịch sử phiên bản</Link>}
      {doc.source_url && <a href={doc.source_url} target="_blank" rel="noopener noreferrer">Mở trên Confluence</a>}</div>
    {canEdit && doc.source_type !== "confluence" && <p><Link className="btn" to={`/tai-lieu/${doc.id}/cap-nhat`}>Cập nhật phiên bản</Link></p>}
    {canEdit && <OpenChangeList docId={doc.id} />}
    {doc.warnings.map((w) => <div key={w} className="notice">{w}</div>)}
    {wanted > 0 && !doc.chunks.some((c) => c.id === wanted) && <div className="notice">Đoạn được trích đã thay đổi trong bản mới của tài liệu.</div>}
    <div className="panel">{doc.chunks.map((c) => (
      <section key={c.id} ref={c.id === wanted ? hit : null} className={`chunk ${c.id === wanted ? "hit" : ""}`}>
        <div className="muted small">{place(c)} {c.state === "skipped" && <Tag>Bỏ qua: {c.skip_reason}</Tag>} {c.state === "uncovered" && <Tag tone="warn">Chưa vào wiki</Tag>}</div>
        <Prose>{c.text}</Prose></section>))}</div>
  </>;
}
