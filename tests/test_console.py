"""Tests for the console web app (V6, V7, V11, V14, V15, V18, V19)."""

import json
import re
import time

import pytest

from conftest import ADMIN_BOOTSTRAP, ADMIN_PASSWORD, csrf, editor_data, flashes, post
from console.publisher import NotConnected, Unconfirmed
from shared import schema, version

STEPS = [
    {"duration_s": 3, "cubes": {"0": {"primitive": "fire", "params": {}}, "1": None}},
    {"duration_s": 2, "cubes": {"1": {"primitive": "static",
                                      "params": {"colors": [[0, 0, 255]]}}}},
]


def publish(client, title="Evening glow", steps=STEPS, description="warm", **kwargs):
    return post(client, "/patterns/new", {
        "title": title, "description": description,
        "steps": steps if isinstance(steps, str) else json.dumps(steps)}, **kwargs)


def actions(rig):
    return [row["action"] for row in rig.db.list_audit()][::-1]


# ---- access: one guard for everything ----

PROTECTED_GETS = ["/", "/patterns", "/patterns/new", "/admin", "/change-password",
                  "/status.json"]
PROTECTED_POSTS = ["/patterns/new", "/patterns/x/activate", "/patterns/x/delete",
                   "/patterns/revoke", "/admin/users", "/admin/sign", "/logout",
                   "/change-password"]


@pytest.mark.parametrize("url", PROTECTED_GETS)
def test_anonymous_get_goes_to_login(rig, url):
    response = rig.client().get(url)
    assert response.status_code == 302
    assert response.headers["Location"].startswith("/login")


@pytest.mark.parametrize("url", PROTECTED_POSTS)
def test_anonymous_post_goes_to_login_and_does_nothing(rig, url):
    response = post(rig.client(), url, {"title": "x", "steps": json.dumps(STEPS),
                                        "action": "sign_on"})
    assert response.status_code == 302
    assert response.headers["Location"].startswith("/login")
    assert rig.publisher.sent == [] and rig.db.list_patterns() == []
    assert actions(rig) == ["bootstrap"], "no audit rows for anonymous requests"


def test_public_pages(rig):
    client = rig.client()
    assert client.get("/login").status_code == 200
    assert client.get("/healthz").get_data() == b"ok\n"
    assert client.get("/static/viz.js").status_code == 200
    assert client.get("/nope").status_code == 404


def test_login_logout_roundtrip(rig):
    client = rig.admin()
    assert client.get("/patterns").status_code == 200
    assert client.get("/logout").status_code == 405, "logging out is a POST"
    assert post(client, "/logout").headers["Location"] == "/login"
    assert client.get("/patterns").status_code == 302
    assert actions(rig) == ["bootstrap", "login", "logout"]


def test_wrong_password(rig):
    client = rig.client()
    response = post(client, "/login", {"username": "admin", "password": "nope"})
    assert response.status_code == 401
    assert flashes(response) == [("error", "Invalid credentials.")]
    response = post(client, "/login", {"username": "nobody", "password": "nope"})
    assert response.status_code == 401
    assert actions(rig)[1:] == ["login_failed", "login_failed"]
    assert client.get("/patterns").status_code == 302


def test_session_is_renewed_at_login(rig):
    client = rig.client()
    before = csrf(client)
    post(client, "/login", {"username": "admin", "password": ADMIN_BOOTSTRAP})
    assert csrf(client) != before, "a token from before the login is worthless"


@pytest.mark.parametrize("target, lands_on", [
    ("/admin", "/admin"),
    ("/patterns?mine=1", "/patterns?mine=1"),
    ("//evil.example/x", "/patterns"),
    ("/\\evil.example/x", "/patterns"),
    ("https://evil.example/", "/patterns"),
    ("/ok\\..\\evil", "/patterns"),
    ("javascript:alert(1)", "/patterns"),
])
def test_next_only_leads_inside_the_site(rig, target, lands_on):
    rig.db.set_password("admin", ADMIN_PASSWORD)
    client = rig.client()
    response = post(client, "/login", {"username": "admin", "password": ADMIN_PASSWORD},
                    query_string={"next": target})
    assert response.headers["Location"] == lands_on


def test_first_login_forces_a_password_change_everywhere(rig):
    """A guard, not a suggestion: nothing else works until it is done."""
    client = rig.login("admin", ADMIN_BOOTSTRAP)
    for url in ("/patterns", "/patterns/new", "/admin", "/status.json"):
        assert client.get(url).headers["Location"] == "/change-password"
    assert publish(client).headers["Location"] == "/change-password"
    assert post(client, "/admin/sign", {"action": "sign_on"}).headers[
        "Location"] == "/change-password"
    assert rig.publisher.sent == []
    assert client.get("/change-password").status_code == 200
    response = post(client, "/change-password", {
        "current": ADMIN_BOOTSTRAP, "password": "my-own-password",
        "password2": "my-own-password"})
    assert response.headers["Location"] == "/patterns"
    assert client.get("/admin").status_code == 200


@pytest.mark.parametrize("form, message", [
    ({"current": "wrong", "password": "new-password-1", "password2": "new-password-1"},
     "The current password is not correct."),
    ({"current": ADMIN_PASSWORD, "password": "short", "password2": "short"},
     "Password must be 8 to 256 characters."),
    ({"current": ADMIN_PASSWORD, "password": "x" * 257, "password2": "x" * 257},
     "Password must be 8 to 256 characters."),
    ({"current": ADMIN_PASSWORD, "password": "new-password-1", "password2": "new-password-2"},
     "Passwords do not match."),
    ({"current": ADMIN_PASSWORD, "password": ADMIN_PASSWORD, "password2": ADMIN_PASSWORD},
     "The new password must differ from the current one."),
])
def test_change_password_rules(rig, form, message):
    client = rig.admin()
    response = post(client, "/change-password", form)
    assert response.status_code == 400 and flashes(response) == [("error", message)]
    assert rig.db.verify_password("admin", ADMIN_PASSWORD)


def test_changing_the_password_ends_every_other_session(rig):
    here, elsewhere = rig.admin(), rig.admin()
    post(here, "/change-password", {"current": ADMIN_PASSWORD,
                                    "password": "brand-new-pass", "password2": "brand-new-pass"})
    assert here.get("/patterns").status_code == 200
    assert elsewhere.get("/patterns").headers["Location"].startswith("/login")


def test_session_of_a_user_that_does_not_exist_is_worthless(rig):
    """The login check used to look at the cookie only."""
    client = rig.client()
    with client.session_transaction() as session:
        session["user"] = "ghost"
        session["sv"] = 0
        session["csrf"] = "t" * 32
    assert client.get("/patterns").status_code == 302
    assert publish(client).headers["Location"].startswith("/login")
    assert rig.db.list_patterns() == [] and rig.publisher.sent == []


def test_a_banned_user_is_out_at_once(rig):
    bob = rig.user("bob")
    assert bob.get("/patterns").status_code == 200
    rig.db.set_banned("bob", True)
    response = bob.get("/patterns", follow_redirects=True)
    assert flashes(response) == [("error", "Account suspended.")]
    assert publish(bob).status_code == 302 and rig.publisher.sent == []
    response = post(rig.client(), "/login", {"username": "bob", "password": "bob-pass-123"})
    assert response.status_code == 401


@pytest.mark.parametrize("method, url, data", [
    ("get", "/admin", None),
    ("post", "/admin/users", {"action": "create", "username": "eve", "password": "eve-pass-123"}),
    ("post", "/admin/sign", {"action": "sign_off"}),
])
def test_admin_pages_are_for_admins(rig, method, url, data):
    bob = rig.user("bob")
    response = bob.get(url) if method == "get" else post(bob, url, data)
    assert response.status_code == 403
    assert rig.db.get_user("eve") is None and rig.publisher.sent == []


def test_admin_rights_come_from_the_database_not_the_cookie(rig):
    bob = rig.user("bob")
    with bob.session_transaction() as session:
        session["is_admin"] = True
    assert bob.get("/admin").status_code == 403


# ---- CSRF, limits, headers ----

def test_post_without_or_with_a_foreign_csrf_token_is_refused(rig):
    client = rig.admin()
    assert client.post("/patterns/revoke").status_code == 400
    assert client.post("/patterns/revoke", data={"_csrf": csrf(rig.client())}).status_code == 400
    assert client.post("/logout", data={"_csrf": ""}).status_code == 400
    assert rig.client().post("/login", data={"username": "admin",
                                             "password": ADMIN_PASSWORD}).status_code == 400
    assert rig.publisher.sent == []
    assert post(client, "/patterns/revoke").status_code == 302


def test_rate_limit_covers_login_and_everything_that_publishes(rig):
    limited = rig.rebuild(RATE_LIMIT_PER_MINUTE="3")
    limited.db.set_password("admin", ADMIN_PASSWORD)
    client = limited.client()
    for _ in range(3):
        assert post(client, "/login", {"username": "admin", "password": "x"}).status_code == 401
    response = post(client, "/login", {"username": "admin", "password": ADMIN_PASSWORD})
    assert response.status_code == 429, "even the right password has to wait"
    assert flashes(response) == [("error", "Rate limit reached — try again in a minute.")]

    limited = rig.rebuild(RATE_LIMIT_PER_MINUTE="3")
    client = limited.admin()                      # 1 of 3
    publish(client)                               # 2
    post(client, "/patterns/revoke")              # 3
    count = len(limited.publisher.sent)
    for url, data in (("/patterns/revoke", None), ("/admin/sign", {"action": "sign_on"}),
                      ("/patterns/new", {"title": "x", "steps": json.dumps(STEPS)})):
        response = post(client, url, data, follow_redirects=True)
        assert ("error", "Rate limit reached — try again in a minute.") in flashes(response)
    assert len(limited.publisher.sent) == count


def test_rate_limit_is_per_client_and_proxy_aware(rig):
    limited = rig.rebuild(RATE_LIMIT_PER_MINUTE="2", TRUST_PROXY="1")
    client = limited.client()

    def attempt(forwarded):
        return post(client, "/login", {"username": "admin", "password": "x"},
                    headers={"X-Forwarded-For": forwarded}).status_code

    assert [attempt("6.6.6.6, 10.0.0.1") for _ in range(3)] == [401, 401, 429]
    # only the last hop counts: a client cannot talk its way into a new bucket
    assert attempt("1.2.3.4, 10.0.0.1") == 429
    assert attempt("6.6.6.6, 10.0.0.2") == 401
    assert limited.db.list_audit()[0]["ip"] == "10.0.0.2"


def test_forwarded_header_is_ignored_unless_behind_a_proxy(rig):
    client = rig.client()
    post(client, "/login", {"username": "admin", "password": "x"},
         headers={"X-Forwarded-For": "6.6.6.6"})
    assert rig.db.list_audit()[0]["ip"] == "127.0.0.1"


def test_security_headers_and_no_inline_code(rig):
    client = rig.admin()
    for url in ("/login", "/patterns", "/patterns/new", "/admin", "/change-password"):
        response = client.get(url)
        policy = response.headers["Content-Security-Policy"]
        assert "default-src 'self'" in policy and "unsafe" not in policy
        assert "frame-ancestors 'none'" in policy
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["X-Frame-Options"] == "DENY"
        assert response.headers["Cache-Control"] == "no-store"
        page = response.get_data(as_text=True)
        # the policy forbids inline code, so the pages must not rely on any
        assert not re.search(r"<script(?![^>]*\b(src=|type=\"application/json\"))", page), url
        assert not re.search(r"<style|\sstyle=|\son[a-z]+=", page), url
    assert "no-store" not in client.get("/static/app.css").headers.get("Cache-Control", "")


def test_session_cookie_flags(rig):
    response = post(rig.client(), "/login", {"username": "admin", "password": ADMIN_BOOTSTRAP})
    cookie = response.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Secure" not in cookie
    secure = rig.rebuild(COOKIE_SECURE="1")
    response = post(secure.client(), "/login", {"username": "admin",
                                                "password": ADMIN_BOOTSTRAP})
    assert "Secure" in response.headers["Set-Cookie"]


def test_oversized_request_is_refused(rig):
    client = rig.admin()
    response = publish(client, description="x" * 300_000)
    assert response.status_code == 413 and rig.db.list_patterns() == []


# ---- publishing a pattern ----

def test_publish_stores_the_people_data_here_and_sends_none_of_it(rig):
    bob = rig.user("bob")
    response = publish(bob, follow_redirects=True)
    assert flashes(response) == [("ok", "Pattern Evening glow published.")]
    topic, message, retain = rig.publisher.sent[0]
    assert topic == rig.cfg.topics.pattern_set and retain is True
    canonical = schema.canonical_steps(STEPS)
    assert message == {"pattern_id": message["pattern_id"],
                       "pattern_hash": schema.pattern_hash(canonical), "steps": canonical}
    # V19: creator, IP, title and description stay in the console database
    wire = json.dumps(message)
    for private in ("bob", "127.0.0.1", "Evening glow", "warm"):
        assert private not in wire
    row = rig.db.get_pattern(message["pattern_id"])
    assert (row["creator"], row["posting_ip"], row["title"], row["description"]) == (
        "bob", "127.0.0.1", "Evening glow", "warm")
    assert row["active"] == 1 and row["steps"] == canonical
    assert actions(rig)[-1] == "publish"


@pytest.mark.parametrize("steps, expect", [
    ("{not json", "steps is not valid JSON"),
    ("", "steps is not valid JSON"),
    ("[]", "non-empty"),
    ('{"a": 1}', "non-empty"),
    ([{"duration_s": 2, "cubes": {"0": {"primitive": "laser", "params": {}}}}], "unknown"),
    ([{"duration_s": 2, "cubes": {"0": {"primitive": "strobe", "params": {"speed": 20}}}}],
     "params.speed"),
    ([{"duration_s": 0.1, "cubes": {"0": None}}], "duration_s"),
    ('[{"duration_s": 1' + "0" * 400 + ', "cubes": {"0": null}}]', "duration_s"),
    ([{"duration_s": 2, "cubes": {"0": {"primitive": "sine",
                                       "params": {"colors": [[255, 0, 0]]}}}}], "at least 2"),
])
def test_invalid_pattern_keeps_the_editor_and_changes_nothing(rig, steps, expect):
    """Used to be a redirect that threw the work away, or a plain 500."""
    client = rig.admin()
    response = publish(client, title="Keep me", steps=steps, description="and me")
    assert response.status_code == 400
    kind, text = flashes(response)[0]
    assert kind == "error" and text.startswith("Invalid pattern:") and expect in text
    page = response.get_data(as_text=True)
    assert 'value="Keep me"' in page and ">and me</textarea>" in page
    if isinstance(steps, list):
        assert editor_data(response)["steps"] == steps
    assert rig.db.list_patterns() == [] and rig.publisher.sent == []


@pytest.mark.parametrize("title, description, message", [
    ("", "", "Give the pattern a title (at most 80 characters)."),
    ("   ", "", "Give the pattern a title (at most 80 characters)."),
    ("T" * 81, "", "Give the pattern a title (at most 80 characters)."),
    ("Fine", "d" * 501, "The description is too long (at most 500 characters)."),
])
def test_title_and_description_limits(rig, title, description, message):
    response = publish(rig.admin(), title=title, description=description)
    assert response.status_code == 400 and flashes(response) == [("error", message)]
    assert editor_data(response)["steps"] == STEPS
    assert rig.db.list_patterns() == []


def test_pattern_too_large_for_the_pi_is_refused_before_it_is_saved(rig):
    colors = [[i, i, i] for i in range(16)]
    big = [{"duration_s": 1, "cubes": {str(c): {"primitive": "fade",
                                               "params": {"colors": colors, "offset": 0.123456}}
                                       for c in range(3)}} for _ in range(20)]
    schema.canonical_steps(big)                   # valid, just big
    response = publish(rig.admin(), steps=big)
    assert response.status_code == 400
    assert flashes(response) == [
        ("error", "This pattern is too large for the Pi: use fewer steps or colors.")]
    assert rig.db.list_patterns() == [] and rig.publisher.sent == []


@pytest.mark.parametrize("error, reason", [
    (NotConnected("no connection to the MQTT broker"), "no connection to the MQTT broker"),
    (Unconfirmed("the broker did not confirm in time"), "the broker did not confirm in time"),
])
def test_publish_failure_is_reported_honestly(rig, error, reason):
    client = rig.admin()
    rig.publisher.fail = error
    response = publish(client, follow_redirects=True)
    assert flashes(response) == [("error", (
        f"Pattern Evening glow is saved but could not be published ({reason}). "
        "Use Activate to try again."))]
    saved = rig.db.list_patterns()
    assert len(saved) == 1 and not saved[0]["active"]
    assert actions(rig)[-1] == "publish_failed"
    # and Activate does what the message says
    rig.publisher.fail = None
    post(client, f"/patterns/{saved[0]['pattern_id']}/activate")
    assert rig.db.get_active()["pattern_id"] == saved[0]["pattern_id"]


def test_old_form_fields_are_not_a_way_in(rig):
    """The pre-alpha2 form (primitive/speed/colors fields) is gone."""
    response = post(rig.admin(), "/patterns/new", {
        "title": "x", "primitive": "static", "speed": "1", "colors": "a,b,c"})
    assert response.status_code == 400 and rig.publisher.sent == []


def test_editor_page_carries_everything_the_script_needs(rig):
    response = rig.admin().get("/patterns/new")
    data = editor_data(response)
    assert set(data["table"]["primitives"]) == schema.PRIMITIVES
    assert data["table"]["limits"]["max_speed"] == 3.0
    assert data["limits"] == {"min_step": 0.5, "max_steps": 20}
    assert data["steps"] is None and data["strings"]["(keep)"] == "(keep)"
    page = response.get_data(as_text=True)
    assert page.count("<strong>") >= len(schema.PRIMITIVES), "the reference table"
    for script in ("viz.js", "editor.js", "theme.js"):
        assert f"/static/{script}" in page


def test_use_as_template_prefills_the_editor(rig):
    client = rig.admin()
    publish(client, title="Original")
    pattern_id = rig.db.list_patterns()[0]["pattern_id"]
    response = client.get(f"/patterns/new?from={pattern_id}")
    assert editor_data(response)["steps"] == schema.canonical_steps(STEPS)
    assert 'value="Original"' in response.get_data(as_text=True)
    assert editor_data(client.get("/patterns/new?from=nope"))["steps"] is None


# ---- activate, revoke, delete ----

def seeded(rig, pattern_id="p1", title="Stored", creator="admin", steps=STEPS):
    canonical = steps if steps is not STEPS else schema.canonical_steps(steps)
    rig.db.add_pattern(pattern_id, "", title, "", creator, "10.0.0.9", canonical)
    return pattern_id


def test_activate_publishes_the_stored_pattern(rig):
    client = rig.admin()
    seeded(rig)
    response = post(client, "/patterns/p1/activate", follow_redirects=True)
    assert flashes(response) == [("ok", "Pattern Stored activated.")]
    _, message, retain = rig.publisher.sent[0]
    assert message["pattern_id"] == "p1" and retain is True
    assert message["pattern_hash"] == schema.pattern_hash(schema.canonical_steps(STEPS))
    assert rig.db.get_active()["pattern_id"] == "p1"
    assert post(client, "/patterns/nope/activate").status_code == 404


def test_activate_checks_a_stored_pattern_against_todays_rules(rig):
    """The console used to say 'activated' while the Pi silently refused."""
    client = rig.admin()
    stale = [{"duration_s": 5, "cubes": {"0": {"primitive": "sine",
                                              "params": {"colors": [[255, 0, 0]]}}}}]
    seeded(rig, "ok1")
    seeded(rig, "stale1", "Old sine", steps=stale)
    post(client, "/patterns/ok1/activate", follow_redirects=True)
    response = post(client, "/patterns/stale1/activate", follow_redirects=True)
    kind, text = flashes(response)[0]
    assert kind == "error" and "Old sine is no longer valid" in text and "at least 2" in text
    assert len(rig.publisher.sent) == 1 and rig.db.get_active()["pattern_id"] == "ok1"


def test_activate_failure_changes_nothing(rig):
    client = rig.admin()
    seeded(rig, "a")
    seeded(rig, "b")
    post(client, "/patterns/a/activate")
    rig.publisher.fail = NotConnected("no connection to the MQTT broker")
    response = post(client, "/patterns/b/activate", follow_redirects=True)
    assert flashes(response)[-1] == ("error", (
        "Publishing failed (no connection to the MQTT broker). Nothing changed."))
    assert rig.db.get_active()["pattern_id"] == "a"
    assert actions(rig)[-1] == "activate_failed"


def test_revoke_sends_the_default_show_retained(rig):
    client = rig.admin()
    seeded(rig)
    post(client, "/patterns/p1/activate")
    response = post(client, "/patterns/revoke", follow_redirects=True)
    assert flashes(response)[-1] == ("ok", "Revoked: the cubes are back on the default show.")
    assert rig.publisher.sent[-1] == (rig.cfg.topics.pattern_set, {"default": True}, True)
    assert rig.db.get_active() is None
    # a failing revoke leaves the console's idea of the active pattern alone
    post(client, "/patterns/p1/activate")
    rig.publisher.fail = Unconfirmed("the broker did not confirm in time")
    post(client, "/patterns/revoke")
    assert rig.db.get_active()["pattern_id"] == "p1"


def test_delete_is_for_the_creator_or_an_admin_and_not_the_active_pattern(rig):
    admin, bob, carl = rig.admin(), rig.user("bob"), rig.user("carl", "carl-pass-123")
    seeded(rig, "bobs", "Bob's", creator="bob")
    assert post(carl, "/patterns/bobs/delete").status_code == 403
    post(bob, "/patterns/bobs/activate")
    response = post(bob, "/patterns/bobs/delete", follow_redirects=True)
    assert flashes(response)[-1] == (
        "error", "The active pattern cannot be deleted: revoke it first.")
    post(bob, "/patterns/revoke")
    response = post(bob, "/patterns/bobs/delete", follow_redirects=True)
    assert flashes(response)[-1] == ("ok", "Pattern Bob's deleted.")
    assert rig.db.get_pattern("bobs") is None
    seeded(rig, "bobs2", creator="bob")
    assert post(admin, "/patterns/bobs2/delete").status_code == 302
    assert rig.db.get_pattern("bobs2") is None
    assert post(admin, "/patterns/bobs2/delete").status_code == 404


def test_patterns_page_lists_and_filters(rig):
    admin = rig.admin()
    seeded(rig, "a", "Alpha <b>", creator="admin")
    seeded(rig, "b", "Beta", creator="bob")
    page = admin.get("/patterns").get_data(as_text=True)
    assert "Alpha &lt;b&gt;" in page and "Beta" in page and "Alpha <b>" not in page
    mine = admin.get("/patterns?mine=1").get_data(as_text=True)
    assert "Alpha" in mine and "Beta" not in mine
    assert "/patterns/b/delete" in page, "an admin may delete anyone's pattern"
    bob = rig.user("bob")
    page = bob.get("/patterns").get_data(as_text=True)
    assert "/patterns/b/delete" in page and "/patterns/a/delete" not in page


# ---- admin: users ----

def test_created_users_must_choose_their_own_password(rig):
    """An admin-chosen password used to stay valid forever."""
    admin = rig.admin()
    response = post(admin, "/admin/users", {"action": "create", "username": "dana",
                                            "password": "from-the-admin"},
                    follow_redirects=True)
    assert flashes(response)[0][1].startswith("User dana created.")
    assert rig.db.get_user("dana")["must_change_password"] == 1
    dana = rig.login("dana", "from-the-admin")
    assert dana.get("/patterns").headers["Location"] == "/change-password"


@pytest.mark.parametrize("form, message", [
    ({"username": "has space", "password": "long-enough-1"}, "A username is 1 to 32"),
    ({"username": "x" * 33, "password": "long-enough-1"}, "A username is 1 to 32"),
    ({"username": "", "password": "long-enough-1"}, "A username is 1 to 32"),
    ({"username": "<script>", "password": "long-enough-1"}, "A username is 1 to 32"),
    ({"username": "erin", "password": "short"}, "Password must be 8 to 256"),
    ({"username": "admin", "password": "long-enough-1"}, "User already exists."),
])
def test_create_user_rules(rig, form, message):
    response = post(rig.admin(), "/admin/users", dict(form, action="create"),
                    follow_redirects=True)
    kind, text = flashes(response)[0]
    assert kind == "error" and text.startswith(message)
    assert len(rig.db.list_users()) == 1


def test_reset_password_ends_sessions_and_forces_a_change(rig):
    admin, bob = rig.admin(), rig.user("bob")
    post(admin, "/admin/users", {"action": "reset", "username": "bob",
                                 "password": "temporary-pass"})
    assert bob.get("/patterns").headers["Location"].startswith("/login")
    assert not rig.db.verify_password("bob", "bob-pass-123")
    bob = rig.login("bob", "temporary-pass")
    assert bob.get("/patterns").headers["Location"] == "/change-password"
    assert actions(rig)[-2] == "user_reset_password"


def test_ban_rules(rig):
    admin = rig.admin()
    rig.user("bob")
    response = post(admin, "/admin/users", {"action": "ban", "username": "admin"},
                    follow_redirects=True)
    assert flashes(response) == [("error", "You cannot ban yourself.")]
    assert not rig.db.get_user("admin")["banned"]
    post(admin, "/admin/users", {"action": "ban", "username": "bob"})
    assert rig.db.get_user("bob")["banned"]
    post(admin, "/admin/users", {"action": "unban", "username": "bob"})
    assert not rig.db.get_user("bob")["banned"]
    assert post(admin, "/admin/users", {"action": "ban", "username": "nobody"}).status_code == 404
    assert post(admin, "/admin/users", {"action": "promote", "username": "bob"}).status_code == 400


def test_there_is_always_an_admin_left(rig):
    """Whoever bans is an admin and cannot ban themselves, so the console
    can never end up without one (the only admin used to be able to)."""
    first = rig.admin()
    second = rig.user("root2", "root2-pass-123", is_admin=True)
    post(second, "/admin/users", {"action": "ban", "username": "admin"})
    assert rig.db.get_user("admin")["banned"], "with two admins, one may ban the other"
    assert first.get("/admin").status_code == 302, "and the banned one is out"
    response = post(second, "/admin/users", {"action": "ban", "username": "root2"},
                    follow_redirects=True)
    assert flashes(response)[-1] == ("error", "You cannot ban yourself.")
    assert not rig.db.get_user("root2")["banned"]
    assert second.get("/admin").status_code == 200


def test_admin_page_shows_users_and_audit(rig):
    admin = rig.admin()
    rig.user("bob")
    page = admin.get("/admin").get_data(as_text=True)
    assert "bob" in page and "bootstrap" in page and "login" in page
    assert 'value="ban"' in page and 'value="reset"' in page
    # no ban button for yourself
    assert len(re.findall(r'name="action" value="ban"', page)) == 1


# ---- admin: sign ----

def test_sign_override_is_a_momentary_command(rig):
    admin = rig.admin()
    response = post(admin, "/admin/sign", {"action": "sign_on"}, follow_redirects=True)
    assert flashes(response) == [("ok", "Sign forced on for one hour.")]
    post(admin, "/admin/sign", {"action": "sign_off"})
    assert rig.publisher.sent == [
        (rig.cfg.topics.sign_set, {"on": True}, False),    # not retained: a late
        (rig.cfg.topics.sign_set, {"on": False}, False),   # override would be wrong
    ]
    assert post(admin, "/admin/sign", {"action": "explode"}).status_code == 400


def test_sign_schedule(rig):
    admin = rig.admin()
    post(admin, "/admin/sign", {"action": "schedule", "start": "18:00", "stop": "23:30",
                                "enabled": "on"})
    post(admin, "/admin/sign", {"action": "schedule", "start": "18:00", "stop": "23:30"})
    assert rig.publisher.sent == [
        (rig.cfg.topics.sign_schedule,
         {"schedule": {"enabled": True, "start": "18:00", "stop": "23:30"}}, True),
        (rig.cfg.topics.sign_schedule,
         {"schedule": {"enabled": False, "start": "18:00", "stop": "23:30"}}, True),
    ]
    response = post(admin, "/admin/sign", {"action": "schedule", "start": "25:00",
                                           "stop": "x"}, follow_redirects=True)
    kind, text = flashes(response)[-1]
    assert kind == "error" and text.startswith("Invalid schedule:")
    assert len(rig.publisher.sent) == 2
    rig.publisher.fail = NotConnected("no connection to the MQTT broker")
    response = post(admin, "/admin/sign", {"action": "sign_on"}, follow_redirects=True)
    assert flashes(response)[-1][0] == "error" and actions(rig)[-1] == "sign_publish_failed"


# ---- what the Pi reports ----

def report(rig, age=1, retained=False, **status):
    base = {"v": "v26.11_0.0-test", "ts": int(time.time()) - age, "clock": True, "every": 30,
            "pattern": None, "db": True, "reject": None,
            "sign": {"on": True, "override": None, "schedule": None},
            "output": {"driver": "pigpio", "ok": True, "errors": 0, "holds": 0}}
    base.update(status)
    rig.publisher.report = {"status": base, "received": time.time() - age,
                            "retained": retained}


def unreadable(rig, kind="format", theirs=3, ours=2, age=120):
    """What the publisher keeps about a status message it could not read."""
    rig.publisher.unreadable = {"kind": kind, "theirs": theirs, "ours": ours,
                                "received": time.time() - age}


def view(rig, client):
    return client.get("/status.json").get_json()


def test_status_without_any_report(rig):
    admin = rig.admin()
    assert view(rig, admin) == {"level": "warn", "headline": "No status from the Pi yet.",
                                "notes": []}
    rig.publisher.connected = False
    assert view(rig, admin)["level"] == "error"
    assert view(rig, admin)["headline"] == "No connection to the MQTT broker."


def test_status_online_and_in_sync(rig):
    admin = rig.admin()
    report(rig)
    assert view(rig, admin) == {
        "level": "ok", "notes": [],
        "headline": "Pi online · v26.11_0.0-test · showing: the default show · sign on"}
    seeded(rig, "p1", "Evening glow")
    post(admin, "/patterns/p1/activate")
    report(rig, pattern={"id": "p1", "hash": "abc"})
    assert "showing: Evening glow" in view(rig, admin)["headline"]
    assert "Pi online" in admin.get("/patterns").get_data(as_text=True)


def test_status_tells_when_the_pi_did_not_follow(rig):
    """The answer to 'the console said published, but nothing happened'."""
    admin = rig.admin()
    seeded(rig, "p1", "Evening glow")
    post(admin, "/patterns/p1/activate")
    report(rig, pattern=None, reject={"topic": "pattern/set", "ts": 1,
                                      "reason": "replay: counter 1 is not above 400"})
    status = view(rig, admin)
    assert status["level"] == "warn"
    assert status["notes"] == [
        "The Pi is not showing what the console published last.",
        "The Pi refused a message on pattern/set: replay: counter 1 is not above 400"]


def test_status_reports_hardware_and_clock_trouble(rig):
    admin = rig.admin()
    report(rig, clock=False, db=False,
           output={"driver": "pigpio", "ok": False, "errors": 9, "holds": 12},
           sign={"on": False, "override": {"on": False, "left": 1500}, "schedule": None})
    status = view(rig, admin)
    assert status["level"] == "warn" and "sign off" in status["headline"]
    assert status["notes"] == [
        "The LED driver (pigpio) is not responding.",
        "The Pi cannot save its state (check the SD card).",
        "The Pi's clock is not set, so the sign schedule is not applied.",
        "The flash guard stepped in 12 times since the Pi started.",
        "Sign forced off for another 25 min."]


def test_status_offline_and_of_unknown_age(rig):
    admin = rig.admin()
    report(rig, age=600)
    status = view(rig, admin)
    assert status["level"] == "error"
    assert status["headline"].startswith("Pi offline, last heard 10 min ago")
    # a Pi that was stopped cleanly says so: no need to wait for it to be late
    report(rig, age=2, stopping=True)
    assert view(rig, admin)["headline"].startswith("Pi offline, last heard 2 s ago")
    # a retained status from a Pi without a clock: no telling how old it is
    report(rig, age=600, retained=True, clock=False)
    assert view(rig, admin)["headline"].startswith("Pi status of unknown age")
    # the same status arriving live is judged by when it arrived
    report(rig, age=2, clock=False)
    assert view(rig, admin)["headline"].startswith("Pi online")


def test_status_says_why_the_pi_cannot_be_read(rig):
    """A Pi on another release, or with another key, used to look exactly
    like no Pi at all: 'No status from the Pi yet.'"""
    admin = rig.admin()
    unreadable(rig)
    assert view(rig, admin) == {
        "level": "warn", "headline": "No status from the Pi yet.",
        "notes": ["The last message on the Pi's status topic (2 min ago) is in message "
                  "format 3; this console uses format 2. The Pi and the console probably "
                  "run different releases: install the same release on both."]}
    unreadable(rig, "key", None, "k1", age=300)
    assert view(rig, admin)["notes"] == [
        "The last message on the Pi's status topic (5 min ago) cannot be opened with "
        "this console's key. If it is from the Pi, PAYLOAD_KEY differs: it must be the "
        "same on both sides."]
    unreadable(rig, "key", "site-b", "k1")
    assert view(rig, admin)["notes"] == [
        "The last message on the Pi's status topic (2 min ago) uses key id site-b; this "
        "console uses k1. If it is from the Pi, KEY_ID differs: it must be the same on "
        "both sides, with the same PAYLOAD_KEY."]
    for url in ("/patterns", "/admin"):
        assert "uses key id site-b" in admin.get(url).get_data(as_text=True)
    admin.set_cookie("lf_lang", "nl")
    assert view(rig, admin)["notes"][0].startswith(
        "Het laatste bericht op het statustopic van de Pi (2 min geleden) gebruikt "
        "sleutel-id site-b; deze console gebruikt k1.")


def test_status_keeps_quiet_about_other_peoples_messages(rig):
    """The broker is public. While the Pi's own status is fresh, a message
    on its topic that the console cannot read is not the Pi."""
    admin = rig.admin()
    report(rig)
    unreadable(rig, "key", None, "k1")
    assert view(rig, admin) == {
        "level": "ok", "notes": [],
        "headline": "Pi online · v26.11_0.0-test · showing: the default show · sign on"}
    # once the Pi has gone quiet, it is the first thing to look at
    report(rig, age=600)
    status = view(rig, admin)
    assert status["level"] == "error" and status["headline"].startswith("Pi offline")
    assert status["notes"][0].startswith(
        "The last message on the Pi's status topic (2 min ago) cannot be opened")
    report(rig, age=600, retained=True, clock=False)
    status = view(rig, admin)
    assert status["headline"].startswith("Pi status of unknown age")
    assert status["notes"][0].startswith("The last message on the Pi's status topic")


def test_status_flags_a_pi_on_another_release(rig):
    admin = rig.admin()
    ours = rig.ctx.version
    assert version.is_release(ours), "the tests run from a tree with a VERSION file"
    report(rig, v=ours)
    assert view(rig, admin)["level"] == "ok" and view(rig, admin)["notes"] == []
    theirs = version.next_version(ours)
    report(rig, v=theirs)
    status = view(rig, admin)
    assert status["level"] == "warn" and f"Pi online · {theirs} · " in status["headline"]
    assert status["notes"] == [
        f"The Pi runs {theirs}, this console {ours}. Keep both on the same release."]
    # a development build has no release to compare with
    for unknown in ("v26.11_0.0-test", "", version.UNKNOWN_VERSION, 7):
        report(rig, v=unknown)
        assert view(rig, admin)["notes"] == [], unknown
    rig.ctx.version = version.UNKNOWN_VERSION
    report(rig, v=theirs)
    assert view(rig, admin)["notes"] == []


def test_status_survives_a_strange_report(rig):
    admin = rig.admin()
    for strange in ({}, {"status": "nope"}, {"status": {"sign": 5, "output": [], "v": 7,
                                                        "pattern": "x", "reject": "y"},
                                             "received": 0, "retained": True}):
        rig.publisher.report = strange
        assert admin.get("/status.json").status_code == 200
        assert admin.get("/admin").status_code == 200
    for strange in ("nope", {}, {"kind": "format"}, {"kind": "other", "received": 1},
                    {"kind": "key", "theirs": 5, "ours": [], "received": "x"},
                    {"kind": "format", "theirs": None, "ours": None, "received": 1e12}):
        rig.publisher.unreadable = strange
        for report_too in (None, {"status": {"ts": 1, "clock": True}, "received": 0,
                                  "retained": False}):
            rig.publisher.report = report_too
            assert admin.get("/status.json").status_code == 200
            assert admin.get("/admin").status_code == 200


def test_admin_schedule_form_shows_the_pis_schedule(rig):
    admin = rig.admin()
    report(rig, sign={"on": True, "override": None,
                      "schedule": {"enabled": True, "start": "17:15", "stop": "22:45"}})
    page = admin.get("/admin").get_data(as_text=True)
    assert 'value="17:15"' in page and 'value="22:45"' in page
    assert re.search(r'name="enabled"\s+checked', page)


# ---- language ----

def test_dutch_ui_and_messages(rig):
    client = rig.client()
    client.set_cookie("lf_lang", "nl")
    page = client.get("/login").get_data(as_text=True)
    assert '<html lang="nl">' in page and "Inloggen" in page
    response = post(client, "/login", {"username": "admin", "password": "x"})
    assert flashes(response) == [("error", "Ongeldige inloggegevens.")]
    rig.db.set_password("admin", ADMIN_PASSWORD)
    rig.login("admin", ADMIN_PASSWORD, client)
    response = publish(client, follow_redirects=True)
    assert flashes(response) == [("ok", "Patroon Evening glow gepubliceerd.")]
    assert editor_data(client.get("/patterns/new"))["strings"]["(keep)"] == "(behoud)"
    rig.publisher.fail = NotConnected("no connection to the MQTT broker")
    response = post(client, "/patterns/revoke", follow_redirects=True)
    assert flashes(response) == [("error", (
        "Publiceren is mislukt (geen verbinding met de MQTT-broker). "
        "Er is niets veranderd."))]
    client.set_cookie("lf_lang", "xx")
    assert "Log in" in rig.client().get("/login").get_data(as_text=True)


def test_language_switch_sets_a_cookie_and_stays_on_the_site(rig):
    client = rig.client()
    response = post(client, "/lang", {"lang": "nl"},
                    headers={"Referer": "http://localhost/patterns?mine=1"})
    assert response.headers["Location"] == "/patterns?mine=1"
    assert client.get_cookie("lf_lang").value == "nl"
    response = post(client, "/lang", {"lang": "en"},
                    headers={"Referer": "https://evil.example/steal"})
    assert response.headers["Location"] == "/patterns"
    response = post(client, "/lang", {"lang": "klingon"})
    assert client.get_cookie("lf_lang").value == "en"
