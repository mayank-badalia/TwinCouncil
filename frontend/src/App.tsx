/**
 * TwinCouncil — one page.
 *
 * The agent pipeline is a single workflow canvas rather than six separate
 * screens, because the thing an operator needs to understand is how the agents
 * feed each other, and that is invisible when each one lives on its own tab.
 *
 * Detail lives in two places: clicking a node opens that agent's record, and a
 * strip of secondary views below the canvas carries the tables that do not fit
 * inside a box — the plans, the stress test, the approval and the ledger.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  api, getToken, setToken, subscribeToEvents,
  type IncidentSummary, type LiveEvent, type Session,
} from './lib/api';
import { Auth } from './pages/Auth';
import { Workflow } from './pages/Workflow';
import { Story } from './pages/Story';
import { CouncilChamber } from './pages/CouncilChamber';
import { SimulationReplay } from './pages/SimulationReplay';
import { ApprovalConsole } from './pages/ApprovalConsole';
import { AuditTrail } from './pages/AuditTrail';
import { IncidentWorkspace } from './pages/IncidentWorkspace';
import { EventFeed } from './components/EventFeed';

type Detail =
  | 'story' | 'evidence' | 'plans' | 'tournament' | 'approvals' | 'audit' | 'none';

const DETAILS: { id: Detail; label: string }[] = [
  { id: 'story', label: 'Plain summary' },
  { id: 'evidence', label: 'Evidence & impact' },
  { id: 'plans', label: 'The plans' },
  { id: 'tournament', label: 'Stress test' },
  { id: 'approvals', label: 'Approvals' },
  { id: 'audit', label: 'Audit ledger' },
];

const MAX_EVENTS = 600;

export function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [checking, setChecking] = useState(true);
  const [incidents, setIncidents] = useState<IncidentSummary[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [events, setEvents] = useState<LiveEvent[]>([]);
  const [connected, setConnected] = useState(false);
  const [health, setHealth] = useState<any>(null);
  const [pending, setPending] = useState(0);
  const [detail, setDetail] = useState<Detail>('story');
  const [showFeed, setShowFeed] = useState(true);
  const [busy, setBusy] = useState(false);
  const buffer = useRef<LiveEvent[]>([]);

  useEffect(() => {
    const token = getToken();
    if (!token) { setChecking(false); return; }
    api.me()
      .then((w) => setSession({ ...w.user, token } as Session))
      .catch(() => setToken(null))
      .finally(() => setChecking(false));
  }, []);

  // Events are buffered and flushed on an interval: a tournament emits
  // hundreds, and re-rendering per event would stall the canvas.
  useEffect(() => {
    if (!session) return;
    const unsubscribe = subscribeToEvents((e) => buffer.current.push(e), setConnected);
    const flush = window.setInterval(() => {
      if (!buffer.current.length) return;
      const batch = buffer.current;
      buffer.current = [];
      setEvents((prev) => [...prev, ...batch].slice(-MAX_EVENTS));
    }, 350);
    return () => { unsubscribe(); window.clearInterval(flush); };
  }, [session]);

  const refresh = useCallback(async () => {
    if (!session) return;
    try {
      const [list, approvals] = await Promise.all([api.incidents(), api.approvals(true)]);
      setIncidents(list);
      setPending(approvals.length);
      setSelected((current) =>
        list.some((i) => i.incident_id === current)
          ? current
          : (list[0]?.incident_id ?? null));
    } catch { /* next poll retries */ }
  }, [session]);

  useEffect(() => {
    if (!session) return;
    refresh();
    api.health().then(setHealth).catch(() => setHealth(null));
    const timer = window.setInterval(() => {
      refresh();
      api.health().then(setHealth).catch(() => {});
    }, 4000);
    return () => window.clearInterval(timer);
  }, [session, refresh]);

  const active = useMemo(
    () => incidents.find((i) => i.incident_id === selected) ?? null,
    [incidents, selected],
  );

  const resetSandbox = async () => {
    setBusy(true);
    try { await api.reset(); setEvents([]); await refresh(); }
    catch { /* ignore */ }
    finally { setBusy(false); }
  };

  if (checking) {
    return <div className="auth"><div className="card muted">Restoring session…</div></div>;
  }
  if (!session) return <Auth onAuthenticated={setSession} />;

  const exhausted = active && active.hours_until_stockout <= 0;

  return (
    <div className="app">
      <header className="top">
        <h1>TwinCouncil</h1>
        <span className="muted small">
          Catches supply problems before they stop production
        </span>
        <span className="spacer" />
        {health?.llm && (
          <span className="small muted">
            {health.llm.usage?.calls ?? 0} AI calls ·{' '}
            {((health.llm.usage?.prompt_tokens ?? 0) +
              (health.llm.usage?.completion_tokens ?? 0)).toLocaleString('en-IN')} tokens
          </span>
        )}
        <span className={`badge ${connected ? 'ok' : 'bad'}`}>
          {connected ? 'live' : 'reconnecting'}
        </span>
        <span className="small">{session.email}</span>
        <button onClick={() => { setToken(null); setSession(null); setEvents([]); }}>
          Sign out
        </button>
      </header>

      <div className="row" style={{
        padding: '8px 16px', background: 'var(--panel)',
        borderBottom: '1px solid var(--border)',
      }}>
        <span className="muted small">Incident</span>
        <select
          value={selected ?? ''}
          onChange={(e) => setSelected(e.target.value || null)}
          style={{ width: 'auto', minWidth: 260 }}
        >
          {incidents.length === 0 && <option value="">none — press Find problems</option>}
          {incidents.map((i) => (
            <option key={i.incident_id} value={i.incident_id}>
              {i.incident_id} · {i.component_id} · {i.severity} · {i.status.replace(/_/g, ' ')}
            </option>
          ))}
        </select>
        {active && (
          <>
            <span className={`badge ${active.severity}`}>{active.severity}</span>
            <span className="small muted">
              {active.hours_until_stockout.toFixed(0)}h left ·{' '}
              INR {active.value_at_risk.toLocaleString('en-IN')} at risk
              {active.replan_count > 0 && ` · replanned ${active.replan_count}x`}
            </span>
          </>
        )}
        <span className="spacer" />
        {pending > 0 && (
          <button className="ok" onClick={() => setDetail('approvals')}>
            {pending} awaiting your approval
          </button>
        )}
        <button className="danger" onClick={resetSandbox} disabled={busy}
                title="Put the simulated factory back to its starting state">
          Reset demo
        </button>
      </div>

      <main>
        {exhausted && (
          <div className="card" style={{ borderColor: 'var(--warn)', marginBottom: 14 }}>
            <strong style={{ color: 'var(--warn)' }}>Nothing left to plan with.</strong>
            <div className="small" style={{ marginTop: 4 }}>
              Stock has been used up by earlier runs, so every plan will be
              correctly rejected. Press <strong>Reset demo</strong> to restore the
              starting position.
            </div>
          </div>
        )}

        <Workflow incidentId={selected} events={events} onRefresh={refresh} />

        <div className="card" style={{ marginTop: 14 }}>
          <div className="row">
            <h3 style={{ margin: 0 }}>Detail</h3>
            {DETAILS.map((d) => (
              <button key={d.id}
                className={detail === d.id ? 'primary' : ''}
                onClick={() => setDetail(detail === d.id ? 'none' : d.id)}>
                {d.label}
                {d.id === 'approvals' && pending > 0 && ` (${pending})`}
              </button>
            ))}
          </div>
        </div>

        {detail === 'story' && (
          <div style={{ marginTop: 14 }}>
            <Story incidentId={selected} onRefresh={refresh} />
          </div>
        )}
        {detail === 'evidence' && (
          <div style={{ marginTop: 14 }}>
            <IncidentWorkspace incidentId={selected} onRefresh={refresh} />
          </div>
        )}
        {detail === 'plans' && (
          <div style={{ marginTop: 14 }}><CouncilChamber incidentId={selected} /></div>
        )}
        {detail === 'tournament' && (
          <div style={{ marginTop: 14 }}>
            <SimulationReplay incidentId={selected} onRefresh={refresh} />
          </div>
        )}
        {detail === 'approvals' && (
          <div style={{ marginTop: 14 }}>
            <ApprovalConsole role={session.role} onDecided={refresh} />
          </div>
        )}
        {detail === 'audit' && (
          <div style={{ marginTop: 14 }}><AuditTrail incidentId={selected} /></div>
        )}

        <div style={{ marginTop: 16 }}>
          <div className="row" style={{ marginBottom: 8 }}>
            <h3 style={{ margin: 0, fontSize: 13, color: 'var(--dim)' }}>
              EVERYTHING THE AGENTS ARE DOING
            </h3>
            <span className="muted small">{events.length} events</span>
            <span className="spacer" />
            <button onClick={() => setShowFeed((v) => !v)}>
              {showFeed ? 'Hide' : 'Show'}
            </button>
            <button onClick={() => setEvents([])}>Clear</button>
          </div>
          {showFeed && <EventFeed events={events} />}
        </div>
      </main>
    </div>
  );
}
