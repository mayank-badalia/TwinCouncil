/**
 * Incident Workspace — verified facts, contradictions, what is still unknown,
 * and the button that runs the whole recovery pipeline.
 */

import { useCallback, useEffect, useState } from 'react';
import { api } from '../lib/api';

const inr = (n: number) => new Intl.NumberFormat('en-IN', { maximumFractionDigits: 0 }).format(n);

export function IncidentWorkspace({
  incidentId, onRefresh,
}: { incidentId: string | null; onRefresh: () => void }) {
  const [data, setData] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!incidentId) return;
    try {
      setData(await api.incident(incidentId));
      setLoadError(null);
    } catch (e) {
      // Surfaced rather than swallowed: an incident that cannot be fetched
      // should say so, not leave the screen loading indefinitely.
      setLoadError(e instanceof Error ? e.message : 'could not load incident');
    }
  }, [incidentId]);

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 3000);
    return () => window.clearInterval(timer);
  }, [load]);

  if (!incidentId) return <div className="card muted">Pick an incident from the dropdown in the header.</div>;
  if (loadError && !data) return <div className="card">
    <div className="error">Could not load {incidentId}: {loadError}</div>
    <div className="muted small">It may have been removed. Pick another from the header dropdown.</div>
  </div>;
  if (!data) return <div className="card muted">Loading incident…</div>;

  const inc = data.incident;
  const impact = inc.impact;

  const run = async () => {
    setBusy(true); setError(null);
    try { await api.runPipeline(incidentId); }
    catch (e) { setError(e instanceof Error ? e.message : 'failed to start'); }
    finally { setBusy(false); onRefresh(); }
  };

  return (
    <div className="grid">
      <div className="card">
        <div className="row">
          <h3 style={{ margin: 0 }}>{inc.incident_id} — {inc.component_id}</h3>
          <span className={`badge ${inc.severity}`}>{inc.severity}</span>
          <span className="badge medium">{inc.status.replace(/_/g, ' ')}</span>
          <span className="muted small">v{inc.version}</span>
          <span className="spacer" />
          {data.running
            ? <span className="badge high">{data.running}…</span>
            : <button className="primary" onClick={run} disabled={busy}>
                Run recovery pipeline
              </button>}
        </div>
        {error && <div className="error">{error}</div>}
        <div className="muted small" style={{ marginTop: 6 }}>
          Investigate → convene the council → run the tournament → apply policy.
          Progress appears in the live feed below.
        </div>
      </div>

      <div className="grid two">
        <div className="card">
          <h3>Stockout clock</h3>
          <div className="kv"><span>Usable stock</span><span>{impact.usable_stock} units</span></div>
          {impact.erp_stock != null && (
            <div className="kv"><span>ERP believes</span>
              <span className="muted">{impact.erp_stock} units (stale)</span></div>
          )}
          <div className="kv"><span>Safety buffer</span><span>{impact.safety_stock}</span></div>
          <div className="kv"><span>Deployable now</span><span>{impact.safe_deployable_stock}</span></div>
          <div className="kv"><span>Consumption</span><span>{impact.daily_consumption.toFixed(0)}/day</span></div>
          <div className="kv"><span>Raw coverage</span><span>{impact.raw_coverage_days.toFixed(2)} days</span></div>
          <div className="kv"><span><strong>Safe coverage</strong></span>
            <span><strong>{impact.safe_coverage_days.toFixed(2)} days</strong></span></div>
          <div className="kv"><span>Buffer breached in</span>
            <span>{impact.hours_until_safety_breach.toFixed(1)}h</span></div>
          <div className="kv"><span>Must source</span><span>{impact.shortage_quantity} units</span></div>
          {impact.demand_anomaly_detected && (
            <div className="small" style={{ color: 'var(--warn)', marginTop: 6 }}>
              {impact.demand_anomaly_note}
            </div>
          )}
        </div>

        <div className="card">
          <h3>Production at risk</h3>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Order</th><th className="num">Pri</th>
                <th className="num">Units</th><th className="num">Value</th></tr></thead>
              <tbody>
                {impact.affected_orders.map((o: any) => (
                  <tr key={o.production_order_id}>
                    <td className="mono">{o.production_order_id}</td>
                    <td className="num">{o.priority}</td>
                    <td className="num">{o.required_quantity}</td>
                    <td className="num">{inr(o.value)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="kv" style={{ marginTop: 8 }}>
            <span>Total at risk</span><span>INR {inr(impact.value_at_risk)}</span></div>
          <div className="kv"><span>High-priority units</span>
            <span>{impact.high_priority_units_at_risk}</span></div>
        </div>
      </div>

      <div className="grid two">
        <div className="card">
          <h3>Verified facts ({inc.confirmed_facts.length})</h3>
          {inc.confirmed_facts.map((f: string, i: number) => (
            <div key={i} className="small" style={{ padding: '3px 0' }}>+ {f}</div>
          ))}
          {!inc.confirmed_facts.length && <div className="muted small">none yet</div>}

          <h3 style={{ marginTop: 14 }}>Contradictions ({inc.contradictions.length})</h3>
          {inc.contradictions.map((c: string, i: number) => (
            <div key={i} className="small" style={{ padding: '3px 0', color: 'var(--warn)' }}>
              ! {c}
            </div>
          ))}
          {!inc.contradictions.length && <div className="muted small">none detected</div>}
        </div>

        <div className="card">
          <h3>Still unknown ({inc.missing_information.length})</h3>
          {inc.missing_information.map((m: string, i: number) => (
            <div key={i} className="small" style={{ padding: '3px 0' }}>? {m}</div>
          ))}

          <h3 style={{ marginTop: 14 }}>Budget</h3>
          <div className="kv"><span>Available</span><span>INR {inr(inc.budget_remaining)}</span></div>
          <div className="kv"><span>Approval threshold</span>
            <span>INR {inr(inc.approval_threshold)}</span></div>
          <div className="kv"><span>Tool calls</span>
            <span>{inc.tool_calls_used} / {inc.tool_budget}</span></div>
          <div className="bar" style={{ marginTop: 4 }}>
            <div style={{ width: `${(inc.tool_calls_used / inc.tool_budget) * 100}%` }} />
          </div>
        </div>
      </div>

      {data.subgraph?.nodes?.length > 0 && (
        <div className="card">
          <h3>Dependency graph — what this disruption touches</h3>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Node</th><th>Type</th><th>Detail</th></tr></thead>
              <tbody>
                {data.subgraph.nodes.map((n: any) => (
                  <tr key={n.id}>
                    <td className="mono">{n.id}</td>
                    <td className="small">{n.type.replace(/_/g, ' ')}</td>
                    <td className="small muted">
                      {n.label}
                      {n.priority ? ` · priority ${n.priority}` : ''}
                      {n.on_time_rate != null ? ` · on-time ${(n.on_time_rate * 100).toFixed(0)}%` : ''}
                      {n.status ? ` · ${n.status}` : ''}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="muted small" style={{ marginTop: 6 }}>
            {data.subgraph.edges.length} relationships traversed in Neo4j
          </div>
        </div>
      )}
    </div>
  );
}
