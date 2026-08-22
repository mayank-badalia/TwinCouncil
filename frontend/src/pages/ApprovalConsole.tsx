/**
 * Approval Console — the decision brief, and the four answers a manager can give.
 *
 * "Request a cheaper plan" and "request a safer plan" reopen the council with
 * an added constraint rather than abandoning the recovery, which is the point
 * the specification makes about giving a manager options short of rejection.
 */

import { useCallback, useEffect, useState } from 'react';
import { api, type ApprovalRow } from '../lib/api';

const inr = (n: number) => new Intl.NumberFormat('en-IN', { maximumFractionDigits: 0 }).format(n);

export function ApprovalConsole({
  role, onDecided,
}: { role: string; onDecided: () => void }) {
  const [rows, setRows] = useState<ApprovalRow[]>([]);
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState<string | null>(null);
  const [result, setResult] = useState<string | null>(null);

  const load = useCallback(async () => {
    try { setRows(await api.approvals(true)); } catch { /* retries */ }
  }, []);

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 4000);
    return () => window.clearInterval(timer);
  }, [load]);

  const decide = async (briefId: string, decision: string) => {
    setBusy(briefId); setResult(null);
    try {
      const response = await api.decide(briefId, decision, note || undefined);
      const governance = response.governance;
      setResult(
        governance
          ? `Decision recorded. ${governance.executed ?? 0} action(s) executed, ` +
            `${governance.watches ?? 0} assumption(s) now monitored.` +
            (governance.receipt_tx ? ` Receipt anchored: ${governance.receipt_tx.slice(0, 18)}…` : '')
          : response.note ?? 'Decision recorded.',
      );
      setNote('');
      load(); onDecided();
    } catch (e) {
      setResult(e instanceof Error ? e.message : 'decision failed');
    } finally { setBusy(null); }
  };

  if (!rows.length) {
    return <div className="card muted">
      No approvals pending. A brief appears here when the policy gate requires
      a human decision.
    </div>;
  }

  return (
    <div className="grid">
      {rows.map((row) => {
        const b = row.brief;
        return (
          <div className="card" key={row.brief_id}>
            <div className="row">
              <h3 style={{ margin: 0 }}>Decision required — {row.incident_id}</h3>
              <span className="badge high">
                {(b.required_roles ?? []).join(' or ')}
              </span>
              <span className="spacer" />
              <span className="muted small">
                deadline {new Date(b.approval_deadline).toLocaleTimeString()}
              </span>
            </div>

            <div className="grid two" style={{ marginTop: 12 }}>
              <div>
                <h3>What happened</h3>
                <div className="small">{b.what_happened}</div>

                <h3 style={{ marginTop: 12 }}>Recommendation</h3>
                <div className="small">{b.recommended_action}</div>

                <h3 style={{ marginTop: 12 }}>If nothing is done</h3>
                <div className="small">{b.consequence_of_no_action}</div>
              </div>

              <div>
                <div className="kv"><span>Additional cost</span>
                  <span><strong>INR {inr(b.additional_cost)}</strong></span></div>
                <div className="kv"><span>Production at risk</span>
                  <span>{b.production_at_risk}</span></div>
                <div className="kv"><span>Value at risk</span>
                  <span>INR {inr(b.value_at_risk)}</span></div>
                <div className="kv"><span>Hours to stockout</span>
                  <span>{b.hours_until_stockout.toFixed(0)}h</span></div>

                <h3 style={{ marginTop: 12 }}>Alternatives rejected</h3>
                {(b.why_alternatives_rejected ?? []).map((r: string, i: number) => (
                  <div key={i} className="small" style={{ padding: '2px 0' }}>· {r}</div>
                ))}

                <h3 style={{ marginTop: 12 }}>Remaining risks</h3>
                {(b.remaining_risks ?? []).map((r: string, i: number) => (
                  <div key={i} className="small" style={{ padding: '2px 0' }}>· {r}</div>
                ))}
              </div>
            </div>

            <div className="card" style={{ marginTop: 12, background: 'var(--panel-2)' }}>
              <h3>This approval authorises</h3>
              <div className="small">{b.approval_scope}</div>
            </div>

            <label className="small muted" style={{ display: 'block', margin: '12px 0 4px' }}>
              Note (recorded in the audit trail)
            </label>
            <input value={note} onChange={(e) => setNote(e.target.value)}
                   placeholder="Optional reason for your decision" />

            {!row.can_decide && (
              <div className="small" style={{ color: 'var(--warn)', marginTop: 8 }}>
                Your role ({role}) cannot authorise this. It requires{' '}
                {(b.required_roles ?? []).join(' or ')}.
              </div>
            )}

            <div className="row" style={{ marginTop: 12 }}>
              <button className="ok" disabled={!row.can_decide || busy === row.brief_id}
                      onClick={() => decide(row.brief_id, 'approved')}>Approve</button>
              <button className="danger" disabled={!row.can_decide || busy === row.brief_id}
                      onClick={() => decide(row.brief_id, 'rejected')}>Reject</button>
              <button disabled={!row.can_decide || busy === row.brief_id}
                      onClick={() => decide(row.brief_id, 'request_cheaper')}>
                Request a cheaper plan</button>
              <button disabled={!row.can_decide || busy === row.brief_id}
                      onClick={() => decide(row.brief_id, 'request_safer')}>
                Request a safer plan</button>
            </div>

            {result && <div className="small" style={{ marginTop: 10 }}>{result}</div>}
          </div>
        );
      })}
    </div>
  );
}
