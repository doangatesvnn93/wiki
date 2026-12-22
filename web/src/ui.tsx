import { useEffect, useRef, useState, type ButtonHTMLAttributes, type ReactNode } from "react";
import Markdown from "react-markdown";
import { Link } from "react-router";
import remarkGfm from "remark-gfm";

export const when = (iso: string) => new Date(iso).toLocaleString("vi-VN", { dateStyle: "short", timeStyle: "short" });

/** Mục và trang của một đoạn, bỏ tên tài liệu ở đầu. */
export const place = (c: { heading: string; page: number | null }) =>
  [c.heading.split(" > ").slice(1).join(" › "), c.page && `trang ${c.page}`].filter(Boolean).join(", ");

export const chunkPath = (c: { document_id: number; id: number }) => `/tai-lieu/${c.document_id}?doan=${c.id}`;

/** Link trích dẫn viết dưới dạng markdown; Prose nhận ra nhờ title "cite". */
export const citeLink = (n: number, path: string) => `[${n}](${path} "cite")`;

/** Hiển thị markdown. react-markdown không cho HTML đi qua, nên nội dung tài liệu không chèn được mã. */
export function Prose({ children }: { children: string }) {
  return (
    <div className="prose">
      <Markdown remarkPlugins={[remarkGfm]} disallowedElements={["img"]} components={{
        table: (props) => <div className="table"><table>{props.children}</table></div>,
        a: ({ href = "", title, children }) => href.startsWith("/")
          ? <Link to={href} className={title === "cite" ? "cite" : undefined}>{children}</Link>
          : <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>,
      }}>{children}</Markdown>
    </div>
  );
}

export const Tag = ({ tone = "", children }: { tone?: "" | "warn" | "bad"; children: ReactNode }) =>
  <span className={`tag ${tone}`}>{children}</span>;

export const Failure = ({ error }: { error: Error }) => <div className="notice" role="alert">{error.message}</div>;

/** Nút chạy một thao tác: tự khoá khi đang chạy và hiện lỗi cạnh nút. `confirm`: phải bấm lần hai. */
export function Action({ run, confirm, children, className = "btn", ...rest }:
  { run: () => Promise<unknown>; confirm?: string } & Omit<ButtonHTMLAttributes<HTMLButtonElement>, "onClick">) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [asking, setAsking] = useState(false);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    if (!asking) return;
    const timer = setTimeout(() => setAsking(false), 4000);
    return () => clearTimeout(timer);
  }, [asking]);
  const click = async () => {
    if (confirm && !asking) return setAsking(true);
    setAsking(false); setBusy(true); setError("");
    try { await run(); } catch (e) { if (alive.current) setError((e as Error).message); }
    if (alive.current) setBusy(false);
  };
  return <>
    <button type="button" className={className} disabled={busy} onClick={click} {...rest}>{asking ? confirm : children}</button>
    {error && <span className="error small" role="alert">{error}</span>}
  </>;
}
