"""console Flask app: accounts, patterns, admin, publishing (V6, V7, V11, V18, V19).

`create_app()` builds the app; nothing happens at import time. All access
control is in one place, `_guard`, which runs before every request.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from flask import (
    Blueprint, Flask, abort, current_app, flash, g, jsonify, redirect,
    render_template, request, session, url_for,
)

from console import i18n, passwords
from console.config import Config
from console.db import ConsoleDB
from console.publisher import NotConnected, Publisher, PublishError, TooLarge, Unconfirmed
from console.ratelimit import RateLimiter
from shared import animation, schema
from shared.version import is_release, release_version

log = logging.getLogger("console")

bp = Blueprint("ui", __name__)

MAX_TITLE = 80
MAX_DESCRIPTION = 500
MAX_REQUEST_BYTES = 256 * 1024
PI_OFFLINE_AFTER = 3.0  # missed status intervals before the Pi counts as offline

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
_PUBLIC = {"ui.login", "ui.set_lang", "ui.healthz", "static"}
_ALWAYS_ALLOWED = {"ui.change_password", "ui.logout"}  # with a forced password change
_RATE_LIMITED = {"ui.login", "ui.new_pattern", "ui.activate", "ui.delete_pattern",
                 "ui.revoke", "ui.admin_sign"}


def create_app(cfg: Config | None = None, db: ConsoleDB | None = None,
               publisher=None) -> Flask:
    """Build the console. Tests pass their own config, database and a fake
    publisher; in production everything comes from the environment."""
    if cfg is None:
        cfg = Config.from_env(Path(__file__).parent / ".env")
    cfg.validate()
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=cfg.secret_key,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=cfg.cookie_secure,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=cfg.session_hours),
        MAX_CONTENT_LENGTH=MAX_REQUEST_BYTES,
    )
    if db is None:
        db = ConsoleDB(cfg.sqlite_path, iterations=cfg.password_iterations)
    if publisher is None:
        publisher = Publisher(cfg, db)
        publisher.start()
    app.extensions["lichtfabriek"] = SimpleNamespace(
        cfg=cfg, db=db, publisher=publisher,
        limiter=RateLimiter(cfg.rate_limit_per_minute),
        version=release_version())
    if db.get_user("admin") is None:
        # first admin from ADMIN_PASSWORD, to be changed at first login (V11)
        db.create_user("admin", cfg.admin_password, is_admin=True,
                       must_change_password=True)
        db.audit("system", "bootstrap", "created the initial admin")

    app.jinja_env.globals.update(t=i18n.t, csrf_token=_csrf_token,
                                 current_lang=i18n.current_lang)
    app.jinja_env.filters["ctime"] = _ctime
    app.register_blueprint(bp)
    app.after_request(_security_headers)
    for code in (400, 403, 404, 413, 429):
        app.register_error_handler(code, _error_page)
    return app


def _ctx() -> SimpleNamespace:
    return current_app.extensions["lichtfabriek"]


# ---- helpers ----

def _ctime(ts: float) -> str:
    return datetime.fromtimestamp(ts, _ctx().cfg.tzinfo).strftime("%Y-%m-%d %H:%M")


def _csrf_token() -> str:
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


def _client_ip() -> str:
    # Trust X-Forwarded-For only when told we are behind a proxy (V7), and
    # then only its last hop: that one was added by our own proxy, the rest
    # is whatever the client sent.
    if _ctx().cfg.trust_proxy:
        forwarded = request.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[-1].strip()
    return request.remote_addr or ""


def _flash(key: str, category: str = "ok", **params) -> None:
    """Flash a message in the user's language."""
    flash(i18n.t(key, **params), category)


def _reason(error: Exception) -> str:
    """Why a publish failed, in the user's language."""
    if isinstance(error, NotConnected):
        return i18n.t("no connection to the MQTT broker")
    if isinstance(error, Unconfirmed):
        return i18n.t("the broker did not confirm in time")
    return str(error)


def _safe_next(target: str | None) -> str:
    """A redirect target inside this site, or the patterns page."""
    if target and target.startswith("/") and not target.startswith(("//", "/\\")):
        parts = urlsplit(target)
        if not parts.scheme and not parts.netloc and "\\" not in target:
            return target
    return url_for("ui.patterns")


def _security_headers(response):
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; object-src 'none'; "
        "base-uri 'self'; form-action 'self'; frame-ancestors 'none'")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    if request.endpoint != "static":
        response.headers.setdefault("Cache-Control", "no-store")
    return response


def _error_page(error):
    code = getattr(error, "code", 500)
    return render_template("error.html", code=code), code


# ---- the guard: CSRF, session, access (one place) ----

@bp.before_app_request
def _guard():
    ctx = _ctx()
    endpoint = request.endpoint
    g.user = None
    if endpoint == "static":
        return None
    if request.method == "POST":
        # CSRF: every POST carries the token bound to this session (V7)
        sent = request.form.get("_csrf", "")
        expected = session.get("csrf", "")
        if not expected or not secrets.compare_digest(sent, expected):
            log.warning("CSRF reject %s from %s", request.path, _client_ip())
            abort(400)
        if endpoint in _RATE_LIMITED and not ctx.limiter.allow(_client_ip()):
            # one bucket per client for login and everything that publishes (V7)
            if endpoint == "ui.login":
                _flash("Rate limit reached — try again in a minute.", "error")
                return render_template("login.html"), 429
            _flash("Rate limit reached — try again in a minute.", "error")
            return redirect(url_for("ui.patterns"))

    username = session.get("user")
    user = ctx.db.get_user(username) if username else None
    if username and (user is None or user["banned"]
                     or user["session_version"] != session.get("sv")):
        # deleted, banned, or the password changed elsewhere: this session is over
        suspended = user is not None and user["banned"]
        session.clear()
        user = None
        if suspended:
            _flash("Account suspended.", "error")
    g.user = user

    if endpoint in _PUBLIC or endpoint is None:
        return None
    if user is None:
        target = request.full_path.rstrip("?") if request.method == "GET" else None
        return redirect(url_for("ui.login", next=target))
    if user["must_change_password"] and endpoint not in _ALWAYS_ALLOWED:
        return redirect(url_for("ui.change_password"))
    if endpoint.startswith("ui.admin") and not user["is_admin"]:
        abort(403)
    return None


# ---- auth ----

@bp.route("/healthz")
def healthz():
    return "ok\n", 200, {"Content-Type": "text/plain; charset=utf-8"}


@bp.route("/login", methods=["GET", "POST"])
def login():
    ctx = _ctx()
    if request.method == "POST":
        username = request.form.get("username", "")[:64]
        password = request.form.get("password", "")[:passwords.MAX_PASSWORD_LENGTH]
        user = ctx.db.get_user(username)
        if ctx.db.verify_password(username, password) and not user["banned"]:
            session.clear()  # a fresh session for the logged-in user
            session.permanent = True
            session["user"] = user["username"]
            session["sv"] = user["session_version"]
            ctx.db.audit(user["username"], "login", "ok", _client_ip())
            if user["must_change_password"]:
                return redirect(url_for("ui.change_password"))
            return redirect(_safe_next(request.args.get("next")))
        ctx.db.audit(username or "?", "login_failed", "", _client_ip())
        _flash("Invalid credentials.", "error")
        return render_template("login.html"), 401
    if g.user is not None:
        return redirect(url_for("ui.patterns"))
    return render_template("login.html")


@bp.route("/logout", methods=["POST"])
def logout():
    _ctx().db.audit(g.user["username"], "logout", "", _client_ip())
    session.clear()
    return redirect(url_for("ui.login"))


@bp.route("/lang", methods=["POST"])
def set_lang():
    """Switch the UI language. The choice is a cookie, so it survives
    logging out; the way back is the same-site referrer only."""
    lang = request.form.get("lang", "")
    back = urlsplit(request.referrer or "")
    target = url_for("ui.patterns")
    if back.netloc == request.host and back.path.startswith("/"):
        target = _safe_next(back.path + ("?" + back.query if back.query else ""))
    response = redirect(target)
    if lang in i18n.LANGS:
        response.set_cookie(i18n.COOKIE, lang, max_age=365 * 24 * 3600,
                            samesite="Lax", secure=_ctx().cfg.cookie_secure,
                            httponly=True)
    return response


@bp.route("/change-password", methods=["GET", "POST"])
def change_password():
    ctx = _ctx()
    username = g.user["username"]
    if request.method == "POST":
        current = request.form.get("current", "")[:passwords.MAX_PASSWORD_LENGTH]
        new = request.form.get("password", "")
        if not ctx.db.verify_password(username, current):
            _flash("The current password is not correct.", "error")
        elif not _password_ok(new):
            _flash("Password must be 8 to 256 characters.", "error")
        elif new != request.form.get("password2", ""):
            _flash("Passwords do not match.", "error")
        elif new == current:
            _flash("The new password must differ from the current one.", "error")
        else:
            ctx.db.set_password(username, new)
            ctx.db.audit(username, "change_password", "ok", _client_ip())
            # every other session of this user just ended; keep this one
            session["sv"] = ctx.db.get_user(username)["session_version"]
            _flash("Password updated.")
            return redirect(url_for("ui.patterns"))
        return render_template("change_password.html"), 400
    return render_template("change_password.html")


def _password_ok(password: str) -> bool:
    return passwords.MIN_PASSWORD_LENGTH <= len(password) <= passwords.MAX_PASSWORD_LENGTH


# ---- Pi status ----

def _unreadable(found, now: float) -> dict | None:
    """The publisher's note on a status message it could not read, checked
    and aged for the UI."""
    if not isinstance(found, dict) or found.get("kind") not in ("format", "key"):
        return None
    received = found.get("received")
    return {"kind": found["kind"], "theirs": found.get("theirs"), "ours": found.get("ours"),
            "age": max(0, int(now - received)) if isinstance(received, (int, float)) else 0}


def pi_summary(ctx, now: float | None = None) -> dict:
    """What the Pi last reported, boiled down for the UI."""
    now = time.time() if now is None else now
    summary = {"broker": bool(ctx.publisher.connected), "state": "unknown",
               "unreadable": _unreadable(ctx.publisher.pi_unreadable(), now)}
    report = ctx.publisher.pi_status()
    if not report or not isinstance(report.get("status"), dict):
        return summary
    status = report["status"]
    every = status.get("every") if isinstance(status.get("every"), (int, float)) else 30
    if status.get("clock") is True and isinstance(status.get("ts"), (int, float)):
        age = now - status["ts"]          # the Pi's own, synchronised clock
    elif not report["retained"]:
        age = now - report["received"]    # arrived live: our clock will do
    else:
        age = None                        # retained and undated: age unknown
    if age is None:
        summary["state"] = "stale"
    else:
        late = age >= max(every, 5) * PI_OFFLINE_AFTER
        stopped = status.get("stopping") is True  # its last word before a clean stop
        summary["state"] = "offline" if late or stopped else "online"
        summary["age"] = max(0, int(age))
    if summary["state"] == "online":
        # the Pi's own status is fresh: whatever else lands on its topic (the
        # broker is public) is not the Pi failing to match this console
        summary["unreadable"] = None
    pattern = status.get("pattern")
    active = ctx.db.get_active()
    if isinstance(pattern, dict) and isinstance(pattern.get("id"), str):
        known = ctx.db.get_pattern(pattern["id"])
        summary["pattern"] = known["title"] if known else pattern["id"]
        summary["in_sync"] = bool(active and active["pattern_id"] == pattern["id"])
    else:
        summary["pattern"] = None         # the default show
        summary["in_sync"] = active is None
    sign = status.get("sign") if isinstance(status.get("sign"), dict) else {}
    output = status.get("output") if isinstance(status.get("output"), dict) else {}
    reject = status.get("reject") if isinstance(status.get("reject"), dict) else None
    version = str(status.get("v", ""))[:40]
    summary.update(
        version=version,
        console_version=ctx.version,
        other_release=(is_release(version) and is_release(ctx.version)
                       and version != ctx.version),
        clock=status.get("clock") is True,
        sign_on=sign.get("on") is True,
        sign_override=sign.get("override") if isinstance(sign.get("override"), dict) else None,
        sign_schedule=sign.get("schedule") if isinstance(sign.get("schedule"), dict) else None,
        output_ok=output.get("ok") is True,
        output_driver=str(output.get("driver", ""))[:20],
        holds=output.get("holds") if isinstance(output.get("holds"), int) else 0,
        stored=status.get("db") is not False,
        reject=None if reject is None else {
            "topic": str(reject.get("topic", ""))[:40],
            "reason": str(reject.get("reason", ""))[:200],
            "ts": reject.get("ts") if isinstance(reject.get("ts"), (int, float)) else None,
        },
    )
    return summary


def _age(seconds: int) -> str:
    if seconds < 90:
        return i18n.t("{n} s", n=seconds)
    if seconds < 90 * 60:
        return i18n.t("{n} min", n=seconds // 60)
    if seconds < 48 * 3600:
        return i18n.t("{n} h", n=seconds // 3600)
    return i18n.t("{n} d", n=seconds // 86400)


def _unreadable_note(found: dict | None) -> str | None:
    """Why the console cannot read what is on the Pi's status topic: a Pi on
    another release, or one with another key. Worded as a hint, because on a
    public broker the message may be somebody else's."""
    if not found:
        return None
    t = i18n.t
    age = _age(found["age"])
    if found["kind"] == "format":
        return t("The last message on the Pi's status topic ({age} ago) is in message "
                 "format {theirs}; this console uses format {ours}. The Pi and the "
                 "console probably run different releases: install the same release on "
                 "both.", age=age, theirs=found["theirs"], ours=found["ours"])
    if isinstance(found["theirs"], str):
        return t("The last message on the Pi's status topic ({age} ago) uses key id "
                 "{theirs}; this console uses {ours}. If it is from the Pi, KEY_ID "
                 "differs: it must be the same on both sides, with the same "
                 "PAYLOAD_KEY.", age=age, theirs=found["theirs"], ours=found["ours"])
    return t("The last message on the Pi's status topic ({age} ago) cannot be opened "
             "with this console's key. If it is from the Pi, PAYLOAD_KEY differs: it "
             "must be the same on both sides.", age=age)


def pi_view(summary: dict) -> dict:
    """The summary as text in the user's language: a level (ok, warn,
    error), a headline and notes about anything that needs attention."""
    t = i18n.t
    if not summary["broker"]:
        return {"level": "error", "headline": t("No connection to the MQTT broker."),
                "notes": [t("Nothing can be published until the connection is back.")]}
    state = summary["state"]
    mismatch = _unreadable_note(summary["unreadable"])
    if state == "unknown":
        return {"level": "warn", "headline": t("No status from the Pi yet."),
                "notes": [mismatch] if mismatch else []}
    showing = summary["pattern"] or t("the default show")
    parts = [t("showing: {pattern}", pattern=showing),
             t("sign on") if summary["sign_on"] else t("sign off")]
    if summary["version"]:
        parts.insert(0, summary["version"])
    if state == "online":
        level, lead = "ok", t("Pi online")
    elif state == "offline":
        level, lead = "error", t("Pi offline, last heard {age} ago",
                                 age=_age(summary["age"]))
    else:
        level, lead = "warn", t("Pi status of unknown age")
    notes = [mismatch] if mismatch else []
    if summary["other_release"]:
        notes.append(t("The Pi runs {pi}, this console {console}. Keep both on the "
                       "same release.", pi=summary["version"],
                       console=summary["console_version"]))
    if not summary["in_sync"]:
        notes.append(t("The Pi is not showing what the console published last."))
    if not summary["output_ok"]:
        notes.append(t("The LED driver ({driver}) is not responding.",
                       driver=summary["output_driver"]))
    if summary["reject"]:
        notes.append(t("The Pi refused a message on {topic}: {reason}",
                       topic=summary["reject"]["topic"],
                       reason=summary["reject"]["reason"]))
    if not summary["stored"]:
        notes.append(t("The Pi cannot save its state (check the SD card)."))
    if not summary["clock"]:
        notes.append(t("The Pi's clock is not set, so the sign schedule is not applied."))
    if summary["holds"]:
        notes.append(t("The flash guard stepped in {n} times since the Pi started.",
                       n=summary["holds"]))
    if notes and level == "ok":
        level = "warn"
    override = summary["sign_override"]
    if override and isinstance(override.get("left"), (int, float)):
        notes.append(t("Sign forced on for another {n} min." if override.get("on")
                       else "Sign forced off for another {n} min.",
                       n=max(1, int(override["left"] // 60))))
    return {"level": level, "headline": " · ".join([lead] + parts), "notes": notes}


@bp.route("/status.json")
def status_json():
    return jsonify(pi_view(pi_summary(_ctx())))


# ---- patterns ----

@bp.route("/")
def index():
    return redirect(url_for("ui.patterns"))


@bp.route("/patterns")
def patterns():
    ctx = _ctx()
    mine = request.args.get("mine") == "1"
    return render_template(
        "patterns.html", mine=mine, pi_view=pi_view(pi_summary(ctx)),
        patterns=ctx.db.list_patterns(g.user["username"] if mine else None))


def _editor(title: str = "", description: str = "", steps=None, status: int = 200):
    data = {
        "table": animation.export_table(),
        "strings": i18n.js_strings(),
        "steps": steps,
        "limits": {"min_step": schema.MIN_STEP_DURATION, "max_steps": schema.MAX_STEPS},
    }
    docs = [(name, i18n.PRIMITIVE_DOCS[name], spec.get("colors"),
             spec["kind"] not in animation.STILL_KINDS, bool(spec.get("seeded")))
            for name, spec in animation.PRIMITIVES.items()]
    return render_template("new_pattern.html", title=title, description=description,
                           editor_data=data, docs=docs, max_title=MAX_TITLE,
                           max_description=MAX_DESCRIPTION), status


@bp.route("/patterns/new", methods=["GET", "POST"])
def new_pattern():
    ctx = _ctx()
    if request.method == "GET":
        source = ctx.db.get_pattern(request.args.get("from", ""))
        if source:  # "use as template": start from an existing pattern
            return _editor(source["title"], source["description"], source["steps"])
        return _editor()

    title = " ".join(request.form.get("title", "").split())
    description = request.form.get("description", "").strip()
    try:
        raw_steps = json.loads(request.form.get("steps", ""))
    except ValueError:
        _flash("Invalid pattern: {e}", "error", e="steps is not valid JSON")
        return _editor(title, description, status=400)
    # on any problem the editor comes back with the work still in it
    if not 1 <= len(title) <= MAX_TITLE:
        _flash("Give the pattern a title (at most {n} characters).", "error", n=MAX_TITLE)
        return _editor(title[:MAX_TITLE], description, raw_steps, 400)
    if len(description) > MAX_DESCRIPTION:
        _flash("The description is too long (at most {n} characters).", "error",
               n=MAX_DESCRIPTION)
        return _editor(title, description, raw_steps, 400)
    try:
        steps = schema.canonical_steps(raw_steps)
    except ValueError as e:
        _flash("Invalid pattern: {e}", "error", e=e)
        return _editor(title, description, raw_steps, 400)
    message = {"pattern_id": secrets.token_hex(8),
               "pattern_hash": schema.pattern_hash(steps), "steps": steps}
    try:
        ctx.publisher.check_size(ctx.publisher.topics.pattern_set, message)
    except TooLarge:
        _flash("This pattern is too large for the Pi: use fewer steps or colors.", "error")
        return _editor(title, description, raw_steps, 400)

    ip = _client_ip()
    username = g.user["username"]
    # V19: creator and IP stay in this database, never in the payload
    ctx.db.add_pattern(message["pattern_id"], message["pattern_hash"], title,
                       description, username, ip, steps)
    try:
        ctx.publisher.publish_pattern(message)
    except PublishError as e:
        ctx.db.audit(username, "publish_failed", f"{message['pattern_id']}: {e}", ip)
        _flash("Pattern {title} is saved but could not be published ({e}). "
               "Use Activate to try again.", "error", title=title, e=_reason(e))
        return redirect(url_for("ui.patterns"))
    ctx.db.set_active(message["pattern_id"])
    ctx.db.audit(username, "publish",
                 f"{message['pattern_id']} ({len(steps)} steps)", ip)
    _flash("Pattern {title} published.", title=title)
    return redirect(url_for("ui.patterns"))


@bp.route("/patterns/<pattern_id>/activate", methods=["POST"])
def activate(pattern_id: str):
    ctx = _ctx()
    pattern = ctx.db.get_pattern(pattern_id)
    if not pattern:
        abort(404)
    ip = _client_ip()
    username = g.user["username"]
    try:
        # stored patterns are checked again: the rules may have tightened
        steps = schema.canonical_steps(pattern["steps"])
        message = {"pattern_id": pattern["pattern_id"],
                   "pattern_hash": schema.pattern_hash(steps), "steps": steps}
        ctx.publisher.publish_pattern(message)
    except (ValueError, TooLarge) as e:
        reason = "too large" if isinstance(e, TooLarge) else str(e)
        _flash("Pattern {title} is no longer valid and cannot be activated ({e}).",
               "error", title=pattern["title"], e=reason)
        return redirect(url_for("ui.patterns"))
    except PublishError as e:
        ctx.db.audit(username, "activate_failed", f"{pattern_id}: {e}", ip)
        _flash("Publishing failed ({e}). Nothing changed.", "error", e=_reason(e))
        return redirect(url_for("ui.patterns"))
    ctx.db.set_active(pattern_id)
    ctx.db.audit(username, "activate", pattern_id, ip)
    _flash("Pattern {title} activated.", title=pattern["title"])
    return redirect(url_for("ui.patterns"))


@bp.route("/patterns/<pattern_id>/delete", methods=["POST"])
def delete_pattern(pattern_id: str):
    ctx = _ctx()
    pattern = ctx.db.get_pattern(pattern_id)
    if not pattern:
        abort(404)
    if pattern["creator"] != g.user["username"] and not g.user["is_admin"]:
        abort(403)
    if pattern["active"]:
        _flash("The active pattern cannot be deleted: revoke it first.", "error")
    else:
        ctx.db.delete_pattern(pattern_id)
        ctx.db.audit(g.user["username"], "delete",
                     f"{pattern_id} {pattern['title']}", _client_ip())
        _flash("Pattern {title} deleted.", title=pattern["title"])
    return redirect(url_for("ui.patterns"))


@bp.route("/patterns/revoke", methods=["POST"])
def revoke():
    """Back to the Pi's built-in default show, retained (V15)."""
    ctx = _ctx()
    ip = _client_ip()
    try:
        ctx.publisher.publish_default()
    except PublishError as e:
        ctx.db.audit(g.user["username"], "revoke_failed", str(e), ip)
        _flash("Publishing failed ({e}). Nothing changed.", "error", e=_reason(e))
        return redirect(url_for("ui.patterns"))
    ctx.db.clear_active()
    ctx.db.audit(g.user["username"], "revoke", "default show", ip)
    _flash("Revoked: the cubes are back on the default show.")
    return redirect(url_for("ui.patterns"))


# ---- admin ----

@bp.route("/admin")
def admin():
    ctx = _ctx()
    pi = pi_summary(ctx)
    schedule = pi.get("sign_schedule") or {"enabled": False, "start": "18:00",
                                           "stop": "23:00"}
    return render_template("admin.html", users=ctx.db.list_users(),
                           pi_view=pi_view(pi), schedule=schedule,
                           audit=ctx.db.list_audit(), version=ctx.version)


@bp.route("/admin/users", methods=["POST"])
def admin_users():
    ctx = _ctx()
    action = request.form.get("action")
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    me = g.user["username"]
    ip = _client_ip()
    target = ctx.db.get_user(username)
    if action == "create":
        if not _USERNAME_RE.match(username):
            _flash("A username is 1 to 32 letters, digits, dots, dashes or "
                   "underscores.", "error")
        elif not _password_ok(password):
            _flash("Password must be 8 to 256 characters.", "error")
        elif target is not None:
            _flash("User already exists.", "error")
        else:
            # the admin picked this password: the user replaces it at first login
            ctx.db.create_user(username, password, is_admin="is_admin" in request.form,
                               must_change_password=True)
            ctx.db.audit(me, "user_create", username, ip)
            _flash("User {username} created. They choose their own password "
                   "at first login.", username=username)
    elif target is None:
        abort(404)
    elif action == "reset":
        if not _password_ok(password):
            _flash("Password must be 8 to 256 characters.", "error")
        else:
            ctx.db.set_password(username, password, must_change=True)
            ctx.db.audit(me, "user_reset_password", username, ip)
            _flash("Password of {username} reset. They choose a new one at "
                   "next login.", username=username)
    elif action == "ban":
        if username == me:
            # so there is always an admin left: whoever bans is one
            _flash("You cannot ban yourself.", "error")
        else:
            ctx.db.set_banned(username, True)
            ctx.db.audit(me, "user_ban", username, ip)
            _flash("User {username} banned.", username=username)
    elif action == "unban":
        ctx.db.set_banned(username, False)
        ctx.db.audit(me, "user_unban", username, ip)
        _flash("User {username} unbanned.", username=username)
    else:
        abort(400)
    return redirect(url_for("ui.admin"))


@bp.route("/admin/sign", methods=["POST"])
def admin_sign():
    """Sign override and schedule: admins only (V18)."""
    ctx = _ctx()
    action = request.form.get("action")
    me = g.user["username"]
    ip = _client_ip()
    try:
        if action in ("sign_on", "sign_off"):
            on = action == "sign_on"
            ctx.publisher.publish_sign_set(on)
            ctx.db.audit(me, "sign_set", "on" if on else "off", ip)
            _flash("Sign forced on for one hour." if on
                   else "Sign forced off for one hour.")
        elif action == "schedule":
            try:
                schedule = schema.canonical_schedule({
                    "enabled": "enabled" in request.form,
                    "start": request.form.get("start", ""),
                    "stop": request.form.get("stop", "")})
            except ValueError as e:
                _flash("Invalid schedule: {e}", "error", e=e)
                return redirect(url_for("ui.admin"))
            ctx.publisher.publish_sign_schedule(schedule)
            ctx.db.audit(me, "sign_schedule", json.dumps(schedule), ip)
            _flash("Schedule published.")
        else:
            abort(400)
    except PublishError as e:
        ctx.db.audit(me, "sign_publish_failed", str(e), ip)
        _flash("Publishing failed ({e}). Nothing changed.", "error", e=_reason(e))
    return redirect(url_for("ui.admin"))
