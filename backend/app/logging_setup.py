"""Single choke point for everything the system does out loud.

Step 1b of the build brief requires that every API call, agent step, tool call,
test run and error appears live in the Python terminal *and* reaches the live
site. Rather than scattering `print` and `logger.info` calls, all of it goes
through `log_event`, which fans out to three sinks:

1. the terminal, colour-coded by actor, for watching a run happen;
2. an append-only JSONL file under `artifacts/logs/`, one file per process
   start, so past runs stay comparable as the program is improved;
3. a Redis stream, which `app.realtime` relays over WebSocket to the UI.

The Redis sink is best-effort: a logging failure must never abort an incident.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
import uuid
from datetime import UTC, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from rich.console import Console
from rich.theme import Theme

from app.config import settings

# Redis stream every process writes to; `app.realtime` is the only reader.
EVENT_STREAM = "twincouncil:events"

# Trimmed so a long-running demo cannot exhaust memory in the Redis container.
EVENT_STREAM_MAXLEN = 20_000

EventKind = Literal[
    "system",           # startup, shutdown, configuration
    "api",              # inbound HTTP request handled
    "observation",      # sandbox emitted an operational change (Feature 1)
    "agent",            # an agent node started, decided or finished
    "llm",              # a real Cerebras request and its outcome
    "tool",             # a typed tool call and its result
    "calculation",      # deterministic maths (impact clock, scoring)
    "graph",            # Neo4j read or write
    "memory",           # Chroma read or write
    "plan",             # a candidate plan produced, repaired or rejected
    "scenario",         # a red-team scenario generated or validated
    "simulation",       # a digital-twin run
    "policy",           # a policy gate decision
    "approval",         # a human decision requested or received
    "execution",        # a simulated ERP action and its result
    "watchdog",         # an assumption check, breach or reschedule
    "chain",            # a decision receipt anchored on the local chain
    "test",             # a test executed during the build protocol
    "error",            # anything that failed
]

_THEME = Theme(
    {
        "system": "dim white",
        "api": "cyan",
        "observation": "bright_blue",
        "agent": "magenta",
        "llm": "bright_magenta",
        "tool": "yellow",
        "calculation": "green",
        "graph": "blue",
        "memory": "blue",
        "plan": "bright_cyan",
        "scenario": "bright_red",
        "simulation": "bright_yellow",
        "policy": "bright_white",
        "approval": "bright_green",
        "execution": "green",
        "watchdog": "bright_yellow",
        "chain": "dim cyan",
        "test": "bright_white",
        "error": "bold red",
    }
)

_console = Console(theme=_THEME, stderr=False, soft_wrap=True)

# Events are stored with a UTC timestamp and displayed in the operator's local
# zone. Storing local time would make the ledger ambiguous across a DST change;
# displaying UTC would make an operator do arithmetic during an incident.
try:
    DISPLAY_TZ = ZoneInfo(settings.display_timezone)
except Exception:
    DISPLAY_TZ = UTC


def to_display_time(value: datetime | str) -> datetime:
    """Convert a stored UTC timestamp into the configured display zone."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(DISPLAY_TZ)

# One log file per process start. The filename carries the start time so that
# successive improvement runs stay side by side and comparable.
_RUN_ID = (
    f"{datetime.now(UTC).astimezone(DISPLAY_TZ).strftime('%Y%m%d-%H%M%S')}"
    f"-{os.getpid()}"
)
_LOG_FILE = settings.run_log_path / f"run-{_RUN_ID}.jsonl"

# Terminal writes and file appends are serialised: Celery workers and the API
# both log from multiple threads, and interleaved half-lines are unreadable.
_write_lock = threading.Lock()

_redis_client: Any | None = None
_redis_unavailable = False


def _get_redis() -> Any | None:
    """Lazily connect to Redis for UI fan-out, degrading silently on failure.

    Logging must work before Redis is reachable (for example while reporting
    that Redis is unreachable), so a failed connection disables the sink for
    the remainder of the process instead of raising.
    """
    global _redis_client, _redis_unavailable
    if _redis_unavailable:
        return None
    if _redis_client is None:
        try:
            import redis

            _redis_client = redis.Redis.from_url(
                settings.redis_url, decode_responses=True
            )
            _redis_client.ping()
        except Exception:
            _redis_unavailable = True
            return None
    return _redis_client


def _coerce(value: Any) -> Any:
    """Make an arbitrary payload JSON-serialisable without losing information.

    Pydantic models, datetimes, sets and exceptions all appear in log payloads;
    anything still unserialisable falls back to its repr rather than raising.
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (list, tuple, set)):
        return [_coerce(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _coerce(v) for k, v in value.items()}
    if hasattr(value, "model_dump"):
        try:
            return _coerce(value.model_dump(mode="json"))
        except Exception:
            return repr(value)
    return repr(value)


def _format_terminal(event: dict[str, Any]) -> str:
    """Render one event as a single readable terminal line."""
    kind = event["kind"]
    actor = event["actor"]
    incident = event.get("incident_id")
    prefix = f"[{kind}]{kind.upper():<11}[/{kind}]"
    scope = f"{actor}"
    if incident:
        scope = f"{incident} · {actor}"
    local = to_display_time(event["ts"])
    line = f"{local:%H:%M:%S}.{local.microsecond // 1000:03d}  {prefix} {scope:<34} {event['message']}"

    # Payloads are summarised inline; the full object is always in the JSONL.
    data = event.get("data") or {}
    if data:
        summary = " ".join(
            f"{k}={json.dumps(v, default=str)}" if not isinstance(v, str) else f"{k}={v}"
            for k, v in list(data.items())[:6]
        )
        if len(summary) > 400:
            summary = summary[:397] + "..."
        line += f"  [dim]{summary}[/dim]"
    return line


def log_event(
    kind: EventKind,
    actor: str,
    message: str,
    *,
    incident_id: str | None = None,
    data: dict[str, Any] | None = None,
    level: str = "info",
    duration_ms: float | None = None,
) -> dict[str, Any]:
    """Record one thing the system did, to terminal, file and UI stream.

    Args:
        kind: category driving colour, filtering and the UI lane it lands in.
        actor: which agent, service or tool acted, e.g. "TruthAgent".
        message: human-readable statement of what happened.
        incident_id: incident this belongs to, when there is one.
        data: structured payload; stored in full, summarised in the terminal.
        level: "info", "warning" or "error".
        duration_ms: wall-clock cost, for tool and LLM calls.

    Returns:
        The event dict, so callers can attach its id to an audit record.
    """
    now_utc = datetime.now(UTC)
    event = {
        "event_id": uuid.uuid4().hex,
        # `ts` stays UTC for storage and ordering; `ts_local` is what the UI
        # renders, so the browser never has to guess the operator's zone.
        "ts": now_utc.isoformat(),
        "ts_local": now_utc.astimezone(DISPLAY_TZ).isoformat(),
        "tz": settings.display_timezone,
        "run_id": _RUN_ID,
        "kind": kind,
        "actor": actor,
        "level": level,
        "message": message,
        "incident_id": incident_id,
        "data": _coerce(data or {}),
    }
    if duration_ms is not None:
        event["duration_ms"] = round(duration_ms, 1)

    with _write_lock:
        try:
            _console.print(_format_terminal(event), markup=True, highlight=False)
        except Exception:
            # Never let a rendering problem in a payload silence the event.
            print(f"{event['ts']} {kind.upper()} {actor} {message}", file=sys.stderr)

        try:
            with _LOG_FILE.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, default=str) + "\n")
        except Exception:
            pass

    redis_client = _get_redis()
    if redis_client is not None:
        try:
            redis_client.xadd(
                EVENT_STREAM,
                {"payload": json.dumps(event, default=str)},
                maxlen=EVENT_STREAM_MAXLEN,
                approximate=True,
            )
        except Exception:
            pass

    return event


def log_error(actor: str, message: str, exc: BaseException | None = None, **kwargs: Any):
    """Record a failure with its exception type and message attached."""
    data = dict(kwargs.pop("data", {}) or {})
    if exc is not None:
        data["exception"] = type(exc).__name__
        data["detail"] = str(exc)[:1000]
    return log_event("error", actor, message, data=data, level="error", **kwargs)


class timed:
    """Context manager that logs how long a bounded operation took.

    Used around every outbound call so the terminal shows real latency rather
    than implying an instant response:

        with timed("tool", "inventory.read", "usable stock", incident_id=inc):
            ...
    """

    def __init__(
        self,
        kind: EventKind,
        actor: str,
        message: str,
        *,
        incident_id: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        self.kind = kind
        self.actor = actor
        self.message = message
        self.incident_id = incident_id
        self.data = data or {}
        self._start = 0.0

    def __enter__(self) -> timed:
        self._start = time.perf_counter()
        return self

    def __exit__(self, exc_type, exc, tb) -> Literal[False]:
        elapsed_ms = (time.perf_counter() - self._start) * 1000
        if exc is not None:
            log_error(
                self.actor,
                f"{self.message} failed",
                exc,
                incident_id=self.incident_id,
                data={**self.data, "duration_ms": round(elapsed_ms, 1)},
            )
        else:
            log_event(
                self.kind,
                self.actor,
                self.message,
                incident_id=self.incident_id,
                data=self.data,
                duration_ms=elapsed_ms,
            )
        return False

    def add(self, **fields: Any) -> None:
        """Attach fields discovered during the block, e.g. a response size."""
        self.data.update(fields)


def configure_stdlib_logging() -> None:
    """Route third-party library logs through the same terminal at a sane level.

    LangChain, httpx and SQLAlchemy are chatty at DEBUG; their INFO output is
    useful context but must not drown the agent narrative.
    """
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s  %(levelname)-7s %(name)s  %(message)s",
        datefmt="%H:%M:%S",
    )
    # Third-party libraries format their own timestamps; point them at the
    # display zone too so the terminal does not mix two clocks.
    logging.Formatter.converter = lambda *args: (
        datetime.now(DISPLAY_TZ).timetuple()
    )
    for noisy in ("httpx", "httpcore", "neo4j", "urllib3", "chromadb"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def current_log_file() -> str:
    """Absolute path of this process's JSONL run log, surfaced in the UI."""
    return str(_LOG_FILE)
