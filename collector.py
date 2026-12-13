"""JobHuntr collector: pull the SimplifyJobs new-grad list into PostgreSQL and rank it.

Usage:
  python collector.py sync --db "$DATABASE_URL" [--category Software] [--active-only]
  python collector.py rank --db "$DATABASE_URL" --user-id 1 [--limit 20] [--save]

`--save` creates applications with status 'drafting'. Nothing here submits an
application: only a person can set 'submitted'.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone

import psycopg
import requests

LISTINGS_URL = (
    "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/"
    "dev/.github/scripts/listings.json"
)
CITIZEN_ONLY = "U.S. Citizenship is Required"


def fetch_listings(url: str = LISTINGS_URL) -> list[dict]:
    resp = requests.get(url, timeout=60)
    resp.raise_for_status()
    return resp.json()


def work_type_of(location: str) -> str | None:
    return "remote" if "remote" in location.lower() else None


def normalize(raw: dict) -> dict | None:
    """Map one Simplify listing onto our tables; None if it is unusable."""
    if not raw.get("is_visible", True) or not raw.get("url") or not raw.get("company_name"):
        return None
    location = "; ".join(raw.get("locations") or []) or None
    posted = raw.get("date_posted")
    return {
        "employer": raw["company_name"].strip(),
        "title": raw["title"].strip(),
        "location": location,
        "work_type": work_type_of(location or ""),
        "source": raw.get("source") or "Simplify",
        "url": raw["url"],
        "date_posted": datetime.fromtimestamp(posted, timezone.utc).date() if posted else None,
        "status": "live" if raw.get("active") else "closed",
        "requires_citizenship": raw.get("sponsorship") == CITIZEN_ONLY,
        "sponsorship": raw.get("sponsorship"),
        "degrees": raw.get("degrees") or [],
    }


def upsert(cur, rec: dict) -> None:
    cur.execute(
        "INSERT INTO employer(name) VALUES (%s) ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name "
        "RETURNING employer_id", (rec["employer"],))
    employer_id = cur.fetchone()[0]
    # NULL locations never conflict in a UNIQUE index, so look the job up first.
    cur.execute(
        "SELECT job_id FROM job WHERE employer_id=%s AND title=%s AND location IS NOT DISTINCT FROM %s",
        (employer_id, rec["title"], rec["location"]))
    row = cur.fetchone()
    if row:
        job_id = row[0]
    else:
        cur.execute(
            "INSERT INTO job(employer_id, title, location, work_type) VALUES (%s,%s,%s,%s) RETURNING job_id",
            (employer_id, rec["title"], rec["location"], rec["work_type"]))
        job_id = cur.fetchone()[0]
    # A new URL for an existing job is a repost: it becomes a new posting row.
    cur.execute(
        """INSERT INTO posting(job_id, source, url, date_posted, status,
                               requires_citizenship, sponsorship, degrees)
           VALUES (%s,%s,%s,%s, %s,%s,%s,%s)
           ON CONFLICT (url) DO UPDATE SET status = EXCLUDED.status,
               requires_citizenship = EXCLUDED.requires_citizenship,
               sponsorship = EXCLUDED.sponsorship, degrees = EXCLUDED.degrees""",
        (job_id, rec["source"], rec["url"], rec["date_posted"], rec["status"],
         rec["requires_citizenship"], rec["sponsorship"], rec["degrees"]))


def sync(conn, listings: list[dict], categories: set[str] | None = None,
         active_only: bool = False) -> int:
    count = 0
    with conn.cursor() as cur:
        for raw in listings:
            if categories and raw.get("category") not in categories:
                continue
            rec = normalize(raw)
            if rec is None or (active_only and rec["status"] != "live"):
                continue
            upsert(cur, rec)
            count += 1
    conn.commit()
    return count


RANK_SQL = """
SELECT p.posting_id, e.name, j.title, j.location, p.url, p.status, p.date_posted,
       p.requires_citizenship, p.sponsorship, p.degrees,
       p.verified, p.verified_location, p.verified_work_type, p.last_checked
FROM posting p JOIN job j USING (job_id) JOIN employer e USING (employer_id)
WHERE p.status = 'live'
  AND NOT EXISTS (SELECT 1 FROM application a WHERE a.posting_id = p.posting_id AND a.user_id = %s
                  AND a.status <> 'drafting')   -- already applied (or beyond): skip
"""


def rank(conn, user_id: int, limit: int = 20, save: bool = False, for_checking: bool = False) -> list[tuple]:
    from scoring import score_posting
    with conn.cursor() as cur:
        cur.execute("SELECT locations, work_types, needs_sponsorship FROM user_preference WHERE user_id=%s",
                    (user_id,))
        row = cur.fetchone()
        if not row:
            raise SystemExit(f"No preferences saved for user {user_id}.")
        prefs = {"locations": row[0], "work_types": row[1], "needs_sponsorship": row[2], "check_mode": for_checking}
        cur.execute(RANK_SQL, (user_id,))
        results = []
        for (pid, emp, title, loc, url, status, posted, cit, spons, degrees,
             ver, vloc, vtype, last_checked) in cur.fetchall():
            s, why = score_posting({"title": title, "status": status, "location": loc, "requires_citizenship": cit,
                                    "sponsorship": spons, "degrees": degrees, "date_posted": posted,
                                    "url": url, "verified": ver, "verified_location": vloc,
                                    "verified_work_type": vtype, "last_checked": last_checked}, prefs)
            if s > 0:
                results.append((s, pid, emp, title, loc, url, "; ".join(why)))
        results.sort(key=lambda r: (-r[0], r[2]))
        results = results[:limit]
        if save:
            for s, pid, *_rest, why in results:
                cur.execute(
                    """INSERT INTO application(user_id, posting_id, status, fit_score, fit_reasons)
                       VALUES (%s,%s,'drafting',%s,%s) ON CONFLICT (user_id, posting_id) DO NOTHING""",
                    (user_id, pid, s, why))
    conn.commit()
    return results


def mark_applied(conn, user_id: int, urls: list[str]) -> int:
    """Record applications the user already submitted (by posting URL)."""
    n = 0
    with conn.cursor() as cur:
        for url in urls:
            cur.execute("SELECT posting_id FROM posting WHERE url = %s", (url,))
            row = cur.fetchone()
            if not row:
                print(f"not in database, run sync first: {url}", file=sys.stderr)
                continue
            cur.execute(
                """INSERT INTO application(user_id, posting_id, status, submitted_at)
                   VALUES (%s,%s,'submitted', now())
                   ON CONFLICT (user_id, posting_id) DO UPDATE
                   SET status='submitted', submitted_at=COALESCE(application.submitted_at, now())""",
                (user_id, row[0]))
            n += 1
    conn.commit()
    return n


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync")
    s.add_argument("--db", required=True)
    s.add_argument("--category", action="append", help="Simplify category, repeatable (default: Software)")
    s.add_argument("--active-only", action="store_true")
    r = sub.add_parser("rank")
    r.add_argument("--db", required=True)
    r.add_argument("--user-id", type=int, required=True)
    r.add_argument("--limit", type=int, default=20)
    r.add_argument("--save", action="store_true")
    m = sub.add_parser("mark-applied", help="record applications you already submitted")
    m.add_argument("--db", required=True)
    m.add_argument("--user-id", type=int, required=True)
    m.add_argument("urls", nargs="+")
    args = ap.parse_args(argv)

    with psycopg.connect(args.db) as conn:
        if args.cmd == "mark-applied":
            print(f"Recorded {mark_applied(conn, args.user_id, args.urls)} application(s).")
        elif args.cmd == "sync":
            n = sync(conn, fetch_listings(), set(args.category or ["Software"]), args.active_only)
            print(f"Synced {n} listings.")
        else:
            for s_, pid, emp, title, loc, url, why in rank(conn, args.user_id, args.limit, args.save):
                print(f"{s_:3d}  {emp} - {title} [{loc if len(loc) < 100 else loc[:97] + '...'}]\n     {url}\n     {why}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
