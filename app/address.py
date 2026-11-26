"""Checks that a registration address is inside Heritage Palms.

The address is geocoded with the free US Census geocoder, then accepted if it lies
within RADIUS_MILES of the clubhouse. If config/hp_streets.yaml lists streets, the
street must also be on that list.
"""

import math
from dataclasses import dataclass
from functools import lru_cache

import httpx
import yaml

from .config import get_settings

CENSUS_URL = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"


@dataclass
class GeocodeResult:
    matched_address: str
    street: str
    lat: float
    lon: float


@dataclass
class AddressCheck:
    ok: bool
    normalized: str = ""
    reason: str = ""  # "not_found" | "outside" | "unavailable"


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 3958.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def geocode(address: str) -> GeocodeResult | None:
    """Raises httpx.HTTPError if the geocoder can't be reached."""
    resp = httpx.get(
        CENSUS_URL,
        params={"address": address, "benchmark": "Public_AR_Current", "format": "json"},
        timeout=15,
    )
    resp.raise_for_status()
    matches = resp.json().get("result", {}).get("addressMatches", [])
    if not matches:
        return None
    m = matches[0]
    c = m["addressComponents"]
    street = " ".join(
        part for part in (c.get("preDirection"), c.get("preType"), c.get("streetName"),
                          c.get("suffixType"), c.get("suffixDirection")) if part
    )
    return GeocodeResult(
        matched_address=m["matchedAddress"],
        street=street.upper(),
        lat=m["coordinates"]["y"],
        lon=m["coordinates"]["x"],
    )


@lru_cache
def allowed_streets() -> frozenset[str]:
    path = get_settings().streets_file
    if not path.exists():
        return frozenset()
    data = yaml.safe_load(path.read_text()) or {}
    return frozenset(s.strip().upper() for s in data.get("streets") or [])


def check_address(address: str) -> AddressCheck:
    s = get_settings()
    try:
        g = geocode(address)
    except httpx.HTTPError:
        return AddressCheck(ok=False, reason="unavailable")
    if g is None:
        return AddressCheck(ok=False, reason="not_found")
    dist = haversine_miles(s.clubhouse_lat, s.clubhouse_lon, g.lat, g.lon)
    streets = allowed_streets()
    if dist > s.radius_miles or (streets and g.street not in streets):
        return AddressCheck(ok=False, reason="outside")
    return AddressCheck(ok=True, normalized=g.matched_address)
