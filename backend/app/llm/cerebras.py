"""Cerebras client — the only path from TwinCouncil to a language model.

Every agent calls through `structured()`, which requires a Pydantic model and
enforces the provider's **strict** JSON-schema mode. That is not a stylistic
preference. Probing this account's models during the build showed
`gpt-oss-120b` inventing `quantity: 1000` for a supplier message that only said
"most of the order" when given loose JSON mode, and correctly returning `null`
for the same message under strict schema mode. The safeguard table in the
specification requires that agents may only use tool-returned values, so loose
mode is not offered here at all.

Two models are available on this account and both are used deliberately:

* `gpt-oss-120b` — plan construction, adversarial scenarios, judging narrative.
* `gemma-4-31b` — extraction, normalisation, short classification.

Failures degrade rather than crash. A timeout, a rate limit or a schema
violation raises `LLMUnavailable`, which callers catch to fall back to a
deterministic path — an incident must never hang because a model was slow.
"""

from __future__ import annotations

import json
import random
import time
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.config import settings
from app.logging_setup import log_error, log_event

ModelT = TypeVar("ModelT", bound=BaseModel)

# Cerebras rejects requests that take too long to schedule under load; 90s is
# generous for a 120B model while still bounded well inside an incident's SLA.
REQUEST_TIMEOUT_SECONDS = 90.0
MAX_ATTEMPTS = 4

# Attempts allowed when the model returns JSON that violates the contract.
# Strict mode makes this rare, but it is transient when it happens, so the
# validation error is fed back and the call retried.
VALIDATION_ATTEMPTS = 3


class LLMUnavailable(RuntimeError):
    """The model could not produce a valid answer.

    Raised for exhausted retries, missing credentials, and schema violations
    alike, because from a caller's perspective the recovery is the same: use
    the deterministic fallback and log why.
    """


class LLMNotConfigured(LLMUnavailable):
    """No usable API key. Distinguished so the UI can prompt for one."""


def _strictify(schema: dict[str, Any]) -> dict[str, Any]:
    """Rewrite a Pydantic JSON schema into provider-strict form, in place.

    Strict mode requires that every object declares `additionalProperties:
    false` and lists all of its properties as required. Pydantic omits both for
    fields with defaults, so the schema is walked and tightened. Optionality is
    preserved by the field's own type union (`["string", "null"]`) rather than
    by absence, which is what lets an agent say "not stated" instead of
    guessing.
    """
    if not isinstance(schema, dict):
        return schema

    if schema.get("type") == "object" or "properties" in schema:
        properties = schema.get("properties", {})
        schema["additionalProperties"] = False
        if properties:
            schema["required"] = list(properties.keys())
        for sub_schema in properties.values():
            _strictify(sub_schema)

    for key in ("items", "additionalItems"):
        if key in schema:
            _strictify(schema[key])

    for key in ("anyOf", "oneOf", "allOf", "prefixItems"):
        for sub_schema in schema.get(key, []):
            _strictify(sub_schema)

    for definition in schema.get("$defs", {}).values():
        _strictify(definition)

    return schema


def build_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Produce the strict JSON schema the provider expects for a model."""
    return _strictify(model.model_json_schema())


class CerebrasClient:
    """Synchronous Cerebras chat client with retries, logging and validation.

    Synchronous on purpose: agent nodes run inside LangGraph and Celery workers
    where a blocking call is simpler to reason about than an event loop, and
    parallelism comes from running whole planners concurrently rather than from
    overlapping individual requests.
    """

    def __init__(self) -> None:
        self._client = httpx.Client(
            base_url=settings.cerebras_base_url,
            headers={
                "Authorization": f"Bearer {settings.cerebras_api_key}",
                "Content-Type": "application/json",
            },
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        # Cumulative usage, surfaced in the UI so tool/token spend is visible.
        self.total_prompt_tokens = 0
        self.total_completion_tokens = 0
        self.total_calls = 0
        # The provider's remaining-quota counters from the response headers.
        #
        # These are ROLLING-WINDOW allowances, not cumulative daily totals: a
        # single call against an otherwise idle key reports one request and ten
        # tokens "used", because the window refills continuously. Subtracting
        # remaining from limit therefore does NOT give usage for the day, and
        # presenting it that way would be actively misleading.
        #
        # So the headers are reported as what they are — headroom right now —
        # and the authoritative answer to "what did this session consume" comes
        # from the local cumulative counters, which are exact.
        self.quota: dict[str, Any] = {}

    # -- public API ---------------------------------------------------------

    def structured(
        self,
        response_model: type[ModelT],
        system: str,
        user: str,
        *,
        actor: str,
        incident_id: str | None = None,
        heavy: bool = False,
        temperature: float = 0.0,
        max_tokens: int = 4096,
    ) -> ModelT:
        """Call the model and return a validated instance of `response_model`.

        Args:
            response_model: the contract the answer must satisfy.
            system: role instruction; state what may not be invented.
            user: the task, including every fact the model is allowed to use.
            actor: agent name, for the live log.
            incident_id: incident this call belongs to.
            heavy: use the 120B reasoning model instead of the fast one.
            temperature: 0 by default so a rerun reproduces the decision.
            max_tokens: ceiling on the completion.

        Returns:
            A validated `response_model` instance.

        Raises:
            LLMNotConfigured: no API key is present.
            LLMUnavailable: retries exhausted, or the model never produced
                output satisfying the contract.
        """
        if not settings.llm_configured:
            raise LLMNotConfigured("CEREBRAS_API_KEY is not set")

        model_name = settings.cerebras_model_heavy if heavy else settings.cerebras_model_fast
        payload = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
            "max_completion_tokens": max_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": response_model.__name__.lower(),
                    "strict": True,
                    "schema": build_schema(response_model),
                },
            },
        }

        # Strict schema mode makes violations rare but not impossible — the
        # model occasionally omits a nullable field or returns the wrong type.
        # Observed in practice: the same prompt validated on one call and
        # failed on the next. Since it is transient, a violation is retried
        # with the error fed back rather than abandoned, which recovers the
        # call instead of degrading a whole planner to its fallback.
        last_error: ValidationError | None = None
        correction = ""

        for attempt in range(1, VALIDATION_ATTEMPTS + 1):
            attempt_payload = payload
            if correction:
                attempt_payload = {
                    **payload,
                    "messages": [
                        payload["messages"][0],
                        {"role": "user", "content": user + correction},
                    ],
                }

            raw, elapsed_ms = self._post_with_retries(
                attempt_payload, actor=actor, incident_id=incident_id,
                model_name=model_name,
            )
            try:
                parsed = response_model.model_validate_json(raw)
                break
            except ValidationError as exc:
                last_error = exc
                missing = "; ".join(
                    f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}"
                    for e in exc.errors()[:5]
                )
                correction = (
                    f"\n\nYour previous response was rejected by the schema: {missing}. "
                    f"Return the complete object with every field present, using null "
                    f"where a value is genuinely not applicable."
                )
                log_event(
                    "llm", actor,
                    f"{model_name} output violated {response_model.__name__}, "
                    f"retrying with the validation error ({attempt}/{VALIDATION_ATTEMPTS})",
                    incident_id=incident_id,
                    data={"errors": missing[:200]}, level="warning",
                )
        else:
            # Retries exhausted. The answer is discarded rather than coerced: a
            # half-valid plan is worse than no plan, because it looks trustworthy.
            log_error(
                actor,
                f"model returned output violating {response_model.__name__} "
                f"after {VALIDATION_ATTEMPTS} attempts",
                last_error,
                incident_id=incident_id,
                data={"model": model_name, "raw_preview": raw[:400]},
            )
            raise LLMUnavailable(
                f"{model_name} produced output violating {response_model.__name__}"
            ) from last_error

        log_event(
            "llm",
            actor,
            f"{model_name} returned {response_model.__name__}",
            incident_id=incident_id,
            data={"model": model_name, "fields": len(parsed.model_fields_set)},
            duration_ms=elapsed_ms,
        )
        return parsed

    def text(
        self,
        system: str,
        user: str,
        *,
        actor: str,
        incident_id: str | None = None,
        heavy: bool = False,
        temperature: float = 0.2,
        max_tokens: int = 1024,
    ) -> str:
        """Free-text completion, for prose that no contract governs.

        Used only where the output is read by a human and never parsed — a
        supplier message body, a narrative explanation. Anything the system
        acts on goes through `structured` instead.
        """
        if not settings.llm_configured:
            raise LLMNotConfigured("CEREBRAS_API_KEY is not set")

        model_name = settings.cerebras_model_heavy if heavy else settings.cerebras_model_fast
        payload = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
            "max_completion_tokens": max_tokens,
        }
        raw, elapsed_ms = self._post_with_retries(
            payload, actor=actor, incident_id=incident_id, model_name=model_name
        )
        log_event(
            "llm",
            actor,
            f"{model_name} returned prose",
            incident_id=incident_id,
            data={"model": model_name, "chars": len(raw)},
            duration_ms=elapsed_ms,
        )
        return raw

    def health(self) -> tuple[bool, str]:
        """Check the API is reachable and report which models are available."""
        if not settings.llm_configured:
            return False, "CEREBRAS_API_KEY not set"
        try:
            response = self._client.get("/models", timeout=15)
            response.raise_for_status()
            ids = [m["id"] for m in response.json().get("data", [])]
            return True, ", ".join(ids)
        except Exception as exc:
            return False, str(exc)[:200]

    def usage(self) -> dict[str, Any]:
        """Cumulative token and call counts, plus the provider's own quota."""
        return {
            "calls": self.total_calls,
            "prompt_tokens": self.total_prompt_tokens,
            "completion_tokens": self.total_completion_tokens,
            "quota": dict(self.quota),
        }

    def _capture_quota(self, headers: Any) -> None:
        """Record the provider's remaining-quota headroom from a response.

        Cerebras returns `x-ratelimit-*` headers on every call. They describe
        the *current rolling window*, so they confirm a request was accepted
        and show how much headroom is left — but they are not a running total
        for the day and are not treated as one.
        """
        def as_int(name: str) -> int | None:
            raw = headers.get(name)
            try:
                return int(raw) if raw is not None else None
            except (TypeError, ValueError):
                return None

        requests_left = as_int("x-ratelimit-remaining-requests-day")
        tokens_left = as_int("x-ratelimit-remaining-tokens-day")

        if requests_left is None and tokens_left is None:
            return

        self.quota = {
            "requests_limit_day": as_int("x-ratelimit-limit-requests-day"),
            "requests_remaining": requests_left,
            "tokens_limit_day": as_int("x-ratelimit-limit-tokens-day"),
            "tokens_remaining": tokens_left,
            "tokens_remaining_minute": as_int("x-ratelimit-remaining-tokens-minute"),
            "requests_remaining_minute": as_int(
                "x-ratelimit-remaining-requests-minute"
            ),
            "note": (
                "rolling-window headroom reported by Cerebras, not cumulative "
                "daily usage — the window refills continuously"
            ),
        }

    # -- internals ----------------------------------------------------------

    def _post_with_retries(
        self,
        payload: dict[str, Any],
        *,
        actor: str,
        incident_id: str | None,
        model_name: str,
    ) -> tuple[str, float]:
        """POST with bounded retries, returning the completion and its latency.

        Retries cover the failures worth retrying — rate limits (429), server
        faults (5xx) and transport errors. A 4xx that is not a rate limit means
        the request itself is wrong, so retrying it would only waste the
        incident's time budget.
        """
        started = time.perf_counter()
        last_error = "unknown"

        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = self._client.post("/chat/completions", json=payload)

                if response.status_code == 200:
                    body = response.json()
                    usage = body.get("usage") or {}
                    self._capture_quota(response.headers)
                    self.total_calls += 1
                    self.total_prompt_tokens += usage.get("prompt_tokens", 0)
                    self.total_completion_tokens += usage.get("completion_tokens", 0)
                    content = body["choices"][0]["message"].get("content") or ""
                    if not content.strip():
                        last_error = "empty completion"
                        raise ValueError(last_error)
                    return content, (time.perf_counter() - started) * 1000

                if response.status_code == 429:
                    # Honour the provider's own backoff hint when it gives one.
                    retry_after = float(response.headers.get("retry-after", 0) or 0)
                    delay = retry_after or self._backoff(attempt)
                    last_error = f"rate limited (429), waiting {delay:.1f}s"
                    log_event(
                        "llm",
                        actor,
                        f"{model_name} rate limited, backing off",
                        incident_id=incident_id,
                        data={"attempt": attempt, "delay_s": round(delay, 2)},
                        level="warning",
                    )
                    time.sleep(delay)
                    continue

                if response.status_code >= 500:
                    last_error = f"server error {response.status_code}"
                    time.sleep(self._backoff(attempt))
                    continue

                # 4xx other than 429: the request is malformed. Retrying cannot help.
                last_error = f"HTTP {response.status_code}: {response.text[:300]}"
                break

            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt < MAX_ATTEMPTS:
                    time.sleep(self._backoff(attempt))
                continue
            except ValueError:
                if attempt < MAX_ATTEMPTS:
                    time.sleep(self._backoff(attempt))
                continue

        log_error(
            actor,
            f"{model_name} unavailable after {MAX_ATTEMPTS} attempts",
            None,
            incident_id=incident_id,
            data={"model": model_name, "last_error": last_error},
        )
        raise LLMUnavailable(f"{model_name}: {last_error}")

    @staticmethod
    def _backoff(attempt: int) -> float:
        """Exponential backoff with jitter, capped at 8 seconds.

        Jitter matters because the four council planners fire simultaneously;
        without it they would retry in lockstep and re-trigger the same limit.
        """
        return min(8.0, (2 ** (attempt - 1)) * 0.75) + random.uniform(0, 0.4)

    def close(self) -> None:
        """Release the underlying connection pool."""
        self._client.close()


# Module-level singleton. Agents import this rather than constructing clients,
# so token accounting is process-wide and connections are pooled.
llm = CerebrasClient()
