"""Profile-aware lead ranking and fit scoring helpers."""
from __future__ import annotations

import math
import re
from typing import Any, Dict, Iterable, List, Sequence

from ai.profile_engine import build_profile
from ai.training_store import TrainingStore


_STOPWORDS = {
    "the",
    "and",
    "for",
    "with",
    "your",
    "local",
    "services",
    "service",
    "limited",
    "ltd",
    "inc",
    "llc",
    "co",
    "company",
    "group",
    "incorporated",
    "solutions",
    "marketing",
    "media",
    "agency",
}


def _tokenise(text: str) -> List[str]:
    parts = re.findall(r"[A-Za-z0-9]+", (text or "").lower())
    return [p for p in parts if p and p not in _STOPWORDS]


def _unique(seq: Iterable[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for item in seq:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _text_from_lead(lead: Dict[str, Any], extra: Sequence[str] = ()) -> str:
    fields = [
        lead.get("name", ""),
        lead.get("address", ""),
        " ".join(lead.get("categories", []) or []),
        lead.get("website", ""),
    ]
    fields.extend(extra)
    return " ".join([f for f in fields if f]).lower()


class LeadRanker:
    """Deterministic ranking that adapts to the user's training profile."""

    def __init__(self) -> None:
        self.store = TrainingStore()
        self.profile: Dict[str, Any] = {}
        self.summary: str = ""
        self.service_keywords: List[str] = []
        self.icp_keywords: List[str] = []
        self.geo_keywords: List[str] = []
        self.keyword_weights: Dict[str, float] = {}
        self._avg_feedback: float = 0.0
        self.refresh()

    def refresh(self) -> None:
        try:
            notes = self.store.get_notes()
        except Exception:
            notes = ""

        try:
            profile = self.store.get_profile()
        except Exception:
            profile = {}

        try:
            profile = profile or build_profile(notes or "")
        except Exception:
            profile = build_profile("")

        self.profile = profile

        try:
            summary = self.store.get_summary()
        except Exception:
            summary = ""
        self.summary = summary or ""

        services_blob = " ".join([profile.get("services", ""), self.summary])
        icp_blob = profile.get("icp", "")
        geo_blob = profile.get("geo", "")

        self.service_keywords = _unique(_tokenise(services_blob) or _tokenise(notes or ""))
        self.icp_keywords = _unique(_tokenise(icp_blob))
        self.geo_keywords = _unique(_tokenise(geo_blob))

        # Feedback-driven keyword weighting
        feedback = []
        try:
            feedback = self.store.get_feedback()
        except Exception:
            feedback = []
        weights: Dict[str, float] = {}
        total_rating = 0.0
        for entry in feedback:
            rating = float(entry.get("rating", 0))
            total_rating += rating
            for token in entry.get("tokens", []) or []:
                if token:
                    weights[token] = weights.get(token, 0.0) + rating
        self.keyword_weights = {tok: weight for tok, weight in weights.items() if abs(weight) >= 1.0}
        self._avg_feedback = total_rating / max(1.0, float(len(feedback))) if feedback else 0.0

    # ------------------------------------------------------------------
    def rank(self, lead: Dict[str, Any], query_text: str = "") -> Dict[str, Any]:
        """Mutate ``lead`` with score, band, and service-fit metadata."""

        base_score = self._base_score(lead, query_text)
        service_fit = self._service_fit_score(lead, query_text)
        tokens = set(_tokenise(_text_from_lead(lead, [query_text])))

        weight_bonus = sum(self.keyword_weights.get(tok, 0.0) for tok in tokens)
        adaptive_bonus = int(round(weight_bonus / 2.0)) if weight_bonus else 0
        fit_bonus = 0
        if service_fit >= 35:
            fit_bonus = min(5, int((service_fit - 35) / 12))
        score = base_score + fit_bonus + adaptive_bonus
        score = max(1, min(10, score))

        if self._avg_feedback:
            service_fit = int(min(100, service_fit + math.tanh(self._avg_feedback / 5.0) * 10))

        if score >= 8:
            band = "HOT"; stars = "★★★★★"
        elif score >= 5:
            band = "WARM"; stars = "★★★☆☆"
        else:
            band = "COLD"; stars = "★☆☆☆☆"

        lead["score"] = score
        lead["priority_band"] = band
        lead["priority"] = stars
        lead["service_fit_score"] = service_fit
        lead["service_fit_label"] = self._fit_label(service_fit)
        lead["training_profile"] = dict(self.profile)
        lead["feedback_tokens"] = sorted(tokens)
        return lead

    # ------------------------------------------------------------------
    def record_feedback(self, lead: Dict[str, Any], rating: int, note: str = "") -> None:
        """Persist feedback and refresh adaptive weights."""
        try:
            tokens = self._feedback_tokens(lead)
            signature = f"{(lead.get('name') or '').strip().lower()}|{(lead.get('address') or '').strip().lower()}"
            meta = {
                "source": lead.get("source"),
                "website": lead.get("website", ""),
                "rating_note": note or "",
            }
            self.store.add_feedback(signature, rating, tokens, meta)
        finally:
            self.refresh()

    # ------------------------------------------------------------------
    def _feedback_tokens(self, lead: Dict[str, Any]) -> List[str]:
        base = _text_from_lead(lead, [lead.get("status", ""), lead.get("priority_band", "")])
        tokens = _tokenise(base)
        categories = lead.get("categories") or []
        if categories:
            tokens.extend(_tokenise(" ".join(categories)))
        return _unique(tokens)

    def _base_score(self, lead: Dict[str, Any], query_text: str) -> int:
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

        owner_conf = float(lead.get("owner_confidence") or 0.0)
        if owner_conf >= 0.6:
            score += 2
        elif owner_conf >= 0.3:
            score += 1

        q_tokens = set(_tokenise(query_text))
        if q_tokens and q_tokens.intersection(_tokenise(lead.get("name", ""))):
            score += 1
        return score

    def _service_fit_score(self, lead: Dict[str, Any], query_text: str) -> int:
        text = _text_from_lead(lead, [query_text])
        tokens = set(_tokenise(text))

        service_hits = self._count_hits(tokens, self.service_keywords)
        icp_hits = self._count_hits(tokens, self.icp_keywords)
        geo_hits = self._count_hits(tokens, self.geo_keywords)

        credibility = 0
        if lead.get("website"):
            credibility += 12
        if lead.get("emails"):
            credibility += min(18, len(lead.get("emails") or []) * 9)
        if lead.get("phones"):
            credibility += min(12, len(lead.get("phones") or []) * 6)

        completeness = 6 if lead.get("owner") else 0
        completeness += 4 if lead.get("status") not in (None, "", "Fetching details...") else 0
        owner_conf = float(lead.get("owner_confidence") or 0.0)
        completeness += int(owner_conf * 15)

        base = 30 if self.service_keywords else 25
        score = base + service_hits * 12 + icp_hits * 8 + geo_hits * 6 + credibility + completeness
        return max(5, min(100, score))

    @staticmethod
    def _count_hits(tokens: Iterable[str], keywords: Sequence[str]) -> int:
        if not keywords:
            return 0
        hits = 0
        token_set = set(tokens)
        for kw in keywords:
            if kw and kw in token_set:
                hits += 1
        return hits

    @staticmethod
    def _fit_label(score: int) -> str:
        if score >= 70:
            return "High"
        if score >= 45:
            return "Medium"
        return "Low"
