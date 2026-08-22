/**
 * Council Chamber — the competing plans side by side.
 *
 * The signature screen. Four planners with deliberately different objectives
 * produce four different strategies; this shows what each chose, what it costs,
 * what it depends on, and why any rejected plan was rejected.
 */

import { useCallback, useEffect, useState } from 'react';
import { api, type PlanRow } from '../lib/api';

const inr = (n: number) => new Intl.NumberFormat('en-IN', { maximumFractionDigits: 0 }).format(n);

export function CouncilChamber({ incidentId }: { incidentId: string | null }) {
  const [plans, setPlans] = useState<PlanRow[]>([]);
  const [expanded, setExpanded] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!incidentId) return;
    try {
      const result = await api.council(incidentId);
      // Only the newest council run; a re-planned incident keeps older
      // versions in the database for the audit trail, not for comparison.
      const newest = result.plans.slice(0, 4);
      setPlans(newest);
    } catch { /* poll retries */ }
  }, [incidentId]);

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 4000);
    return () => window.clearInterval(timer);
  }, [load]);

  if (!incidentId) return <div className="card muted">Select an incident first.</div>;
  if (!plans.length) {
    return <div className="card muted">
      No plans yet. Run the recovery pipeline from the Incident Workspace.
    </div>;
  }

  return (
    <div className="grid">
      <div className="card">
        <h3>Competing recovery plans</h3>
        <div className="muted small" style={{ marginBottom: 10 }}>
          Four planners, one frozen snapshot, no sight of each other's work.
          Feasibility is proved by OR-Tools CP-SAT, not asserted by a model.
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Planner</th><th>Strategy</th><th className="num">Cost</th>
                <th className="num">Saves</th><th className="num">Concentration</th>
                <th>Approvals</th><th>Status</th>
              </tr>
            </thead>
            <tbody>
              {plans.map((p) => {
                const payload = p.payload ?? {};
                const concentration = payload.supplier_concentration ?? 0;
                return (
                  <tr key={p.plan_id}
                      onClick={() => setExpanded(expanded === p.plan_id ? null : p.plan_id)}
                      className={expanded === p.plan_id ? 'selected' : ''}
                      style={{ cursor: 'pointer' }}>
                    <td><strong>{p.planner.replace(/_/g, ' ')}</strong></td>
                    <td className="small">{(payload.strategy_summary ?? '').slice(0, 60)}</td>
                    <td className="num">INR {inr(p.estimated_cost)}</td>
                    <td className="num">{(p.expected_production_saved * 100).toFixed(0)}%</td>
                    <td className="num">{(concentration * 100).toFixed(0)}%</td>
                    <td className="small">
                      {(payload.required_approvals ?? []).length
                        ? (payload.required_approvals ?? []).join(', ')
                        : <span className="muted">autonomous</span>}
                    </td>
                    <td>
                      <span className={`badge ${p.feasible ? 'ok' : 'bad'}`}>
                        {p.feasible ? 'certified' : 'rejected'}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {expanded && (() => {
        const plan = plans.find((p) => p.plan_id === expanded);
        if (!plan) return null;
        const payload = plan.payload ?? {};
        return (
          <div className="grid two">
            <div className="card">
              <h3>{plan.planner.replace(/_/g, ' ')} — actions</h3>
              <div className="small" style={{ marginBottom: 8 }}>
                {payload.reasoning}
              </div>
              <div className="table-wrap">
                <table>
                  <thead><tr><th className="num">#</th><th>Action</th><th>Tool</th></tr></thead>
                  <tbody>
                    {(payload.actions ?? []).map((a: any) => (
                      <tr key={a.action_id}>
                        <td className="num">{a.sequence}</td>
                        <td className="small">{a.description}</td>
                        <td className="mono small">{a.tool_name}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="card">
              <h3>Dependencies and assumptions</h3>
              <div className="kv"><span>Recovery time</span>
                <span>{(payload.estimated_recovery_hours ?? 0).toFixed(0)}h</span></div>
              <div className="kv"><span>Plan hash</span>
                <span className="mono small">{plan.plan_hash.slice(0, 18)}</span></div>

              <h3 style={{ marginTop: 12 }}>Hard dependencies</h3>
              {(payload.hard_dependencies ?? []).map((d: string, i: number) => (
                <div key={i} className="small" style={{ padding: '2px 0' }}>· {d}</div>
              ))}

              <h3 style={{ marginTop: 12 }}>Watched assumptions</h3>
              {(payload.watched_assumptions ?? []).map((a: any, i: number) => (
                <div key={i} className="small" style={{ padding: '2px 0' }}>
                  · {a.claim} <span className="muted">({a.criticality})</span>
                </div>
              ))}

              {payload.feasibility && (
                <>
                  <h3 style={{ marginTop: 12 }}>
                    Feasibility — solver said {payload.feasibility.solver_status}
                  </h3>
                  {(payload.feasibility.checks_passed ?? []).map((c: string, i: number) => (
                    <div key={i} className="small" style={{ color: 'var(--ok)' }}>+ {c}</div>
                  ))}
                  {(payload.feasibility.violations ?? []).map((v: string, i: number) => (
                    <div key={i} className="small" style={{ color: 'var(--bad)' }}>! {v}</div>
                  ))}
                </>
              )}
            </div>
          </div>
        );
      })()}
    </div>
  );
}
