import { useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { Link } from "react-router";
import { ask, send, type AskEvent, type Cite } from "../api";
import { chunkPath, citeLink, place, Prose } from "../ui";

interface Turn {
  question: string; parts: AskEvent[]; finished: boolean;
  id?: number; answered?: boolean; error?: string; rated?: 1 | -1;
}
export interface Chat { id: string; turns: Turn[] }
export const newChat = (): Chat => ({ id: Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16)).join(""), turns: [] });

const pathOf = (c: Cite) => (c.source === "page" ? `/wiki/${c.slug}` : chunkPath(c));
/** Đoạn trích thành một dòng chữ thường: bỏ ký hiệu tiêu đề và bảng. */
const plain = (s: string) => s.replace(/^#+\s*/gm, "").replace(/[|\s-]*\|[|\s-]*/g, " ").replace(/\s+/g, " ").trim();

/** Ghép chữ và trích dẫn thành markdown, đặt số ngay sau ý được trích, trước khoảng trắng và viền bảng ở cuối. */
function toMarkdown(parts: AskEvent[]): string {
  let text = "";
  let recent = new Set<number>();
  for (const part of parts) {
    if (part.type === "text") {
      text += part.text;
      if (/[^\s|.,;:]/.test(part.text)) recent = new Set();
    } else if (part.type === "cite" && !recent.has(part.n)) {
      recent.add(part.n);
      const tail = text.match(/[\s|]*$/)![0];
      text = text.slice(0, text.length - tail.length) + citeLink(part.n, pathOf(part)) + tail;
    }
  }
  return text;
}

export default function Ask({ chat, setChat }: { chat: Chat; setChat: Dispatch<SetStateAction<Chat>> }) {
  const [question, setQuestion] = useState("");
  const last = useRef<HTMLElement>(null);
  const count = chat.turns.length;
  const busy = count > 0 && !chat.turns[count - 1].finished;
  useEffect(() => { if (busy) last.current?.scrollIntoView({ block: "start" }); }, [count]);

  const submit = async () => {
    const text = question.trim();
    if (text.length < 2 || busy) return;
    setQuestion("");
    const update = (change: (t: Turn) => Turn) => setChat((c) => (c.id !== chat.id ? c
      : { ...c, turns: c.turns.map((t, i) => (i === count ? change(t) : t)) }));
    setChat((c) => ({ ...c, turns: [...c.turns, { question: text, parts: [], finished: false }] }));
    let ended = false;
    try {
      await ask(text, chat.id, (e) => {
        if (e.type === "done") { ended = true; update((t) => ({ ...t, id: e.id, answered: e.answered })); }
        else if (e.type === "error") { ended = true; update((t) => ({ ...t, error: e.message })); }
        else update((t) => ({ ...t, parts: [...t.parts, e] }));
      });
      update((t) => ({ ...t, finished: true, error: ended ? t.error : "Kết nối bị ngắt giữa chừng. Hãy hỏi lại." }));
    } catch (e) {
      update((t) => ({ ...t, finished: true, error: (e as Error).message }));
    }
  };
  const rate = async (index: number, id: number, value: 1 | -1) => {
    await send("POST", `/api/questions/${id}/feedback`, { value });
    setChat((c) => ({ ...c, turns: c.turns.map((t, i) => (i === index ? { ...t, rated: value } : t)) }));
  };

  return (
    <div className="chat">
      <div className="row between">
        <div><h1>Hỏi đáp nghiệp vụ</h1><p className="muted">Câu trả lời lấy từ tài liệu đã tải lên, kèm nguồn để bạn đối chiếu.</p></div>
        <button className="btn ghost" onClick={() => setChat(newChat())}>Cuộc hỏi mới</button>
      </div>
      <div className="turns">
        {chat.turns.map((turn, i) => (
          <section key={i} ref={i === count - 1 ? last : null}>
            <div className="asked">{turn.question}</div>
            <div className="panel"><Answer turn={turn} onRate={(v) => rate(i, turn.id!, v)} /></div>
          </section>
        ))}
      </div>
      <form className="composer" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <textarea rows={2} autoFocus aria-label="Câu hỏi" value={question} onChange={(e) => setQuestion(e.target.value)}
          placeholder="Ví dụ: Hạn mức chuyển khoản của khách hàng cá nhân là bao nhiêu?"
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit(); } }} />
        <button className="btn" disabled={busy}>Gửi</button>
      </form>
    </div>
  );
}

function Answer({ turn, onRate }: { turn: Turn; onRate: (value: 1 | -1) => void }) {
  const cites = [...new Map(turn.parts.filter((p) => p.type === "cite").map((c) => [c.n, c])).values()];
  return <>
    {!turn.finished && !turn.parts.length && <p className="muted" role="status">Đang tìm trong tài liệu…</p>}
    <Prose>{toMarkdown(turn.parts)}</Prose>
    {turn.error && <div className="notice" role="alert">{turn.error}</div>}
    {turn.finished && turn.answered === false &&
      <div className="notice">Câu trả lời này không dẫn được nguồn nào. Câu hỏi đã được chuyển cho BA để bổ sung tài liệu.</div>}
    {turn.finished && cites.length > 0 &&
      <div className="sources"><strong>Nguồn</strong><ol>{cites.map((c) => (
        <li key={c.n}>{c.n}. <Link to={pathOf(c)}>{c.source === "page" ? `Wiki: ${c.title}` : c.title}</Link>{" "}
          {c.source === "chunk" && <span className="muted">{place(c)}</span>}<q>{plain(c.quote).slice(0, 280)}</q></li>))}</ol></div>}
    {turn.finished && turn.id &&
      <div className="row small"><span className="muted">Câu trả lời có đúng không?</span>
        {([[1, "Đúng"], [-1, "Chưa đúng"]] as const).map(([value, label]) => (
          <button key={value} className="btn ghost small" aria-pressed={turn.rated === value} onClick={() => onRate(value)}>
            {turn.rated === value && "✓ "}{label}</button>))}</div>}
  </>;
}
