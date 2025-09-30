# scrapers/osm_scraper.py
import math
import re
import time
from functools import lru_cache
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import requests
from geopy.geocoders import Nominatim

from utils.cache import load_json_cache, store_json_cache, prune_json_cache

OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.openstreetmap.fr/api/interpreter",
    "https://overpass.osm.ch/api/interpreter",
    "https://overpass.openstreetmap.ru/api/interpreter",
]
UA = {"User-Agent": "LeadScraperV2/1.7 (OSM)"}
CACHE_NAMESPACE = "osm"
CACHE_TTL_SECONDS = 60 * 60 * 24
PRUNE_TTL_SECONDS = CACHE_TTL_SECONDS * 2


@lru_cache(maxsize=128)
def _coords(location: str) -> Optional[Tuple[float, float]]:
    txt = (location or "").strip()
    if "," in txt:
        try:
            lat, lon = map(float, [p.strip() for p in txt.split(",", 1)])
            return (lat, lon)
        except Exception:
            pass
    try:
        geolocator = Nominatim(user_agent="lead-scraper-v2-osm")
        loc = geolocator.geocode(txt, timeout=8)
        if loc:
            return (loc.latitude, loc.longitude)
    except Exception:
        pass
    return None


def _meters_to_lat(delta_m: float) -> float:
    return delta_m / 111_320.0


def _meters_to_lon(delta_m: float, at_lat_deg: float) -> float:
    k = 111_320.0 * max(0.2, math.cos(math.radians(at_lat_deg)))
    return delta_m / k


def _distance_m(lat1, lon1, lat2, lon2) -> float:
    R = 6371000.0
    x = math.radians(lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2.0))
    y = math.radians(lat2 - lat1)
    return math.sqrt(x * x + y * y) * R


def _bbox_for_radius(lat: float, lon: float, radius_m: int) -> Tuple[float, float, float, float]:
    dlat = _meters_to_lat(radius_m)
    dlon = _meters_to_lon(radius_m, lat)
    south, west = lat - dlat, lon - dlon
    north, east = lat + dlat, lon + dlon
    return west, north, east, south  # Nominatim wants left, top, right, bottom


def _tile_centers(lat: float, lon: float, radius_m: int, tile_radius_m: int) -> List[Tuple[float, float]]:
    step_m = int(tile_radius_m * 1.7)
    dlat = _meters_to_lat(step_m)
    dlon = _meters_to_lon(step_m, lat)
    max_dlat = _meters_to_lat(radius_m)
    max_dlon = _meters_to_lon(radius_m, lat)
    centers: List[Tuple[float, float]] = []
    y = -max_dlat
    while y <= max_dlat + 1e-9:
        x = -max_dlon
        while x <= max_dlon + 1e-9:
            cy, cx = lat + y, lon + x
            if _distance_m(lat, lon, cy, cx) <= radius_m * 1.05:
                centers.append((cy, cx))
            x += dlon
        y += dlat
    centers.sort(key=lambda p: _distance_m(lat, lon, p[0], p[1]))
    if not centers or _distance_m(lat, lon, centers[0][0], centers[0][1]) > 100:
        centers.insert(0, (lat, lon))
    return centers[:8]


def _synonyms_for(query: str) -> List[str]:
    q = (query or "").lower()
    toks = [t for t in re.split(r"[^a-z0-9]+", q) if t]
    syn: Set[str] = set()
    if "roof" in q:
        syn |= {"roof", "roofer", "roofers", "roofing", "roofing contractor", "roof repairs", "flat roof"}
    syn |= set(toks)
    return [s for s in syn if s]


def _q_trade(lat: float, lon: float, r_m: int, trade_regex: str) -> str:
    return f"""
    [out:json][timeout:12];
    (
      node["craft"~"{trade_regex}", i](around:{r_m},{lat},{lon});
      way["craft"~"{trade_regex}", i](around:{r_m},{lat},{lon});
      node["shop"~"{trade_regex}", i](around:{r_m},{lat},{lon});
      way["shop"~"{trade_regex}", i](around:{r_m},{lat},{lon});
      node["office"="company"]["name"~"{trade_regex}", i](around:{r_m},{lat},{lon});
      way["office"="company"]["name"~"{trade_regex}", i](around:{r_m},{lat},{lon});
    );
    out center tags;
    """


def _q_name(lat: float, lon: float, r_m: int, name_regex: str) -> str:
    return f"""
    [out:json][timeout:10];
    (
      node["name"~"{name_regex}", i](around:{r_m},{lat},{lon});
      way["name"~"{name_regex}", i](around:{r_m},{lat},{lon});
      relation["name"~"{name_regex}", i](around:{r_m},{lat},{lon});
    );
    out center tags;
    """


def _call_overpass(query: str, endpoint_idx: int, status_cb: Callable[[str], None]) -> Optional[Dict[str, Any]]:
    order = list(range(len(OVERPASS_ENDPOINTS)))
    order = order[endpoint_idx % len(order):] + order[:endpoint_idx % len(order)]
    for i, idx in enumerate(order):
        url = OVERPASS_ENDPOINTS[idx]
        try:
            r = requests.post(url, data={"data": query}, timeout=14, headers=UA)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            status_cb(f"[OSM] HTTP error on {url}: {e}")
            time.sleep(0.25 + 0.2 * i)
            continue
    status_cb("[OSM] All mirrors failed for this sub-query.")
    return None


def _normalize(data: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    leads: List[Dict[str, Any]] = []
    if not data:
        return leads
    for el in data.get("elements", []):
        tags = el.get("tags") or {}
        name = tags.get("name") or ""
        if not name:
            continue
        lat2 = el.get("lat") or (el.get("center") or {}).get("lat")
        lon2 = el.get("lon") or (el.get("center") or {}).get("lon")
        if lat2 is None or lon2 is None:
            continue
        addr_parts = [tags.get(k, "") for k in ("addr:housenumber", "addr:street", "addr:city", "addr:postcode", "addr:country")]
        address = ", ".join([p for p in addr_parts if p])
        website = tags.get("website") or tags.get("contact:website") or ""
        phones = [p for p in [tags.get("phone"), tags.get("contact:phone")] if p]
        emails = [e for e in [tags.get("email"), tags.get("contact:email")] if e]
        leads.append({
            "source": "OSM",
            "name": name,
            "address": address,
            "lat": lat2,
            "lon": lon2,
            "website": website,
            "phones": phones,
            "emails": emails,
        })
    return leads


def _dedupe(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen: Set[str] = set()
    out: List[Dict[str, Any]] = []
    for r in rows:
        try:
            k = f"{(r.get('name') or '').lower()}|{round(float(r.get('lat', 0)), 6)}|{round(float(r.get('lon', 0)), 6)}"
        except Exception:
            k = (r.get('name') or '').lower()
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def _nominatim_search(query: str, lat: float, lon: float, radius_m: int, status_cb: Callable[[str], None]) -> List[Dict[str, Any]]:
    left, top, right, bottom = _bbox_for_radius(lat, lon, radius_m)
    terms = _synonyms_for(query) or ["roofing", "roofer"]
    q_text = " ".join([t for t in terms if len(t) >= 4][:3]) or "roofing"
    params = {
        "q": q_text,
        "format": "jsonv2",
        "bounded": 1,
        "viewbox": f"{left},{top},{right},{bottom}",
        "limit": 60,
        "addressdetails": 1,
        "extratags": 1,
        "accept-language": "en",
        "email": "contact@leadprospector.local"
    }
    rows: List[Dict[str, Any]] = []
    try:
        r = requests.get("https://nominatim.openstreetmap.org/search", params=params, headers=UA, timeout=12)
        r.raise_for_status()
        data = r.json() or []
        for it in data:
            name = it.get("name") or (it.get("display_name") or "").split(",")[0]
            lat2 = it.get("lat"); lon2 = it.get("lon")
            if not (name and lat2 and lon2):
                continue
            cls = (it.get("class") or "").lower()
            typ = (it.get("type") or "").lower()
            if not any(tok in (cls + " " + typ) for tok in ["shop", "craft", "office", "amenity"]):
                if not re.search(r"\broof|roofer|roofing\b", name, re.I):
                    continue
            tags = it.get("extratags") or {}
            rows.append({
                "source": "OSM",
                "name": name,
                "address": it.get("display_name") or "",
                "lat": float(lat2),
                "lon": float(lon2),
                "website": tags.get("website") or tags.get("contact:website") or "",
                "phones": [p for p in [tags.get("phone"), tags.get("contact:phone")] if p],
                "emails": [e for e in [tags.get("email"), tags.get("contact:email")] if e],
            })
        status_cb(f"[OSM Fallback] Nominatim returned {len(rows)} places.")
    except Exception as e:
        status_cb(f"[OSM Fallback] Nominatim error: {e}")
    return rows


def search_osm(
    query: str,
    location: str,
    radius_m: int,
    status_cb: Callable[[str], None] = lambda s: None,
    yield_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    stop_evt=None,
) -> List[Dict[str, Any]]:
    pos = _coords(location or "")
    if not pos:
        status_cb("[OSM] Geocoding failed.")
        return []

    lat, lon = pos
    miles = int(radius_m / 1609.344)
    status_cb(f"[OSM] Searching '{query}' within {miles} miles...")

    try:
        prune_json_cache(CACHE_NAMESPACE, PRUNE_TTL_SECONDS)
    except Exception:
        pass

    cache_key = {
        "query": (query or "").strip().lower(),
        "lat": round(lat, 4),
        "lon": round(lon, 4),
        "radius_m": int(radius_m),
    }
    cached_rows = load_json_cache(CACHE_NAMESPACE, cache_key, CACHE_TTL_SECONDS)
    if cached_rows:
        status_cb(f"[OSM] Cache hit — returning {len(cached_rows)} cached places.")
        leads = [dict(row) for row in cached_rows if isinstance(row, dict)]
        if yield_cb:
            for lead in leads:
                if stop_evt and stop_evt.is_set():
                    break
                try:
                    yield_cb(dict(lead))
                except Exception:
                    pass
        return leads

    # Time-box Overpass
    deadline_s = time.time() + 8.0
    tile_r = min(3000, max(1500, int(radius_m / 2)))
    centers = _tile_centers(lat, lon, radius_m, tile_r)

    terms = _synonyms_for(query)
    trade_regex = "roofer|roof|roofing" if any("roof" in t for t in terms) else "|".join([re.escape(t) for t in terms[:5]]) or "contractor"
    name_regex = "|".join([re.escape(t) for t in terms if len(t) >= 4]) or re.escape((query or "").strip() or "roof")

    all_rows: List[Dict[str, Any]] = []
    overpass_hits = 0

    for i, (cy, cx) in enumerate(centers, start=1):
        if stop_evt and stop_evt.is_set():
            break
        if time.time() > deadline_s:
            status_cb("[OSM] Time budget exceeded; switching to fallback.")
            break

        data1 = _call_overpass(_q_trade(cy, cx, tile_r, trade_regex), i - 1, status_cb)
        r1 = _normalize(data1)
        if r1:
            overpass_hits += 1
            for L in r1:
                if stop_evt and stop_evt.is_set():
                    break
                all_rows.append(L)
                if yield_cb:
                    try:
                        yield_cb(L)
                    except Exception:
                        pass
        status_cb(f"[OSM] Tile {i}/{len(centers)} (trade) → {len(r1)}")

        if stop_evt and stop_evt.is_set():
            break
        if time.time() > deadline_s:
            status_cb("[OSM] Time budget exceeded; switching to fallback.")
            break

        data2 = _call_overpass(_q_name(cy, cx, tile_r, name_regex), i, status_cb)
        r2 = _normalize(data2)
        if r2:
            overpass_hits += 1
            for L in r2:
                if stop_evt and stop_evt.is_set():
                    break
                all_rows.append(L)
                if yield_cb:
                    try:
                        yield_cb(L)
                    except Exception:
                        pass
        status_cb(f"[OSM] Tile {i}/{len(centers)} (name) → {len(r2)}")

        if i >= 3 and overpass_hits == 0:
            status_cb("[OSM] Overpass unresponsive; switching to fallback.")
            break

        time.sleep(0.2)

    leads = _dedupe(all_rows)
    if (stop_evt and stop_evt.is_set()):
        return leads

    if len(leads) < 3:
        more = _nominatim_search(query, lat, lon, radius_m, status_cb)
        if more:
            for L in more:
                if stop_evt and stop_evt.is_set():
                    break
                leads.append(L)
                if yield_cb:
                    try:
                        yield_cb(L)
                    except Exception:
                        pass

    if not leads:
        status_cb("[OSM] No mapped results in OSM for this radius.")
    else:
        status_cb(f"[OSM] Found {len(leads)} places.")
        try:
            store_json_cache(CACHE_NAMESPACE, cache_key, leads)
        except Exception:
            pass
    return leads
