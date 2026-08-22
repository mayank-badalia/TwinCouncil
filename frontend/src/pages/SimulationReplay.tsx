/**
 * Simulation Replay — the tournament result, and the controls that let a judge
 * inject a disruption and watch the system replan.
 */

import { useCallback, useEffect, useState } from 'react';
import { api } from '../lib/api';

const inr = (n: number) => new Intl.NumberFormat('en-IN', { maximumFractionDigits: 0 }).format(n);

const DISRUPTIONS = [
  ['inventory_correction', 'Inventory corrected downward'],
  ['supplier_withdraws', 'Supplier withdraws'],
  ['demand_spike', 'Demand spike'],
  ['tracking_contradiction', 'Tracking contradiction'],
  ['quality_failure', 'Quality hold'],
];

export function SimulationReplay({
  incidentId, onRefresh,
}: { incidentId: string | null; onRefresh: () => void }) {
  const [data, setData] = useState<any>(null);
  const [selectedRun, setSelectedRun] = useState<any>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    if (!incidentId) return;
    try { setData(await api.tournament(incidentId)); } catch { /* retries */ }
  }, [incidentId]);

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 4000);
    return () => window.clearInterval(timer);
  }, [load]);

  const inject = async (kind: string) => {
    setBusy(true); setNote(null);
    try {
      const result = await api.inject(kind, 0.3);
      setNote(`Injected ${kind}: ${JSON.stringify(result)}`);
      onRefresh();
    } catch (e) { setNote(e instanceof Error ? e.message : 'injection failed'); }
    finally { setBusy(false); }
  };

  const sweep = async () => {
    setBusy(true);
    try {
      const result = await api.sweep();
      setNote(
        `Watchdog: ${result.checked} assumption(s) checked, ${result.breaches} breached, ` +
        `${result.replans.length} replan(s) triggered.`,
      );
      onRefresh();
    } catch (e) { setNote(e instanceof Error ? e.message : 'sweep failed'); }
    finally { setBusy(false); }
  };

  const tournament = data?.tournament;

  return (
    <div className="grid">
      <div className="card">
        <h3>Inject a disruption — then watch it replan</h3>
        <div className="muted small" style={{ marginBottom: 10 }}>
          These write to the real sandbox tables, so the change is picked up by
          the same tools every agent uses. Nothing is special-cased.
        </div>
        <div className="row">
          {DISRUPTIONS.map(([kind, label]) => (
            <button key={kind} onClick={() => inject(kind)} disabled={busy}>{label}</button>
          ))}
          <span className="spacer" />
          <button className="primary" onClick={sweep} disabled={busy}>
            Run watchdog sweep
          </button>
        </div>
        {note && <div className="small" style={{ marginTop: 10 }}>{note}</div>}
      </div>

      {!tournament && (
        <div className="card muted">
          No tournament yet. Run the recovery pipeline from the Incident Workspace.
        </div>
      )}

      {tournament && (
        <>
          <div className="card">
            <h3>Plan tournament — {tournament.total_runs} simulation runs</h3>
            <div className="muted small" style={{ marginBottom: 10 }}>
              Every plan faced the same frozen scenario set. Score =
              0.35P + 0.20C + 0.15S + 0.10T + 0.10R + 0.10A, less a fragility
              penalty of 0.30 x (1 − survival rate).
            </div>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Plan</th><th className="num">Base</th><th className="num">Survival</th>
                    <th className="num">Fragility</th><th className="num">Final</th>
                    <th className="num">Cost</th><th className="num">Shortfall</th><th>Approval</th>
                  </tr>
                </thead>
                <tbody>
                  {[...tournament.scores]
                    .sort((a: any, b: any) => b.final_score - a.final_score)
                    .map((s: any) => (
                    <tr key={s.plan_id}
                        className={s.plan_id === tournament.selected_plan_id ? 'selected' : ''}>
                      <td className="mono small">
                        {s.plan_id}
                        {s.plan_id === tournament.selected_plan_id && (
                          <span className="badge ok" style={{ marginLeft: 6 }}>selected</span>
                        )}
                      </td>
                      <td className="num">{s.base_score.toFixed(1)}</td>
                      <td className="num">{(s.scenario_survival_rate * 100).toFixed(0)}%</td>
                      <td className="num" style={{ color: 'var(--bad)' }}>
                        −{s.fragility_penalty.toFixed(1)}</td>
                      <td className="num"><strong>{s.final_score.toFixed(1)}</strong></td>
                      <td className="num">INR {inr(s.mean_additional_cost)}</td>
                      <td className="num">{s.expected_production_loss.toFixed(0)}u</td>
                      <td className="small">{s.requires_approval ? 'required' : 'autonomous'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="small" style={{ marginTop: 10 }}>
              <strong>Judge:</strong> {tournament.selection_reason}
            </div>
          </div>

          {tournament.explanation && (
            <div className="card">
              <h3>Explanation</h3>
              <div className="small" style={{ whiteSpace: 'pre-wrap' }}>
                {tournament.explanation}
              </div>
            </div>
          )}

          <div className="grid two">
            <div className="card">
              <h3>Simulation runs ({data.runs.length} stored)</h3>
              <div className="table-wrap" style={{ maxHeight: 300, overflowY: 'auto' }}>
                <table>
                  <thead><tr><th>Plan</th><th>Scenario</th><th>Result</th></tr></thead>
                  <tbody>
                    {data.runs.map((r: any) => (
                      <tr key={r.run_id} onClick={() => setSelectedRun(r)}
                          style={{ cursor: 'pointer' }}
                          className={selectedRun?.run_id === r.run_id ? 'selected' : ''}>
                        <td className="mono small">{r.plan_id.slice(-6)}</td>
                        <td className="mono small">{r.scenario_id}</td>
                        <td>
                          <span className={`badge ${r.survived ? 'ok' : 'bad'}`}>
                            {r.survived ? 'survived' : 'failed'}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="card">
              <h3>Twin event log</h3>
              {selectedRun ? (
                <>
                  <div className="small muted" style={{ marginBottom: 8 }}>
                    {selectedRun.failure_reason ?? 'production protected'}
                  </div>
                  <div className="feed" style={{ height: 260 }}>
                    {(selectedRun.event_log ?? []).map((line: string, i: number) => (
                      <div key={i}>{line}</div>
                    ))}
                  </div>
                </>
              ) : (
                <div className="muted small">Select a run to replay its events.</div>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
