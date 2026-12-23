import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { get, send, type ChangeKind, type ChangeRequest, type Decision, type OpenChanges, type Place } from "../api";
import { Action, Failure, Tag } from "../ui";
import { ChangeList } from "./Versions";

const STATUS = { queued: "Đang đọc file", ready: "Chờ duyệt", failed: "Có lỗi", scheduled: "Chờ ngày hiệu lực", applied: "Đã áp dụng", cancelled: "Đã huỷ" };
const KINDS: [ChangeKind, string][] = [["replace", "Sửa"], ["add", "Thêm mới"], ["remove", "Bỏ"]];
const day = (iso: string) => iso.split("-").reverse().join("/");
const short = (text: string) => (text.length > 110 ? `${text.slice(0, 110)}…` : text);

/** Các yêu cầu thay đổi chưa xong của một tài liệu. */
export function OpenChangeList({ docId }: { docId: number }) {
  const { data } = useQuery({ queryKey: ["changes", "of", docId], queryFn: () => get<OpenChanges[]>(`/api/documents/${docId}/changes`) });
  return <>{data?.map((r) => (
    <div key={r.id} className="notice"><Link to={`/thay-doi/${r.id}`}>Yêu cầu thay đổi từ {r.filename}</Link>: {STATUS[r.status].toLowerCase()}
      {r.status === "scheduled" && ` ${day(r.effective_date!)}. Tới ngày đó tài liệu tự cập nhật`}.</div>))}</>;
}

export function ReviewChanges() {
  const { id } = useParams();
  const url = `/api/changes/${id}`;
  const client = useQueryClient();
  const navigate = useNavigate();
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState<Error | null>(null);
  const turn = useRef(0);
  const queue = useRef(Promise.resolve());
  const { data: r, error } = useQuery({
    queryKey: ["changes", id], queryFn: () => get<ChangeRequest>(url),
    refetchInterval: (q) => (q.state.data?.status === "queued" ? 3000 : false),
  });
  if (error) return <Failure error={error} />;
  if (!r) return null;

  const key = ["changes", id];
  const latest = () => client.getQueryData<ChangeRequest>(key) ?? r;
  const put = (next: ChangeRequest) => client.setQueryData(key, next);
  /** Hiện ngay lựa chọn, rồi lấy bản xem trước do máy chủ tính. Các lần lưu nối đuôi nhau để lần sau không bị lần trước đè. */
  const save = (edit: (old: ChangeRequest) => Pick<ChangeRequest, "decisions"> | Pick<ChangeRequest, "effective_date">) => {
    put({ ...latest(), ...edit(latest()) });
    const mine = ++turn.current;
    setSaving(true); setFailure(null);
    queue.current = queue.current.then(async () => {
      if (mine !== turn.current) return; // lần sau đã gồm lựa chọn này
      const { decisions, effective_date } = latest();
      try {
        const saved = await send<ChangeRequest>("PUT", url, { decisions, effective_date });
        if (mine === turn.current) put(saved);
      } catch (e) {
        if (mine === turn.current) { setFailure(e as Error); await client.invalidateQueries({ queryKey: key }); }
      }
      if (mine === turn.current) setSaving(false);
    });
  };
  const act = (action: string) => async () => { put(await send<ChangeRequest>("POST", `${url}/${action}`)); };
  const apply = async () => {
    const { scheduled } = await send<{ scheduled: boolean }>("POST", `${url}/apply`);
    await Promise.all(["changes", "document", "documents", "versions", "pages", "page"].map((key) => client.invalidateQueries({ queryKey: [key] })));
    if (!scheduled) navigate(`/tai-lieu/${r.document_id}/phien-ban`);
  };
  const change = (d: Decision) => (next: Partial<Decision>) => save((o) => ({ decisions: o.decisions.map((x) => (x.id === d.id ? { ...x, ...next } : x)) }));
  const addLine = (text: string) => save((o) => ({ decisions: [...o.decisions,
    { id: Math.max(1000, ...o.decisions.map((d) => d.id)) + 1, status: "pending", kind: "add", start: null, end: null, text }] }));
  const unused = r.unused.filter((text) => !r.decisions.some((d) => d.id >= 1000 && d.text === text));
  const waiting = r.decisions.filter((d) => d.status === "pending").length;
  const agreed = r.decisions.filter((d) => d.status === "approve").length;
  const reviewing = r.status === "ready" && !r.stale;

  return <>
    <div className="small"><Link to="/tai-lieu">Tài liệu</Link> <span className="muted">›</span> <Link to={`/tai-lieu/${r.document_id}`}>{r.title}</Link></div>
    <div className="row between"><h1>Duyệt thay đổi</h1><Tag tone={r.status === "failed" ? "bad" : r.status === "applied" ? "" : "warn"}>{STATUS[r.status]}</Tag></div>
    <p className="muted">Từ file {r.filename}, áp dụng vào bản {r.base_version} của tài liệu.</p>
    {r.warnings.map((w) => <div key={w} className="notice">{w}</div>)}
    {r.status === "queued" && <p role="status">AI đang đọc file. Việc này có thể mất vài phút, lâu hơn nếu wiki đang được dựng. Bạn có thể rời trang và quay lại sau.</p>}
    {r.error && <div className="notice" role="alert">{r.error}</div>}
    {r.status === "failed" && <div className="row"><Action run={act("retry")}>Đọc lại</Action><Action className="btn ghost" run={act("back")}>Huỷ yêu cầu</Action></div>}
    {r.stale && <div className="notice">Tài liệu đã lên bản {r.current}, khác bản {r.base_version} lúc tìm vị trí. {r.status === "scheduled"
      ? "Hãy quay lại bước duyệt để tìm lại vị trí, nếu không thay đổi này sẽ không tự áp dụng được." : "Hãy tìm lại vị trí rồi duyệt lại."}</div>}
    {r.stale && r.status === "ready" && <Action run={act("relocate")}>Tìm lại vị trí</Action>}
    {r.status === "applied" && <p>Đã áp dụng thành bản {r.applied_version}. <Link to={`/tai-lieu/${r.document_id}/phien-ban`}>Xem lịch sử phiên bản</Link></p>}
    {r.status === "scheduled" && <><p>Đã duyệt {agreed} thay đổi, có hiệu lực từ {day(r.effective_date!)}. Trước ngày đó hỏi đáp vẫn trả lời theo nội dung đang áp dụng.</p>
      <p><Action className="btn ghost" run={act("back")}>Quay lại bước duyệt</Action></p></>}

    {reviewing && <>
      {!r.changes.length && <div className="notice">AI không tách được thay đổi nào từ file này. Bạn có thể chọn từ các dòng bên dưới, hoặc quay lại dùng Ghi đè hay Gộp.</div>}
      {r.decisions.length > 0 && <ul className="list">{r.decisions.map((d) => (
        <Change key={d.id} request={r} decision={d} update={change(d)} remove={() => save((o) => ({ decisions: o.decisions.filter((x) => x.id !== d.id) }))} />))}</ul>}
      {unused.length > 0 && <details open={!r.changes.length}><summary>{unused.length} dòng trong file không nằm trong thay đổi nào. Hãy xem lại để tránh sót.</summary>
        <ul className="list">{unused.map((text, i) => <li key={i} className="row between"><span className="grow">{text}</span>
          <button className="link" onClick={() => addLine(text)}>Đưa vào tài liệu</button></li>)}</ul></details>}
      <h2>Ngày hiệu lực</h2>
      <div className="row"><input type="date" aria-label="Ngày hiệu lực" value={r.effective_date ?? ""} onChange={(e) => save(() => ({ effective_date: e.target.value || null }))} />
        <span className="muted small">{r.effective_date ? `Trước ngày ${day(r.effective_date)} hỏi đáp vẫn trả lời theo nội dung cũ.` : "Để trống thì áp dụng ngay."}</span></div>
    </>}
    {failure && <Failure error={failure} />}
    {r.problem && <div className="notice" role="alert">{r.problem}</div>}
    {r.preview && r.preview.changes.length > 0 && <><h2>Kết quả với các thay đổi đã đồng ý</h2><ChangeList diff={r.preview} /></>}
    {reviewing && <div className="apply row">
      <Action disabled={saving || waiting > 0 || !agreed || !!r.problem} run={apply}>{r.effective_date && new Date(`${r.effective_date}T00:00`) > new Date() ? `Hẹn áp dụng ngày ${day(r.effective_date)}` : `Áp dụng thành bản ${r.base_version + 1}`}</Action>
      <Action className="btn ghost" confirm="Bấm lần nữa để huỷ" run={act("back")}>Huỷ yêu cầu</Action>
      <span className="small">{waiting > 0 ? `Còn ${waiting} thay đổi chưa duyệt.` : `Đồng ý ${agreed}, bỏ qua ${r.decisions.length - agreed}.`}</span></div>}
  </>;
}

function Change({ request: r, decision: d, update, remove }:
  { request: ChangeRequest; decision: Decision; update: (next: Partial<Decision>) => void; remove: () => void }) {
  const [all, setAll] = useState(false);
  const [text, setText] = useState({ from: d.text, value: d.text ?? "" });
  if (text.from !== d.text) setText({ from: d.text, value: d.text ?? "" }); // máy chủ vừa tính lại chữ theo vị trí mới
  const found = r.changes.find((c) => c.id === d.id);
  const old = d.start === null ? "" : r.places.slice(d.start, d.end! + 1).map((p) => p.text).join("\n");
  const label = (p: Place, count = 1) => `${p.section}: ${short(p.text)}${count > 1 ? ` (và ${count - 1} dòng tiếp)` : ""}`;
  const value = d.start === null ? "" : `${d.start}-${d.end}`;
  const near = [...(found?.targets ?? [])];
  if (d.start !== null && !near.some((t) => `${t.start}-${t.end}` === value)) near.unshift({ start: d.start, end: d.end! });
  const recompute = found ? { text: null } : {}; // chữ của thay đổi do BA tự thêm thì giữ nguyên
  const name = found?.step || (found ? `Thay đổi ${d.id}` : "Dòng bạn đưa vào");
  const move = (v: string) => {
    if (v === "all") return setAll(true);
    const [start, end] = v.split("-").map(Number);
    update({ start, end, status: "pending", ...recompute });
  };
  return (
    <li className="change" data-status={d.status}>
      <div className="row between"><div className="row"><strong>{name}</strong>
        <select aria-label={`Loại thay đổi, ${name}`} value={d.kind} onChange={(e) => update({ kind: e.target.value as ChangeKind, status: "pending", ...recompute })}>
          {KINDS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></div>
        {d.status !== "pending" && <Tag tone={d.status === "approve" ? "" : "warn"}>{d.status === "approve" ? "Đã đồng ý" : "Bỏ qua"}</Tag>}</div>
      {found && !found.sure && d.status === "pending" && <div className="notice small">{found.kind === "add" ? "Hãy kiểm tra vị trí chèn."
        : found.current ? "Hiện trạng trong file không khớp hẳn với tài liệu đang dùng. Hãy kiểm tra vị trí, hoặc tài liệu gốc đã cũ."
        : "File không nêu hiện trạng, hãy kiểm tra vị trí."}</div>}
      {found?.unsplit && d.status === "pending" && <div className="notice small">Chưa tách được phần cũ và phần mới trong câu này. Hãy sửa lại nội dung mới.</div>}
      <dl>
        {found?.current && <><dt>Hiện trạng theo file</dt><dd>{found.current}</dd></>}
        <dt>{d.kind === "add" ? "Chèn vào sau" : "Chỗ trong tài liệu"}</dt>
        <dd><select aria-label={`Vị trí, ${name}`} value={value} onChange={(e) => move(e.target.value)}>
          <option value="" disabled>Chọn vị trí…</option>
          {near.map((t) => <option key={`${t.start}-${t.end}`} value={`${t.start}-${t.end}`}>{label(r.places[t.start], t.end - t.start + 1)}</option>)}
          {all ? r.places.filter((p) => !near.some((t) => t.start === p.index && t.end === p.index)).map((p) => <option key={p.index} value={`${p.index}-${p.index}`}>{label(p)}</option>)
            : <option value="all">Chỗ khác…</option>}</select>
          {old && <div>{old}</div>}{d.start !== null && r.places[d.start].beside && <div className="muted small">Cả hàng: {r.places[d.start].beside}</div>}</dd>
        {d.kind !== "remove" && <><dt>Nội dung mới</dt><dd>
          <textarea aria-label={`Nội dung mới, ${name}`} value={text.value} onChange={(e) => setText({ ...text, value: e.target.value })}
            onBlur={() => text.value !== (d.text ?? "") && update({ text: text.value })} />
          {found && found.text !== text.value && <div className="muted small">Theo file: {found.text}</div>}</dd></>}
      </dl>
      <div className="row">
        <button className={d.status === "approve" ? "btn ghost" : "btn"} disabled={d.start === null || (d.kind !== "remove" && !text.value.trim())}
          onClick={() => update({ status: d.status === "approve" ? "pending" : "approve", text: text.value })}>{d.status === "approve" ? "Bỏ đồng ý" : "Đồng ý"}</button>
        {found ? d.status !== "skip" && <button className="btn ghost" onClick={() => update({ status: "skip" })}>Bỏ qua</button>
          : <button className="btn ghost" onClick={remove}>Bỏ dòng này</button>}
      </div>
    </li>
  );
}
