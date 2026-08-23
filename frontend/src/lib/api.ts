/**
 * Typed client for the TwinCouncil API.
 *
 * Types mirror the backend Pydantic contracts. They are kept deliberately
 * loose where the backend stores a contract as a JSON payload — duplicating
 * forty models in TypeScript would guarantee drift, and the screens only read
 * a handful of fields from each.
 */

const TOKEN_KEY = 'twincouncil.token';
const API_BASE_KEY = 'twincouncil.apiBase';

/**
 * Where the API lives.
 *
 * Resolved at call time, not at module load, because the deployed frontend
 * talks to a development tunnel whose hostname changes on every restart.
 * Baking the URL into the bundle would mean redeploying the site each time the
 * backend is restarted, so a value saved in the browser wins over the build
 * -time default and can be changed from the UI.
 */
export function getApiBase(): string {
  try {
    const saved = localStorage.getItem(API_BASE_KEY);
    if (saved) return saved.replace(/\/+$/, '');
  } catch {
    /* private browsing — fall through to the build-time default */
  }
  return (import.meta.env.VITE_API_URL ?? 'http://localhost:8000').replace(/\/+$/, '');
}

export function setApiBase(url: string | null): void {
  try {
    if (url) localStorage.setItem(API_BASE_KEY, url.replace(/\/+$/, ''));
    else localStorage.removeItem(API_BASE_KEY);
  } catch {
    /* nothing to do — the default still applies for this session */
  }
}

/** True when the API location came from the browser rather than the build. */
export function apiBaseIsOverridden(): boolean {
  try {
    return Boolean(localStorage.getItem(API_BASE_KEY));
  } catch {
    return false;
  }
}

export type Severity = 'informational' | 'low' | 'medium' | 'high' | 'critical';

export interface Session {
  user_id: string;
  email: string;
  role: string;
  full_name: string;
  token: string;
}

export interface IncidentSummary {
  incident_id: string;
  component_id: string;
  triggering_po_id: string | null;
  severity: Severity;
  status: string;
  version: number;
  hours_until_stockout: number;
  overall_confidence: number;
  value_at_risk: number;
  replan_count: number;
  opened_at: string;
}

export interface LiveEvent {
  event_id: string;
  ts: string;
  ts_local?: string;
  tz?: string;
  kind: string;
  actor: string;
  level: string;
  message: string;
  incident_id: string | null;
  data: Record<string, unknown>;
  duration_ms?: number;
}

export interface PlanRow {
  plan_id: string;
  planner: string;
  version: number;
  estimated_cost: number;
  expected_production_saved: number;
  feasible: boolean;
  rejected: boolean;
  rejection_reason: string | null;
  plan_hash: string;
  payload: Record<string, any>;
}

export interface ApprovalRow {
  brief_id: string;
  incident_id: string;
  plan_id: string;
  decision: string;
  deadline: string;
  can_decide: boolean;
  brief: Record<string, any>;
}

export interface WatchRow {
  watch_id: string;
  claim: string;
  status: string;
  tool: string;
  checks_performed: number;
  deadline: string;
  next_check_at: string;
  breach_detected_at: string | null;
}

/** Display timezone for every timestamp a person reads. */
export const DISPLAY_TZ = 'Asia/Kolkata';

/**
 * Format a stored UTC timestamp in the display timezone.
 *
 * Everything is stored in UTC — a ledger holding local times cannot be
 * reasoned about across a DST change — so conversion happens at the point of
 * display rather than at the point of writing.
 */
export function formatTime(value: string | undefined | null, withDate = false): string {
  if (!value) return '—';
  try {
    return new Date(value).toLocaleString('en-IN', {
      timeZone: DISPLAY_TZ,
      hour12: false,
      ...(withDate ? { day: '2-digit', month: 'short' } : {}),
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
  } catch {
    return value;
  }
}

export function formatTimeMs(value: string | undefined | null): string {
  if (!value) return '—';
  try {
    const d = new Date(value);
    const base = d.toLocaleTimeString('en-IN', {
      timeZone: DISPLAY_TZ, hour12: false,
      hour: '2-digit', minute: '2-digit', second: '2-digit',
    });
    return `${base}.${String(d.getMilliseconds()).padStart(3, '0')}`;
  } catch {
    return value;
  }
}

export function getToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setToken(token: string | null): void {
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  } catch {
    /* private browsing — the session simply does not persist */
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = getToken();
  const response = await fetch(`${getApiBase()}${path}`, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(init.headers ?? {}),
    },
  });

  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      if (body?.detail) detail = typeof body.detail === 'string' ? body.detail : detail;
    } catch {
      /* non-JSON error body */
    }
    throw new Error(detail);
  }
  return response.json() as Promise<T>;
}

export const api = {
  signup: (body: {
    email: string;
    password: string;
    full_name?: string;
    role?: string;
  }) => request<Session>('/api/auth/signup', { method: 'POST', body: JSON.stringify(body) }),

  login: (body: { email: string; password: string }) =>
    request<Session>('/api/auth/login', { method: 'POST', body: JSON.stringify(body) }),

  me: () => request<any>('/api/auth/me'),

  health: () => request<any>('/api/health'),

  incidents: (openOnly = false) =>
    request<IncidentSummary[]>(`/api/incidents?open_only=${openOnly}`),

  incident: (id: string) => request<any>(`/api/incidents/${id}`),

  summary: (id: string) => request<any>(`/api/incidents/${id}/summary`),

  scan: (componentId?: string) =>
    request<any[]>('/api/scan', {
      method: 'POST',
      body: JSON.stringify({ component_id: componentId ?? null }),
    }),

  runPipeline: (id: string) =>
    request<any>(`/api/incidents/${id}/run`, { method: 'POST' }),

  council: (id: string) => request<{ plans: PlanRow[] }>(`/api/incidents/${id}/council`),

  tournament: (id: string) =>
    request<{ tournament: any; runs: any[] }>(`/api/incidents/${id}/tournament`),

  approvals: (pendingOnly = true) =>
    request<ApprovalRow[]>(`/api/approvals?pending_only=${pendingOnly}`),

  decide: (briefId: string, decision: string, note?: string) =>
    request<any>(`/api/approvals/${briefId}/decide`, {
      method: 'POST',
      body: JSON.stringify({ decision, note: note ?? null }),
    }),

  watches: (id: string) => request<WatchRow[]>(`/api/incidents/${id}/watches`),

  audit: (id: string) => request<any>(`/api/incidents/${id}/audit`),

  sweep: () => request<any>('/api/watchdog/sweep', { method: 'POST' }),

  inject: (kind: string, magnitude = 0.2, componentId = 'COMP-104') =>
    request<any>('/api/inject', {
      method: 'POST',
      body: JSON.stringify({ kind, magnitude, component_id: componentId }),
    }),

  sandbox: () => request<any>('/api/sandbox'),

  reset: () => request<any>('/api/reset', { method: 'POST', body: JSON.stringify({}) }),

  pipeline: () => request<any>('/api/pipeline'),

  pipelineNodes: (id: string) => request<any>(`/api/incidents/${id}/nodes`),

  nodeLogs: (id: string, nodeId: string) =>
    request<any>(`/api/incidents/${id}/nodes/${nodeId}/logs`),
};

/**
 * Download a report the API generates.
 *
 * Fetched with the auth header and handed to the browser as a blob, because a
 * plain link cannot carry a bearer token.
 */
export async function downloadFile(path: string, filename: string): Promise<void> {
  const token = getToken();
  const response = await fetch(`${getApiBase()}${path}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!response.ok) throw new Error(`download failed: ${response.status}`);
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

/**
 * Subscribe to the live event stream.
 *
 * Reconnects on drop, because a tournament emits hundreds of events and an
 * operator watching a run should not lose the feed to a transient blip.
 */
export function subscribeToEvents(
  onEvent: (event: LiveEvent) => void,
  onStatus?: (connected: boolean) => void,
): () => void {
  let socket: WebSocket | null = null;
  let closed = false;
  let retry: number | undefined;

  const connect = () => {
    if (closed) return;
    const url = getApiBase().replace(/^http/, 'ws') + '/ws/events';
    socket = new WebSocket(url);

    socket.onopen = () => {
      onStatus?.(true);
      // A periodic ping keeps the socket from idling out behind a proxy.
      retry = window.setInterval(() => socket?.send('ping'), 25_000);
    };
    socket.onmessage = (message) => {
      try {
        onEvent(JSON.parse(message.data) as LiveEvent);
      } catch {
        /* ignore a malformed frame rather than tearing down the feed */
      }
    };
    socket.onclose = () => {
      onStatus?.(false);
      window.clearInterval(retry);
      if (!closed) window.setTimeout(connect, 2000);
    };
    socket.onerror = () => socket?.close();
  };

  connect();
  return () => {
    closed = true;
    window.clearInterval(retry);
    socket?.close();
  };
}
