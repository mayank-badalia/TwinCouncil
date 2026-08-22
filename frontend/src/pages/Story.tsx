/**
 * The Story screen — the whole incident in plain English.
 *
 * Every other screen shows one stage in detail, which is right for someone who
 * already knows the system. This one answers the question people actually open
 * the tool with: what went wrong, what was decided, and what happens next.
 *
 * Nothing here is generated prose. Each line is assembled by the API from the
 * stored record, so the narrative cannot drift from what actually happened.
 */

import { useCallback, useEffect, useState } from 'react';
import { api } from '../lib/api';

const inr = (n: number) =>
  new Intl.NumberFormat('en-IN', { maximumFractionDigits: 0 }).format(n);

export function Story({
  incidentId, onRefresh,
}: { incidentId: string | null; onRefresh: () => void }) {
  const [data, setData] = useState<any>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    if (!incidentId) { setData(null); return; }
    try {
      setData(await api.summary(incidentId));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'could not load summary');
    }
  }, [incidentId]);

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 3000);
    return () => window.clearInterval(timer);
  }, [load]);

  const runPipeline = async () => {
    if (!incidentId) return;
    setBusy(true);
    try { await api.runPipeline(incidentId); } catch { /* surfaced by polling */ }
    finally { setBusy(false); onRefresh(); }
  };

  if (!incidentId) {
    return (
      <div className="card">
        <h3>Nothing is wrong right now</h3>
        <p className="small">
          TwinCouncil watches purchase orders for delays that would actually stop
          production. Go to the Control Room and press <strong>Run Sentinel
          scan</strong> to check the current position.
        </p>
      </div>
    );
  }

  if (error && !data) return <div className="card"><div className="error">{error}</div></div>;
  if (!data) return <div className="card muted">Loading…</div>;

  return (
    <div className="grid">
      <div className="card">
        <div className="row">
          <h3 style={{ margin: 0 }}>{data.component}</h3>
          <span className={`badge ${data.severity}`}>{data.severity}</span>
          <span className="badge medium">{data.status_plain}</span>
          <span className="spacer" />
          {['detected', 'investigating'].includes(data.status) && (
            <button className="primary" onClick={runPipeline} disabled={busy}>
              {busy ? 'Starting…' : 'Solve this'}
            </button>
          )}
        </div>
        <div className="grid three" style={{ marginTop: 12 }}>
          <div>
            <div className="muted small">Time before production stops</div>
            <div style={{ fontSize: 26, fontWeight: 600 }}>
              {data.hours_left.toFixed(0)} hours
            </div>
          </div>
          <div>
            <div className="muted small">Value at stake</div>
            <div style={{ fontSize: 26, fontWeight: 600 }}>
              INR {inr(data.value_at_risk)}
            </div>
          </div>
          <div>
            <div className="muted small">Confidence in the evidence</div>
            <div style={{ fontSize: 26, fontWeight: 600 }}>
              {(data.confidence * 100).toFixed(0)}%
            </div>
          </div>
        </div>
      </div>

      {data.stages.map((stage: any) => (
        <div className="card" key={stage.step}>
          <div className="row" style={{ marginBottom: 6 }}>
            <span className="badge medium">{stage.step}</span>
            <h3 style={{ margin: 0 }}>{stage.title}</h3>
          </div>
          <div style={{ fontSize: 15, fontWeight: 600, marginBottom: 6 }}>
            {stage.headline}
          </div>
          <div className="small" style={{ marginBottom: 10 }}>{stage.detail}</div>

          {stage.facts?.filter(Boolean).length > 0 && (
            <div style={{
              background: 'var(--panel-2)', borderRadius: 6, padding: '8px 12px',
            }}>
              {stage.facts.filter(Boolean).map((f: string, i: number) => (
                <div key={i} className="small" style={{ padding: '2px 0' }}>· {f}</div>
              ))}
            </div>
          )}

          {stage.chosen && (
            <div style={{
              marginTop: 10, padding: 12, borderRadius: 6,
              background: '#12281a', border: '1px solid #238636',
            }}>
              <div className="muted small">RECOMMENDED</div>
              <div style={{ fontSize: 15, fontWeight: 600, margin: '4px 0' }}>
                {stage.chosen.planner} plan — INR {inr(stage.chosen.cost)}
              </div>
              <div className="small">{stage.chosen.strategy}</div>
              <div className="small muted" style={{ marginTop: 6 }}>
                Survived {(stage.chosen.survival * 100).toFixed(0)}% of the tested
                disasters. {stage.chosen.reason}
              </div>
            </div>
          )}
        </div>
      ))}

      {data.stages.length <= 2 && (
        <div className="card">
          <h3>Not solved yet</h3>
          <p className="small">
            The problem has been identified and verified. Press <strong>Solve
            this</strong> above to have the agents investigate the supplier, find
            alternatives, build competing rescue plans and stress-test them.
            It takes about 25 seconds and you can watch it happen in the feed
            below.
          </p>
        </div>
      )}
    </div>
  );
}
