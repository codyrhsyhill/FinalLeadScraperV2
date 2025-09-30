# controllers/chat_controller.py
import hashlib
import json
import threading
import textwrap
from typing import Callable, Dict, Any

from ai.chat_agent import ChatAgent
from ai.training_store import TrainingStore
from ai.profile_engine import build_profile


class ChatController:
    def __init__(self, status_cb: Callable[[str], None] = lambda s: None):
        self.status = status_cb
        self.agent = ChatAgent(status_cb=self.status)
        self.store = TrainingStore()
        self._assets_lock = threading.Lock()

    # ------------------------------------------------------------------
    def train(self, notes: str) -> str:
        """Persist notes, build a structured profile, and summarize."""
        existing = self.store.get_notes()
        cleaned = (notes or "").strip()
        combined = existing.strip()
        if cleaned:
            if combined and cleaned.lower() not in combined.lower():
                combined = f"{combined}\n\n{cleaned}"
            elif not combined:
                combined = cleaned
        self.store.set_notes(combined)

        profile = build_profile(combined or "")
        self.store.set_profile(profile)
        try:
            summary = self.agent.summarize_notes(combined or "")
            if not summary.strip():
                summary = self._local_summary(profile)
        except Exception as e:
            self.status(f"[CHAT] summarize failed: {e}")
            summary = self._local_summary(profile)
        self.store.set_summary(summary)
        return "Training saved. Profile learned and summarized."

    def summary(self) -> str:
        s = self.store.get_summary()
        if s:
            return s
        profile = self.store.get_profile() or build_profile(self.store.get_notes() or "")
        s = self._local_summary(profile)
        self.store.set_summary(s)
        return s

    def ask(self, prompt: str) -> str:
        """Use provider if available; otherwise profile-aware offline plan/snippets."""
        profile = self.store.get_profile() or build_profile(self.store.get_notes() or "")
        enriched_prompt = self._inject_profile(prompt, profile, self.store.get_interactions(n=5))
        try:
            reply = self.agent.ask(enriched_prompt)
            if reply and reply.strip():
                self.store.log_interaction(prompt, reply)
                return reply
        except Exception as e:
            self.status(f"[CHAT ERROR] {e}")
        reply = self._offline_answer(prompt, profile, self.store.get_summary() or "")
        self.store.log_interaction(prompt, reply)
        return reply

    def get_notes(self) -> str:
        return self.store.get_notes()

    # ------------------------------------------------------------------
    def generate_assets(self, lead: Dict[str, Any], query: str = "", rating_hint: int = 0) -> Dict[str, Any]:
        """Generate pain points, openers, and call script for a lead."""
        profile = self.store.get_profile() or build_profile(self.store.get_notes() or "")
        summary = self.store.get_summary() or self._local_summary(profile)

        payload = {
            "brand_profile": profile,
            "training_summary": summary,
            "lead": {
                "name": lead.get("name"),
                "address": lead.get("address"),
                "website": lead.get("website"),
                "emails": lead.get("emails", []),
                "phones": lead.get("phones", []),
                "status": lead.get("status"),
                "owner": lead.get("owner"),
                "owner_verified": lead.get("owner_verified"),
                "source": lead.get("source"),
                "score": lead.get("score"),
            },
            "query": query,
            "rating_hint": rating_hint,
        }

        prompt = textwrap.dedent(
            """
            You are an SDR assistant helping a lead generation agency. You are given
            structured JSON describing the agency profile and a prospective lead.
            Return a compact JSON object with the following keys:
              - owner_name: the best owner/contact name from the provided data only ("" if unknown).
              - owner_confidence: float 0-1 estimating certainty that owner_name is correct.
              - pain_points: array of up to 3 short bullets tailored to the lead.
              - openers: array of up to 3 first-touch openers (email/call) referencing specifics.
              - call_script: a 2-3 step outline (single string) for a cold call.
            Do NOT fabricate details. If data lacks owner info, use "" and confidence 0.2.
            Output valid JSON only, no commentary.
            """
        ).strip()

        context_blob = json.dumps(payload, ensure_ascii=False, indent=2)
        full_prompt = f"{prompt}\nContext:\n{context_blob}"

        generated: Dict[str, Any] = {}
        reply = ""
        try:
            with self._assets_lock:
                reply = self.agent.ask(full_prompt)
            generated = json.loads(reply) if reply else {}
        except Exception as exc:
            if reply:
                self.status(f"[ASSETS] parse failed: {exc} :: {reply[:120]}")
            generated = {}

        fallback_assets: Dict[str, Any] = {}
        if not generated:
            fallback_assets = self._offline_assets(lead, profile, summary, query)
            generated = dict(fallback_assets)

        openers = [o.strip() for o in generated.get("openers", []) if o and isinstance(o, str)]
        pain_points = [p.strip() for p in generated.get("pain_points", []) if p and isinstance(p, str)]
        call_script = (generated.get("call_script") or "").strip()
        owner_name = (generated.get("owner_name") or "").strip()
        owner_conf = float(generated.get("owner_confidence") or 0.0)

        if not fallback_assets:
            fallback_assets = self._offline_assets(lead, profile, summary, query)

        if lead.get("owner") and not owner_name:
            owner_name = lead.get("owner")
            owner_conf = max(owner_conf, 0.8 if lead.get("owner_verified") else 0.5)
        elif not owner_name:
            owner_name = fallback_assets.get("owner", "")
            owner_conf = max(owner_conf, fallback_assets.get("owner_confidence", 0.0))

        if not openers:
            openers = fallback_assets.get("openers", [])
        if not pain_points:
            pain_points = fallback_assets.get("pain_points", [])
        if not call_script:
            call_script = fallback_assets.get("call_script", "")

        openers = list(dict.fromkeys(openers))[:3]
        pain_points = list(dict.fromkeys(pain_points))[:3]

        return {
            "owner": owner_name,
            "owner_confidence": max(0.0, min(1.0, owner_conf)),
            "pain_points": pain_points,
            "openers": openers,
            "call_script": call_script,
            "owner_verified": bool(owner_name) and owner_conf >= 0.6,
        }

    # ------------------------------------------------------------------
    def _inject_profile(self, prompt: str, profile: dict, history):
        blocks = []
        blocks.append("You are a growth-minded SDR/ads coach. Be concise, actionable.")
        if profile:
            blocks.append("Brand Profile:\n" + "\n".join([
                f"- Brand: {profile.get('brand','') or 'N/A'}",
                f"- Services: {profile.get('services','')}",
                f"- ICP: {profile.get('icp','')}",
                f"- Geo: {profile.get('geo','')}",
                f"- Tone: {profile.get('tone','')}",
                f"- CTA: {profile.get('cta','')}",
            ]))
        if history:
            blocks.append("Recent Q/A:\n" + "\n".join([f"- Q: {h['prompt']} | A: {h['reply'][:120]}..." for h in history]))
        blocks.append("User Task:\n" + prompt)
        return "\n\n".join([b for b in blocks if b.strip()])

    def _local_summary(self, profile: dict) -> str:
        return (
            "What I learned (profile):\n"
            f"- Brand: {profile.get('brand','') or 'N/A'}\n"
            f"- Services: {profile.get('services','')}\n"
            f"- ICP: {profile.get('icp','')}\n"
            f"- Geo: {profile.get('geo','')}\n"
            f"- Tone: {profile.get('tone','')}\n"
            f"- CTA: {profile.get('cta','')}\n"
            f"- Proof: {profile.get('proof','')}\n"
            f"- Common objections: {profile.get('objections','') or 'N/A'}"
        )

    def _offline_answer(self, prompt: str, profile: dict, summary: str) -> str:
        seed = int(hashlib.md5(prompt.encode("utf-8")).hexdigest(), 16) % 3
        brand = profile.get("brand") or "your agency"
        tone = profile.get("tone") or "direct, ROI-driven"
        icp = profile.get("icp") or "roofers and local trades"
        geo = profile.get("geo") or "your service area"
        cta = profile.get("cta") or "Book a 10-minute audit"
        services = profile.get("services") or "Meta Ads lead gen"

        plans = [
            [
                f"Positioning — {brand}: {services} for {icp} in {geo}. Keep tone {tone}.",
                "Offer — Free 48-hour audit with 3 concrete fixes (CPL, targeting, funnel).",
                "Prospecting — Pull 30/day via OSM+GMaps; filter: weak site, <50 reviews, no recent posts.",
                "Outreach — 3-touch sequence (Day0/2/5), short opener + single CTA.",
                f"CTA — {cta}.",
            ],
            [
                "List build — export 50 targets; enrich domain, owner, phone.",
                "Creative — 1 case study, 1 testimonial, 1 Loom demo (30–45s).",
                "Openers — reference 1 quick win (“cut CPL ~30%”), ask for 2-min call.",
                "Follow-ups — alternate email/call/DM; stop after 5 touches if no signal.",
                f"Close — calendar link + {cta.lower()}.",
            ],
            [
                "Ads fast start — 1 campaign, 2 ad sets (geo + intent), 3 creatives.",
                "Landing — no nav, headline with number, calendar above the fold.",
                "Measurement — track calls/forms, weekly CPL target, pause losers fast.",
                "Retention — monthly review with 3 highlights + next test.",
            ],
        ]
        blocks = [f"Custom plan for {brand} ({tone}) — based on your training profile.\n"]
        blocks += [("\n".join([f"- {p}" for p in plan])) for plan in plans[seed:seed+2]]
        blocks.append("\nReply with 'write opener for roofer in LE65' or 'give cold call steps' to go deeper.")
        return "\n\n".join(blocks)

    def _offline_assets(self, lead: Dict[str, Any], profile: Dict[str, Any], summary: str, query: str) -> Dict[str, Any]:
        brand = profile.get("brand") or "our agency"
        icp = profile.get("icp") or "local service businesses"
        geo = lead.get("address") or profile.get("geo") or "your patch"
        name = lead.get("name") or "this business"
        website = lead.get("website") or "their site"
        owner = lead.get("owner", "")
        call_script = (
            f"1) Intro + credibility ({brand} helping {icp}). "
            f"2) Reference quick audit insight from {website or 'their online presence'}. "
            f"3) Ask for {owner or 'the owner'} to book a 10-minute plan review."
        )
        pains = [
            f"Website {website} has room for clearer lead capture above the fold.",
            "Meta ads can deliver steady roofing leads — most rivals under-use remarketing.",
            f"Few proof assets showcased; easy win for trust with before/after content in {geo}.",
        ]
        openers = [
            f"Saw {name} online — noticed the enquiry flow could use a quick win; have a 2-min idea?",
            f"Helping {icp} nearby trim CPL ~30%. Can I share a fast audit for {name}?",
            "Quick note — mapped 3 fixes to boost booked jobs next week. Worth a 10-min chat?",
        ]
        return {
            "owner": owner,
            "owner_confidence": 0.7 if owner else 0.2,
            "pain_points": pains,
            "openers": openers,
            "call_script": call_script,
            "owner_verified": bool(owner),
        }
