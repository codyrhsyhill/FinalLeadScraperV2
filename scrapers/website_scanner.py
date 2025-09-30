# scrapers/website_scanner.py
import json
import re
from typing import Dict, List
import requests

UA = {"User-Agent": "LeadScraperV2/1.0 (+https://local.app)"}
EMAIL_RE = re.compile(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", re.I)
PHONE_RE = re.compile(r"(\+?\d[\d\-\s\(\)]{7,}\d)")
OWNER_HINTS = re.compile(r"(owner|founder|managing director|director|proprietor)\s*[:\-]?\s*([A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)", re.I)
LD_JSON_RE = re.compile(r"<script[^>]+type=\"application/ld\+json\"[^>]*>(.*?)</script>", re.I | re.S)


def _fetch(url: str) -> str:
    if not url:
        return ""
    try:
        r = requests.get(url, headers=UA, timeout=15)
        if r.ok:
            return r.text or ""
    except Exception:
        pass
    return ""


def _find_owner(html: str) -> str:
    if not html:
        return ""
    m = OWNER_HINTS.search(html)
    if m:
        return m.group(2).strip()
    # JSON-LD extraction
    for block in LD_JSON_RE.findall(html or ""):
        try:
            data = json.loads(block.strip())
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        for node in stack:
            if isinstance(node, dict):
                if node.get("@type") in {"Person", "Owner", "Employee"}:
                    title = (node.get("jobTitle") or "").lower()
                    if any(t in title for t in ["owner", "founder", "director", "principal"]):
                        name = node.get("name") or ""
                        if name:
                            return name.strip()
                for value in node.values():
                    if isinstance(value, list):
                        stack.extend(value)
                    elif isinstance(value, dict):
                        stack.append(value)
    return ""


def scan_site(url: str) -> Dict:
    html = _fetch(url)
    emails: List[str] = []
    phones: List[str] = []
    owner = ""

    if html:
        emails = sorted(set(EMAIL_RE.findall(html)))[:5]
        phs = PHONE_RE.findall(html)
        phones = sorted(set([" ".join(p.split()) for p in phs]))[:5]
        owner = _find_owner(html)

        for path in ["/about", "/team", "/contact", "/our-story", "/meet-the-team"]:
            sub = _fetch(url.rstrip("/") + path)
            if sub:
                emails = sorted(set(emails + EMAIL_RE.findall(sub)))[:8]
                phs2 = PHONE_RE.findall(sub)
                phones = sorted(set(phones + [" ".join(p.split()) for p in phs2]))[:8]
                if not owner:
                    own = _find_owner(sub)
                    if own:
                        owner = own

    return {
        "emails": emails,
        "phones": phones,
        "owner": owner,
        "owner_verified": bool(owner),
    }
