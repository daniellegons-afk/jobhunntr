"""Score a posting against one user's preferences.

Pure functions only (no database, no network) so they are easy to test.
A score of 0 means "do not apply"; the reasons list says why.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone

NOT_OFFERED = "Does Not Offer Sponsorship"
TOO_SENIOR = re.compile(r"\b(senior|sr\.?|staff|principal|lead|manager|director|head|iii|iv|vp)\b", re.I)
POOR_FIT = re.compile(r"\b(specialist|scientist|analyst|product|sales|marketing|recruit\w*)\b", re.I)
GOOD_TITLE = re.compile(r"software (engineer|developer)|\b(developer|backend|full[- ]?stack|new grad|"
                        r"entry|junior|associate)\b|engineer (i|1)\b", re.I)
URL_SENIOR = re.compile(r"(?<![a-z0-9])(senior|sr|staff|principal|lead|iii|iv)(?![a-z0-9])", re.I)
STALE_DAYS = 60          # older than this and not re-checked recently: do not rank
RECHECK_DAYS = 7
MAX_RAW = 140


def is_remote_us(location: str) -> bool:
    loc = (location or "").lower()
    return "remote" in loc and ("usa" in loc or "united states" in loc)


def location_matches(location: str, wanted: list[str]) -> bool:
    # Whole-word match so "Charlotte" does not match "Charlottesville".
    loc = location or ""
    return any(re.search(rf"\b{re.escape(w.strip())}\b", loc, re.IGNORECASE) for w in wanted if w.strip())


def score_posting(posting: dict, prefs: dict, today: date | None = None) -> tuple[int, list[str]]:
    """posting keys: status, location, requires_citizenship, sponsorship, degrees, date_posted.
    prefs keys: locations (list), work_types (list), needs_sponsorship (bool|None)."""
    today = today or datetime.now(timezone.utc).date()
    reasons: list[str] = []

    if posting.get("status") != "live":
        return 0, ["posting is closed or unverified"]
    if posting.get("requires_citizenship"):
        return 0, ["requires U.S. citizenship"]
    if prefs.get("needs_sponsorship") and posting.get("sponsorship") == NOT_OFFERED:
        return 0, ["does not offer sponsorship"]
    degrees = posting.get("degrees") or []
    if degrees and "Bachelor's" not in degrees:
        return 0, ["does not accept a bachelor's degree"]

    title = posting.get("title") or ""
    if TOO_SENIOR.search(title):
        return 0, ["title looks too senior"]

    posted = posting.get("date_posted")
    if isinstance(posted, datetime):
        posted = posted.date()
    checked = posting.get("last_checked")
    if isinstance(checked, datetime):
        checked = checked.date()
    recently_verified = bool(posting.get("verified") and checked and (today - checked).days <= RECHECK_DAYS)
    if posted and (today - posted).days > STALE_DAYS and not recently_verified and not prefs.get("check_mode"):
        return 0, [f"posted {(today - posted).days} days ago and not recently verified open"]

    if URL_SENIOR.search(posting.get("url") or ""):
        return 0, ["link says senior/lead/III level"]

    location = posting.get("location") or ""
    wanted_types = [t.lower() for t in prefs.get("work_types") or []]
    wanted_places = prefs.get("locations") or []
    verified = posting.get("verified")
    vtype = (posting.get("verified_work_type") or "").lower() if verified else ""
    vloc = (posting.get("verified_location") or "") if verified else ""

    if vtype in ("hybrid", "on-site", "onsite"):
        # The page itself says someone must come in, so the listing's "Remote" label is wrong.
        # Only the place the page names counts (the listing may list several cities).
        remote_ok = False
        place_ok = location_matches(vloc or location, wanted_places)
        if not place_ok:
            return 0, [f"page says {vtype}" + (f" in {vloc}" if vloc else "") + ", outside preferred locations"]
        reasons.append(f"{vtype}, in a preferred location (verified)")
    else:
        remote_ok = "remote" in wanted_types and (vtype == "remote" or is_remote_us(location))
        place_ok = location_matches(location, wanted_places)
        if not (remote_ok or place_ok):
            return 0, ["outside preferred locations"]
        if vtype == "remote":
            reasons.append("page confirms remote")

    score = 50
    if place_ok:
        score += 30
        if not (vtype in ("hybrid", "on-site", "onsite")):
            reasons.append("in a preferred location")
    if remote_ok:
        score += 30 if not place_ok else 10
        if vtype != "remote":
            reasons.append("remote within the U.S.")
    if verified is False:
        score -= 10
        reasons.append("not verified yet")

    if GOOD_TITLE.search(title):
        score += 10
        reasons.append("title fits an entry-level software role")
    if POOR_FIT.search(title):
        score -= 20
        reasons.append("title looks like a non-engineering role")

    if posted:
        age = (today - posted).days
        if age <= 14:
            score += 20
            reasons.append(f"posted {age} day(s) ago")
        elif age <= 30:
            score += 10
            reasons.append(f"posted {age} days ago")
        else:
            reasons.append(f"older posting ({age} days), checked open recently" if recently_verified
                           else f"older posting ({age} days), verify it is still open")

    return max(1, round(score * 100 / MAX_RAW)), reasons
