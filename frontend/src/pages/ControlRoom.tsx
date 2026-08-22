/**
 * Control Room — active disruptions, what is at risk, and the scan trigger.
 */

import { useState } from 'react';
import { api, type IncidentSummary } from '../lib/api';

const inr = (n: number) =>
  new Intl.NumberFormat('en-IN', { maximumFractionDigits: 0 }).format(n);

const fmt = (n: number | null | undefined) =>
  n == null ? '—' : new Intl.NumberFormat('en-IN').format(n);

const pct = (used: number | null | undefined, limit: number | null | undefined) =>
  used == null || !limit ? 0 : (used / limit) * 100;

export function ControlRoom({
  incidents, selected, onSelect, onRefresh, health,
}: {
  incidents: IncidentSummary[];
  selected: string | null;
  onSelect: (id: string) => void;
  onRefresh: () => void;
  health: any;
}) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  const reset = async () => {
    setBusy(true); setNote(null);
    try {
      const result = await api.reset();
      setNote(
        `Sandbox restored: ${result.seeded.suppliers} suppliers, ` +
        `${result.seeded.components} components, ${result.seeded.purchase_orders} ` +
        `purchase orders. All incidents, plans and ledgers cleared.`,
      );
      onRefresh();
    } catch (e) {
      setNote(e instanceof Error ? e.message : 'reset failed');
    } finally { setBusy(false); }
  };

  const scan = async () => {
    setBusy(true); setNote(null);
    try {
      const results = await api.scan();
      const raised = results.filter((r) => r.raised);
      setNote(
        raised.length
          ? `${raised.length} incident(s) opened or updated. ${
              results.length - raised.length
            } delay(s) correctly judged harmless.`
          : `Scanned ${results.length} delayed order(s); none warranted an incident.`,
      );
      onRefresh();
    } catch (e) {
      setNote(e instanceof Error ? e.message : 'scan failed');
    } finally { setBusy(false); }
  };

  const quota = health?.llm?.usage?.quota?.tokens_limit_day
    ? health.llm.usage.quota
    : null;

  const open = incidents.filter(
    (i) => !['resolved', 'failed'].includes(i.status),
  );
  const valueAtRisk = open.reduce((sum, i) => sum + i.value_at_risk, 0);
  // Zero hours with an open incident means the buffer is already gone: no plan
  // can succeed, which looks like broken agents until you know why.
  const exhausted = open.some((i) => i.hours_until_stockout <= 0);

  return (
    <div className="grid">
      <div className="grid three">
        <div className="card">
          <h3>Active disruptions</h3>
          <div style={{ fontSize: 30, fontWeight: 600 }}>{open.length}</div>
          <div className="muted small">{incidents.length} total recorded</div>
        </div>
        <div className="card">
          <h3>Production value at risk</h3>
          <div style={{ fontSize: 30, fontWeight: 600 }}>INR {inr(valueAtRisk)}</div>
          <div className="muted small">across all open incidents</div>
        </div>
        <div className="card">
          <h3>Soonest stockout</h3>
          <div style={{ fontSize: 30, fontWeight: 600 }}>
            {open.length
              ? `${Math.min(...open.map((i) => i.hours_until_stockout)).toFixed(0)}h`
              : '—'}
          </div>
          <div className="muted small">until a safety buffer is breached</div>
        </div>
      </div>

      <div className="card">
        <div className="row" style={{ marginBottom: 10 }}>
          <h3 style={{ margin: 0 }}>Incidents</h3>
          <span className="spacer" />
          <button className="primary" onClick={scan} disabled={busy}>
            {busy ? 'Working…' : 'Run Sentinel scan'}
          </button>
          <button onClick={onRefresh}>Refresh</button>
          <span className="spacer" />
          <button className="danger" onClick={reset} disabled={busy}
                  title="Restore the simulated supply chain to its starting state">
            Reset sandbox
          </button>
        </div>
        {note && <div className="small muted" style={{ marginBottom: 8 }}>{note}</div>}
        {exhausted && (
          <div className="small" style={{ color: 'var(--warn)', marginBottom: 8 }}>
            Stock is exhausted, so every plan will be correctly rejected — there is
            nothing left to plan with. This is accumulated demo state, not a fault.
            Press <strong>Reset sandbox</strong> to restore the starting position.
          </div>
        )}

        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Incident</th><th>Component</th><th>Severity</th><th>Status</th>
                <th className="num">Hours left</th><th className="num">At risk</th>
                <th className="num">Confidence</th><th className="num">Replans</th>
              </tr>
            </thead>
            <tbody>
              {incidents.map((i) => (
                <tr
                  key={i.incident_id}
                  onClick={() => onSelect(i.incident_id)}
                  className={selected === i.incident_id ? 'selected' : ''}
                  style={{ cursor: 'pointer' }}
                >
                  <td className="mono">{i.incident_id}</td>
                  <td>{i.component_id}</td>
                  <td><span className={`badge ${i.severity}`}>{i.severity}</span></td>
                  <td className="small">{i.status.replace(/_/g, ' ')}</td>
                  <td className="num">{i.hours_until_stockout.toFixed(0)}</td>
                  <td className="num">{inr(i.value_at_risk)}</td>
                  <td className="num">{(i.overall_confidence * 100).toFixed(0)}%</td>
                  <td className="num">{i.replan_count}</td>
                </tr>
              ))}
              {incidents.length === 0 && (
                <tr><td colSpan={8} className="muted">
                  No incidents yet. Run a Sentinel scan to assess the delayed orders.
                </td></tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {health && (
        <div className="card">
          <h3>System</h3>
          <div className="grid three">
            <div>
              <div className="kv"><span>PostgreSQL</span>
                <span className={`badge ${health.postgres?.ok ? 'ok' : 'bad'}`}>
                  {health.postgres?.ok ? 'up' : 'down'}</span></div>
              <div className="kv"><span>Neo4j</span>
                <span className={`badge ${health.neo4j?.ok ? 'ok' : 'bad'}`}>
                  {health.neo4j?.ok ? 'up' : 'down'}</span></div>
              <div className="kv"><span>Cerebras</span>
                <span className={`badge ${health.llm?.ok ? 'ok' : 'bad'}`}>
                  {health.llm?.ok ? 'up' : 'down'}</span></div>
            </div>
            <div>
              <div className="kv"><span>Models</span>
                <span className="small">{health.llm?.models}</span></div>
              <div className="kv"><span>LLM calls</span>
                <span>{health.llm?.usage?.calls ?? 0}</span></div>
              <div className="kv"><span>Tokens</span>
                <span>{(health.llm?.usage?.prompt_tokens ?? 0) +
                  (health.llm?.usage?.completion_tokens ?? 0)}</span></div>
            </div>
            <div>
              <div className="kv"><span>NLI model</span>
                <span className="small">{health.nli_model?.loaded ? 'loaded' : 'lazy'}</span></div>
              <div className="kv"><span>Reliability model</span>
                <span className="small">
                  {health.reliability_model?.trained ? 'in use' : 'weighted score'}
                </span></div>
              <div className="kv"><span>Feed clients</span>
                <span>{health.websocket_clients}</span></div>
            </div>
          </div>
          {health.reliability_model && !health.reliability_model.trained &&
            health.reliability_model.reason && (
            <div className="small muted" style={{ marginTop: 8 }}>
              Reliability: {health.reliability_model.reason}
            </div>
          )}

          {quota && (
            <div style={{ marginTop: 12, paddingTop: 12,
                          borderTop: '1px solid var(--border)' }}>
              <h3>Cerebras — this session vs available headroom</h3>
              <div className="grid two">
                <div>
                  <div className="kv"><span>Calls this session</span>
                    <span>{fmt(health.llm?.usage?.calls)}</span></div>
                  <div className="kv"><span>Tokens this session</span>
                    <span>{fmt((health.llm?.usage?.prompt_tokens ?? 0) +
                      (health.llm?.usage?.completion_tokens ?? 0))}</span></div>
                </div>
                <div>
                  <div className="kv"><span>Requests headroom</span>
                    <span>{fmt(quota.requests_remaining)} / {fmt(quota.requests_limit_day)}</span></div>
                  <div className="kv"><span>Tokens headroom</span>
                    <span>{fmt(quota.tokens_remaining)} / {fmt(quota.tokens_limit_day)}</span></div>
                  <div className="kv"><span>Tokens left this minute</span>
                    <span>{fmt(quota.tokens_remaining_minute)}</span></div>
                </div>
              </div>
              <div className="small muted" style={{ marginTop: 8 }}>
                The session figures are exact counts of real calls. The headroom
                figures come from Cerebras response headers and describe the
                current rolling window, which refills continuously — they are not
                a running daily total. With a {fmt(quota.tokens_limit_day)}-token
                allowance, a full pipeline run is far under a thousandth of one
                percent, which is why a provider dashboard still shows nothing.
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
