/**
 * TwinCouncil operations console.
 *
 * Six screens matching the product interface in the specification: Control
 * Room, Incident Workspace, Council Chamber, Simulation Replay, Approval
 * Console and Audit Trail. The live event feed is always visible, because the
 * point of the demo is watching the agents work, not only seeing the answer.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  api,
  getToken,
  setToken,
  subscribeToEvents,
  type IncidentSummary,
  type LiveEvent,
  type Session,
} from './lib/api';
import { Auth } from './pages/Auth';
import { ControlRoom } from './pages/ControlRoom';
import { IncidentWorkspace } from './pages/IncidentWorkspace';
import { CouncilChamber } from './pages/CouncilChamber';
import { SimulationReplay } from './pages/SimulationReplay';
import { ApprovalConsole } from './pages/ApprovalConsole';
import { AuditTrail } from './pages/AuditTrail';
import { EventFeed } from './components/EventFeed';

type Tab =
  | 'control'
  | 'workspace'
  | 'council'
  | 'replay'
  | 'approvals'
  | 'audit';

const TABS: { id: Tab; label: string }[] = [
  { id: 'control', label: 'Control Room' },
  { id: 'workspace', label: 'Incident Workspace' },
  { id: 'council', label: 'Council Chamber' },
  { id: 'replay', label: 'Simulation Replay' },
  { id: 'approvals', label: 'Approval Console' },
  { id: 'audit', label: 'Audit Trail' },
];

// Events are capped so a long demo cannot grow the DOM without bound.
const MAX_EVENTS = 600;

export function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [checking, setChecking] = useState(true);
  const [tab, setTab] = useState<Tab>('control');
  const [incidents, setIncidents] = useState<IncidentSummary[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [events, setEvents] = useState<LiveEvent[]>([]);
  const [connected, setConnected] = useState(false);
  const [health, setHealth] = useState<any>(null);
  const [pendingCount, setPendingCount] = useState(0);
  const eventBuffer = useRef<LiveEvent[]>([]);

  // Restore a session from a previous visit.
  useEffect(() => {
    const token = getToken();
    if (!token) {
      setChecking(false);
      return;
    }
    api
      .me()
      .then((workspace) =>
        setSession({ ...workspace.user, token } as Session),
      )
      .catch(() => setToken(null))
      .finally(() => setChecking(false));
  }, []);

  // Live event feed. Batched through a ref and flushed on an interval so a
  // tournament emitting hundreds of events does not re-render per event.
  useEffect(() => {
    if (!session) return;
    const unsubscribe = subscribeToEvents(
      (event) => eventBuffer.current.push(event),
      setConnected,
    );
    const flush = window.setInterval(() => {
      if (!eventBuffer.current.length) return;
      const batch = eventBuffer.current;
      eventBuffer.current = [];
      setEvents((prev) => [...prev, ...batch].slice(-MAX_EVENTS));
    }, 400);
    return () => {
      unsubscribe();
      window.clearInterval(flush);
    };
  }, [session]);

  const refresh = useCallback(async () => {
    if (!session) return;
    try {
      const [list, pending] = await Promise.all([
        api.incidents(),
        api.approvals(true),
      ]);
      setIncidents(list);
      setPendingCount(pending.length);
      // Fall back to the first incident when nothing is selected, and also
      // when the selection has disappeared — a reseeded sandbox otherwise
      // leaves every detail screen loading an incident that no longer exists.
      setSelected((current) => {
        const stillExists = list.some((i) => i.incident_id === current);
        return stillExists ? current : (list[0]?.incident_id ?? null);
      });
    } catch {
      /* transient network failure; the next poll retries */
    }
  }, [session]);

  useEffect(() => {
    if (!session) return;
    refresh();
    api.health().then(setHealth).catch(() => setHealth(null));
    const timer = window.setInterval(refresh, 5000);
    return () => window.clearInterval(timer);
  }, [session, refresh]);

  const activeIncident = useMemo(
    () => incidents.find((i) => i.incident_id === selected) ?? null,
    [incidents, selected],
  );

  const signOut = () => {
    setToken(null);
    setSession(null);
    setEvents([]);
  };

  if (checking) {
    return (
      <div className="auth">
        <div className="card muted">Restoring session…</div>
      </div>
    );
  }

  if (!session) {
    return <Auth onAuthenticated={setSession} />;
  }

  return (
    <div className="app">
      <header className="top">
        <h1>TwinCouncil</h1>
        <span className="muted small">
          Autonomous supply-chain disruption controller
        </span>
        <span className="spacer" />
        {health && (
          <span className="small muted">
            {health.llm?.ok ? health.llm.models : 'LLM offline'} ·{' '}
            {health.llm?.usage?.calls ?? 0} calls
          </span>
        )}
        <span className={`badge ${connected ? 'ok' : 'bad'}`}>
          {connected ? 'live' : 'reconnecting'}
        </span>
        <span className="small">
          {session.email} <span className="muted">({session.role})</span>
        </span>
        <button onClick={signOut}>Sign out</button>
      </header>

      <nav className="tabs">
        {TABS.map((t) => (
          <button
            key={t.id}
            className={tab === t.id ? 'active' : ''}
            onClick={() => setTab(t.id)}
          >
            {t.label}
            {t.id === 'approvals' && pendingCount > 0 && ` (${pendingCount})`}
          </button>
        ))}
      </nav>

      <main>
        {tab === 'control' && (
          <ControlRoom
            incidents={incidents}
            selected={selected}
            onSelect={setSelected}
            onRefresh={refresh}
            health={health}
          />
        )}
        {tab === 'workspace' && (
          <IncidentWorkspace incidentId={selected} onRefresh={refresh} />
        )}
        {tab === 'council' && <CouncilChamber incidentId={selected} />}
        {tab === 'replay' && (
          <SimulationReplay incidentId={selected} onRefresh={refresh} />
        )}
        {tab === 'approvals' && (
          <ApprovalConsole role={session.role} onDecided={refresh} />
        )}
        {tab === 'audit' && <AuditTrail incidentId={selected} />}

        <div style={{ marginTop: 16 }}>
          <div className="row" style={{ marginBottom: 8 }}>
            <h3 style={{ margin: 0, fontSize: 13, color: 'var(--dim)' }}>
              LIVE AGENT FEED
            </h3>
            <span className="muted small">
              {events.length} events
              {activeIncident ? ` · ${activeIncident.incident_id}` : ''}
            </span>
            <span className="spacer" />
            <button onClick={() => setEvents([])}>Clear</button>
          </div>
          <EventFeed events={events} />
        </div>
      </main>
    </div>
  );
}
