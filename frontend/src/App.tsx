/**
 * TwinCouncil — one screen.
 *
 * The workflow canvas is the application; everything else is a panel over it.
 * The alternative (a tab per feature) hid the only thing that makes this system
 * legible: that twenty-four agents feed each other in a fixed order, and that
 * you can see where a run has got to.
 *
 * The older feature screens are not deleted — they hold tables that do not fit
 * in a node box — but they open as sheets from the rail rather than competing
 * with the canvas for the page.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  api, downloadFile, getToken, setToken, subscribeToEvents,
  type IncidentSummary, type LiveEvent, type Session,
} from './lib/api';
import {
  ExecutionTimeline, STAGE_COLOUR, STAGE_ORDER, STAGE_SHORT, WorkflowCanvas,
  usePipeline, type Stage,
} from './pages/Workflow';
import { NodeInspector } from './components/NodeInspector';
import { Auth } from './pages/Auth';
import { Story } from './pages/Story';
import { CouncilChamber } from './pages/CouncilChamber';
import { SimulationReplay } from './pages/SimulationReplay';
import { ApprovalConsole } from './pages/ApprovalConsole';
import { AuditTrail } from './pages/AuditTrail';
import { IncidentWorkspace } from './pages/IncidentWorkspace';
import { ControlRoom } from './pages/ControlRoom';
import { EventFeed } from './components/EventFeed';

type Sheet =
  | 'story' | 'evidence' | 'plans' | 'tournament' | 'approvals' | 'audit'
  | 'feed' | 'control' | null;

const SHEET_TITLE: Record<string, string> = {
  story: 'What happened, in plain English',
  evidence: 'Evidence & impact',
  plans: 'The competing recovery plans',
  tournament: 'Stress test results',
  approvals: 'Approval console',
  audit: 'Audit ledger',
  feed: 'Raw agent activity',
  control: 'Control room — scan, inject a disruption, sweep the watchdog',
};

const MAX_EVENTS = 600;

/** Rail icons, kept as inline paths so the app ships no icon dependency. */
function RailIcon({ name }: { name: string }) {
  const p = { width: 18, height: 18, viewBox: '0 0 20 20', fill: 'currentColor' };
  switch (name) {
    case 'graph':
      return <svg {...p}><circle cx="4" cy="4" r="2.4" /><circle cx="16" cy="10" r="2.4" />
        <circle cx="4" cy="16" r="2.4" />
        <path d="M6 5l8 4M6 15l8-4" stroke="currentColor" strokeWidth="1.4" fill="none" /></svg>;
    case 'story':
      return <svg {...p}><rect x="3" y="3" width="14" height="14" rx="2.5" fill="none"
        stroke="currentColor" strokeWidth="1.6" /><path d="M6.5 7.5h7M6.5 10.5h7M6.5 13.5h4"
        stroke="currentColor" strokeWidth="1.5" /></svg>;
    case 'plans':
      return <svg {...p}><rect x="3" y="4" width="5" height="12" rx="1.4" />
        <rect x="9.5" y="4" width="5" height="8" rx="1.4" opacity=".55" /></svg>;
    case 'chart':
      return <svg {...p}><path d="M4 16V9M9 16V4M14 16v-5" stroke="currentColor"
        strokeWidth="2.2" strokeLinecap="round" fill="none" /></svg>;
    case 'shield':
      return <svg {...p}><path d="M10 2.5l6 2.4v5c0 3.6-2.5 6.6-6 7.6-3.5-1-6-4-6-7.6v-5z" /></svg>;
    case 'ledger':
      return <svg {...p}><rect x="4" y="2.5" width="12" height="15" rx="2" fill="none"
        stroke="currentColor" strokeWidth="1.6" /><path d="M7 6.5h6M7 10h6M7 13.5h3.5"
        stroke="currentColor" strokeWidth="1.4" /></svg>;
    case 'feed':
      return <svg {...p}><path d="M3 5h14M3 10h9M3 15h12" stroke="currentColor"
        strokeWidth="1.8" strokeLinecap="round" fill="none" /></svg>;
    case 'cog':
      return <svg {...p}><circle cx="10" cy="10" r="2.6" fill="none"
        stroke="currentColor" strokeWidth="1.7" /><path d="M10 2v2.4M10 15.6V18M18 10h-2.4M4.4 10H2M15.7 4.3l-1.7 1.7M6 14l-1.7 1.7M15.7 15.7L14 14M6 6L4.3 4.3"
        stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>;
    default:
      return <svg {...p}><circle cx="10" cy="10" r="7" fill="none" stroke="currentColor"
        strokeWidth="1.6" /></svg>;
  }
}

export function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [checking, setChecking] = useState(true);
  const [incidents, setIncidents] = useState<IncidentSummary[]>([]);
  const [selectedIncident, setSelectedIncident] = useState<string | null>(null);
  const [events, setEvents] = useState<LiveEvent[]>([]);
  const [connected, setConnected] = useState(false);
  const [health, setHealth] = useState<any>(null);
  const [pending, setPending] = useState(0);
  const [sheet, setSheet] = useState<Sheet>(null);
  const [selectedNode, setSelectedNode] = useState<string | null>(null);
  const [stageFilter, setStageFilter] = useState<Stage | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [elapsed, setElapsed] = useState(0);
  const buffer = useRef<LiveEvent[]>([]);
  const startedAt = useRef<number | null>(null);

  const pipeline = usePipeline(selectedIncident, events, Boolean(session));
  const { nodes, byId, edges, states, phase, statusOf, counts } = pipeline;

  useEffect(() => {
    const token = getToken();
    if (!token) { setChecking(false); return; }
    api.me()
      .then((w) => setSession({ ...w.user, token } as Session))
      .catch(() => setToken(null))
      .finally(() => setChecking(false));
  }, []);

  // Events are buffered and flushed on a timer: a tournament emits hundreds,
  // and re-rendering the canvas per event would stall it.
  useEffect(() => {
    if (!session) return;
    const unsubscribe = subscribeToEvents((e) => buffer.current.push(e), setConnected);
    const flush = window.setInterval(() => {
      if (!buffer.current.length) return;
      const batch = buffer.current;
      buffer.current = [];
      setEvents((prev) => [...prev, ...batch].slice(-MAX_EVENTS));
    }, 300);
    return () => { unsubscribe(); window.clearInterval(flush); };
  }, [session]);

  const refresh = useCallback(async () => {
    if (!session) return;
    try {
      const [list, approvals] = await Promise.all([api.incidents(), api.approvals(true)]);
      setIncidents(list);
      setPending(approvals.length);
      setSelectedIncident((current) =>
        list.some((i) => i.incident_id === current)
          ? current
          : (list[0]?.incident_id ?? null));
    } catch { /* the next poll retries */ }
  }, [session]);

  useEffect(() => {
    if (!session) return;
    refresh();
    api.health().then(setHealth).catch(() => setHealth(null));
    const t = window.setInterval(() => {
      refresh();
      api.health().then(setHealth).catch(() => {});
    }, 4000);
    return () => window.clearInterval(t);
  }, [session, refresh]);

  // Elapsed time for the current run. Reset when a run starts, frozen when it
  // ends, so the header shows how long the last run actually took.
  useEffect(() => {
    if (phase && startedAt.current === null) startedAt.current = Date.now();
    if (!phase) startedAt.current = null;
  }, [phase]);
  useEffect(() => {
    if (!phase) return;
    const t = window.setInterval(() => {
      if (startedAt.current) setElapsed(Math.floor((Date.now() - startedAt.current) / 1000));
    }, 500);
    return () => window.clearInterval(t);
  }, [phase]);

  const active = useMemo(
    () => incidents.find((i) => i.incident_id === selectedIncident) ?? null,
    [incidents, selectedIncident],
  );

  /**
   * Run every agent.
   *
   * If nothing has been detected yet there is no incident to run against, so
   * this scans first and then starts the pipeline on whatever it found. The
   * button therefore always does the whole job, which is what "run all" should
   * mean to somebody who has just opened the page.
   */
  const runAll = async () => {
    setBusy('run');
    try {
      let id = selectedIncident;
      if (!id) {
        const found = await api.scan();
        id = found?.[0]?.incident_id ?? null;
        if (id) setSelectedIncident(id);
        await refresh();
      }
      if (!id) {
        setBusy(null);
        return;
      }
      await api.runPipeline(id);
      startedAt.current = Date.now();
      setElapsed(0);
    } catch { /* a 409 means it is already running, which is not an error */ }
    finally { setBusy(null); await refresh(); }
  };

  const resetSandbox = async () => {
    setBusy('reset');
    try {
      await api.reset();
      setEvents([]); setSelectedNode(null); startedAt.current = null; setElapsed(0);
      await refresh();
    } catch { /* ignore */ }
    finally { setBusy(null); }
  };

  const downloadVerdict = () => {
    if (!selectedIncident) return;
    downloadFile(
      `/api/incidents/${selectedIncident}/verdict`,
      `${selectedIncident}-verified-verdict.md`,
    ).catch(() => {});
  };

  if (checking) {
    return <div className="auth"><div className="card muted">Restoring session…</div></div>;
  }
  if (!session) return <Auth onAuthenticated={setSession} />;

  const node = selectedNode ? byId[selectedNode] : null;
  const running = Boolean(phase);
  const complete = counts.total > 0 && counts.done >= counts.total - 3;
  const exhausted = active && active.hours_until_stockout <= 0;

  const stageCounts = STAGE_ORDER.map((s) => ({
    stage: s,
    total: nodes.filter((n) => n.stage === s).length,
  }));

  return (
    <div className="shell">
      <nav className="rail">
        <div className="logo">TC</div>
        <button className={sheet === null ? 'active' : ''} onClick={() => setSheet(null)}
                title="Workflow canvas"><RailIcon name="graph" /></button>
        <button className={sheet === 'story' ? 'active' : ''} onClick={() => setSheet('story')}
                title="Plain summary"><RailIcon name="story" /></button>
        <button className={sheet === 'plans' ? 'active' : ''} onClick={() => setSheet('plans')}
                title="The plans"><RailIcon name="plans" /></button>
        <button className={sheet === 'tournament' ? 'active' : ''}
                onClick={() => setSheet('tournament')}
                title="Stress test"><RailIcon name="chart" /></button>
        <button className={sheet === 'approvals' ? 'active' : ''}
                onClick={() => setSheet('approvals')}
                title="Approvals"><RailIcon name="shield" /></button>
        <button className={sheet === 'audit' ? 'active' : ''} onClick={() => setSheet('audit')}
                title="Audit ledger"><RailIcon name="ledger" /></button>
        <button className={sheet === 'feed' ? 'active' : ''} onClick={() => setSheet('feed')}
                title="Raw activity"><RailIcon name="feed" /></button>
        <div className="spacer" />
        {/* The scan trigger, the disruption injector and the manual watchdog
            sweep still live here. The canvas replaced the Control Room as the
            landing screen, not as the place those controls exist. */}
        <button className={sheet === 'control' ? 'active' : ''}
                onClick={() => setSheet('control')}
                title="Control room"><RailIcon name="cog" /></button>
      </nav>

      <div className="workspace">
        <header className="top">
          <span className="runstate">
            <i className={`dot ${running ? 'busy' : complete ? 'live' : 'off'}`} />
            {running ? 'Running the recovery workflow'
              : complete ? 'Recovery workflow complete'
              : counts.done > 0 ? 'Workflow partly complete'
              : 'Workflow ready'}
          </span>

          <span className="metric">
            <strong>{counts.done}</strong> completed
          </span>
          {counts.running > 0 && (
            <span className="metric" style={{ color: 'var(--accent)' }}>
              <strong style={{ color: 'var(--accent)' }}>{counts.running}</strong> running
            </span>
          )}
          {pending > 0 && (
            <span className="metric" style={{ color: 'var(--warn)' }}>
              <strong style={{ color: 'var(--warn)' }}>{pending}</strong> awaiting approval
            </span>
          )}
          {(running || elapsed > 0) && (
            <span className="metric">
              ⏱ <strong>
                {String(Math.floor(elapsed / 60)).padStart(2, '0')}:
                {String(elapsed % 60).padStart(2, '0')}
              </strong>
            </span>
          )}

          <span className="spacer" />

          <button className="primary" onClick={runAll} disabled={busy !== null || running}>
            {running ? 'Running…'
              : busy === 'run' ? 'Starting…'
              : `▶ Run all ${counts.total || 24} agents`}
          </button>
          <button onClick={downloadVerdict} disabled={!selectedIncident}
                  title="The full verified decision record, with the audit chain checked">
            ⤓ Final verdict
          </button>
          <button className="danger" onClick={resetSandbox} disabled={busy !== null}
                  title="Put the simulated factory back to its starting state">
            Reset
          </button>
          <button className="ghost" onClick={() => {
            setToken(null); setSession(null); setEvents([]);
          }}>Sign out</button>
        </header>

        <div className="chipbar">
          <button className={`chip${stageFilter === null ? ' active' : ''}`}
                  onClick={() => setStageFilter(null)}>
            All agents <span className="n">{counts.total}</span>
          </button>
          {stageCounts.map(({ stage, total }) => (
            <button key={stage}
                    className={`chip${stageFilter === stage ? ' active' : ''}`}
                    onClick={() => setStageFilter(stageFilter === stage ? null : stage)}>
              <i className="sw" style={{ background: STAGE_COLOUR[stage] }} />
              {STAGE_SHORT[stage]} <span className="n">{total}</span>
            </button>
          ))}

          <span className="spacer" style={{ flex: 1 }} />

          <span className="small muted">Incident</span>
          <select
            value={selectedIncident ?? ''}
            onChange={(e) => { setSelectedIncident(e.target.value || null); setSelectedNode(null); }}
            style={{ width: 'auto', minWidth: 230 }}
          >
            {incidents.length === 0 && <option value="">none yet — press Run all</option>}
            {incidents.map((i) => (
              <option key={i.incident_id} value={i.incident_id}>
                {i.incident_id} · {i.component_id} · {i.severity}
              </option>
            ))}
          </select>
          {active && (
            <span className="small muted">
              {active.hours_until_stockout.toFixed(0)}h left ·
              {' '}INR {active.value_at_risk.toLocaleString('en-IN')} at risk
            </span>
          )}
        </div>

        {exhausted && (
          <div className="card" style={{
            borderColor: 'var(--warn)', borderRadius: 0, borderLeft: 'none',
            borderRight: 'none', boxShadow: 'none',
          }}>
            <strong style={{ color: 'var(--warn)' }}>Nothing left to plan with.</strong>
            <span className="small" style={{ marginLeft: 8 }}>
              Stock has been used up by earlier runs, so every plan will be correctly
              rejected. Press <strong>Reset</strong> to restore the starting position.
            </span>
          </div>
        )}

        <div className="stage-area">
          <WorkflowCanvas
            nodes={nodes} edges={edges} states={states} statusOf={statusOf}
            selected={selectedNode} onSelect={setSelectedNode}
            stageFilter={stageFilter}
          />
          {node && (
            <NodeInspector
              incidentId={selectedIncident}
              node={node}
              state={states[node.id]}
              status={statusOf(node.id)}
              statusOf={statusOf}
              upstream={node.depends.map((d) => byId[d]).filter(Boolean)}
              downstream={nodes.filter((n) => n.depends.includes(node.id))}
              onClose={() => setSelectedNode(null)}
              onOpenApprovals={() => setSheet('approvals')}
            />
          )}
        </div>

        <ExecutionTimeline
          nodes={nodes} statusOf={statusOf}
          selected={selectedNode} onSelect={setSelectedNode}
        />
      </div>

      {sheet && (
        <div className="sheet" onClick={(e) => {
          if (e.target === e.currentTarget) setSheet(null);
        }}>
          <div className="sheet-inner">
            <div className="sheet-head">
              <strong>{SHEET_TITLE[sheet]}</strong>
              <span className="spacer" style={{ flex: 1 }} />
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
              <button className="ghost tiny" onClick={() => setSheet(null)}>✕ Close</button>
            </div>
            {/* Keyed on the sheet name so switching panels while the sheet is
                already open cross-fades instead of snapping. */}
            <div className="sheet-content" key={sheet} style={{ padding: 18 }}>
              {sheet === 'story' && <Story incidentId={selectedIncident} onRefresh={refresh} />}
              {sheet === 'evidence' && (
                <IncidentWorkspace incidentId={selectedIncident} onRefresh={refresh} />
              )}
              {sheet === 'plans' && <CouncilChamber incidentId={selectedIncident} />}
              {sheet === 'tournament' && (
                <SimulationReplay incidentId={selectedIncident} onRefresh={refresh} />
              )}
              {sheet === 'approvals' && (
                <ApprovalConsole role={session.role} onDecided={refresh} />
              )}
              {sheet === 'audit' && <AuditTrail incidentId={selectedIncident} />}
              {sheet === 'control' && (
                <ControlRoom
                  incidents={incidents}
                  selected={selectedIncident}
                  onSelect={(id) => { setSelectedIncident(id); setSelectedNode(null); }}
                  onRefresh={refresh}
                  health={health}
                />
              )}
              {sheet === 'feed' && (
                <>
                  <div className="row" style={{ marginBottom: 8 }}>
                    <span className="muted small">{events.length} events</span>
                    <span className="spacer" style={{ flex: 1 }} />
                    <button className="tiny" onClick={() => setEvents([])}>Clear</button>
                  </div>
                  <EventFeed events={events} />
                </>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
