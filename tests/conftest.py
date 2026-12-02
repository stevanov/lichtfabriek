"""Shared fixtures: a console app wired to a publisher that records instead
of talking to a broker."""

import json
import re
from types import SimpleNamespace

import pytest

from shared import crypto

SECRET_KEY = "5f" * 32
ADMIN_BOOTSTRAP = "bootstrap-pass-1"
ADMIN_PASSWORD = "admin-pass-123"


def console_config(tmp_path, **env):
    from console.config import Config

    env.setdefault("PAYLOAD_KEY", crypto.new_key())
    env.setdefault("SECRET_KEY", SECRET_KEY)
    env.setdefault("ADMIN_PASSWORD", ADMIN_BOOTSTRAP)
    env.setdefault("SQLITE_PATH", str(tmp_path / "console.db"))
    env.setdefault("RATE_LIMIT_PER_MINUTE", "1000")
    env.setdefault("PASSWORD_ITERATIONS", "1000")   # fast tests; stored per hash
    return Config.from_env(None, environ=env)


def make_fake_publisher(cfg, db):
    from console.publisher import Publisher

    class FakePublisher(Publisher):
        """The real publisher minus the network: records what would go out."""

        def __init__(self, cfg, db):
            super().__init__(cfg, db)
            self.connected = True
            self.sent = []      # (topic, message, retain)
            self.fail = None    # an exception to raise instead of sending
            self.report = None  # what pi_status() returns
            self.unreadable = None  # what pi_unreadable() returns

        def start(self):
            pass

        def publish(self, topic, message, retain):
            self.check_size(topic, message)
            if self.fail is not None:
                raise self.fail
            self.sent.append((topic, message, retain))
            return self.db.next_counter()

        def pi_status(self):
            return self.report

        def pi_unreadable(self):
            return self.unreadable

    return FakePublisher(cfg, db)


def csrf(client) -> str:
    """The CSRF token of this client's session, as a form would carry it."""
    with client.session_transaction() as session:
        if "csrf" in session:
            return session["csrf"]
    page = client.get("/login", follow_redirects=True).get_data(as_text=True)
    return re.search(r'name="_csrf" value="([0-9a-f]{32})"', page).group(1)


def post(client, url, data=None, **kwargs):
    data = dict(data or {})
    data.setdefault("_csrf", csrf(client))
    return client.post(url, data=data, **kwargs)


def flashes(response) -> list[tuple[str, str]]:
    import html

    return [(kind, html.unescape(text)) for kind, text in re.findall(
        r'<div class="flash (\w+)">(.*?)</div>', response.get_data(as_text=True), re.S)]


def editor_data(response) -> dict:
    import html

    block = re.search(r'<script type="application/json" id="editor-data">(.*?)</script>',
                      response.get_data(as_text=True), re.S).group(1)
    return json.loads(html.unescape(block))


@pytest.fixture()
def rig(tmp_path):
    """A console with a bootstrapped admin whose password is still unchanged."""
    from console.app import create_app
    from console.db import ConsoleDB

    def build(**env):
        cfg = console_config(tmp_path, **env)
        db = ConsoleDB(cfg.sqlite_path, iterations=cfg.password_iterations)
        publisher = make_fake_publisher(cfg, db)
        app = create_app(cfg, db=db, publisher=publisher)
        app.config["TESTING"] = True
        r = SimpleNamespace(app=app, db=db, publisher=publisher, cfg=cfg,
                            ctx=app.extensions["lichtfabriek"])
        r.client = app.test_client

        def login(username, password, client=None):
            client = client or app.test_client()
            response = post(client, "/login", {"username": username, "password": password})
            assert response.status_code == 302, response.get_data(as_text=True)
            return client

        def admin():
            """A logged-in admin who has already replaced the bootstrap password."""
            if db.get_user("admin")["must_change_password"]:
                db.set_password("admin", ADMIN_PASSWORD)
            return login("admin", ADMIN_PASSWORD)

        def user(name="bob", password="bob-pass-123", is_admin=False):
            """A logged-in ordinary user with their own password already set."""
            if db.get_user(name) is None:
                db.create_user(name, password, is_admin=is_admin,
                               must_change_password=False)
            return login(name, password)

        r.login, r.admin, r.user = login, admin, user
        return r

    built = build()
    built.rebuild = build
    yield built
    built.db.close()
