/**
 * The live agent feed — every backend event as it happens.
 *
 * This is the panel that shows the system working rather than only its
 * conclusions: each agent step, tool call, solver run and error appears here
 * within a few hundred milliseconds of occurring on the server.
 */

import { useEffect, useRef } from 'react';
import { formatTimeMs, type LiveEvent } from '../lib/api';

export function EventFeed({ events }: { events: LiveEvent[] }) {
  const container = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);

  // Follow the tail only while the operator has not scrolled up to read
  // something — yanking them back to the bottom mid-read is infuriating.
  useEffect(() => {
    const node = container.current;
    if (!node || !pinned.current) return;
    node.scrollTop = node.scrollHeight;
  }, [events]);

  const onScroll = () => {
    const node = container.current;
    if (!node) return;
    pinned.current =
      node.scrollHeight - node.scrollTop - node.clientHeight < 40;
  };

  return (
    <div className="feed" ref={container} onScroll={onScroll}>
      {events.length === 0 && (
        <div className="muted">
          Waiting for agent activity. Run a scan or a pipeline to see the
          system work.
        </div>
      )}
      {events.map((event) => (
        <div key={event.event_id} className={`k-${event.kind}`}>
          <span className="ts">{formatTimeMs(event.ts_local ?? event.ts)} </span>
          <strong>{event.kind.toUpperCase().padEnd(11)}</strong>{' '}
          {event.actor} — {event.message}
          {event.duration_ms ? ` (${Math.round(event.duration_ms)}ms)` : ''}
        </div>
      ))}
    </div>
  );
}
