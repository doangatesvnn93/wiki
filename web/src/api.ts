import Keycloak from "keycloak-js";

export type Role = "viewer" | "editor" | "admin";
export interface User { id: string; username: string; role: Role }
export interface WikiPage {
  id: number; slug: string; title: string; category: string; summary: string;
  status: "pending" | "published" | "review"; dirty: boolean; locked: boolean; updated_at: string;
}
export interface PageSource { id: number; heading: string; page: number | null; document_id: number; title: string }
export interface WikiPageDetail extends WikiPage { body: string; issues: string[]; sources: PageSource[]; slugs: string[] }
export interface Doc {
  id: number; title: string; source_type: "docx" | "pdf" | "confluence"; source_ref: string; source_url: string | null;
  version: number; warnings: string[]; uploaded_by: string; updated_at: string;
  chunks: number; assigned: number; skipped: number; uncovered: number; new: number;
}
export interface Chunk { id: number; heading: string; page: number | null; text: string; state: string; skip_reason: string | null }
export interface DocDetail extends Omit<Doc, "chunks"> { filename: string | null; merged: boolean; has_file: boolean; chunks: Chunk[] }
export interface Version {
  version: number; action: "upload" | "overwrite" | "merge" | "change" | "restore"; filename: string | null; merged: boolean; note: string;
  created_by: string; created_at: string; has_file: boolean; readable: boolean;
}
export interface Changes {
  changes: { status: "added" | "changed" | "removed"; path: string; lines: [" " | "-" | "+" | "…", string][] }[];
  added: number; changed: number; removed: number; same: number;
}
export type MergeAction = "replace" | "append" | "add" | "skip";
export interface MergeItem {
  index: number; path: string; action: MergeAction | null; target: number | null; candidates: number[];
  lines?: string[]; location?: string; fixed?: string;
}
export interface Preview extends Changes {
  mode: "overwrite" | "merge"; suggested: "overwrite" | "merge" | "changes"; base_version: number; warnings: string[]; identical: boolean;
  sections: { index: number; path: string }[]; items: MergeItem[]; unresolved: number[];
}
export type ChangeKind = "replace" | "add" | "remove";
export interface Decision {
  id: number; status: "pending" | "approve" | "skip"; kind: ChangeKind; start: number | null; end: number | null; text: string | null;
}
export interface OpenChanges {
  id: number; filename: string; status: "queued" | "ready" | "failed" | "scheduled" | "applied" | "cancelled";
  effective_date: string | null; created_by: string; created_at: string;
}
export interface Place { index: number; kind: "heading" | "line" | "cell"; section: string; text: string; beside: string }
export interface ChangeRequest extends OpenChanges {
  document_id: number; title: string; warnings: string[]; error: string; stale: boolean; problem: string;
  changes: { id: number; step: string; kind: ChangeKind; current: string; text: string; unsplit: boolean; sure: boolean; targets: { start: number; end: number }[] }[];
  unused: string[]; decisions: Decision[]; base_version: number; current: number; applied_version: number | null;
  places: Place[]; preview: Changes | null;
}
export interface UpdateOptions {
  mode?: "overwrite" | "merge"; base_version?: number; remove?: number[];
  choices?: Record<number, { action: MergeAction; target: number | null }>;
}
export interface Job {
  id: number; kind: "build" | "confluence" | "changes"; status: "queued" | "running" | "done" | "failed"; log: string;
  created_by: string; created_at: string;
}
export interface Gap { id: number; question: string; answer: string; answered: boolean; username: string; created_at: string }
export type Cite = { type: "cite"; n: number; quote: string; title: string } & (
  | { source: "page"; slug: string }
  | { source: "chunk"; id: number; document_id: number; heading: string; page: number | null });
export type AskEvent = { type: "text"; text: string } | Cite
  | { type: "done"; id: number; answered: boolean } | { type: "error"; message: string };

let keycloak: Keycloak;

/** Chuyển sang trang đăng nhập Keycloak nếu chưa đăng nhập. */
export async function signIn(): Promise<void> {
  const config = await fetch("/api/config").then((r) => r.json());
  keycloak = new Keycloak(config);
  await keycloak.init({ onLoad: "login-required", pkceMethod: "S256", checkLoginIframe: false, locale: "vi" });
}
export const signOut = () => keycloak.logout({ redirectUri: location.origin });
export const accountUrl = () => keycloak.createAccountUrl();

async function request(path: string, init: RequestInit = {}): Promise<Response> {
  try {
    await keycloak.updateToken(30);
  } catch {
    await keycloak.login();
  }
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${keycloak.token}`);
  if (typeof init.body === "string") headers.set("Content-Type", "application/json");
  const response = await fetch(path, { ...init, headers });
  if (response.ok) return response;
  const detail = (await response.json().catch(() => ({}))).detail;
  throw new Error(typeof detail === "string" ? detail
    : response.status === 422 ? "Dữ liệu nhập chưa hợp lệ." : `Lỗi máy chủ (${response.status}).`);
}

export const get = <T>(path: string): Promise<T> => request(path).then((r) => r.json());
export const send = <T = unknown>(method: string, path: string, json?: unknown): Promise<T> =>
  request(path, { method, body: json === undefined ? undefined : JSON.stringify(json) }).then((r) => r.json());

export interface Saved { added: number; removed: number; updated: boolean; job: number | null }
function sendFile<T>(path: string, file: File, options?: UpdateOptions): Promise<T> {
  const body = new FormData();
  body.append("file", file);
  if (options) body.append("options", JSON.stringify(options));
  return request(path, { method: "POST", body }).then((r) => r.json());
}
export const upload = (file: File) => sendFile<Saved>("/api/documents", file);
export const previewUpdate = (id: number, file: File, options: UpdateOptions) => sendFile<Preview>(`/api/documents/${id}/preview`, file, options);
export const applyUpdate = (id: number, file: File, options: UpdateOptions) => sendFile<Saved>(`/api/documents/${id}/versions`, file, options);

export const startChanges = (id: number, file: File) => sendFile<{ id: number }>(`/api/documents/${id}/changes`, file);

export async function download(path: string, name: string) {
  const url = URL.createObjectURL(await request(path).then((r) => r.blob()));
  Object.assign(document.createElement("a"), { href: url, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

export async function ask(question: string, conversation: string, onEvent: (e: AskEvent) => void) {
  const response = await request("/api/ask", { method: "POST", body: JSON.stringify({ question, conversation }) });
  const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return;
    buffer += value;
    const lines = buffer.split("\n");
    buffer = lines.pop()!;
    lines.filter(Boolean).forEach((line) => onEvent(JSON.parse(line)));
  }
}
