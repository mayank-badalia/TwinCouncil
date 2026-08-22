/**
 * Audit Trail — every observation, decision, approval and action, hash-linked.
 *
 * The verification banner is the point: the chain is recomputed on every load,
 * so a modified or deleted entry shows up here rather than being taken on trust.
 */

import { useCallback, useEffect, useState } from 'react';
import { api, formatTimeMs } from '../lib/api';

export function AuditTrail({ incidentId }: { incidentId: string | null }) {
  const [data, setData] = useState<any>(null);
  const [expanded, setExpanded] = useState<number | null>(null);

  const load = useCallback(async () => {
    if (!incidentId) return;
    try { setData(await api.audit(incidentId)); } catch { /* retries */ }
  }, [incidentId]);

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 5000);
    return () => window.clearInterval(timer);
  }, [load]);

  if (!incidentId) return <div className="card muted">Select an incident first.</div>;
  if (!data) return <div className="card muted">Loading audit trail…</div>;

  const receipt = data.receipt ?? {};

  return (
    <div className="grid">
      <div className="card">
        <div className="row">
          <h3 style={{ margin: 0 }}>Decision ledger — {data.entries} entries</h3>
          <span className={`badge ${data.intact ? 'ok' : 'bad'}`}>
            {data.intact ? 'chain intact' : 'TAMPERED'}
          </span>
          <span className="spacer" />
          <span className="muted small">{data.verification}</span>
        </div>
        <div className="muted small" style={{ marginTop: 6 }}>
          Each entry stores the hash of the one before it. Altering or deleting
          any record invalidates every hash that follows, which is what makes
          the trail tamper-evident without needing a chain at all.
        </div>
      </div>

      <div className="card">
        <h3>Decision receipt</h3>
        <div className="kv"><span>Anchored audit head</span>
          <span className="mono small">{(receipt.anchored_audit_head ?? '—').slice(0, 22)}</span></div>
        <div className="kv"><span>Current audit head</span>
          <span className="mono small">{(receipt.current_audit_head ?? '—').slice(0, 22)}</span></div>
        <div className="kv"><span>On-chain transaction</span>
          <span className="mono small">
            {receipt.tx_hash ? `${receipt.tx_hash.slice(0, 24)}…` : 'not anchored'}
          </span></div>
        {(receipt.notes ?? []).map((n: string, i: number) => (
          <div key={i} className="small muted" style={{ marginTop: 6 }}>{n}</div>
        ))}
      </div>

      <div className="card">
        <h3>Trail</h3>
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th className="num">#</th><th>Actor</th><th>Action</th>
                <th>Category</th><th>Hash</th><th>At</th></tr>
            </thead>
            <tbody>
              {data.trail.map((e: any) => (
                <tr key={e.event_id}
                    onClick={() => setExpanded(expanded === e.sequence ? null : e.sequence)}
                    className={expanded === e.sequence ? 'selected' : ''}
                    style={{ cursor: 'pointer' }}>
                  <td className="num">{e.sequence}</td>
                  <td className="small">{e.actor}</td>
                  <td className="small"><strong>{e.action}</strong></td>
                  <td className="small muted">{e.category}</td>
                  <td className="mono small">{e.entry_hash.slice(0, 12)}</td>
                  <td className="small muted">{formatTimeMs(e.recorded_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {expanded !== null && (() => {
        const entry = data.trail.find((e: any) => e.sequence === expanded);
        if (!entry) return null;
        return (
          <div className="card">
            <h3>Entry {entry.sequence} — {entry.action}</h3>
            <div className="kv"><span>Previous hash</span>
              <span className="mono small">{entry.previous_hash.slice(0, 26)}</span></div>
            <div className="kv"><span>This hash</span>
              <span className="mono small">{entry.entry_hash.slice(0, 26)}</span></div>
            <div className="kv"><span>Incident version</span><span>{entry.incident_version}</span></div>
            <pre className="mono small" style={{
              background: '#010409', padding: 10, borderRadius: 6,
              overflowX: 'auto', marginTop: 10,
            }}>
              {JSON.stringify(entry.payload, null, 2)}
            </pre>
          </div>
        );
      })()}
    </div>
  );
}
