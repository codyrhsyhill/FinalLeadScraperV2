# controllers/scraper_main.py
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, Any, List, Callable, Optional

from utils.config import load_config
from utils.dedupe import merge_duplicates
from scrapers.osm_scraper import search_osm
from scrapers.google_scraper import search_google
from scrapers.website_scanner import scan_site


def _basic_score(lead: Dict[str, Any], query_text: str = "") -> Dict[str, Any]:
    """Fallback scoring used when the profile-aware ranker is unavailable."""

    score = 0
    if lead.get("source") == "GOOGLE":
        score += 1
    if lead.get("website"):
        score += 2
    emails = lead.get("emails") or []
    phones = lead.get("phones") or []
    score += min(3, len(emails))
    score += min(2, len(phones))
    if lead.get("owner_verified"):
        score += 3
    elif lead.get("owner"):
        score += 1

    q = (query_text or "").lower()
    name = (lead.get("name") or "").lower()
    if q and any(tok and tok in name for tok in q.split()):
        score += 1

    if score >= 6:
        band, stars = "HOT", "★★★★★"
    elif score >= 3:
        band, stars = "WARM", "★★★☆☆"
    else:
        band, stars = "COLD", "★☆☆☆☆"

    service_score = 35
    if lead.get("website"):
        service_score += 18
    service_score += min(24, len(emails) * 8)
    service_score += min(18, len(phones) * 6)
    if lead.get("owner"):
        service_score += 10
    if lead.get("status") not in (None, "", "Fetching details..."):
        service_score += 4

    service_score = max(5, min(100, service_score))
    if service_score >= 70:
        fit_label = "High"
    elif service_score >= 45:
        fit_label = "Medium"
    else:
        fit_label = "Low"

    lead["score"] = score
    lead["priority_band"] = band
    lead["priority"] = stars
    lead["service_fit_score"] = service_score
    lead["service_fit_label"] = fit_label
    return lead


class _BasicRanker:
    """Drop-in replacement if the profile-driven ranker cannot be loaded."""

    def refresh(self) -> None:
        pass

    def rank(self, lead: Dict[str, Any], query_text: str = "") -> Dict[str, Any]:
        return _basic_score(lead, query_text)

    def record_feedback(self, lead: Dict[str, Any], rating: int, note: str = "") -> None:
        return None


try:  # pragma: no cover - import guarded for end-user robustness
    from ai.lead_ranker import LeadRanker as _ProfileRanker
    _RANKER_IMPORT_ERROR: Optional[Exception] = None
except Exception as exc:  # pragma: no cover - executed when dependencies missing
    _ProfileRanker = _BasicRanker  # type: ignore[assignment]
    _RANKER_IMPORT_ERROR = exc
else:
    _RANKER_IMPORT_ERROR = None

try:
    from scrapers.web_fallback_scraper import search_open_web  # type: ignore
except Exception:  # pragma: no cover - fallback stub for missing deps
    def search_open_web(*args, **kwargs):
        status_cb = kwargs.get("status_cb") or (lambda *_: None)
        status_cb("[WEB] Fallback scraper unavailable (missing dependencies).")
        return []

_M_TO_MILES = 1 / 1609.344


class ScraperController:
    def __init__(
        self,
        status_cb: Callable[[str], None] = lambda s: None,
        on_lead: Callable[[Dict[str, Any]], None] = lambda L: None,
        on_done: Callable[[], None] = lambda: None,
        progress_cb: Callable[[int, str], None] = lambda p, s: None,
        asset_cb: Optional[Callable[[Dict[str, Any], str, int], Dict[str, Any]]] = None,
    ):
        self.status = status_cb
        self.on_lead = on_lead
        self.on_done = on_done
        self.progress = progress_cb
        self._asset_cb = asset_cb
        self._stop_evt = threading.Event()
        self.cfg = load_config()
        self._fallback_ranker = _BasicRanker()
        try:
            self.ranker = _ProfileRanker()
        except Exception as exc:  # pragma: no cover - runtime guard for user envs
            self.status(f"[RANKER] Failed to initialise profile ranker: {exc} — using basic scoring.")
            self.ranker = _BasicRanker()
            self._ranker_failed = True
        else:
            self._ranker_failed = isinstance(self.ranker, _BasicRanker)
            if _RANKER_IMPORT_ERROR is not None:
                if self._ranker_failed:
                    self.status(f"[RANKER] Profile ranker unavailable ({_RANKER_IMPORT_ERROR}); using basic scoring.")
                else:
                    self.status(f"[RANKER] Profile-aware scoring ready.")

    def _rank_lead(self, lead: Dict[str, Any], query_text: str) -> Dict[str, Any]:
        if not lead:
            return lead
        if self._ranker_failed:
            return self._fallback_ranker.rank(lead, query_text)
        try:
            return self.ranker.rank(lead, query_text)
        except Exception as exc:  # pragma: no cover - defensive user env guard
            if not self._ranker_failed:
                self._ranker_failed = True
                self.status(f"[RANKER] Error '{exc}'. Reverting to basic scoring for this run.")
            return self._fallback_ranker.rank(lead, query_text)

    def record_feedback(self, lead: Dict[str, Any], rating: int, note: str = "") -> None:
        try:
            if hasattr(self.ranker, "record_feedback"):
                self.ranker.record_feedback(lead, rating, note)
        except Exception as exc:
            self.status(f"[RANKER] feedback error: {exc}")

    def stop(self):
        self._stop_evt.set()
        self.status("[SCRAPER] Stop requested.")

    def start(self, query: str, location: str, radius_m: int, use_osm: bool, use_google: bool):
        try:
            self._run(query, location, radius_m, use_osm, use_google)
        except Exception as e:
            self.status(f"[SCRAPER FATAL] {e}")
            try:
                self.on_done()
            except Exception:
                pass

    def _yield_partial(self, L: Dict[str, Any], query_text: str):
        if self._stop_evt.is_set():
            return
        L0 = dict(L)
        L0.setdefault("status", "Fetching details...")
        L0["partial"] = True
        self._rank_lead(L0, query_text)
        try:
            self.on_lead(L0)
        except Exception:
            pass

    def _run(self, query: str, location: str, radius_m: int, use_osm: bool, use_google: bool):
        self._stop_evt.clear()
        if not self._ranker_failed:
            try:
                self.ranker.refresh()
            except Exception as exc:  # pragma: no cover - defensive
                self._ranker_failed = True
                self.status(f"[RANKER] Refresh failed: {exc}. Using basic scoring instead.")
        miles = max(1, int(radius_m * _M_TO_MILES))
        self.status(f"Scrape start: '{query}' @ '{location}' within {miles} miles")
        self.progress(5, "Starting...")

        leads: List[Dict[str, Any]] = []
        fetch_targets = []
        if use_osm:
            fetch_targets.append(("OSM", search_osm, {}))
        if use_google:
            key = (self.cfg.get("google_api_key") or "").strip()
            fetch_targets.append(("GOOGLE", search_google, {"api_key": key}))

        if not fetch_targets:
            self.status("[SCRAPER] No sources selected.")
            self.progress(100, "Done")
            self.on_done()
            return

        # --- 1) Fetch in parallel with per-lead streaming ---
        self.progress(10, "Fetching sources...")
        with ThreadPoolExecutor(max_workers=len(fetch_targets)) as pool:
            fut_map = {}
            for name, fn, extra in fetch_targets:
                if name == "OSM":
                    fut = pool.submit(
                        fn,
                        query,
                        location,
                        radius_m,
                        self.status,
                        lambda L, q=query: self._yield_partial(L, q),
                        self._stop_evt,
                    )
                else:
                    fut = pool.submit(
                        fn,
                        query,
                        location,
                        radius_m,
                        extra.get("api_key", ""),
                        self.status,
                        lambda L, q=query: self._yield_partial(L, q),
                        self._stop_evt,
                    )
                fut_map[fut] = name

            finished = 0
            total = len(fut_map) or 1
            for fut in as_completed(fut_map):
                name = fut_map[fut]
                if self._stop_evt.is_set():
                    break

                chunk: List[Dict[str, Any]] = []
                try:
                    chunk = fut.result() or []
                except Exception as e:
                    self.status(f"[{name}] ERROR: {e}")

                if not chunk:
                    self.status(f"[{name}] returned 0 rows.")
                else:
                    self.status(f"[{name}] returned {len(chunk)} rows.")
                    leads.extend(chunk)

                finished += 1
                pct = 10 + int(35 * (finished / total))
                self.progress(min(pct, 45), f"Fetched {name}")

            if self._stop_evt.is_set():
                for fut in fut_map:
                    fut.cancel()

        if not leads and not self._stop_evt.is_set():
            self.status("[SCRAPER] Primary sources returned nothing; invoking open web fallback.")
            try:
                web_rows = search_open_web(
                    query,
                    location,
                    radius_m,
                    status_cb=self.status,
                    yield_cb=lambda L: self._yield_partial(L, query),
                    stop_evt=self._stop_evt,
                )
                if web_rows:
                    leads.extend(web_rows)
            except Exception as exc:
                self.status(f"[WEB] Fallback error: {exc}")

        if self._stop_evt.is_set():
            self.status("Stopped.")
            self.on_done()
            return

        # --- 2) Merge & dedupe (rows already streaming) ---
        self.status("Merging & deduping...")
        self.progress(50, "Merging & deduping")
        merged = merge_duplicates(leads) if leads else []
        if not merged and leads:
            merged = leads

        # Publish merged rows (update in place) before enrichment
        self.progress(60, f"Publishing {len(merged)} leads")
        for L in merged:
            if self._stop_evt.is_set():
                break
            L0 = dict(L)
            L0["partial"] = True
            self._rank_lead(L0, query)
            try:
                self.on_lead(L0)
            except Exception:
                pass

        if self._stop_evt.is_set():
            self.status("Stopped.")
            self.on_done()
            return

        # --- 3) Enrich concurrently; stream updates ---
        self.status("Enriching websites...")
        n = max(1, len(merged))
        base = 65
        rng = 30
        done = 0

        def _enrich_one(L: Dict[str, Any]) -> Dict[str, Any]:
            if self._stop_evt.is_set():
                return L
            site = (L.get("website") or "").strip()
            info = scan_site(site) if site and not self._stop_evt.is_set() else {
                "emails": [],
                "phones": [],
                "owner": "",
                "owner_verified": False,
            }

            if info.get("emails"):
                L["emails"] = sorted({*(L.get("emails") or []), *info["emails"]})
            if info.get("phones"):
                L["phones"] = sorted({*(L.get("phones") or []), *info["phones"]})
            if info.get("owner") and not L.get("owner"):
                L["owner"] = info["owner"]
            if info.get("owner_verified"):
                L["owner_verified"] = True

            if not L.get("status") or L.get("status") == "Fetching details...":
                L["status"] = "New"

            self._rank_lead(L, query)

            if "owner_confidence" not in L:
                L["owner_confidence"] = 0.0

            if self._asset_cb:
                try:
                    assets = self._asset_cb(dict(L), query, int(L.get("user_rating", 0) or 0))
                except Exception as exc:
                    self.status(f"[ASSETS] {exc}")
                    assets = {}
                if assets:
                    if assets.get("owner") and not L.get("owner"):
                        L["owner"] = assets.get("owner")
                    if assets.get("owner_verified"):
                        L["owner_verified"] = True
                    try:
                        L["owner_confidence"] = float(assets.get("owner_confidence", 0.0))
                    except Exception:
                        L["owner_confidence"] = 0.0
                    if assets.get("openers"):
                        if isinstance(assets.get("openers"), (list, tuple, set)):
                            fresh_openers = [o for o in assets.get("openers") if o]
                        else:
                            fresh_openers = [assets.get("openers")]
                        merged_openers = list(dict.fromkeys((L.get("openers") or []) + fresh_openers))
                        L["openers"] = merged_openers[:5]
                    if assets.get("pain_points"):
                        if isinstance(assets.get("pain_points"), (list, tuple, set)):
                            fresh_pains = [p for p in assets.get("pain_points") if p]
                        else:
                            fresh_pains = [assets.get("pain_points")]
                        merged_pains = list(dict.fromkeys((L.get("pain_points") or []) + fresh_pains))
                        L["pain_points"] = merged_pains[:5]
                    if assets.get("call_script"):
                        L["call_script"] = assets.get("call_script")

            if "openers" not in L or not L.get("openers"):
                L["openers"] = [
                    f"Quick one — noticed local visibility gaps for {L.get('name','your business')}. Worth a 2-min idea?",
                    f"We help trades in {L.get('address','town')} turn missed calls into booked jobs. Share a 10-sec plan?",
                    "Mapped 3 funnel fixes last night — can I run you through them?",
                ]
            if "call_script" not in L or not L.get("call_script"):
                L["call_script"] = "Intro → cite quick win → ask for next step (audit/meeting)."
            if "pain_points" not in L or not L.get("pain_points"):
                L["pain_points"] = [
                    "Website could convert more leads with clearer CTA",
                    "Ads/SEO presence seems under-leveraged versus local rivals",
                    "Few proof assets online — easy win for trust",
                ]

            openers_list = L.get("openers") or []
            if not isinstance(openers_list, list):
                openers_list = [openers_list] if openers_list else []
            L["openers"] = [o for o in list(dict.fromkeys(openers_list)) if o][:5]

            pain_list = L.get("pain_points") or []
            if not isinstance(pain_list, list):
                pain_list = [pain_list] if pain_list else []
            L["pain_points"] = [p for p in list(dict.fromkeys(pain_list)) if p][:5]

            L["seen"] = L.get("seen", False)
            L["partial"] = False
            return L

        with ThreadPoolExecutor(max_workers=min(8, len(merged) or 1)) as pool:
            fut_map = {pool.submit(_enrich_one, L): L for L in merged}
            for fut in as_completed(fut_map):
                if self._stop_evt.is_set():
                    break
                try:
                    full = fut.result()
                    self.on_lead(full)  # update in place
                except Exception as e:
                    self.status(f"[ENRICH ERROR] {e}")
                done += 1
                pct = base + int(rng * (done / n))
                self.progress(min(pct, 95), f"Enriching ({done}/{n})")

        self.progress(100, "Done")
        self.status("Scrape complete.")
        try:
            self.on_done()
        except Exception:
            pass
