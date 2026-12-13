"""JobHuntr web page. Run:  python app.py --db "$DATABASE_URL"   (log in or sign up in the browser)
Existing user:  python app.py set-password --user-id 1 --email you@example.com

The page never submits an application. You submit on the employer's site yourself,
then click "I submitted this" here so the tracker stays accurate.
"""
from __future__ import annotations

import argparse
import datetime
import os
import secrets
import time

import psycopg
from psycopg.types.json import Jsonb
from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

import checker
import collector
import drafter
import suggest

ANSWER_FIELDS = [("full_name", "Full name"), ("email", "Email"), ("phone", "Phone"), ("address", "Address"),
                 ("linkedin", "LinkedIn URL"), ("work_authorized", "Authorized to work in the U.S.? (Yes/No)"),
                 ("school", "School"), ("degree", "Degree"), ("graduation", "Graduation (e.g. May 2027)"),
                 ("gpa", "GPA (optional)"), ("salary_rule", "Salary answer (optional)"),
                 ("bio", "One or two real sentences about what you've built (used in cover notes)")]
WORK_TYPES = ["remote", "hybrid", "on-site"]
STAGES = [("drafting", "Drafting"), ("ready_for_review", "Ready for review"), ("submitted", "Submitted"),
          ("responded", "Responded"), ("offer", "Offer")]


def load_secret() -> str:
    """Session-signing key: from JOBHUNTR_SECRET, else a random one saved in .secret_key (git-ignored)."""
    if os.environ.get("JOBHUNTR_SECRET"):
        return os.environ["JOBHUNTR_SECRET"]
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".secret_key")
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
        os.chmod(path, 0o600)
    return open(path).read().strip()


MIN_PASSWORD = 10
MAX_FAILS, LOCK_SECONDS = 5, 60
DUMMY_HASH = generate_password_hash("not-a-real-password")


MAX_AI_CALLS_PER_DAY = 100      # total across all users on this server: a cost guard


def create_app(dsn: str, allow_signup: bool | None = None, ai_client=None, fetch=None, listings_fetch=None) -> Flask:
    app = Flask(__name__)
    app.secret_key = load_secret()
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_SECURE=bool(os.environ.get("JOBHUNTR_HTTPS")))
    if allow_signup is None:
        allow_signup = os.environ.get("JOBHUNTR_ALLOW_SIGNUP", "1") == "1"
    fails: dict[str, list[float]] = {}     # email -> recent failed-login times (in memory)
    spent = {"day": None, "calls": 0}      # AI calls today (in memory; resets when the server restarts)
    fetch = fetch or checker.fetch_text
    listings_fetch = listings_fetch or collector.fetch_listings

    def get_client():
        if ai_client is not None:
            return ai_client
        checker.load_env_file()
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise RuntimeError("No API key. Put ANTHROPIC_API_KEY in .env, then restart the page.")
        import anthropic
        return anthropic.Anthropic()

    def ai_allowed(calls: int) -> bool:
        today = datetime.date.today()
        if spent["day"] != today:
            spent.update(day=today, calls=0)
        if spent["calls"] + calls > MAX_AI_CALLS_PER_DAY:
            return False
        spent["calls"] += calls
        return True

    def db():
        return psycopg.connect(dsn)

    def csrf() -> str:
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(16)
        return session["csrf"]

    app.jinja_env.globals["csrf"] = csrf

    @app.before_request
    def guard():
        if request.method == "POST":
            sent = request.form.get("csrf", "")
            if not sent or not secrets.compare_digest(sent, session.get("csrf", "")):
                abort(400, "Bad or missing form token. Go back, reload the page and try again.")
        public = request.endpoint in ("login", "signup", "static")
        if "uid" not in session and not public:
            return redirect(url_for("login"))
        g.user_id = session.get("uid")

    @app.after_request
    def no_cache(resp):
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/")
    def dashboard():
        with db() as conn, conn.cursor() as cur:
            cur.execute("SELECT status, count(*) FROM application WHERE user_id=%s GROUP BY status", (g.user_id,))
            by_status = dict(cur.fetchall())
            cur.execute("SELECT count(*) FROM application WHERE user_id=%s AND submitted_at IS NOT NULL", (g.user_id,))
            submitted = cur.fetchone()[0]
            cur.execute("""SELECT r.kind, count(*) FROM response r JOIN application a USING (application_id)
                           WHERE a.user_id=%s GROUP BY r.kind""", (g.user_id,))
            responses = dict(cur.fetchall())
            cur.execute("""SELECT count(DISTINCT r.application_id) FROM response r JOIN application a USING (application_id)
                           WHERE a.user_id=%s AND r.kind <> 'follow_up'""", (g.user_id,))
            heard_back = cur.fetchone()[0]
        with db() as conn, conn.cursor() as cur:
            cur.execute("""SELECT r.kind, count(DISTINCT r.application_id) FROM response r
                           JOIN application a USING (application_id) WHERE a.user_id=%s GROUP BY r.kind""", (g.user_id,))
            kind_apps = dict(cur.fetchall())
        total = sum(by_status.values())
        ready_reached = total - by_status.get("drafting", 0)
        flow = {"total": total, "ready": ready_reached, "submitted": submitted,
                "branches": [("No response yet", max(submitted - heard_back, 0)),
                             ("Assessment", kind_apps.get("assessment", 0)),
                             ("Interview", kind_apps.get("interview", 0)),
                             ("Offer", kind_apps.get("offer", 0)),
                             ("Rejection", kind_apps.get("rejection", 0))]}
        funnel = [("Drafting", by_status.get("drafting", 0)),
                  ("Ready for review", by_status.get("ready_for_review", 0)),
                  ("Submitted (ever)", submitted),
                  ("Heard back", heard_back),
                  ("Offers", responses.get("offer", 0))]
        rate = round(100 * heard_back / submitted) if submitted else None
        return render_template("dashboard.html", funnel=funnel, responses=responses, submitted=submitted,
                               rate=rate, flow=flow, top=max([n for _, n in funnel] + [1]))

    @app.get("/postings")
    def postings():
        with db() as conn:
            rows = collector.rank(conn, g.user_id, limit=25)
            info = {}
            if rows:
                cur = conn.execute("""SELECT posting_id, verified, checked_by, check_notes, verified_location,
                                             verified_work_type, last_checked
                                      FROM posting WHERE posting_id = ANY(%s)""", ([r[1] for r in rows],))
                info = {r[0]: {"verified": r[1], "by": r[2], "note": r[3], "loc": r[4], "type": r[5],
                               "checked": r[6]} for r in cur.fetchall()}
        return render_template("postings.html", rows=rows, info=info)

    @app.post("/postings/refresh")
    def refresh_postings():
        """Pull the latest public listings and update the database (no AI, no cost)."""
        try:
            listings = listings_fetch()
        except Exception as e:                      # network down, GitHub unreachable, bad JSON
            flash(f"Couldn't download the listings ({type(e).__name__}). Try again in a minute.")
            return redirect(url_for("postings"))
        with db() as conn:
            before = conn.execute("SELECT count(*) FROM posting WHERE status='live'").fetchone()[0]
            n = collector.sync(conn, listings, categories={"Software"})
            after = conn.execute("SELECT count(*) FROM posting WHERE status='live'").fetchone()[0]
        diff = after - before
        flash(f"Refreshed: {n} listings read, {after} open now ({diff:+d} since last time). "
              "New ones show \u201cnot checked yet\u201d; use Check the top 10.")
        return redirect(url_for("postings"))

    @app.post("/postings/check")
    def check_now():
        if not ai_allowed(0):
            flash("Daily AI limit reached on this server. Try tomorrow.")
            return redirect(url_for("postings"))
        try:
            reader = checker.ClaudeReader(client=get_client())
        except RuntimeError:
            reader = checker.DryRunReader()          # no key: free keyword reader
        if hasattr(reader, "usage_line") and not ai_allowed(10):
            flash("Daily AI limit reached on this server. Try tomorrow.")
            return redirect(url_for("postings"))
        with db() as conn:
            done = checker.check_pending(conn, reader, 10, fetch=fetch, user_id=g.user_id, upgrade=True)
        msg = f"Checked {len(done)} posting(s) with the {reader.name} reader."
        if hasattr(reader, "usage_line"):
            msg += " " + reader.usage_line()
        flash(msg if done else "Nothing needed checking right now.")
        return redirect(url_for("postings"))

    @app.post("/postings/<int:posting_id>/save")
    def save_posting(posting_id: int):
        score = request.form.get("score", type=float)
        with db() as conn:
            conn.execute("""INSERT INTO application(user_id, posting_id, status, fit_score)
                            VALUES (%s,%s,'drafting',%s) ON CONFLICT (user_id, posting_id) DO NOTHING""",
                         (g.user_id, posting_id, score))
            drafter.create_drafts(conn, g.user_id)
        flash("Saved. A draft was created.")
        return redirect(url_for("drafts"))

    @app.get("/drafts")
    def drafts():
        with db() as conn:
            items = [d for d in drafter.show(conn, g.user_id) if d["status"] in ("drafting", "ready_for_review")]
        return render_template("drafts.html", items=items)

    @app.post("/drafts/refresh")
    def refresh():
        with db() as conn:
            drafter.create_drafts(conn, g.user_id)
        return redirect(url_for("drafts"))

    @app.post("/applications/<int:app_id>/fill")
    def fill(app_id: int):
        with db() as conn:
            drafter.fill(conn, app_id, "why_this_company", request.form["value"].strip())
        return redirect(url_for("drafts"))

    @app.post("/applications/<int:app_id>/suggest")
    def suggest_route(app_id: int):
        with db() as conn:
            row = conn.execute("""SELECT e.name, j.title, p.url FROM application a JOIN posting p USING (posting_id)
                                  JOIN job j USING (job_id) JOIN employer e USING (employer_id)
                                  WHERE a.application_id=%s AND a.user_id=%s AND a.status='drafting'""",
                               (app_id, g.user_id)).fetchone()
            if not row:
                abort(404)
            if not ai_allowed(1):
                flash("Daily AI limit reached on this server. Try tomorrow.")
                return redirect(url_for("drafts"))
            try:
                client = get_client()
            except RuntimeError as exc:
                flash(str(exc))
                return redirect(url_for("drafts"))
            try:
                page = fetch(row[2])
            except Exception:
                page = ""                                  # still works from the title and your saved facts
            standing = drafter.standing_answers(conn.cursor(), g.user_id)
            try:
                text, usage = suggest.suggest_why(client, standing, row[0], row[1], page)
            except Exception as exc:
                flash(f"Could not get a suggestion: {str(exc)[:160]}")
                return redirect(url_for("drafts"))
            conn.execute("UPDATE draft SET answers = answers || %s WHERE application_id=%s",
                         (Jsonb({"suggestion": text}), app_id))
        flash(f"Suggestion ready, review and edit it below. ({usage['input']} in / {usage['output']} out tokens, "
              f"about ${usage['cost']:.3f})")
        return redirect(url_for("drafts"))

    @app.post("/applications/<int:app_id>/ready")
    def ready(app_id: int):
        with db() as conn:
            try:
                drafter.mark_ready(conn, app_id)
                flash("Marked ready for review. Submit it on the employer's site yourself.")
            except SystemExit as e:
                flash(str(e))
        return redirect(url_for("drafts"))

    @app.post("/applications/<int:app_id>/submitted")
    def submitted(app_id: int):
        with db() as conn:
            cur = conn.execute("""UPDATE application SET status='submitted', submitted_at=now()
                                  WHERE application_id=%s AND user_id=%s AND status='ready_for_review'""",
                               (app_id, g.user_id))
            flash("Recorded as submitted." if cur.rowcount else "Only 'ready for review' applications can be marked.")
        return redirect(url_for("applications"))

    @app.get("/applications")
    def applications():
        with db() as conn, conn.cursor() as cur:
            cur.execute("""SELECT a.application_id, e.name, j.title, a.status, a.submitted_at, p.url,
                                  (SELECT count(*) FROM response r WHERE r.application_id=a.application_id)
                           FROM application a JOIN posting p USING (posting_id) JOIN job j USING (job_id)
                           JOIN employer e USING (employer_id)
                           WHERE a.user_id=%s ORDER BY a.application_id DESC""", (g.user_id,))
            rows = cur.fetchall()
        return render_template("applications.html", rows=rows)

    @app.post("/applications/<int:app_id>/response")
    def add_response(app_id: int):
        kind = request.form["kind"]
        with db() as conn:
            conn.execute("""INSERT INTO response(application_id, kind, source, note)
                            SELECT application_id, %s, 'manual', %s FROM application
                            WHERE application_id=%s AND user_id=%s""",
                         (kind, request.form.get("note") or None, app_id, g.user_id))
            if kind in ("interview", "offer", "rejection"):
                new = {"interview": "responded", "offer": "offer", "rejection": "rejected"}[kind]
                conn.execute("UPDATE application SET status=%s WHERE application_id=%s AND user_id=%s AND submitted_at IS NOT NULL",
                             (new, app_id, g.user_id))
        return redirect(url_for("applications"))

    @app.get("/settings")
    def settings():
        with db() as conn, conn.cursor() as cur:
            answers = drafter.standing_answers(cur, g.user_id)
            cur.execute("SELECT locations, work_types, needs_sponsorship FROM user_preference WHERE user_id=%s",
                        (g.user_id,))
            row = cur.fetchone() or ([], [], False)
        return render_template("settings.html", fields=ANSWER_FIELDS, answers=answers, work_types=WORK_TYPES,
                               locations=", ".join(row[0] or []), chosen=row[1] or [], sponsorship=bool(row[2]))

    @app.post("/settings")
    def save_settings():
        with db() as conn:
            for key, _label in ANSWER_FIELDS:
                value = request.form.get(f"a_{key}", "").strip()
                if value:
                    drafter.set_answer(conn, g.user_id, key, value)
                else:
                    conn.execute("DELETE FROM user_answer WHERE user_id=%s AND key=%s", (g.user_id, key))
            places = [p.strip() for p in request.form.get("locations", "").split(",") if p.strip()]
            types = [t for t in WORK_TYPES if request.form.get(f"wt_{t}")]
            conn.execute("""INSERT INTO user_preference(user_id, locations, work_types, needs_sponsorship)
                            VALUES (%s,%s,%s,%s) ON CONFLICT (user_id) DO UPDATE
                            SET locations=EXCLUDED.locations, work_types=EXCLUDED.work_types,
                                needs_sponsorship=EXCLUDED.needs_sponsorship""",
                         (g.user_id, places, types, bool(request.form.get("needs_sponsorship"))))
            drafter.create_drafts(conn, g.user_id)   # refresh existing drafts with the new answers
        flash("Settings saved. Your drafts were refreshed.")
        return redirect(url_for("settings"))

    @app.route("/signup", methods=["GET", "POST"])
    def signup():
        if not allow_signup:
            abort(404)
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            pw = request.form.get("password", "")
            if "@" not in email or "." not in email.split("@")[-1]:
                flash("Enter a valid email address.")
            elif len(pw) < MIN_PASSWORD:
                flash(f"Use a password of at least {MIN_PASSWORD} characters.")
            elif pw != request.form.get("confirm", ""):
                flash("The two passwords do not match.")
            else:
                try:
                    with db() as conn:
                        uid = conn.execute("INSERT INTO app_user(email, password_hash) VALUES (%s,%s) RETURNING user_id",
                                           (email, generate_password_hash(pw))).fetchone()[0]
                        conn.execute("INSERT INTO user_preference(user_id, locations, work_types, needs_sponsorship) "
                                     "VALUES (%s,'{}','{remote}',false)", (uid,))
                except psycopg.errors.UniqueViolation:
                    flash("That email already has an account. Log in instead.")
                else:
                    session.clear()
                    session["uid"] = uid
                    flash("Account created. Start by filling in your settings.")
                    return redirect(url_for("settings"))
        return render_template("auth.html", mode="signup", allow_signup=allow_signup)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            now = time.time()
            recent = [t for t in fails.get(email, []) if now - t < LOCK_SECONDS]
            fails[email] = recent
            if len(recent) >= MAX_FAILS:
                flash("Too many failed attempts. Wait a minute and try again.")
            else:
                with db() as conn:
                    row = conn.execute("SELECT user_id, password_hash FROM app_user WHERE email=%s", (email,)).fetchone()
                ok = check_password_hash(row[1] if row else DUMMY_HASH, request.form.get("password", ""))
                if row and ok:
                    fails.pop(email, None)
                    session.clear()
                    session["uid"] = row[0]
                    return redirect(url_for("dashboard"))
                fails.setdefault(email, []).append(now)
                flash("Wrong email or password.")
        return render_template("auth.html", mode="login", allow_signup=allow_signup)

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.post("/account/delete")
    def delete_account():
        with db() as conn:
            row = conn.execute("SELECT password_hash FROM app_user WHERE user_id=%s", (g.user_id,)).fetchone()
            if request.form.get("confirm") != "DELETE" or not row or \
                    not check_password_hash(row[0], request.form.get("password", "")):
                flash("Not deleted: type DELETE and enter your current password.")
                return redirect(url_for("settings"))
            conn.execute("DELETE FROM app_user WHERE user_id=%s", (g.user_id,))   # cascades to all their data
        session.clear()
        flash("Your account and all its data were deleted.")
        return redirect(url_for("login"))

    return app


if __name__ == "__main__":
    import getpass
    import sys
    if sys.argv[1:2] == ["set-password"]:      # python app.py set-password --user-id 1 [--email you@x.com]
        sp = argparse.ArgumentParser()
        sp.add_argument("cmd")
        sp.add_argument("--db", default=os.environ.get("DATABASE_URL"))
        sp.add_argument("--user-id", type=int, required=True)
        sp.add_argument("--email")
        b = sp.parse_args()
        pw = getpass.getpass(f"New password (min {MIN_PASSWORD} chars): ")
        if len(pw) < MIN_PASSWORD or pw != getpass.getpass("Again: "):
            raise SystemExit("Too short, or the two did not match.")
        with psycopg.connect(b.db) as conn:
            conn.execute("UPDATE app_user SET password_hash=%s, email=COALESCE(%s, email) WHERE user_id=%s",
                         (generate_password_hash(pw), b.email.lower() if b.email else None, b.user_id))
        raise SystemExit("Password set.")
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.environ.get("DATABASE_URL"))
    ap.add_argument("--port", type=int, default=5000)
    a = ap.parse_args()
    create_app(a.db).run(port=a.port, debug=False)
