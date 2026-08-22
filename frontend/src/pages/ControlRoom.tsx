/**
 * Control Room — active disruptions, what is at risk, and the scan trigger.
 */

import { useState } from 'react';
import { api, type IncidentSummary } from '../lib/api';

const inr = (n: number) =>
  new Intl.NumberFormat('en-IN', { maximumFractionDigits: 0 }).format(n);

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

  const open = incidents.filter(
    (i) => !['resolved', 'failed'].includes(i.status),
  );
  const valueAtRisk = open.reduce((sum, i) => sum + i.value_at_risk, 0);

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
            {busy ? 'Scanning…' : 'Run Sentinel scan'}
          </button>
          <button onClick={onRefresh}>Refresh</button>
        </div>
        {note && <div className="small muted" style={{ marginBottom: 8 }}>{note}</div>}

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
        </div>
      )}
    </div>
  );
}
