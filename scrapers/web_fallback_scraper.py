"""DuckDuckGo-backed open web fallback scraper."""
from __future__ import annotations

import re
import time
from typing import Any, Callable, Dict, Iterable, List, Optional
from urllib.parse import urlencode

import requests
from bs4 import BeautifulSoup

from utils.cache import load_json_cache, store_json_cache
from utils.geocode import geocode_location

USER_AGENT = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    )
}
SEARCH_ENDPOINT = "https://html.duckduckgo.com/html/"
CACHE_NAMESPACE = "web_fallback"
CACHE_TTL_SECONDS = 6 * 60 * 60  # 6 hours
MAX_RESULTS = 12


def _normalise_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _extract_results(html: str) -> Iterable[Dict[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    for block in soup.select("div.result"):
        title_el = block.select_one("a.result__a")
        if not title_el:
            continue
        name = _normalise_whitespace(title_el.get_text(" ", strip=True))
        href = title_el.get("href", "")
        snippet_el = block.select_one("a.result__snippet") or block.select_one(
            "div.result__snippet"
        )
        snippet = (
            _normalise_whitespace(snippet_el.get_text(" ", strip=True))
            if snippet_el
            else ""
        )

        yield {
            "name": name,
            "website": href,
            "summary": snippet,
        }


def _geocode_business(name: str, location: str, summary: str) -> Optional[Dict[str, float]]:
    """Return latitude/longitude for the business if we can infer it."""
    candidates = [
        f"{name} {location}".strip(),
        summary,
        location,
    ]
    for text in candidates:
        if not text:
            continue
        pos = geocode_location(text)
        if pos:
            lat, lon = pos
            return {"lat": lat, "lon": lon}
    return None


def search_open_web(
    query: str,
    location: str,
    radius_m: int,
    status_cb: Callable[[str], None] = lambda s: None,
    yield_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    stop_evt=None,
) -> List[Dict[str, Any]]:
    """Search the open web for likely businesses."""

    term = " ".join(part for part in [query, location] if part).strip()
    if not term:
        return []

    cache_key = {
        "term": term.lower(),
        "radius": int(radius_m or 0),
    }
    cached = load_json_cache(CACHE_NAMESPACE, cache_key, CACHE_TTL_SECONDS)
    if cached:
        status_cb(f"[WEB] Cache hit → {len(cached)} leads")
        leads: List[Dict[str, Any]] = []
        for lead in cached:
            if stop_evt and stop_evt.is_set():
                break
            lead_dict = dict(lead)
            leads.append(lead_dict)
            if yield_cb:
                try:
                    yield_cb(dict(lead_dict))
                except Exception:
                    pass
        return leads

    status_cb(f"[WEB] Searching DuckDuckGo for '{term}'")
    params = urlencode({"q": term})
    try:
        response = requests.get(
            f"{SEARCH_ENDPOINT}?{params}",
            headers=USER_AGENT,
            timeout=20,
        )
        response.raise_for_status()
    except Exception as exc:
        status_cb(f"[WEB] HTTP error: {exc}")
        return []

    leads: List[Dict[str, Any]] = []
    for idx, meta in enumerate(_extract_results(response.text)):
        if stop_evt and stop_evt.is_set():
            break
        if idx >= MAX_RESULTS:
            break

        name = meta.get("name")
        if not name:
            continue

        lead: Dict[str, Any] = {
            "source": "WEB",
            "name": name,
            "address": meta.get("summary", ""),
            "website": meta.get("website", ""),
            "emails": [],
            "phones": [],
            "status": "New",
            "priority": "★☆☆☆☆",
            "priority_band": "COLD",
            "summary": meta.get("summary", ""),
        }

        geo = _geocode_business(name, location, meta.get("summary", ""))
        if geo:
            lead.update(geo)

        leads.append(lead)
        if yield_cb:
            try:
                yield_cb(dict(lead))
            except Exception:
                pass

        time.sleep(0.2)

    if leads:
        status_cb(f"[WEB] Fallback discovered {len(leads)} leads")
        try:
            store_json_cache(CACHE_NAMESPACE, cache_key, leads)
        except Exception:
            pass
    else:
        status_cb("[WEB] No leads discovered from open web fallback")

    return leads
