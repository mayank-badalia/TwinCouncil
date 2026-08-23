/**
 * The workflow canvas — the pipeline as a graph of connected agents.
 *
 * The shape of the graph comes from the backend (`/api/pipeline`), never from
 * a list hardcoded here. Twenty-four agent names duplicated in the frontend
 * would drift the first time one was renamed, and the wiring would then be
 * described in two places that disagree.
 *
 * Node status is derived from two sources that answer different questions: the
 * API's stored state says what has *finished* (it survives a reload), and the
 * live event stream says what is *happening right now* (it does not). Neither
 * alone produces a canvas that is both correct and live.
 */

import {
  useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState,
} from 'react';
import { api, type LiveEvent } from '../lib/api';

export const COL_W = 336;
export const ROW_H = 152;
export const NODE_W = 252;
export const NODE_H = 112;

/** Left-to-right order of the pipeline's phases. */
export const STAGE_ORDER = [
  'radar', 'investigation', 'council', 'tournament', 'governance',
] as const;
export type Stage = (typeof STAGE_ORDER)[number];

/** Short names for the filter chips; the API's own titles are numbered prose. */
export const STAGE_SHORT: Record<string, string> = {
  radar: 'Truth & Impact',
  investigation: 'Investigation',
  council: 'Recovery Council',
  tournament: 'Plan Tournament',
  governance: 'Execution',
};

export const STAGE_COLOUR: Record<string, string> = {
  radar: 'var(--s-radar)',
  investigation: 'var(--s-investigation)',
  council: 'var(--s-council)',
  tournament: 'var(--s-tournament)',
  governance: 'var(--s-governance)',
};

/** What a node *is*, in plain language rather than our internal vocabulary. */
export const KIND_LABEL: Record<string, string> = {
  llm: 'AI Agent',
  deterministic: 'Calculation Agent',
  model: 'ML Model Agent',
  tool: 'System Lookup',
  human: 'Human gate',
};

export type NodeStatus = 'done' | 'running' | 'queued' | 'idle';

export interface RawNode {
  id: string; label: string; stage: Stage; kind: string;
  plain: string; produces: string; depends: string[]; actors: string[];
}
export interface LaidOutNode extends RawNode {
  x: number; y: number; index: number; number: string;
}
export interface NodeState {
  status: string; result: string | null; detail: Record<string, any>;
}

/** Which stage each background pipeline phase is currently working through. */
const PHASE_STAGE: Record<string, Stage> = {
  investigating: 'investigation',
  planning: 'council',
  tournament: 'tournament',
  governing: 'governance',
};

/** How long an event keeps a node lit. Long enough to see a fast agent flash,
 *  short enough that the canvas does not stay lit after the run ends. */
const LIVE_WINDOW_MS = 6000;

function KindIcon({ kind }: { kind: string }) {
  const c = { width: 12, height: 12, viewBox: '0 0 16 16', fill: 'currentColor' };
  switch (kind) {
    case 'llm':
      return <svg {...c}><path d="M8 1l1.8 4.2L14 7l-4.2 1.8L8 13l-1.8-4.2L2 7l4.2-1.8z" /></svg>;
    case 'model':
      return (
        <svg {...c}>
          <circle cx="4" cy="4" r="1.9" /><circle cx="12" cy="4" r="1.9" />
          <circle cx="8" cy="12" r="1.9" />
          <path d="M4 4l4 8 4-8" stroke="currentColor" strokeWidth="1.1" fill="none" />
        </svg>
      );
    case 'tool':
      return (
        <svg {...c}>
          <path d="M1.5 8h4M10.5 8h4" stroke="currentColor" strokeWidth="1.6" />
          <circle cx="8" cy="8" r="2.5" fill="none" stroke="currentColor" strokeWidth="1.6" />
        </svg>
      );
    case 'human':
      return (
        <svg {...c}>
          <circle cx="8" cy="5" r="2.5" />
          <path d="M2.6 14c0-2.9 2.4-4.5 5.4-4.5s5.4 1.6 5.4 4.5z" />
        </svg>
      );
    default:
      return (
        <svg {...c}>
          <rect x="2" y="2" width="12" height="12" rx="2" fill="none"
                stroke="currentColor" strokeWidth="1.6" />
          <path d="M5 8h6M8 5v6" stroke="currentColor" strokeWidth="1.5" />
        </svg>
      );
  }
}

/**
 * Fetch the graph and keep every node's status current.
 *
 * Polling and the event stream are combined here rather than inside the canvas
 * so the timeline, the header counters and the inspector all read one truth.
 */
export function usePipeline(
  incidentId: string | null, events: LiveEvent[], authenticated: boolean,
) {
  const [raw, setRaw] = useState<RawNode[]>([]);
  const [states, setStates] = useState<Record<string, NodeState>>({});
  const [phase, setPhase] = useState<string | null>(null);

  /**
   * Load the agent graph.
   *
   * Gated on `authenticated` and retried on failure, because hooks run before
   * the early return that shows the login form: on a browser with no saved
   * session this fired once, unauthenticated, took a 401 and left the canvas
   * permanently empty — signing in did not re-run it. Every local test had a
   * token in storage already, so the fresh-login path was never exercised.
   */
  useEffect(() => {
    if (!authenticated) { setRaw([]); return; }
    let cancelled = false;
    let timer: number | undefined;

    const load = async () => {
      try {
        const p = await api.pipeline();
        if (!cancelled) setRaw(p.nodes ?? []);
      } catch {
        // The backend may still be waking, or the tunnel may have rotated.
        if (!cancelled) timer = window.setTimeout(load, 3000);
      }
    };

    load();
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [authenticated]);

  const refresh = useCallback(async () => {
    // Also gated: without this the login screen polls the API every two
    // seconds purely to collect 401s.
    if (!authenticated || !incidentId) { setStates({}); setPhase(null); return; }
    try {
      const r = await api.pipelineNodes(incidentId);
      setStates(r.states ?? {});
      setPhase(r.running ?? null);
    } catch {
      setStates({}); setPhase(null);
    }
  }, [authenticated, incidentId]);

  useEffect(() => {
    refresh();
    const t = window.setInterval(refresh, 2000);
    return () => window.clearInterval(t);
  }, [refresh]);

  // Laid out in reading order: stage left to right, agents top to bottom
  // within a stage. Numbering follows the same order, so "09" on the timeline
  // is the same agent as "09" on the canvas.
  const nodes = useMemo<LaidOutNode[]>(() => {
    const byStage = new Map<string, RawNode[]>();
    for (const s of STAGE_ORDER) byStage.set(s, []);
    for (const n of raw) byStage.get(n.stage)?.push(n);

    const out: LaidOutNode[] = [];
    let counter = 0;
    STAGE_ORDER.forEach((stage, col) => {
      (byStage.get(stage) ?? []).forEach((n, row) => {
        counter += 1;
        out.push({
          ...n,
          x: col * COL_W,
          y: row * ROW_H,
          index: counter,
          number: String(counter).padStart(2, '0'),
        });
      });
    });
    return out;
  }, [raw]);

  const byId = useMemo(
    () => Object.fromEntries(nodes.map((n) => [n.id, n])) as Record<string, LaidOutNode>,
    [nodes],
  );

  const edges = useMemo(
    () => nodes.flatMap((n) => n.depends
      .filter((d) => byId[d])
      .map((d) => ({ id: `${d}->${n.id}`, from: byId[d], to: n }))),
    [nodes, byId],
  );

  // Reverse index from log actor to node, mirroring the backend's own routing
  // so a tool call lands on the agent that made it.
  const actorToNode = useMemo(() => {
    const m: Record<string, string> = {};
    for (const n of nodes) for (const a of n.actors) m[a] = n.id;
    return m;
  }, [nodes]);

  const resolveActor = useCallback((actor: string): string | null => {
    if (actorToNode[actor]) return actorToNode[actor];
    if (/^(inventory|purchase_order|tracking|consumption)\./.test(actor)) return 'impact';
    if (/^(supplier|rfq)\./.test(actor)) return 'sourcing';
    if (/^(erp|production)\./.test(actor)) return 'execution';
    return null;
  }, [actorToNode]);

  // A ticking clock, so a node stops looking busy once its events go stale
  // even if no new event arrives to trigger a re-render.
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(t);
  }, []);

  const liveNodes = useMemo(() => {
    const hot = new Set<string>();
    for (let i = events.length - 1; i >= 0; i -= 1) {
      const e = events[i];
      const at = Date.parse(e.ts);
      if (Number.isFinite(at) && now - at > LIVE_WINDOW_MS) break;
      const id = resolveActor(e.actor);
      if (id) hot.add(id);
    }
    return hot;
  }, [events, now, resolveActor]);

  const statusOf = useCallback((id: string): NodeStatus => {
    if (states[id]?.status === 'done') return 'done';
    if (liveNodes.has(id)) return 'running';
    if (phase && PHASE_STAGE[phase] === byId[id]?.stage) return 'queued';
    return 'idle';
  }, [states, liveNodes, phase, byId]);

  const counts = useMemo(() => {
    let done = 0, running = 0;
    for (const n of nodes) {
      const s = statusOf(n.id);
      if (s === 'done') done += 1;
      else if (s === 'running') running += 1;
    }
    return { done, running, total: nodes.length };
  }, [nodes, statusOf]);

  return { nodes, byId, edges, states, phase, statusOf, counts, refresh };
}

function edgePath(a: LaidOutNode, b: LaidOutNode): string {
  if (b.x > a.x) {
    const ax = a.x + NODE_W, ay = a.y + NODE_H / 2;
    const bx = b.x, by = b.y + NODE_H / 2;
    const dx = Math.max(28, (bx - ax) / 2);
    return `M${ax},${ay} C${ax + dx},${ay} ${bx - dx},${by} ${bx},${by}`;
  }
  // Same column: leave the bottom edge, arrive at the top edge.
  const cx = a.x + NODE_W / 2;
  const sy = a.y + NODE_H, ty = b.y;
  return `M${cx},${sy} C${cx},${sy + 24} ${cx},${ty - 24} ${cx},${ty}`;
}

export function StatusPill({ status }: { status: NodeStatus }) {
  if (status === 'done') return <span className="wf-status done">✓ Completed</span>;
  if (status === 'running') {
    return <span className="wf-status running"><i className="spin" /> Running</span>;
  }
  if (status === 'queued') return <span className="wf-status queued">◷ Scheduled</span>;
  return <span className="wf-status idle">○ Not started</span>;
}

export function WorkflowCanvas({
  nodes, edges, states, statusOf, selected, onSelect, stageFilter,
}: {
  nodes: LaidOutNode[];
  edges: { id: string; from: LaidOutNode; to: LaidOutNode }[];
  states: Record<string, NodeState>;
  statusOf: (id: string) => NodeStatus;
  selected: string | null;
  onSelect: (id: string | null) => void;
  stageFilter: Stage | null;
}) {
  const wrap = useRef<HTMLDivElement | null>(null);
  const [zoom, setZoom] = useState(0.82);
  const [pan, setPan] = useState({ x: 40, y: 28 });
  const [viewport, setViewport] = useState({ w: 1000, h: 600 });
  const drag = useRef<{ x: number; y: number; px: number; py: number } | null>(null);
  const [panning, setPanning] = useState(false);

  const bounds = useMemo(() => {
    const rows = Math.max(
      1, ...STAGE_ORDER.map((s) => nodes.filter((n) => n.stage === s).length),
    );
    return { w: STAGE_ORDER.length * COL_W, h: rows * ROW_H };
  }, [nodes]);

  useLayoutEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const ro = new ResizeObserver(() =>
      setViewport({ w: el.clientWidth, h: el.clientHeight }));
    ro.observe(el);
    setViewport({ w: el.clientWidth, h: el.clientHeight });
    return () => ro.disconnect();
  }, []);

  // The legend and the zoom bar float over the canvas, so fitting has to leave
  // room for them — otherwise the first row lands underneath the legend and
  // looks clipped, which is exactly what it is.
  const TOP_CLEARANCE = 58;
  const BOTTOM_CLEARANCE = 52;

  /**
   * Fit the graph to the width, not to the height.
   *
   * Fitting both dimensions drove the zoom to ~56% on a laptop, which is below
   * the point where the result line inside a node is readable — and an
   * unreadable overview is worth less than a readable one you have to scroll.
   * So width decides the zoom, a floor keeps the text legible, and the extra
   * rows are reached by panning.
   */
  const MIN_FIT_ZOOM = 0.7;

  const fit = useCallback(() => {
    if (!viewport.w || !bounds.w) return;
    const usableH = viewport.h - TOP_CLEARANCE - BOTTOM_CLEARANCE;
    const byWidth = (viewport.w - 56) / bounds.w;
    const z = Math.max(MIN_FIT_ZOOM, Math.min(1.1, byWidth));
    setZoom(z);
    setPan({
      x: Math.max(24, (viewport.w - bounds.w * z) / 2),
      y: TOP_CLEARANCE + Math.max(0, (usableH - bounds.h * z) / 2),
    });
  }, [viewport, bounds]);

  // Fit once the graph has actually arrived — not on every status poll, which
  // would yank the canvas back every two seconds while somebody is reading it.
  const fitted = useRef(false);
  useEffect(() => {
    if (!fitted.current && nodes.length && viewport.w) { fitted.current = true; fit(); }
  }, [nodes.length, viewport.w, fit]);

  const onMouseDown = (e: React.MouseEvent) => {
    if ((e.target as HTMLElement).closest('.wf-node')) return;
    drag.current = { x: e.clientX, y: e.clientY, px: pan.x, py: pan.y };
    setPanning(true);
  };

  useEffect(() => {
    if (!panning) return;
    const move = (e: MouseEvent) => {
      const d = drag.current;
      if (d) setPan({ x: d.px + (e.clientX - d.x), y: d.py + (e.clientY - d.y) });
    };
    const up = () => { drag.current = null; setPanning(false); };
    window.addEventListener('mousemove', move);
    window.addEventListener('mouseup', up);
    return () => {
      window.removeEventListener('mousemove', move);
      window.removeEventListener('mouseup', up);
    };
  }, [panning]);

  const onWheel = (e: React.WheelEvent) => {
    if (e.ctrlKey || e.metaKey) {
      setZoom((z) => Math.min(1.6, Math.max(0.3, z - e.deltaY * 0.002)));
    } else {
      setPan((p) => ({ x: p.x - e.deltaX, y: p.y - e.deltaY }));
    }
  };

  const visible = (n: LaidOutNode) => !stageFilter || n.stage === stageFilter;

  const mm = { w: 168, h: 92 };
  const mmScale = Math.min(mm.w / bounds.w, mm.h / bounds.h);

  return (
    <div
      ref={wrap}
      className={`canvas-wrap${panning ? ' panning' : ''}`}
      onMouseDown={onMouseDown}
      onWheel={onWheel}
    >
      <div className="legend">
        <span><i className="dot live" /> Completed</span>
        <span><i className="dot busy" /> Running</span>
        <span><i className="dot off" /> Not started</span>
        <span>⌘ + scroll to zoom · drag to pan</span>
      </div>

      <div
        className="canvas-inner"
        style={{
          transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
          width: bounds.w, height: bounds.h,
        }}
      >
        <svg
          width={bounds.w} height={bounds.h}
          style={{ position: 'absolute', inset: 0, pointerEvents: 'none', overflow: 'visible' }}
        >
          {edges.map(({ id, from, to }) => {
            const sf = statusOf(from.id), st = statusOf(to.id);
            const cls = st === 'running' ? 'hot'
              : sf === 'done' && st === 'done' ? 'done' : '';
            return (
              <path
                key={id} className={`edge ${cls}`} d={edgePath(from, to)}
                opacity={visible(from) && visible(to) ? 1 : 0.12}
              />
            );
          })}
        </svg>

        {nodes.map((n) => {
          const status = statusOf(n.id);
          const state = states[n.id];
          return (
            <div
              key={n.id}
              className={[
                'wf-node',
                selected === n.id ? 'selected' : '',
                status === 'running' ? 'is-running' : '',
                visible(n) ? '' : 'dim',
              ].filter(Boolean).join(' ')}
              style={{
                left: n.x, top: n.y, width: NODE_W, minHeight: NODE_H,
                ['--nc' as any]: STAGE_COLOUR[n.stage],
              }}
              onClick={() => onSelect(selected === n.id ? null : n.id)}
            >
              <div className="wf-head">
                <span className="wf-num">{n.number}</span>
                <span className="wf-icon"><KindIcon kind={n.kind} /></span>
                <span className="wf-title" title={n.label}>{n.label}</span>
              </div>
              <div className="row" style={{ gap: 8, justifyContent: 'space-between' }}>
                <span className="wf-kind">{KIND_LABEL[n.kind] ?? n.kind}</span>
                <StatusPill status={status} />
              </div>
              <div className="wf-result">{state?.result || n.produces}</div>
            </div>
          );
        })}
      </div>

      <div className="zoombar">
        <button className="ghost tiny" title="Zoom out"
                onClick={() => setZoom((z) => Math.max(0.3, z - 0.1))}>−</button>
        <span className="z">{Math.round(zoom * 100)}%</span>
        <button className="ghost tiny" title="Zoom in"
                onClick={() => setZoom((z) => Math.min(1.6, z + 0.1))}>+</button>
        <button className="ghost tiny" title="Fit the whole graph" onClick={fit}>Fit</button>
      </div>

      <div className="minimap">
        {/* Clipped, because when the viewport is larger than the graph the
            indicator rectangle otherwise draws outside the map. */}
        <svg width={mm.w} height={mm.h} viewBox={`0 0 ${mm.w} ${mm.h}`}
             style={{ overflow: 'hidden' }}>
          {nodes.map((n) => {
            const idle = statusOf(n.id) === 'idle';
            return (
              <rect
                key={n.id}
                x={n.x * mmScale} y={n.y * mmScale}
                width={NODE_W * mmScale} height={NODE_H * mmScale} rx={1.5}
                fill={idle ? '#dbe2ec' : STAGE_COLOUR[n.stage]}
                opacity={idle ? 1 : 0.85}
              />
            );
          })}
          <rect
            x={Math.max(0, (-pan.x / zoom) * mmScale)}
            y={Math.max(0, (-pan.y / zoom) * mmScale)}
            width={Math.min(mm.w, (viewport.w / zoom) * mmScale)}
            height={Math.min(mm.h, (viewport.h / zoom) * mmScale)}
            fill="none" stroke="var(--accent)" strokeWidth="1.2" rx="2"
          />
        </svg>
      </div>
    </div>
  );
}

/**
 * The run strip along the bottom: every agent as a numbered pip.
 *
 * It answers "how far along is this?" at a glance, which the canvas cannot do
 * once the graph is large enough to need panning.
 */
export function ExecutionTimeline({
  nodes, statusOf, selected, onSelect,
}: {
  nodes: LaidOutNode[];
  statusOf: (id: string) => NodeStatus;
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  return (
    <div className="timeline">
      <div className="row" style={{ marginBottom: 7 }}>
        <span className="insp-label" style={{ margin: 0 }}>Execution timeline</span>
        <span style={{ flex: 1 }} />
        <span className="small muted">Click any step to open its record</span>
      </div>
      <div className="tl-track">
        {nodes.map((n) => {
          const s = statusOf(n.id);
          return (
            <button
              key={n.id}
              className={`tl-node${selected === n.id ? ' selected' : ''}`}
              onClick={() => onSelect(n.id)}
              title={`${n.number} · ${n.label} — ${s}`}
            >
              {/* The number lives in the caption, so the pip is free to carry
                  status. Printing it in both places read as a duplicate. */}
              <span className={`tl-pip ${s}`}>
                {s === 'done' ? '✓' : s === 'running' ? '●' : ''}
              </span>
              <span className="tl-cap">{n.number}</span>
            </button>
          );
        })}
      </div>
    </div>
  );
}
