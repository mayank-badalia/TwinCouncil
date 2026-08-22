/**
 * The right-hand panel: everything one agent did.
 *
 * Split into tabs because the three questions people ask about an agent are
 * different questions. "What is this for?" is answered once and never changes;
 * "what did it produce?" is the result; "what did it actually do?" is the log.
 * Stacking all three in one column buried the result under the log.
 *
 * Nothing here is generated prose — every line is a stored value from the
 * ledger, so the panel cannot describe a run that did not happen.
 */

import { useCallback, useEffect, useState } from 'react';
import { api, downloadFile, formatTime } from '../lib/api';
import {
  KIND_LABEL, STAGE_COLOUR, STAGE_SHORT, StatusPill,
  type LaidOutNode, type NodeState, type NodeStatus,
} from '../pages/Workflow';

type Tab = 'overview' | 'outputs' | 'activity';

const inr = (n: number) => new Intl.NumberFormat('en-IN', {
  maximumFractionDigits: 0,
}).format(n);

/** Turn a stored detail key into something readable without a lookup table
 *  per node — the keys are already descriptive, they are just snake_case. */
function humanise(key: string): string {
  const s = key.replace(/_/g, ' ');
  return s.charAt(0).toUpperCase() + s.slice(1);
}

function formatValue(key: string, value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (Array.isArray(value)) return value.length ? value.join(', ') : 'none';
  if (typeof value === 'number') {
    if (/cost|value|price|budget|spend/.test(key)) return `INR ${inr(value)}`;
    if (/hours/.test(key)) return `${value.toFixed(1)} h`;
    if (/rate|survival|confidence|score/.test(key) && value <= 1) {
      return `${(value * 100).toFixed(0)}%`;
    }
    return Number.isInteger(value) ? String(value) : value.toFixed(2);
  }
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

export function NodeInspector({
  incidentId, node, state, status, upstream, downstream, statusOf, onClose, onOpenApprovals,
}: {
  incidentId: string | null;
  node: LaidOutNode;
  state: NodeState | undefined;
  status: NodeStatus;
  upstream: LaidOutNode[];
  downstream: LaidOutNode[];
  statusOf: (id: string) => NodeStatus;
  onClose: () => void;
  onOpenApprovals: () => void;
}) {
  const [tab, setTab] = useState<Tab>('overview');
  const [logs, setLogs] = useState<any[]>([]);
  const [loading, setLoading] = useState(false);

  const loadLogs = useCallback(async () => {
    if (!incidentId) { setLogs([]); return; }
    setLoading(true);
    try {
      const r = await api.nodeLogs(incidentId, node.id);
      setLogs(r.logs ?? []);
    } catch {
      setLogs([]);
    } finally {
      setLoading(false);
    }
  }, [incidentId, node.id]);

  // Reset to the summary whenever a different node is opened, otherwise the
  // panel silently keeps showing the previous agent's chosen tab.
  useEffect(() => { setTab('overview'); }, [node.id]);

  useEffect(() => {
    loadLogs();
    const t = window.setInterval(loadLogs, 4000);
    return () => window.clearInterval(t);
  }, [loadLogs]);

  const detail = state?.detail ?? {};
  const entries = Object.entries(detail).filter(([, v]) =>
    v !== null && v !== undefined && !(Array.isArray(v) && v.length === 0));

  const report = () => {
    if (!incidentId) return;
    downloadFile(
      `/api/incidents/${incidentId}/nodes/${node.id}/report`,
      `${incidentId}-${node.id}.md`,
    ).catch(() => { /* surfaced by the browser's own download UI */ });
  };

  return (
    <aside className="inspector">
      <div className="insp-head">
        <div className="row" style={{ flexWrap: 'nowrap' }}>
          <span className="wf-icon" style={{ ['--nc' as any]: STAGE_COLOUR[node.stage] }}>
            {node.number}
          </span>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontWeight: 640, fontSize: 14 }}>{node.label}</div>
            <div className="small muted">{KIND_LABEL[node.kind] ?? node.kind}</div>
          </div>
          <button className="ghost tiny" onClick={onClose} title="Close">✕</button>
        </div>
        <div className="row" style={{ marginTop: 9 }}>
          <span className="badge medium">{STAGE_SHORT[node.stage]}</span>
          <StatusPill status={status} />
        </div>
        <div className="tabs2">
          {(['overview', 'outputs', 'activity'] as Tab[]).map((t) => (
            <button key={t} className={tab === t ? 'active' : ''} onClick={() => setTab(t)}>
              {t === 'overview' ? 'Overview' : t === 'outputs' ? 'Outputs' : 'Activity'}
              {t === 'activity' && logs.length > 0 ? ` (${logs.length})` : ''}
            </button>
          ))}
        </div>
      </div>

      <div className="insp-body">
        {tab === 'overview' && (
          <>
            <div className="insp-label">Why this node exists</div>
            <p style={{ margin: 0, fontSize: 13, color: 'var(--text-2)' }}>{node.plain}</p>

            <div className="insp-label">What it hands downstream</div>
            <div className="statrow">
              <span className="ico">→</span>
              <div style={{ minWidth: 0 }}>
                <div className="v" style={{ fontSize: 13 }}>{node.produces}</div>
                <div className="l">
                  {status === 'done' ? 'Delivered' : 'Not produced yet'}
                </div>
              </div>
            </div>

            {upstream.length > 0 && (
              <>
                <div className="insp-label">Upstream — what it waits for</div>
                {upstream.map((u) => (
                  <div className="kv" key={u.id}>
                    <span>{u.number} · {u.label}</span>
                    <span style={{
                      color: statusOf(u.id) === 'done' ? 'var(--ok)' : 'var(--dim)',
                    }}>
                      {statusOf(u.id) === 'done' ? 'ready' : 'waiting'}
                    </span>
                  </div>
                ))}
              </>
            )}

            {downstream.length > 0 && (
              <>
                <div className="insp-label">Downstream — what it unblocks</div>
                {downstream.map((d) => (
                  <div className="kv" key={d.id}>
                    <span>{d.number} · {d.label}</span>
                    <span style={{
                      color: statusOf(d.id) === 'done' ? 'var(--ok)' : 'var(--dim)',
                    }}>
                      {statusOf(d.id)}
                    </span>
                  </div>
                ))}
              </>
            )}
          </>
        )}

        {tab === 'outputs' && (
          <>
            <div className="insp-label">Result</div>
            {state?.result ? (
              <div className="statrow">
                <span className="ico" style={{
                  background: 'var(--ok-soft)', color: 'var(--ok)',
                }}>✓</span>
                <div className="v" style={{ fontSize: 13, fontWeight: 550 }}>
                  {state.result}
                </div>
              </div>
            ) : (
              <p className="small muted" style={{ margin: 0 }}>
                This agent has not produced a result yet. Press <strong>Run all
                agents</strong> in the header to start the pipeline.
              </p>
            )}

            {entries.length > 0 && (
              <>
                <div className="insp-label">Key figures</div>
                {entries.map(([k, v]) => (
                  <div className="kv" key={k}>
                    <span>{humanise(k)}</span>
                    <span>{formatValue(k, v)}</span>
                  </div>
                ))}
              </>
            )}

            {node.id === 'approval' && status === 'done' && (
              <>
                <div className="insp-label">Human decision</div>
                <button className="primary" style={{ width: '100%' }}
                        onClick={onOpenApprovals}>
                  Open the approval console
                </button>
                <p className="small muted" style={{ marginTop: 8 }}>
                  Approving buys real stock in the sandbox ERP, so the decision
                  is made on its own screen rather than from a side panel.
                </p>
              </>
            )}

            <div className="insp-label">Report</div>
            <button onClick={report} disabled={!incidentId} style={{ width: '100%' }}>
              ⤓ Download this agent's report (.md)
            </button>
          </>
        )}

        {tab === 'activity' && (
          <>
            {loading && logs.length === 0 && (
              <p className="small muted" style={{ margin: 0 }}>Loading…</p>
            )}
            {!loading && logs.length === 0 && (
              <p className="small muted" style={{ margin: 0 }}>
                Nothing recorded for this agent yet. Every entry here is a sealed
                ledger record, so it only appears once the agent has actually run.
              </p>
            )}
            {logs.map((l) => (
              <div key={l.sequence} style={{
                borderBottom: '1px solid var(--border)', padding: '8px 0',
              }}>
                <div className="row" style={{ gap: 7 }}>
                  <span className="badge low">#{l.sequence}</span>
                  <strong style={{ fontSize: 12.5 }}>{l.action}</strong>
                  <span style={{ flex: 1 }} />
                  <span className="small muted">{formatTime(l.at)}</span>
                </div>
                <div className="small muted" style={{ marginTop: 2 }}>{l.actor}</div>
                {l.payload && Object.keys(l.payload).length > 0 && (
                  <pre style={{
                    margin: '6px 0 0', fontSize: 11, lineHeight: 1.45,
                    background: 'var(--surface-2)', border: '1px solid var(--border)',
                    borderRadius: 7, padding: 8, overflowX: 'auto',
                    whiteSpace: 'pre-wrap', wordBreak: 'break-word',
                  }}>
                    {JSON.stringify(l.payload, null, 2)}
                  </pre>
                )}
              </div>
            ))}
          </>
        )}
      </div>
    </aside>
  );
}
