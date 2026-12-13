"""Prepare application drafts. Never submits anything.

  set-answer  save a standing answer (address, phone, ...) for a user
  draft       create a draft for each of the user's 'drafting' applications
  show        print drafts and what is still missing
  fill        answer one missing item on one application
  ready       mark an application ready_for_review (only when nothing is missing)

Dry-run mode: no AI. The cover note is a template filled only with facts you saved yourself.
"""
from __future__ import annotations

import argparse
import sys

import psycopg
from psycopg.types.json import Jsonb

# Standing answers every application needs.
REQUIRED = ["full_name", "email", "phone", "address", "linkedin", "work_authorized", "school", "degree",
            "graduation"]
OPTIONAL = ["gpa", "bio", "salary_rule"]
PER_APPLICATION = ["why_this_company"]


def standing_answers(cur, user_id: int) -> dict:
    cur.execute("SELECT key, value FROM user_answer WHERE user_id=%s", (user_id,))
    return dict(cur.fetchall())


def set_answer(conn, user_id: int, key: str, value: str) -> None:
    with conn.cursor() as cur:
        cur.execute("""INSERT INTO user_answer(user_id, key, value) VALUES (%s,%s,%s)
                       ON CONFLICT (user_id, key) DO UPDATE SET value = EXCLUDED.value""",
                    (user_id, key, value))
    conn.commit()


def make_cover_note(a: dict, employer: str, title: str) -> str:
    """Only uses what the user supplied. Missing pieces are left out, not invented."""
    intro = f"I'm applying for the {title} role at {employer}."
    who = []
    if a.get("degree") and a.get("school"):
        grad = f", graduating {a['graduation']}" if a.get("graduation") else ""
        gpa = f" with a {a['gpa']} GPA" if a.get("gpa") else ""
        who.append(f"I'm studying {a['degree']} at {a['school']}{grad}{gpa}.")
    if a.get("bio"):
        who.append(a["bio"].strip())
    parts = [intro + (" " + " ".join(who) if who else "")]
    if a.get("why_this_company"):
        parts.append(a["why_this_company"].strip())
    parts.append("Thank you for your time.")
    if a.get("full_name"):
        parts.append(a["full_name"])
    return "\n\n".join(parts)


def build(standing: dict, prefs_needs_sponsorship, per_app: dict, employer: str, title: str) -> dict:
    """Return {'answers', 'cover_note', 'missing'} for one application."""
    answers = {k: standing[k] for k in REQUIRED + OPTIONAL if standing.get(k)}
    answers.setdefault("salary_rule", "Per the posted range (minimum)")
    answers["needs_sponsorship"] = "Yes" if prefs_needs_sponsorship else "No"
    answers.update({k: v for k, v in per_app.items() if v})
    missing = [k for k in REQUIRED + PER_APPLICATION if not answers.get(k)]
    return {"answers": answers, "cover_note": make_cover_note(answers, employer, title), "missing": missing}


APP_SQL = """
SELECT a.application_id, e.name, j.title, p.url, up.needs_sponsorship, d.draft_id, d.answers
FROM application a
JOIN posting p USING (posting_id) JOIN job j USING (job_id) JOIN employer e USING (employer_id)
LEFT JOIN user_preference up ON up.user_id = a.user_id
LEFT JOIN draft d ON d.application_id = a.application_id
"""


def _save(cur, app_id, built, create: bool) -> None:
    if create:
        cur.execute("""INSERT INTO draft(application_id, answers, cover_note, missing) VALUES (%s,%s,%s,%s)""",
                    (app_id, Jsonb(built["answers"]), built["cover_note"], built["missing"]))
    else:
        cur.execute("""UPDATE draft SET answers=%s, cover_note=%s, missing=%s, updated_at=now()
                       WHERE application_id=%s""",
                    (Jsonb(built["answers"]), built["cover_note"], built["missing"], app_id))


def create_drafts(conn, user_id: int) -> int:
    """Create a draft for each 'drafting' application, and refresh existing ones with newly saved answers."""
    n = 0
    with conn.cursor() as cur:
        standing = standing_answers(cur, user_id)
        cur.execute(APP_SQL + "WHERE a.user_id=%s AND a.status='drafting'", (user_id,))
        for app_id, emp, title, _url, needs, draft_id, saved in cur.fetchall():
            per_app = {k: v for k, v in (saved or {}).items() if k in PER_APPLICATION}
            _save(cur, app_id, build(standing, needs, per_app, emp, title), create=draft_id is None)
            n += draft_id is None
    conn.commit()
    return n


def fill(conn, application_id: int, key: str, value: str) -> list[str]:
    """Set one per-application answer and rebuild the note. Returns what is still missing."""
    with conn.cursor() as cur:
        cur.execute(APP_SQL + "WHERE a.application_id=%s", (application_id,))
        row = cur.fetchone()
        if not row or row[5] is None:
            raise SystemExit("No draft for that application. Run 'draft' first.")
        _id, emp, title, _url, needs, _d, saved = row
        cur.execute("SELECT user_id FROM application WHERE application_id=%s", (application_id,))
        standing = standing_answers(cur, cur.fetchone()[0])
        per_app = {k: v for k, v in saved.items() if k in PER_APPLICATION}
        per_app[key] = value
        built = build(standing, needs, per_app, emp, title)
        _save(cur, application_id, built, create=False)
    conn.commit()
    return built["missing"]


def mark_ready(conn, application_id: int) -> None:
    with conn.cursor() as cur:
        cur.execute("""SELECT d.missing, a.status FROM application a JOIN draft d USING (application_id)
                       WHERE a.application_id=%s""", (application_id,))
        row = cur.fetchone()
        if not row:
            raise SystemExit("No draft for that application.")
        if row[0]:
            raise SystemExit(f"Still missing: {', '.join(row[0])}")
        if row[1] != "drafting":
            raise SystemExit(f"Status is '{row[1]}', not 'drafting'.")
        cur.execute("UPDATE application SET status='ready_for_review', prepared_at=now() "
                    "WHERE application_id=%s", (application_id,))
    conn.commit()


def show(conn, user_id: int, application_id: int | None = None) -> list[dict]:
    q = APP_SQL.replace("d.answers", "d.answers, d.cover_note, d.missing, a.status") + \
        "WHERE a.user_id=%s AND d.draft_id IS NOT NULL" + (" AND a.application_id=%s" if application_id else "")
    with conn.cursor() as cur:
        cur.execute(q + " ORDER BY a.application_id", (user_id, application_id) if application_id else (user_id,))
        return [{"application_id": r[0], "employer": r[1], "title": r[2], "url": r[3], "answers": r[6],
                 "cover_note": r[7], "missing": r[8], "status": r[9]} for r in cur.fetchall()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("set-answer", "draft", "show", "fill", "ready"):
        p = sub.add_parser(name)
        p.add_argument("--db", required=True)
        if name in ("set-answer", "draft", "show"):
            p.add_argument("--user-id", type=int, required=True)
        if name in ("fill", "ready"):
            p.add_argument("--application-id", type=int, required=True)
        if name == "show":
            p.add_argument("--application-id", type=int)
        if name in ("set-answer", "fill"):
            p.add_argument("key")
            p.add_argument("value")
    args = ap.parse_args(argv)
    with psycopg.connect(args.db) as conn:
        if args.cmd == "set-answer":
            set_answer(conn, args.user_id, args.key, args.value)
            print(f"Saved {args.key}.")
        elif args.cmd == "draft":
            print(f"Created {create_drafts(conn, args.user_id)} draft(s).")
        elif args.cmd == "fill":
            left = fill(conn, args.application_id, args.key, args.value)
            print("Still missing: " + (", ".join(left) if left else "nothing, ready to review"))
        elif args.cmd == "ready":
            mark_ready(conn, args.application_id)
            print("Marked ready_for_review. You submit it yourself.")
        else:
            for d in show(conn, args.user_id, args.application_id):
                print(f"#{d['application_id']} {d['employer']} - {d['title']} [{d['status']}]\n  {d['url']}")
                print("  missing: " + (", ".join(d["missing"]) or "nothing"))
                print("  cover note:\n    " + d["cover_note"].replace("\n", "\n    ") + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
