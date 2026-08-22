"""Route feasibility via OSRM — Feature 2 qualification, Feature 3 ETA estimates.

Real drive times between a supplier's city and the plant, from the public OSRM
demo server. The resource map ranks OSRM above hosted openrouteservice for
reproducibility and because it needs no key.

Why this matters rather than being decoration: a supplier 1,900km away quoting
a two-day delivery is making a claim the road network contradicts. Comparing a
quoted lead time against real transit time turns "the supplier says four days"
into "the supplier says four days and the drive alone is 31 hours, so the claim
is tight but physically possible".

OSRM is an external service on the public internet, so every call is bounded by
a short timeout and degrades to a great-circle estimate. A routing outage must
slow the qualification step, never stop an incident.
"""

from __future__ import annotations

import math
import threading
from typing import Any

import httpx

from app.config import settings
from app.db.seed import PLANT_LAT, PLANT_LON
from app.logging_setup import log_event, timed

# The demo server is rate limited and shared; keep the timeout short so a slow
# response costs seconds rather than blocking an incident.
ROUTE_TIMEOUT_SECONDS = 8.0

# Average sustained speed for Indian long-haul road freight, used for the
# fallback estimate. Deliberately conservative: overestimating speed would
# make an infeasible lead time look achievable.
FALLBACK_AVERAGE_KMH = 45.0

# Routes are stable for the life of a process, and the same supplier is scored
# repeatedly across planners and scenarios.
_cache: dict[tuple[float, float], dict[str, Any]] = {}
_cache_lock = threading.Lock()


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometres."""
    radius = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    )
    return radius * 2 * math.asin(math.sqrt(a))


def _fallback_route(latitude: float, longitude: float, reason: str) -> dict[str, Any]:
    """Straight-line estimate used when OSRM cannot be reached.

    Road distance exceeds great-circle distance, so the figure is inflated by a
    detour factor rather than used raw — an optimistic distance would let an
    unreachable supplier pass the feasibility check.
    """
    straight_km = haversine_km(PLANT_LAT, PLANT_LON, latitude, longitude)
    road_km = straight_km * 1.35
    return {
        "distance_km": round(road_km, 1),
        "duration_hours": round(road_km / FALLBACK_AVERAGE_KMH, 2),
        "source": "great_circle_estimate",
        "note": f"OSRM unavailable ({reason}); estimated from straight-line distance",
    }


def route_to_plant(latitude: float, longitude: float, *, incident_id: str | None = None) -> dict[str, Any]:
    """Return real road distance and drive time from a supplier to the plant.

    Args:
        latitude: supplier latitude.
        longitude: supplier longitude.
        incident_id: for the live log.

    Returns:
        `distance_km`, `duration_hours`, `source` (`"osrm"` or
        `"great_circle_estimate"`) and a `note`. `source` is carried through to
        the UI so an estimated figure is never shown as a measured one.
    """
    key = (round(latitude, 4), round(longitude, 4))
    with _cache_lock:
        if key in _cache:
            return _cache[key]

    # OSRM expects lon,lat ordering — reversing these silently routes to the
    # wrong hemisphere rather than erroring.
    url = (
        f"{settings.osrm_base_url}/route/v1/driving/"
        f"{longitude},{latitude};{PLANT_LON},{PLANT_LAT}"
        f"?overview=false&alternatives=false"
    )

    try:
        with timed("tool", "osrm.route", "query real road route",
                   incident_id=incident_id,
                   data={"from": f"{latitude:.3f},{longitude:.3f}"}) as span:
            response = httpx.get(url, timeout=ROUTE_TIMEOUT_SECONDS)
            response.raise_for_status()
            body = response.json()

            if body.get("code") != "Ok" or not body.get("routes"):
                result = _fallback_route(latitude, longitude, body.get("code", "no route"))
            else:
                route = body["routes"][0]
                result = {
                    "distance_km": round(route["distance"] / 1000.0, 1),
                    "duration_hours": round(route["duration"] / 3600.0, 2),
                    "source": "osrm",
                    "note": "real road route from OSRM",
                }
            span.add(km=result["distance_km"], hours=result["duration_hours"],
                     source=result["source"])
    except Exception as exc:
        result = _fallback_route(latitude, longitude, type(exc).__name__)
        log_event(
            "tool", "osrm.route",
            "routing unavailable, using great-circle estimate",
            incident_id=incident_id,
            data={"error": str(exc)[:120]}, level="warning",
        )

    with _cache_lock:
        _cache[key] = result
    return result


def lead_time_is_physically_possible(
    quoted_days: float, route: dict[str, Any], *, handling_hours: float = 12.0
) -> tuple[bool, str]:
    """Check a quoted lead time against actual transit time.

    Args:
        quoted_days: the lead time the supplier is offering.
        route: the result of `route_to_plant`.
        handling_hours: picking, packing, loading and unloading.

    Returns:
        `(is_possible, explanation)`. A quote that cannot physically arrive in
        time is a red flag the Truth Engine and the Risk Planner both need.
    """
    transit_hours = route["duration_hours"]
    # Freight does not drive continuously: drivers rest, and depots have cut-off
    # times. Doubling road time plus handling approximates real door-to-door
    # performance far better than raw drive time.
    realistic_hours = transit_hours * 2.0 + handling_hours
    quoted_hours = quoted_days * 24.0

    if quoted_hours >= realistic_hours:
        return True, (
            f"{quoted_days:.1f}d quoted against {realistic_hours / 24:.1f}d realistic "
            f"door-to-door ({transit_hours:.1f}h drive) — achievable"
        )
    if quoted_hours >= transit_hours + handling_hours:
        return True, (
            f"{quoted_days:.1f}d quoted against {transit_hours:.1f}h drive — tight but "
            f"possible with a direct run"
        )
    return False, (
        f"{quoted_days:.1f}d quoted but the drive alone is {transit_hours:.1f}h plus "
        f"{handling_hours:.0f}h handling — not physically achievable"
    )


def routes_for_suppliers(
    suppliers: list[dict[str, Any]], *, incident_id: str | None = None
) -> dict[str, dict[str, Any]]:
    """Resolve routes for a set of candidates, keyed by supplier id.

    Called once per qualification pass rather than per planner, because the
    four council planners all need the same distances and the demo server is
    rate limited.
    """
    routes: dict[str, dict[str, Any]] = {}
    for supplier in suppliers:
        latitude = supplier.get("latitude")
        longitude = supplier.get("longitude")
        if latitude is None or longitude is None:
            continue
        routes[supplier["supplier_id"]] = route_to_plant(
            float(latitude), float(longitude), incident_id=incident_id
        )
    return routes
