const KEY = "ancilla.webui.token";

export const getToken = () => localStorage.getItem(KEY) ?? "";
export const setToken = (t: string) => localStorage.setItem(KEY, t);
export const clearToken = () => localStorage.removeItem(KEY);

export class Unauthorized extends Error {
  constructor() { super("トークンが無効です。サインインし直してください。"); }
}

export async function get<T>(path: string, signal?: AbortSignal, extra: Record<string, string> = {}): Promise<T> {
  const r = await fetch(`/api/v1${path}`, { headers: { Authorization: `Bearer ${getToken()}`, ...extra }, signal, cache: "no-store" });
  if (r.status === 401) throw new Unauthorized();
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.error ?? `HTTP ${r.status}`);
  return body as T;
}

export async function post<T>(path: string, json?: unknown): Promise<T> {
  const headers: Record<string, string> = { Authorization: `Bearer ${getToken()}` };
  if (json !== undefined) headers["Content-Type"] = "application/json";
  const r = await fetch(`/api/v1${path}`, { method: "POST", headers, body: json === undefined ? undefined : JSON.stringify(json) });
  if (r.status === 401) throw new Unauthorized();
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.error ?? `HTTP ${r.status}`);
  return body as T;
}

/** ブラウザの引き継ぎを返す。画面を離れるときに使うので、返事は待たない（keepalive でページを閉じても届く） */
export function releaseBrowser(id: string): void {
  void fetch("/api/v1/browser", {
    method: "POST", keepalive: true, headers: { Authorization: `Bearer ${getToken()}`, "Content-Type": "application/json" },
    body: JSON.stringify({ action: "release", id }),
  }).catch(() => {});
}

/** ワンタイムコードをトークンに換える（トークン不要） */
export async function redeemCode(code: string): Promise<string> {
  const r = await fetch("/api/v1/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code }) });
  const body = await r.json().catch(() => ({}));
  if (r.status === 401) throw new Error("コードが違うか、期限が切れています");
  if (!r.ok) throw new Error(body.error ?? `HTTP ${r.status}`);
  return body.token as string;
}

export async function patch<T>(path: string, json: unknown): Promise<T> {
  const r = await fetch(`/api/v1${path}`, {
    method: "PATCH", headers: { Authorization: `Bearer ${getToken()}`, "Content-Type": "application/json" }, body: JSON.stringify(json),
  });
  if (r.status === 401) throw new Unauthorized();
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(body.error ?? `HTTP ${r.status}`), { field: body.name as string | null | undefined });
  return body as T;
}

export async function put<T>(path: string, json: unknown): Promise<T> {
  const r = await fetch(`/api/v1${path}`, {
    method: "PUT", headers: { Authorization: `Bearer ${getToken()}`, "Content-Type": "application/json" }, body: JSON.stringify(json),
  });
  if (r.status === 401) throw new Unauthorized();
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.error ?? `HTTP ${r.status}`);
  return body as T;
}

export async function del<T>(path: string): Promise<T> {
  const r = await fetch(`/api/v1${path}`, { method: "DELETE", headers: { Authorization: `Bearer ${getToken()}` } });
  if (r.status === 401) throw new Unauthorized();
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.error ?? `HTTP ${r.status}`);
  return body as T;
}

export type Conn = "connecting" | "open" | "retrying";

/** SSE を fetch で読む（EventSource は Authorization を付けられない）。signal で停止。 */
export async function stream(
  onEvent: (name: string) => void,
  onConn: (c: Conn) => void,
  onUnauthorized: () => void,
  signal: AbortSignal,
): Promise<void> {
  let lastId = "";
  let delay = 1000;
  while (!signal.aborted) {
    onConn(lastId ? "retrying" : "connecting");
    try {
      const headers: Record<string, string> = { Authorization: `Bearer ${getToken()}` };
      if (lastId) headers["Last-Event-ID"] = lastId;
      const r = await fetch("/api/v1/stream", { headers, signal });
      if (r.status === 401) return onUnauthorized();
      if (!r.ok || !r.body) throw new Error(`HTTP ${r.status}`);
      onConn("open");
      onEvent("connected"); // 切断中に変わった分を取り直す
      delay = 1000;
      const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
      let buf = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += value.replace(/\r\n?/g, "\n");
        let i: number;
        while ((i = buf.indexOf("\n\n")) >= 0) {
          const block = buf.slice(0, i);
          buf = buf.slice(i + 2);
          let name = "message";
          let id = "";
          for (const line of block.split("\n")) {
            if (line.startsWith("event:")) name = line.slice(6).trim();
            else if (line.startsWith("id:")) id = line.slice(3).trim();
          }
          if (id) lastId = id;
          if (name === "homelab_event" || name === "incidents_changed" || name === "approvals_changed" || name === "notification") onEvent(name);
        }
      }
    } catch {
      if (signal.aborted) return;
    }
    onConn("retrying");
    await new Promise((res) => setTimeout(res, delay));
    delay = Math.min(delay * 2, 30000);
  }
}

// ---- 型（API の返す形。必要な所だけ） ----
export type Feature = { id: string; label: string; ok: boolean; detail: string; next: string | null; optional: boolean };
export type Evidence = { source: string; freshness: string; observed_at: string | null; values: unknown };
export type Status = { id: string; type: string; state: string; flags: string[]; evidence: Evidence[]; mismatches: string[] };
export type Host = {
  id: string; name: string; os: string; role: string; criticality: string; address: string; node: boolean;
  status: Status; evaluated_at: string; services?: string[];
};
export type Service = {
  id: string; name: string; host: string; kind: string; unit: string; health_url: string; criticality: string;
  depends_on: string[]; status: Status; evaluated_at: string; impact?: { dependencies: string[]; dependents: string[] };
};
export type Summary = {
  evaluated_at: string; hosts: Record<string, number>; services: Record<string, number>;
  open_incidents: Record<string, number>;
};
export type NodeInfo = {
  host_id: string; connected: boolean; last_seen: string | null; os: string | null; version: string | null;
  hostname: string | null;
};
export type Incident = {
  id: string; subject: string; kind: string; severity: string; status: string; detected_at: string;
  acknowledged_at: string | null; resolved_at: string | null; resolved_by: string | null; diagnosis_status: string | null;
};
export type IncidentDetail = Incident & {
  affected_services: string[]; diagnosis: string | null;
  events: { id: number; role: string; subject: string; kind: string; from: string; to: string; detected_at: string; evidence: Evidence[] }[];
};
export type Approval = {
  run_id: string; tool: string; args: Record<string, unknown>; description: string;
  created_at: string; expires_at: string; source: string;
  effect: string; remember_options: ("task" | "always")[];
};
export type Rule = { id: number; target: string; verdict: "allow" | "ask" | "deny"; note: string; created_by: string; created_at: string };
export type Permit = { id: number; target: string; scope: string; expires_at: string; created_at: string };
export type ApprovalMode = "careful" | "standard" | "auto";
export type Me = { name: string; role: "read" | "operate"; approval_mode: ApprovalMode; homelab: boolean; browser: boolean };
export type Page = {
  slug: string; title: string; format: "markdown" | "html"; path: string; created_by: string;
  run_id: string | null; created_at: string; updated_at: string;
};
export type Memory = {
  id: number; kind: string; subject: string; predicate: string; content: string; status: string; source_type: string;
  confidence: number | null; importance: number | null; expires_at: string | null; created_at: string; updated_at: string;
};
export type Job = {
  id: number; content: string; status: string; progress: string; owner: string; source: string; artifacts: string[];
  scheduled_at: string; created_at: string; completed: boolean; last_run_id: string; thread_id?: number;
};
export type AgentTask = { id: number; content: string; status: string; source: string; scheduled_at: string; created_at: string; completed: boolean };
export type Handoff = Job & { assignee: string; claimed_by: string; thread_id: number; result: string };
export type Tasks = { jobs: Job[]; handoffs: Handoff[]; todos: Job[]; agent_tasks: AgentTask[] };
export type RoutineRow = {
  id: number; title: string; prompt: string; schedule_text: string; enabled: boolean; next_run_at: string | null;
  last_run_at: string | null; last_status: string | null; owner: string; draft: boolean;
};
export type Drafts = { skills: { name: string; created_at: string; run_id: string | null; preview: string }[]; routines: RoutineRow[]; scripts: { id: number; title: string; schedule_text: string; script: string }[] };
export type Notif = {
  id: number; created_at: string; category: string; title: string | null; message: string; delivery: string;
  reason: string | null; feedback: string | null;
};
export type ActivityItem = { at: string; kind: "tool" | "approval" | "change" | "homelab"; source: string; name: string; summary: string; status: string };
export type Connections = {
  mcp: { name: string; transport: "stdio" | "http"; disabled: boolean; access: "read" | "write"; secret_keys: string[] }[];
  nodes: (NodeInfo & { revoked_at: string | null })[];
  tokens?: { name: string; role: string; created_at: string }[];
};
export type Onboarding = {
  llm: { provider: string; configured: boolean }; name: string | null; approval_mode: ApprovalMode;
  channels: { discord: boolean; slack: boolean };
};
export type Setting = {
  name: string; group: string; type: "bool" | "int" | "float" | "str"; default: string | number | boolean | null; help: string;
  secret: boolean; live: boolean; locked: boolean; core_only: boolean; source: "environment" | ".env" | "default"; set: boolean;
  value?: string | null; restart_required: boolean;
};
