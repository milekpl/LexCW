"""Registration, password change, and password reset — driven through the real forms.

The existing login suite (test_auth_login_e2e.py) proves that a known user can log
in. Nothing proved the paths that *create* or *replace* credentials:

- /auth/register — gated by app/auth_gate.py: reachable anonymously only when
  ALLOW_REGISTRATION is on (default: OFF — fail-closed by design). The gate
  itself is asserted here, both with registration disabled and enabled.
- /auth/change-password (round trip with the new secret)
- /auth/forgot-password — PUBLIC by design ("recovery has to work precisely when
  you cannot log in", auth_gate.py). The anti-enumeration message must not leak
  whether the account exists.
- /auth/reset-password/<token> — the flow that silently broke for months when the
  users table lacked reset_token_used (see test_auth_login_e2e.py's docstring).

Reset tokens are plain columns on the User model (auth_service.py stores
``secrets.token_urlsafe(32)`` raw and clears the token after a successful reset),
and no SMTP is wired in tests, so the token is read straight from the database
instead of from an inbox. Everything else is driven through the actual UI: CSRF
tokens come from the rendered forms, and assertions check session/database state
rather than flash text — except where the flash text *is* the security property.
"""

from __future__ import annotations

import json
import uuid

import pytest
from playwright.sync_api import Page

pytestmark = [pytest.mark.e2e, pytest.mark.playwright]

REGISTER_SUBMIT = 'form:has(input[name="password_confirm"]) button[type="submit"]'
LOGIN_SUBMIT = 'form:has(input[name="password"]) button[type="submit"]'
RESET_SUBMIT = 'form:has(input[name="confirm_password"]) button[type="submit"]'

STRONG_PASSWORD = "Str0ngPassw0rd!"


# --------------------------------------------------------------------------- #
# Fixtures / helpers
# --------------------------------------------------------------------------- #

@pytest.fixture
def registration_enabled(configured_flask_app, monkeypatch):
    """Turn on self-service registration for the duration of one test.

    The gate (app/auth_gate.py) recomputes the public allowlist per request from
    app.config, so flipping the flag here is enough — no app rebuild.
    """
    app, base_url = configured_flask_app
    monkeypatch.setitem(app.config, "ALLOW_REGISTRATION", True)
    return app, base_url


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _is_authenticated(page: Page, app_url: str) -> bool:
    page.goto(f"{app_url}/api/auth/check", wait_until="domcontentloaded")
    return json.loads(page.inner_text("body")).get("authenticated") is True


def _register(page: Page, app_url: str, username: str, email: str,
              password: str, confirm: str | None = None) -> None:
    page.goto(f"{app_url}/auth/register", wait_until="domcontentloaded")
    page.fill('input[name="first_name"]', "E2E")
    page.fill('input[name="last_name"]', "User")
    page.fill('input[name="username"]', username)
    page.fill('input[name="email"]', email)
    page.fill('input[name="password"]', password)
    page.fill('input[name="password_confirm"]', confirm if confirm is not None else password)
    page.click(REGISTER_SUBMIT)
    page.wait_for_load_state("load")


def _log_in(page: Page, app_url: str, username: str, password: str) -> None:
    page.goto(f"{app_url}/auth/login", wait_until="domcontentloaded")
    page.fill('input[name="username"]', username)
    page.fill('input[name="password"]', password)
    page.click(LOGIN_SUBMIT)
    page.wait_for_load_state("load")


def _user_snapshot(app, username: str) -> dict | None:
    """Copy the fields we assert on inside the app context (detached instances
    cannot be read afterwards)."""
    from app.models.project_settings import User

    with app.app_context():
        user = User.query.filter_by(username=username).first()
        if user is None:
            return None
        return {
            "id": user.id,
            "email": user.email,
            "reset_token": user.reset_token,
            "reset_token_used": user.reset_token_used,
            "password_hash": user.password_hash,
        }


def _request_reset(page: Page, app_url: str, email: str) -> str:
    page.goto(f"{app_url}/auth/forgot-password", wait_until="domcontentloaded")
    page.fill('input[name="email"]', email)
    page.click('form:has(input[name="email"]) button[type="submit"]')
    page.wait_for_load_state("load")
    return page.inner_text("body")


def _submit_reset(page: Page, app_url: str, token: str, password: str,
                  confirm: str | None = None) -> None:
    page.goto(f"{app_url}/auth/reset-password/{token}", wait_until="domcontentloaded")
    page.fill('input[name="new_password"]', password)
    page.fill('input[name="confirm_password"]', confirm if confirm is not None else password)
    page.click(RESET_SUBMIT)
    page.wait_for_load_state("load")


# --------------------------------------------------------------------------- #
# The registration gate (fail-closed by default)
# --------------------------------------------------------------------------- #

def test_register_is_gated_when_registration_disabled(
    anonymous_page: Page, app_url, configured_flask_app, monkeypatch,
):
    """ALLOW_REGISTRATION off (the shipped default): anonymous visitors must not
    even reach the registration form — the gate bounces them to the login page."""
    app, _ = configured_flask_app
    monkeypatch.setitem(app.config, "ALLOW_REGISTRATION", False)

    anonymous_page.goto(f"{app_url}/auth/register", wait_until="domcontentloaded")

    assert anonymous_page.url.startswith(f"{app_url}/auth/login"), (
        f"expected redirect to login, landed on {anonymous_page.url}"
    )
    assert "register" in anonymous_page.url, "login redirect lost the next= deep link"


# --------------------------------------------------------------------------- #
# Registration (with self-service enabled)
# --------------------------------------------------------------------------- #

def test_register_creates_user_and_signs_them_in(
    anonymous_page: Page, registration_enabled,
):
    app, app_url = registration_enabled
    username = _unique("reg_ok")

    _register(anonymous_page, app_url, username, f"{username}@example.test", STRONG_PASSWORD)

    assert _is_authenticated(anonymous_page, app_url), "registration did not auto-login"
    assert _user_snapshot(app, username) is not None, "registered user missing from database"


def test_register_with_mismatched_confirmation_is_refused(
    anonymous_page: Page, registration_enabled,
):
    app, app_url = registration_enabled
    username = _unique("reg_mismatch")

    _register(anonymous_page, app_url, username, f"{username}@example.test",
              STRONG_PASSWORD, confirm="DifferentPass123!")

    assert not _is_authenticated(anonymous_page, app_url), "mismatched passwords signed the user in"
    assert _user_snapshot(app, username) is None, "user created despite password mismatch"


def test_register_with_weak_password_is_refused(
    anonymous_page: Page, registration_enabled,
):
    app, app_url = registration_enabled
    username = _unique("reg_weak")

    _register(anonymous_page, app_url, username, f"{username}@example.test", "short")

    assert not _is_authenticated(anonymous_page, app_url), "weak password signed the user in"
    assert _user_snapshot(app, username) is None, "user created despite weak password"


def test_register_duplicate_username_is_refused(
    anonymous_page: Page, registration_enabled,
):
    app, app_url = registration_enabled
    username = _unique("reg_dup")
    _register(anonymous_page, app_url, username, f"{username}@example.test", STRONG_PASSWORD)
    first = _user_snapshot(app, username)

    # Second attempt: same username, different email, from a clean session.
    # Must not create a second account or hijack the existing one.
    anonymous_page.context.clear_cookies()
    _register(anonymous_page, app_url, username, f"{username}2@example.test", STRONG_PASSWORD)
    second = _user_snapshot(app, username)

    assert first is not None and second is not None
    assert first["id"] == second["id"], "duplicate registration replaced the original user"
    assert not _is_authenticated(anonymous_page, app_url), (
        "duplicate registration auto-logged in as the existing account"
    )


# --------------------------------------------------------------------------- #
# Password change
# --------------------------------------------------------------------------- #

def test_change_password_round_trip(
    anonymous_page: Page, registration_enabled,
):
    app, app_url = registration_enabled
    username = _unique("chg")
    new_password = "N3wPasswordRoundTrip!"
    _register(anonymous_page, app_url, username, f"{username}@example.test", STRONG_PASSWORD)
    old_hash = _user_snapshot(app, username)["password_hash"]

    page = anonymous_page
    page.goto(f"{app_url}/auth/change-password", wait_until="domcontentloaded")
    page.fill('input[name="current_password"]', STRONG_PASSWORD)
    page.fill('input[name="new_password"]', new_password)
    page.fill('input[name="confirm_password"]', new_password)
    page.click('form:has(input[name="confirm_password"]) button[type="submit"]')
    page.wait_for_load_state("load")

    assert _user_snapshot(app, username)["password_hash"] != old_hash, (
        "password hash unchanged after change-password"
    )

    # The new secret must actually work, through a clean session.
    page.context.clear_cookies()
    _log_in(page, app_url, username, new_password)
    assert _is_authenticated(page, app_url), "login with the new password failed"

    page.context.clear_cookies()
    _log_in(page, app_url, username, STRONG_PASSWORD)
    assert not _is_authenticated(page, app_url), "the old password still works"


# --------------------------------------------------------------------------- #
# Forgot password / reset token
# --------------------------------------------------------------------------- #

def test_forgot_password_never_reveals_existence(
    anonymous_page: Page, registration_enabled,
):
    app, app_url = registration_enabled
    username = _unique("fgt")
    email = f"{username}@example.test"
    _register(anonymous_page, app_url, username, email, STRONG_PASSWORD)
    # forgot/reset redirect *logged-in* users to the dashboard; recovery must
    # work from a clean session — that is the whole point of the public gate.
    anonymous_page.context.clear_cookies()

    unknown_body = _request_reset(anonymous_page, app_url, f"nobody_{uuid.uuid4().hex[:6]}@example.test")
    known_body = _request_reset(anonymous_page, app_url, email)

    marker = "If an account with that email exists"
    assert marker in unknown_body, "unknown email did not get the anti-enumeration message"
    assert marker in known_body, "known email got a different message — existence leaked"
    assert _user_snapshot(app, username)["reset_token"], "no reset token stored for known email"


def test_reset_password_completes_the_flow(
    anonymous_page: Page, registration_enabled,
):
    app, app_url = registration_enabled
    username = _unique("rst")
    email = f"{username}@example.test"
    new_password = "Res3tPasswordComplete!"
    _register(anonymous_page, app_url, username, email, STRONG_PASSWORD)
    old_hash = _user_snapshot(app, username)["password_hash"]
    anonymous_page.context.clear_cookies()

    _request_reset(anonymous_page, app_url, email)
    token = _user_snapshot(app, username)["reset_token"]
    assert token, "reset token was not stored"

    page = anonymous_page
    _submit_reset(page, app_url, token, new_password)

    assert _user_snapshot(app, username)["password_hash"] != old_hash, (
        "password unchanged after reset"
    )
    page.context.clear_cookies()
    _log_in(page, app_url, username, new_password)
    assert _is_authenticated(page, app_url), "login with the reset password failed"


def test_reset_token_is_single_use(
    anonymous_page: Page, registration_enabled,
):
    app, app_url = registration_enabled
    username = _unique("rst_once")
    email = f"{username}@example.test"
    first_password = "FirstResetP4ss!"
    second_password = "SecondResetP4ss!"
    _register(anonymous_page, app_url, username, email, STRONG_PASSWORD)
    anonymous_page.context.clear_cookies()

    _request_reset(anonymous_page, app_url, email)
    token = _user_snapshot(app, username)["reset_token"]

    page = anonymous_page
    # First use: succeeds (redirects to login).
    _submit_reset(page, app_url, token, first_password)
    # Replay: the token was cleared on success, so this must NOT reset again.
    # The GET always renders the form (token validity is not revealed early),
    # but the POST must fail.
    _submit_reset(page, app_url, token, second_password)

    page.context.clear_cookies()
    _log_in(page, app_url, username, first_password)
    assert _is_authenticated(page, app_url), "first reset did not take effect"

    page.context.clear_cookies()
    _log_in(page, app_url, username, second_password)
    assert not _is_authenticated(page, app_url), "replayed reset token changed the password again"


def test_reset_with_weak_password_keeps_old_password(
    anonymous_page: Page, registration_enabled,
):
    app, app_url = registration_enabled
    username = _unique("rst_weak")
    email = f"{username}@example.test"
    _register(anonymous_page, app_url, username, email, STRONG_PASSWORD)
    anonymous_page.context.clear_cookies()

    _request_reset(anonymous_page, app_url, email)
    token = _user_snapshot(app, username)["reset_token"]

    page = anonymous_page
    _submit_reset(page, app_url, token, "abc")

    page.context.clear_cookies()
    _log_in(page, app_url, username, STRONG_PASSWORD)
    assert _is_authenticated(page, app_url), "weak reset password replaced the working one"