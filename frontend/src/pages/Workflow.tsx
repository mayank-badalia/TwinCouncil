/**
 * The workflow canvas — every agent on one page, wired together.
 *
 * Replaces six separate screens with one picture of the pipeline. Each box is
 * an agent; edges show what feeds what; a box lights up while it works and
 * carries its result once it finishes. Clicking a box opens its record and a
 * download.
 *
 * Laid out by hand rather than by an auto-layout library: a stable picture is
 * something an operator can learn, whereas one that reshuffles between runs
 * has to be re-read every time.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, downloadFile, type LiveEvent } from '../lib/api';

const NODE_W = 240;
const NODE_H = 96;
const PAD_X = 44;
const PAD_Y = 70;

type NodeStatus = 'idle' | 'running' | 'done' | 'failed';

interface PipelineNode {
  id: string; label: string; stage: string; kind: string;
  plain: string; produces: string; depends: string[]; actors: string[];
  x: number; y: number;
}

const KIND_LABEL: Record<string, string> = {
  llm: 'AI agent',
  deterministic: 'Calculation',
  tool: 'System lookup',
  model: 'ML model',
  human: 'Needs a person',
};

const KIND_COLOR: Record<string, string> = {
  llm: '#d2a8ff',
  deterministic: '#7ee787',
  tool: '#e3b341',
  model: '#79c0ff',
  human: '#ff9e64',
};

export function Workflow({
  incidentId, events, onRefresh,
}: {
  incidentId: string | null;
  events: LiveEvent[];
  onRefresh: () => void;
}) {
  const [shape, setShape] = useState<{ nodes: PipelineNode[]; edges: any[]; stages: any } | null>(null);
  const [states, setStates] = useState<Record<string, any>>({});
  const [running, setRunning] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [zoom, setZoom] = useState(0.78);
  const lastEventAt = useRef<Record<string, number>>({});

  useEffect(() => { api.pipeline().then(setShape).catch(() => {}); }, []);

  const loadStates = useCallback(async () => {
    if (!incidentId) { setStates({}); setRunning(null); return; }
    try {
      const result = await api.pipelineNodes(incidentId);
      setStates(result.states);
      setRunning(result.running);
    } catch { /* poll retries */ }
  }, [incidentId]);

  useEffect(() => {
    loadStates();
    const timer = window.setInterval(loadStates, 1500);
    return () => window.clearInterval(timer);
  }, [loadStates]);

  // A node counts as "running" when one of its agents emitted an event in the
  // last few seconds. That is what makes the canvas feel alive during a run,
  // and it comes from the same event stream the log panel shows.
  const activeNodes = useMemo(() => {
    if (!shape) return new Set<string>();
    const byActor = new Map<string, string>();
    shape.nodes.forEach((n) => n.actors.forEach((a) => byActor.set(a, n.id)));
    const now = Date.now();
    events.slice(-80).forEach((e) => {
      let nodeId = byActor.get(e.actor);
      if (!nodeId) {
        // Tool calls are named after the tool, not the agent.
        if (/^(inventory|purchase_order|tracking|consumption)\./.test(e.actor)) nodeId = 'impact';
        else if (/^(supplier|rfq)\./.test(e.actor)) nodeId = 'sourcing';
        else if (/^(erp|production)\./.test(e.actor)) nodeId = 'execution';
        else if (/^Optimiser/.test(e.actor)) nodeId = 'optimiser';
      }
      if (nodeId) lastEventAt.current[nodeId] = now;
    });
    const active = new Set<string>();
    Object.entries(lastEventAt.current).forEach(([id, at]) => {
      if (now - at < 4000) active.add(id);
    });
    return active;
  }, [events, shape]);

  const statusOf = (id: string): NodeStatus => {
    if (activeNodes.has(id) && running) return 'running';
    const s = states[id];
    if (!s) return 'idle';
    if (s.status === 'done') return 'done';
    return 'idle';
  };

  const openNode = async (id: string) => {
    setSelected(id);
    setDetail(null);
    if (!incidentId) return;
    try { setDetail(await api.nodeLogs(incidentId, id)); } catch { /* shown as empty */ }
  };

  const runAll = async () => {
    if (!incidentId) return;
    setBusy(true);
    lastEventAt.current = {};
    try { await api.runPipeline(incidentId); } catch { /* surfaced by polling */ }
    finally { setBusy(false); onRefresh(); }
  };

  const scan = async () => {
    setBusy(true);
    try { await api.scan(); onRefresh(); } catch { /* ignore */ }
    finally { setBusy(false); }
  };

  if (!shape) return <div className="card muted">Loading the pipeline…</div>;

  const doneCount = Object.values(states).filter((s: any) => s.status === 'done').length;
  const total = shape.nodes.length;
  const allDone = doneCount >= total - 2; // watchdog/audit trail the rest

  const width = Math.max(...shape.nodes.map((n) => n.x)) + NODE_W + PAD_X * 2;
  const height = Math.max(...shape.nodes.map((n) => n.y)) + NODE_H + PAD_Y * 2;
  const byId = new Map(shape.nodes.map((n) => [n.id, n]));

  return (
    <div className="grid">
      <div className="card">
        <div className="row">
          <h3 style={{ margin: 0 }}>Agent workflow</h3>
          <span className="muted small">
            {incidentId
              ? `${doneCount} of ${total} agents have run`
              : 'no incident selected'}
          </span>
          {running && <span className="badge high">{running}…</span>}
          <span className="spacer" />
          <button onClick={scan} disabled={busy}>Find problems</button>
          <button className="primary" onClick={runAll} disabled={busy || !incidentId || !!running}>
            {running ? 'Running…' : 'Run all agents'}
          </button>
          {incidentId && allDone && (
            <button className="ok"
              onClick={() => downloadFile(
                `/api/incidents/${incidentId}/verdict`,
                `${incidentId}-verified-verdict.md`,
              )}>
              Download verified verdict
            </button>
          )}
          <button onClick={() => setZoom((z) => Math.max(0.4, z - 0.12))}>−</button>
          <button onClick={() => setZoom((z) => Math.min(1.3, z + 0.12))}>+</button>
        </div>
        <div className="row small muted" style={{ marginTop: 8, gap: 16 }}>
          {Object.entries(KIND_LABEL).map(([k, label]) => (
            <span key={k}>
              <span style={{
                display: 'inline-block', width: 9, height: 9, borderRadius: 2,
                background: KIND_COLOR[k], marginRight: 6,
              }} />
              {label}
            </span>
          ))}
          <span className="spacer" />
          <span>Click any box to see what that agent did and download its report.</span>
        </div>
      </div>

      <div className="card" style={{ padding: 0, overflow: 'auto', maxHeight: '72vh' }}>
        <div style={{
          width: width * zoom, height: height * zoom,
          position: 'relative', transformOrigin: 'top left',
        }}>
          <div style={{
            transform: `scale(${zoom})`, transformOrigin: 'top left',
            width, height, position: 'absolute',
          }}>
            {/* Stage bands, so the five phases read as phases. */}
            {Object.entries(shape.stages).map(([key, meta]: [string, any], i) => {
              const stageNodes = shape.nodes.filter((n) => n.stage === key);
              if (!stageNodes.length) return null;
              const x = Math.min(...stageNodes.map((n) => n.x)) + PAD_X;
              return (
                <div key={key} style={{
                  position: 'absolute', left: x - 14, top: 8,
                  width: NODE_W + 28, height: height - 24,
                  background: i % 2 ? 'rgba(255,255,255,0.012)' : 'transparent',
                  borderRadius: 10, pointerEvents: 'none',
                }}>
                  <div style={{
                    padding: '8px 12px', fontSize: 12, fontWeight: 600,
                    color: 'var(--dim)', letterSpacing: 0.4,
                  }}>
                    {meta.title}
                    <div style={{ fontWeight: 400, fontSize: 11, marginTop: 2 }}>
                      {meta.plain}
                    </div>
                  </div>
                </div>
              );
            })}

            <svg width={width} height={height}
                 style={{ position: 'absolute', inset: 0, pointerEvents: 'none' }}>
              <defs>
                <marker id="arrow" markerWidth="9" markerHeight="9"
                        refX="8" refY="3" orient="auto">
                  <path d="M0,0 L0,6 L8,3 z" fill="#3d444d" />
                </marker>
                <marker id="arrow-live" markerWidth="9" markerHeight="9"
                        refX="8" refY="3" orient="auto">
                  <path d="M0,0 L0,6 L8,3 z" fill="#58a6ff" />
                </marker>
              </defs>
              {shape.edges.map((e: any, i: number) => {
                const from = byId.get(e.source); const to = byId.get(e.target);
                if (!from || !to) return null;
                const x1 = from.x + PAD_X + NODE_W;
                const y1 = from.y + PAD_Y + NODE_H / 2;
                const x2 = to.x + PAD_X;
                const y2 = to.y + PAD_Y + NODE_H / 2;
                const sameCol = from.x === to.x;
                const live = statusOf(e.source) === 'done' && statusOf(e.target) !== 'idle';
                const d = sameCol
                  ? `M ${from.x + PAD_X + NODE_W / 2} ${from.y + PAD_Y + NODE_H}
                     L ${to.x + PAD_X + NODE_W / 2} ${to.y + PAD_Y}`
                  : `M ${x1} ${y1} C ${x1 + 46} ${y1}, ${x2 - 46} ${y2}, ${x2} ${y2}`;
                return (
                  <path key={i} d={d} fill="none"
                        stroke={live ? '#58a6ff' : '#3d444d'}
                        strokeWidth={live ? 2 : 1.4}
                        markerEnd={live ? 'url(#arrow-live)' : 'url(#arrow)'} />
                );
              })}
            </svg>

            {shape.nodes.map((n) => {
              const status = statusOf(n.id);
              const state = states[n.id] || {};
              const border =
                status === 'running' ? '#58a6ff'
                : status === 'done' ? '#238636'
                : 'var(--border)';
              return (
                <div key={n.id}
                  onClick={() => openNode(n.id)}
                  title={n.plain}
                  style={{
                    position: 'absolute', left: n.x + PAD_X, top: n.y + PAD_Y,
                    width: NODE_W, minHeight: NODE_H,
                    background: status === 'running' ? '#12283f' : 'var(--panel)',
                    border: `1.5px solid ${border}`,
                    borderLeft: `4px solid ${KIND_COLOR[n.kind]}`,
                    borderRadius: 8, padding: '9px 11px', cursor: 'pointer',
                    boxShadow: status === 'running'
                      ? '0 0 0 3px rgba(88,166,255,0.16)' : 'none',
                    outline: selected === n.id ? '2px solid var(--accent)' : 'none',
                  }}>
                  <div className="row" style={{ gap: 6, marginBottom: 3 }}>
                    <strong style={{ fontSize: 13 }}>{n.label}</strong>
                    <span className="spacer" />
                    {status === 'done' && <span style={{ color: 'var(--ok)' }}>✓</span>}
                    {status === 'running' && (
                      <span style={{ color: 'var(--accent)', fontSize: 11 }}>running</span>
                    )}
                  </div>
                  <div className="small muted" style={{
                    fontSize: 10.5, textTransform: 'uppercase', letterSpacing: 0.4,
                  }}>
                    {KIND_LABEL[n.kind]}
                  </div>
                  <div className="small" style={{
                    marginTop: 5, fontSize: 11.5,
                    color: state.result ? 'var(--text)' : 'var(--dim)',
                  }}>
                    {state.result ?? n.produces}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </div>

      {selected && (
        <NodeInspector
          incidentId={incidentId}
          nodeId={selected}
          detail={detail}
          onClose={() => { setSelected(null); setDetail(null); }}
        />
      )}
    </div>
  );
}

function NodeInspector({
  incidentId, nodeId, detail, onClose,
}: {
  incidentId: string | null;
  nodeId: string;
  detail: any;
  onClose: () => void;
}) {
  const node = detail?.node;
  const state = detail?.state ?? {};
  const logs = detail?.logs ?? [];

  return (
    <div className="card" style={{ borderColor: 'var(--accent)' }}>
      <div className="row">
        <h3 style={{ margin: 0 }}>{node?.label ?? nodeId}</h3>
        {node && (
          <span className="badge medium">{KIND_LABEL[node.kind]}</span>
        )}
        {state.status === 'done' && <span className="badge ok">finished</span>}
        <span className="spacer" />
        {incidentId && (
          <button onClick={() => downloadFile(
            `/api/incidents/${incidentId}/nodes/${nodeId}/report`,
            `${incidentId}-${nodeId}.md`,
          )}>
            Download this agent&rsquo;s report
          </button>
        )}
        <button onClick={onClose}>Close</button>
      </div>

      {!detail && <div className="muted small" style={{ marginTop: 10 }}>Loading…</div>}

      {node && (
        <>
          <div className="grid two" style={{ marginTop: 12 }}>
            <div>
              <h3>What this agent does</h3>
              <div className="small">{node.plain}</div>
              <div className="small muted" style={{ marginTop: 8 }}>
                Hands downstream: {node.produces}
              </div>
            </div>
            <div>
              <h3>What it produced on this run</h3>
              <div className="small" style={{ fontWeight: 600 }}>
                {state.result ?? 'Has not run yet.'}
              </div>
              {state.detail && Object.keys(state.detail).length > 0 && (
                <div style={{ marginTop: 8 }}>
                  {Object.entries(state.detail).map(([k, v]) => (
                    <div className="kv small" key={k}>
                      <span>{k.replace(/_/g, ' ')}</span>
                      <span>{typeof v === 'object' ? JSON.stringify(v) : String(v)}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          <h3 style={{ marginTop: 14 }}>Its record ({logs.length})</h3>
          {logs.length === 0 && (
            <div className="muted small">
              Nothing recorded yet — this agent has not run on this incident.
            </div>
          )}
          {logs.length > 0 && (
            <div className="feed" style={{ height: 260 }}>
              {logs.map((l: any) => (
                <div key={l.sequence}>
                  <span className="ts">{l.at.slice(11, 19)} </span>
                  <strong>#{l.sequence} {l.action}</strong> — {l.actor}
                  {'\n'}
                  {JSON.stringify(l.payload, null, 1).slice(0, 700)}
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
