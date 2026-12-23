import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { applyUpdate, download, get, previewUpdate, send, startChanges, type Changes, type DocDetail, type MergeAction, type MergeItem, type Preview, type UpdateOptions, type Version } from "../api";
import { Action, Failure, Tag, when } from "../ui";

const ACTION = { upload: "Tải lên", overwrite: "Ghi đè", merge: "Gộp", change: "Áp dụng thay đổi", restore: "Khôi phục" };
const STATUS = { added: ["Thêm", ""], changed: ["Sửa", "warn"], removed: ["Xoá", "bad"] } as const;
const LINE = { "+": "add", "-": "del", "…": "gap", " ": "" };
const CHOICES: [MergeAction, string][] = [["replace", "Thay nội dung mục"], ["append", "Nối thêm vào mục"], ["add", "Thêm thành mục mới"], ["skip", "Bỏ qua"]];

const useDocument = () => {
  const { id = "" } = useParams();
  return useQuery({ queryKey: ["document", id], queryFn: () => get<DocDetail>(`/api/documents/${id}`) });
};

const Crumbs = ({ doc }: { doc: DocDetail }) =>
  <div className="small"><Link to="/tai-lieu">Tài liệu</Link> <span className="muted">›</span> <Link to={`/tai-lieu/${doc.id}`}>{doc.title}</Link></div>;

export function ChangeList({ diff }: { diff: Changes }) {
  if (!diff.changes.length) return <p className="muted">Không có mục nào được sửa, thêm hoặc xoá.</p>;
  return <>
    <p className="muted">Sửa {diff.changed}, thêm {diff.added}, xoá {diff.removed} mục. Giữ nguyên {diff.same} mục.</p>
    <ul className="list">{diff.changes.map((c, i) => (
      <li key={i}><Tag tone={STATUS[c.status][1]}>{STATUS[c.status][0]}</Tag> <strong>{c.path}</strong>
        <div className="diff">{c.lines.map(([op, text], n) => <div key={n} className={LINE[op]}>{op === "…" ? text : op === " " ? text
          : <><span aria-label={op === "+" ? "Thêm" : "Bỏ"}>{op === "+" ? "+" : "−"}</span> {text}</>}</div>)}</div></li>))}</ul>
  </>;
}

/** Một mục trong file sửa đổi và cách đưa nó vào BRD. */
function Item({ item, sections, choose }: { item: MergeItem; sections: Preview["sections"]; choose: (action: MergeAction, target: number | null) => void }) {
  const needsTarget = item.action === "replace" || item.action === "append";
  const near = sections.filter((s) => item.candidates.includes(s.index));
  return (
    <li><strong>{item.path}</strong>
      {item.fixed ? <div className="muted small">{item.fixed}</div> : <>
        <div className="excerpt muted small">{item.lines?.join("\n")}</div>
        <div className="row">
          <select aria-label={`Cách xử lý mục ${item.path}`} value={item.action ?? ""} onChange={(e) => {
            const action = e.target.value as MergeAction;
            choose(action, action === "replace" || action === "append" ? item.target ?? item.candidates[0] ?? null : null);
          }}>
            <option value="" disabled>Chọn cách xử lý…</option>
            {CHOICES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
          {needsTarget && <select className="grow" aria-label={`Mục trong bản đang dùng, cho ${item.path}`} value={item.target ?? ""} onChange={(e) => choose(item.action!, Number(e.target.value))}>
            <option value="" disabled>Chọn mục trong bản đang dùng…</option>
            {near.length > 0 && <optgroup label="Gần giống">{near.map((s) => <option key={s.index} value={s.index}>{s.path}</option>)}</optgroup>}
            <optgroup label="Các mục khác">{sections.filter((s) => !near.includes(s)).map((s) => <option key={s.index} value={s.index}>{s.path}</option>)}</optgroup>
          </select>}
          {item.action === "add" && <span className="muted small">{item.location}</span>}
        </div></>}
    </li>);
}

export function UpdateDocument() {
  const { data: doc, error: missing } = useDocument();
  const client = useQueryClient();
  const navigate = useNavigate();
  const input = useRef<HTMLInputElement>(null);
  const turn = useRef(0);
  const [file, setFile] = useState<File | null>(null);
  const [options, setOptions] = useState<UpdateOptions>({});
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const [busy, setBusy] = useState(false);
  const [picked, setPicked] = useState<boolean | null>(null); // BA đã chọn hay bỏ cách "áp dụng thay đổi"
  if (missing) return <Failure error={missing} />;
  if (!doc) return null;

  /** Tính lại bản xem trước sau mỗi lựa chọn; chỉ kết quả của lần bấm cuối được dùng. */
  const load = async (next: UpdateOptions, from = file) => {
    if (!from) return;
    const mine = ++turn.current;
    setOptions(next); setBusy(true); setError(null);
    try {
      const result = await previewUpdate(doc.id, from, next);
      if (mine === turn.current) setPreview(result);
    } catch (e) {
      if (mine === turn.current) setError(e as Error);
    }
    if (mine === turn.current) setBusy(false);
  };
  const pick = (f?: File) => { if (f) { setFile(f); setPreview(null); setPicked(null); load({}, f); } };
  const setMode = (mode: "overwrite" | "merge") => { setPicked(false); load({ mode }); };
  const choose = (index: number) => (action: MergeAction, target: number | null) =>
    load({ ...options, mode: "merge", choices: { ...options.choices, [index]: { action, target } } });
  const toggle = (index: number) => {
    const remove = options.remove ?? [];
    load({ ...options, mode: "merge", remove: remove.includes(index) ? remove.filter((i) => i !== index) : [...remove, index] });
  };
  const apply = async () => {
    await applyUpdate(doc.id, file!, { ...options, mode: preview!.mode, base_version: preview!.base_version });
    await Promise.all(["document", "documents", "versions", "pages", "page"].map((key) => client.invalidateQueries({ queryKey: [key] })));
    navigate(`/tai-lieu/${doc.id}/phien-ban`);
  };
  const asChanges = picked ?? preview?.suggested === "changes";
  const asked = preview?.items.filter((i) => i.candidates.length > 0) ?? [];
  const matched = preview?.items.filter((i) => !i.candidates.length) ?? [];
  const waiting = preview?.unresolved.length ?? 0;

  return <>
    <Crumbs doc={doc} />
    <h1>Cập nhật phiên bản</h1>
    <p className="muted">Đang dùng bản {doc.version}{doc.filename && `, từ file ${doc.filename}`}. Tên file mới có thể khác. Chưa có gì thay đổi cho tới khi bạn bấm áp dụng.</p>
    <div className="panel drop row between" onDragOver={(e) => e.preventDefault()} onDrop={(e) => { e.preventDefault(); pick(e.dataTransfer.files[0]); }}>
      <div>{file ? <strong>{file.name}</strong> : <strong>Kéo thả file DOCX hoặc PDF mới vào đây</strong>}</div>
      <button className={file ? "btn ghost" : "btn"} onClick={() => input.current!.click()}>{file ? "Chọn file khác" : "Chọn file"}</button>
      <input ref={input} type="file" accept=".docx,.pdf" hidden aria-label="File mới" onChange={(e) => { pick(e.target.files![0]); e.target.value = ""; }} />
    </div>
    <div role="status" className="muted small">{busy && (preview ? "Đang tính lại…" : "Đang đọc file và so sánh…")}</div>
    {error && <Failure error={error} />}
    {preview && <>
      <fieldset className="choices" aria-label="Cách cập nhật">
        <label className="choice"><input type="radio" name="mode" checked={!asChanges && preview.mode === "overwrite"} onChange={() => setMode("overwrite")} />
          <span><strong>Ghi đè</strong> {preview.suggested === "overwrite" && <Tag>Gợi ý</Tag>}<br /><span className="small">File mới là tài liệu đầy đủ. Mục không còn trong file mới sẽ bị bỏ.</span></span></label>
        <label className="choice"><input type="radio" name="mode" checked={!asChanges && preview.mode === "merge"} onChange={() => setMode("merge")} />
          <span><strong>Gộp</strong> {preview.suggested === "merge" && <Tag>Gợi ý</Tag>}<br /><span className="small">File mới chỉ có các mục được sửa. Mục không nhắc tới được giữ nguyên.</span></span></label>
        <label className="choice"><input type="radio" name="mode" checked={asChanges} onChange={() => setPicked(true)} />
          <span><strong>Áp dụng thay đổi</strong> {preview.suggested === "changes" && <Tag>Gợi ý</Tag>}<br /><span className="small">File mới mô tả hiện trạng và nội dung sẽ sửa. AI tách từng thay đổi để bạn duyệt.</span></span></label>
      </fieldset>
      {preview.warnings.map((w) => <div key={w} className="notice">{w}</div>)}
      {asChanges && <>
        <p>AI đọc file và lập danh sách thay đổi, rồi tìm chỗ tương ứng trong tài liệu đang dùng. Nội dung mới được lấy nguyên văn từ file. Bạn duyệt từng thay đổi trước khi áp dụng. Việc này có thể mất vài phút.</p>
        <div className="apply row"><Action run={async () => { const { id } = await startChanges(doc.id, file!); navigate(`/thay-doi/${id}`); }}>Tách các thay đổi</Action>
          <Link className="btn ghost" to={`/tai-lieu/${doc.id}`}>Huỷ</Link></div></>}
      {!asChanges && <>
      {preview.mode === "merge" && <>
        {preview.sections.length === 1 && <div className="notice">Bản đang dùng không có tiêu đề mục nào nên không gộp theo mục được. Hãy dùng Ghi đè, hoặc đặt kiểu Heading cho các tiêu đề trong Word.</div>}
        {asked.length > 0 && <><h2>Cần bạn chọn{waiting > 0 && ` (còn ${waiting})`}</h2>
          <p className="muted">Hệ thống không chắc các mục này thuộc về đâu.</p>
          <ul className="list">{asked.map((i) => <Item key={i.index} item={i} sections={preview.sections} choose={choose(i.index)} />)}</ul></>}
        {matched.length > 0 && <details open={!asked.length}><summary>{matched.length} mục hệ thống tự xếp, bấm để xem hoặc đổi</summary>
          <ul className="list">{matched.map((i) => <Item key={i.index} item={i} sections={preview.sections} choose={choose(i.index)} />)}</ul></details>}
        <details><summary>Xoá thêm mục cũ{options.remove?.length ? ` (đã chọn ${options.remove.length})` : ""}</summary>
          <p className="muted small">Chọn các mục mà bản sửa đổi đã bãi bỏ. Mục con bị xoá theo.</p>
          <ul className="list">{preview.sections.slice(1).map((s) => <li key={s.index}><label className="check">
            <input type="checkbox" checked={options.remove?.includes(s.index) ?? false} onChange={() => toggle(s.index)} /> {s.path}</label></li>)}</ul></details>
      </>}
      <h2>Kết quả sau khi {preview.mode === "merge" ? "gộp" : "ghi đè"}</h2>
      {preview.mode === "merge" && <p className="muted small">Bản gộp tải về được dạng Word, gồm chữ và bảng. Hình và định dạng riêng không có trong bản này, nhưng các file bạn đã tải lên vẫn được giữ.</p>}
      <ChangeList diff={preview} />
      <div className="apply row">
        <Action disabled={busy || !!error || waiting > 0 || preview.identical} run={apply}>Áp dụng thành bản {preview.base_version + 1}</Action>
        <Link className="btn ghost" to={`/tai-lieu/${doc.id}`}>Huỷ</Link>
        {waiting > 0 && <span className="small">Còn {waiting} mục cần bạn chọn cách xử lý.</span>}
        {!waiting && preview.identical && <span className="small">Nội dung giống hệt bản đang dùng nên không cần áp dụng.</span>}
      </div></>}
    </>}
  </>;
}

export function VersionHistory() {
  const { data: doc, error: missing } = useDocument();
  const client = useQueryClient();
  const [open, setOpen] = useState<number | null>(null);
  const { data, error } = useQuery({ queryKey: ["versions", doc?.id], enabled: !!doc, queryFn: () => get<Version[]>(`/api/documents/${doc!.id}/versions`) });
  if (missing || error) return <Failure error={(missing ?? error)!} />;
  if (!doc || !data) return null;
  const path = (v: Version) => `/api/documents/${doc.id}/versions/${v.version}`;
  const restore = async (v: Version) => {
    await send("POST", `${path(v)}/restore`, { base_version: data[0].version });
    setOpen(null);
    await Promise.all(["document", "documents", "versions", "pages", "page"].map((key) => client.invalidateQueries({ queryKey: [key] })));
  };
  return <>
    <Crumbs doc={doc} />
    <div className="row between"><h1>Lịch sử phiên bản</h1>
      {doc.source_type !== "confluence" && <Link className="btn" to={`/tai-lieu/${doc.id}/cap-nhat`}>Cập nhật phiên bản</Link>}</div>
    <ul className="list">{data.map((v, i) => (
      <li key={v.version}>
        <strong>Bản {v.version}</strong> <Tag>{ACTION[v.action]}</Tag> {i === 0 && <Tag tone="warn">Đang dùng</Tag>}
        <div className="muted small">{v.created_by}, {when(v.created_at)}{v.filename && `, file ${v.filename}`}{v.note && `. ${v.note}`}.</div>
        <div className="row small">
          {v.has_file && <Action className="link" run={() => download(`${path(v)}/file`, v.merged ? `${doc.title} - bản ${v.version}.docx` : v.filename!)}>{v.merged ? "Tải bản đã gộp (DOCX)" : "Tải file"}</Action>}
          {v.merged && v.filename && <Action className="link" run={() => download(`${path(v)}/file?uploaded=true`, v.filename!)}>Tải file sửa đổi</Action>}
          {i > 0 && v.readable && <button className="link" aria-expanded={open === v.version} onClick={() => setOpen(open === v.version ? null : v.version)}>So với bản đang dùng</button>}
          {i > 0 && v.readable && <Action className="link" confirm="Bấm lần nữa để khôi phục" run={() => restore(v)}>Khôi phục bản này</Action>}
        </div>
        {open === v.version && <Compare path={path(v)} current={data[0].version} version={v.version} />}
      </li>))}</ul>
  </>;
}

function Compare({ path, version, current }: { path: string; version: number; current: number }) {
  const { data, error } = useQuery({ queryKey: ["versions", path, current], queryFn: () => get<Changes>(`${path}/changes`) });
  if (error) return <Failure error={error} />;
  return data ? <><p className="small">Từ bản {version} tới bản {current}:</p><ChangeList diff={data} /></> : <p className="muted small">Đang so sánh…</p>;
}
