import { useQuery, useQueryClient } from "@tanstack/react-query";
import { get, send, type Gap, type Job } from "../api";
import { Action, Failure, Prose, Tag, when } from "../ui";

const KIND = { build: "Dựng wiki", confluence: "Lấy từ Confluence", changes: "Đọc yêu cầu thay đổi" };
const STATUS = { queued: "Đang chờ", running: "Đang chạy", done: "Xong", failed: "Có lỗi" };

export function Jobs() {
  const client = useQueryClient();
  const { data, error } = useQuery({ queryKey: ["jobs"], queryFn: () => get<Job[]>("/api/jobs"), refetchInterval: 2500 });
  return <>
    <div className="row between"><div><h1>Tiến trình</h1><p className="muted">Các việc chạy nền gần đây: lấy Confluence, đọc yêu cầu thay đổi, dựng wiki.</p></div>
      <div><Action run={async () => { await send("POST", "/api/build"); await client.invalidateQueries({ queryKey: ["jobs"] }); }}>Dựng wiki ngay</Action></div></div>
    {error && <Failure error={error} />}
    {data?.length === 0 && <p className="muted">Chưa có tiến trình nào.</p>}
    {data && data.length > 0 && <ul className="list">{data.map((j) => (
      <li key={j.id}><strong>{KIND[j.kind]}</strong> <Tag tone={j.status === "failed" ? "bad" : ""}>{STATUS[j.status]}</Tag>{" "}
        <span className="muted small">{j.created_by}, {when(j.created_at)}</span><pre className="log">{j.log.trim()}</pre></li>))}</ul>}
  </>;
}

export function Gaps() {
  const { data, error } = useQuery({ queryKey: ["gaps"], queryFn: () => get<Gap[]>("/api/gaps") });
  return <>
    <h1>Còn thiếu</h1>
    <p className="muted">Câu hỏi mà tài liệu chưa trả lời được, hoặc người dùng báo chưa đúng. Đây là danh sách nên bổ sung tài liệu.</p>
    {error && <Failure error={error} />}
    {data?.length === 0 && <p className="muted">Chưa có câu hỏi nào.</p>}
    {data && data.length > 0 && <ul className="list">{data.map((q) => (
      <li key={q.id}><strong>{q.question}</strong> <Tag tone="warn">{q.answered ? "Bị báo chưa đúng" : "Chưa có tài liệu"}</Tag>
        <div className="muted small">{q.username}, {when(q.created_at)}</div>
        <details className="small"><summary>Câu trả lời đã đưa</summary><Prose>{q.answer}</Prose></details></li>))}</ul>}
  </>;
}
