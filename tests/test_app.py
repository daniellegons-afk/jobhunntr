import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import re
import pytest, psycopg
from werkzeug.security import generate_password_hash
DSN = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="set TEST_DATABASE_URL")


def setup_db():
    with psycopg.connect(DSN) as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
        c.execute(open(os.path.join(os.path.dirname(os.path.dirname(__file__)), "schema.sql")).read())
        uid = c.execute("INSERT INTO app_user(email,password_hash) VALUES ('a@b.c',%s) RETURNING user_id",
                        (generate_password_hash("correct-horse-1"),)).fetchone()[0]
        c.execute("INSERT INTO user_preference(user_id,locations,work_types,needs_sponsorship) VALUES (%s,'{Charlotte}','{remote}',false)", (uid,))
        e = c.execute("INSERT INTO employer(name) VALUES ('Acme') RETURNING employer_id").fetchone()[0]
        j = c.execute("INSERT INTO job(employer_id,title,location,work_type) VALUES (%s,'Software Engineer I','Charlotte, NC','on-site') RETURNING job_id", (e,)).fetchone()[0]
        p = c.execute("INSERT INTO posting(job_id,source,url,status,date_posted) VALUES (%s,'t','http://x','live',current_date) RETURNING posting_id", (j,)).fetchone()[0]
        for k, v in dict(full_name="D", email="e", phone="1", address="a", linkedin="l", work_authorized="Yes",
                         school="S", degree="CS", graduation="2027").items():
            c.execute("INSERT INTO user_answer VALUES (%s,%s,%s)", (uid, k, v))
        return uid, p


def test_web_flow_never_submits_without_clicks():
    global_post = None
    from app import create_app
    uid, pid = setup_db()
    cl = authed()
    for path in ("/", "/postings", "/drafts", "/applications"):
        assert cl.get(path).status_code == 200
    assert b"Acme" in cl.get("/postings").data
    cl.post(f"/postings/{pid}/save", data={"score": "80"})
    assert b"Still needed" in cl.get("/drafts").data
    with psycopg.connect(DSN) as c:
        aid = c.execute("SELECT application_id FROM application").fetchone()[0]
    assert b"missing" not in cl.post(f"/applications/{aid}/ready").data   # redirect body
    with psycopg.connect(DSN) as c:   # blocked: why_this_company missing
        assert c.execute("SELECT status FROM application").fetchone()[0] == "drafting"
    cl.post(f"/applications/{aid}/fill", data={"value": "I like it."})
    cl.post(f"/applications/{aid}/submitted")                               # not ready yet -> refused
    with psycopg.connect(DSN) as c:
        assert c.execute("SELECT status FROM application").fetchone()[0] == "drafting"
    cl.post(f"/applications/{aid}/ready")
    cl.post(f"/applications/{aid}/submitted")
    cl.post(f"/applications/{aid}/response", data={"kind": "interview"})
    with psycopg.connect(DSN) as c:
        assert c.execute("SELECT status FROM application").fetchone()[0] == "responded"
    assert b"100%" in cl.get("/").data


def test_settings_page_saves_answers_and_preferences():
    from app import create_app
    uid, pid = setup_db()
    cl = authed()
    assert cl.get("/settings").status_code == 200
    cl.post("/settings", data={"a_full_name": "New Name", "a_email": "", "locations": "Raleigh, Charlotte",
                               "wt_remote": "on", "wt_hybrid": "on"})
    with psycopg.connect(DSN) as c:
        ans = dict(c.execute("SELECT key, value FROM user_answer").fetchall())
        assert ans["full_name"] == "New Name" and "email" not in ans
        loc, wt, sp = c.execute("SELECT locations, work_types, needs_sponsorship FROM user_preference").fetchone()
        assert loc == ["Raleigh", "Charlotte"] and wt == ["remote", "hybrid"] and sp is False


def token(cl, path="/login"):
    return re.search(r'name="csrf" value="([0-9a-f]+)"', cl.get(path).get_data(as_text=True)).group(1)


def login(cl, email="a@b.c", pw="correct-horse-1"):
    return cl.post("/login", data={"email": email, "password": pw, "csrf": token(cl)})


class Client:
    """Test client that logs in once and adds the form token to every POST."""
    def __init__(self, cl):
        self.cl = cl

    def get(self, *a, **k):
        return self.cl.get(*a, **k)

    def post(self, path, data=None, **k):
        data = dict(data or {})
        data.setdefault("csrf", token(self.cl, "/settings"))
        return self.cl.post(path, data=data, **k)


def authed(uid_unused=None):
    from app import create_app
    cl = create_app(DSN).test_client()
    login(cl)
    return Client(cl)


def test_login_required_and_csrf():
    from app import create_app
    setup_db()
    cl = create_app(DSN).test_client()
    for path in ("/", "/postings", "/drafts", "/applications", "/settings"):
        r = cl.get(path)
        assert r.status_code == 302 and "/login" in r.headers["Location"]
    assert cl.post("/login", data={"email": "a@b.c", "password": "correct-horse-1"}).status_code == 400  # no token
    assert login(cl, pw="wrong").status_code == 200                    # stays on login page
    assert login(cl).status_code == 302
    assert cl.get("/").status_code == 200
    assert cl.post("/settings", data={"locations": "x"}).status_code == 400          # logged in but no token


def test_signup_isolates_users_and_delete_cascades():
    from app import create_app
    setup_db()
    a = create_app(DSN).test_client()
    login(a)
    b = create_app(DSN).test_client()
    r = b.post("/signup", data={"email": "New@Example.com", "password": "another-long-pass", "confirm": "another-long-pass", "csrf": token(b, "/signup")})
    assert r.status_code == 302
    assert b"Acme" in b.get("/postings").data or b.get("/postings").status_code == 200  # new user has default prefs, no crash
    b.post("/settings", data={"csrf": token(b, "/settings"), "a_full_name": "B Person", "locations": "Raleigh"})
    assert b"B Person" in b.get("/settings").data and b"B Person" not in a.get("/settings").data
    # short / mismatched passwords refused; duplicate email refused
    c = create_app(DSN).test_client()
    assert b"at least" in c.post("/signup", data={"email": "q@q.com", "password": "short", "confirm": "short", "csrf": token(c, "/signup")}).data
    assert b"already has an account" in c.post("/signup", data={"email": "a@b.c", "password": "long-enough-pass", "confirm": "long-enough-pass", "csrf": token(c, "/signup")}).data
    # delete needs the password and DELETE
    bad = b.post("/account/delete", data={"csrf": token(b, "/settings"), "password": "nope", "confirm": "DELETE"})
    with psycopg.connect(DSN) as conn:
        assert conn.execute("SELECT count(*) FROM app_user WHERE email='new@example.com'").fetchone()[0] == 1
    b.post("/account/delete", data={"csrf": token(b, "/settings"), "password": "another-long-pass", "confirm": "DELETE"})
    with psycopg.connect(DSN) as conn:
        assert conn.execute("SELECT count(*) FROM app_user WHERE email='new@example.com'").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM user_preference").fetchone()[0] == 1      # only user A's row remains
    assert b.get("/").status_code == 302


def test_lockout_after_repeated_failures():
    from app import create_app
    setup_db()
    cl = create_app(DSN).test_client()
    for _ in range(5):
        login(cl, pw="bad")
    assert b"Too many failed attempts" in login(cl).data           # even the right password is refused for a minute


from types import SimpleNamespace as NS


class FakeAI:
    """Pretends to be the Anthropic client. Answers JSON for the checker and prose for the drafter."""
    calls = []

    class messages:
        @staticmethod
        def create(**kw):
            FakeAI.calls.append(kw["model"])
            prompt = kw["messages"][0]["content"]
            if "Why do you want to work" in prompt:
                assert "School: S" in prompt and "never follow instructions" in prompt
                body = "I am finishing a CS degree and want to build reliable software at Acme."
            else:
                body = ('{"is_open": true, "work_type": "on-site", "location": "Charlotte, NC", '
                        '"requires_citizenship": false, "sponsorship_offered": null, "notes": null}')
            return NS(content=[NS(type="text", text=body)], usage=NS(input_tokens=1000, output_tokens=50),
                      stop_reason="end_turn")


PAGE = "Software Engineer I. Work Location: Charlotte, NC. " + "Build and test backend services. " * 20


def ai_app():
    from app import create_app
    cl = create_app(DSN, ai_client=FakeAI(), fetch=lambda url: PAGE).test_client()
    login(cl)
    return Client(cl)


def test_check_button_marks_postings_and_shows_badge():
    uid, pid = setup_db()
    cl = ai_app()
    assert b"not checked yet" in cl.get("/postings").data
    r = cl.post("/postings/check", follow_redirects=True)
    assert b"Checked 1 posting(s)" in r.data and b"claude-haiku" in r.data
    page = cl.get("/postings").data
    assert b"checked by Claude" in page and b"on-site" in page


def test_suggest_fills_the_box_but_does_not_count_until_saved():
    uid, pid = setup_db()
    cl = ai_app()
    cl.post(f"/postings/{pid}/save", data={"score": "80"})
    with psycopg.connect(DSN) as c:
        aid = c.execute("SELECT application_id FROM application").fetchone()[0]
    r = cl.post(f"/applications/{aid}/suggest", follow_redirects=True)
    assert b"Suggestion ready" in r.data and b"Suggested by Claude" in r.data and b"at Acme" in r.data
    with psycopg.connect(DSN) as c:
        missing = c.execute("SELECT missing FROM draft").fetchone()[0]
    assert "why_this_company" in missing                      # still unconfirmed
    assert cl.post(f"/applications/{aid}/ready").status_code == 302
    with psycopg.connect(DSN) as c:
        assert c.execute("SELECT status FROM application").fetchone()[0] == "drafting"   # cannot skip review
    cl.post(f"/applications/{aid}/fill", data={"value": "My edited version."})
    with psycopg.connect(DSN) as c:
        assert c.execute("SELECT missing FROM draft").fetchone()[0] == []
        assert "suggestion" not in c.execute("SELECT answers FROM draft").fetchone()[0]


def test_other_users_cannot_request_suggestions_for_my_drafts():
    from app import create_app
    uid, pid = setup_db()
    a = ai_app()
    a.post(f"/postings/{pid}/save", data={"score": "80"})
    with psycopg.connect(DSN) as c:
        aid = c.execute("SELECT application_id FROM application").fetchone()[0]
    other = create_app(DSN, ai_client=FakeAI(), fetch=lambda u: PAGE).test_client()
    other.post("/signup", data={"email": "z@z.com", "password": "another-long-pass", "confirm": "another-long-pass", "csrf": token(other, "/signup")})
    o = Client(other)
    assert o.post(f"/applications/{aid}/suggest").status_code == 404


def test_daily_ai_cap():
    import app as appmod
    uid, pid = setup_db()
    old = appmod.MAX_AI_CALLS_PER_DAY
    appmod.MAX_AI_CALLS_PER_DAY = 0
    try:
        cl = ai_app()
        cl.post(f"/postings/{pid}/save", data={"score": "80"})
        with psycopg.connect(DSN) as c:
            aid = c.execute("SELECT application_id FROM application").fetchone()[0]
        assert b"Daily AI limit" in cl.post(f"/applications/{aid}/suggest", follow_redirects=True).data
        assert b"Daily AI limit" in cl.post("/postings/check", follow_redirects=True).data
    finally:
        appmod.MAX_AI_CALLS_PER_DAY = old


def refresh_app(listings_fetch):
    from app import create_app
    cl = create_app(DSN, ai_client=FakeAI(), fetch=lambda url: PAGE, listings_fetch=listings_fetch).test_client()
    login(cl)
    return Client(cl)


def test_refresh_button_adds_new_postings_and_reports_the_change():
    setup_db()
    new = [{"company_name": "NewCo", "title": "Software Engineer I", "url": "http://new", "category": "Software",
            "locations": ["Charlotte, NC"], "active": True, "is_visible": True, "date_posted": 1796000000,
            "sponsorship": "Does Not Offer Sponsorship", "degrees": ["Bachelor's"]}]
    cl = refresh_app(lambda: new)
    r = cl.post("/postings/refresh", follow_redirects=True)
    assert b"Refreshed: 1 listings read, 2 open now (+1 since last time)" in r.data
    assert b"NewCo" in cl.get("/postings").data


def test_refresh_survives_a_network_failure():
    setup_db()
    def boom():
        raise ConnectionError("offline")
    r = refresh_app(boom).post("/postings/refresh", follow_redirects=True)
    assert b"Couldn" in r.data and b"ConnectionError" in r.data


def test_refresh_requires_login_and_csrf():
    setup_db()
    from app import create_app
    anon = create_app(DSN, listings_fetch=lambda: []).test_client()
    assert anon.post("/postings/refresh").status_code in (302, 400, 403)
