"""Nubra login: automatic TOTP, retries, token file and re-login on auth errors.

How the SDK handles TOTP (nubra-sdk 0.5.5, start_sdk.py - read before writing this):
  * InitNubraSdk(env, totp_login=True, env_creds=True) reads PHONE_NO / MPIN from the environment.
  * `_login()` calls the private `__prompt_and_verify_totp(phone, x_device_id)`, which uses
    `input()` for the code and then `_totp_login(phone, device, code)` -> POST /totp/login.
  * MPIN is then verified from the env automatically.
  * The SDK has NO way to accept a TOTP *secret*, so we subclass it and override the
    (name-mangled) prompt hook with a pyotp generator. The REST call itself stays the SDK's.
  * Tokens are kept in a shelve DB at `InitNubraSdk.TOKEN_STORE` (relative to cwd); we point
    that at data/<ENV>/token/auth_data.db and chmod it 0600.
"""
from __future__ import annotations

import glob
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger("auth")

TOTP_STEP = 30
MIN_REMAINING = 5          # never submit a code that expires in < 5 s
RELOGIN_COOLDOWN = 120     # forced re-logins at most once per 2 minutes (a flaky API must not cause a login storm)


class AuthError(RuntimeError):
    pass


HTTP_TIMEOUT = (10, 30)    # (connect, read) seconds


def install_http_timeout(default=HTTP_TIMEOUT) -> None:
    """The Nubra SDK calls requests.get/post with NO timeout, so a Nubra server that accepts the
    connection but never answers hangs the call forever (seen: login stuck for 7+ minutes).
    Give every requests call without an explicit timeout a default one, so it fails and retries."""
    import requests
    orig = requests.sessions.Session.request
    if getattr(orig, "_md_default_timeout", False):
        return

    def request(self, method, url, **kw):
        if kw.get("timeout") is None:
            kw["timeout"] = default
        return orig(self, method, url, **kw)

    request._md_default_timeout = True
    requests.sessions.Session.request = request


def looks_like_auth_error(msg: str) -> bool:
    m = (msg or "").lower()
    return any(k in m for k in ("invalid token", "401", "unauthor", "token expired", "session expired",
                                "forbidden", "403"))


class TotpCodeSource:
    """Generates TOTP codes that are (a) never reused and (b) valid for >= MIN_REMAINING s.
    `clock` and `sleep` are injectable for tests."""

    def __init__(self, secret: str, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep):
        import pyotp
        self._totp = pyotp.TOTP(secret.replace(" ", "").upper())
        self._clock, self._sleep = clock, sleep
        self._last_counter: int | None = None
        self._lock = threading.Lock()

    def code(self) -> str:
        with self._lock:
            while True:
                now = self._clock()
                counter = int(now // TOTP_STEP)
                remaining = TOTP_STEP - (now % TOTP_STEP)
                if counter == self._last_counter or remaining < MIN_REMAINING:
                    # wait for the start of the next window (plus a small margin)
                    self._sleep(remaining + 0.2)
                    continue
                self._last_counter = counter
                return self._totp.at(now)


def make_sdk_class(base, code_source: TotpCodeSource | None):
    """Subclass of InitNubraSdk whose TOTP prompt is answered by `code_source`."""
    if code_source is None:
        return base
    hook = "_InitNubraSdk__prompt_and_verify_totp"
    if not hasattr(base, hook):
        raise AuthError("This nubra-sdk version has no TOTP prompt hook; automatic TOTP login is not "
                        "possible. Pin nubra-sdk to a version listed in requirements.txt.")

    def _auto_totp(self, phone, x_device_id, max_attempts=3):
        last = None
        for _ in range(max_attempts):
            try:
                return self._totp_login(phone, x_device_id, code_source.code())
            except Exception as e:  # SDK raises ValueError with the HTTP status inside
                last = e
                log.warning("TOTP login attempt rejected: %s", type(e).__name__)
        raise AuthError(f"TOTP login failed after {max_attempts} fresh codes: {last}")

    return type("AutoTotpNubraSdk", (base,), {hook: _auto_totp})


class NubraSession:
    """Holds the logged-in SDK object. `login()` retries with backoff (max 3) then alerts."""

    def __init__(self, settings, alerter=None, sdk_module=None, sleep=time.sleep):
        self.s = settings
        self.alerter = alerter
        self._sleep = sleep
        self._mod = sdk_module
        self.sdk = None
        self.logged_in_at: float | None = None
        self.last_error: str | None = None
        self.attempts = 0
        self.last_forced = 0.0
        self._lock = threading.RLock()
        self.token_dir = Path(settings.data_dir) / "token"
        self.code_source = TotpCodeSource(settings.totp_secret) if settings.totp_secret else None
        install_http_timeout()

    def _sdk_module(self):
        if self._mod is None:
            from nubra_python_sdk import start_sdk
            self._mod = start_sdk
        return self._mod

    def _secure_token_files(self) -> None:
        for f in glob.glob(str(self.token_dir / "auth_data.db*")):
            try:
                os.chmod(f, 0o600)
            except OSError:
                pass

    def _login_once(self):
        # The SDK prints emoji ("✅ Login successful"); on a cp1252 Windows console that raises
        # UnicodeEncodeError and aborts the login half way. Make stdout/stderr tolerant first.
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(errors="replace")
            except (AttributeError, ValueError):
                pass
        mod = self._sdk_module()
        self.token_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.token_dir, 0o700)
        except OSError:
            pass
        os.environ["PHONE_NO"], os.environ["MPIN"] = self.s.phone_no, self.s.mpin
        cls = make_sdk_class(mod.InitNubraSdk, self.code_source)
        cls.TOKEN_STORE = str(self.token_dir / "auth_data.db")
        env = getattr(mod.NubraEnv, self.s.nubra_env)
        sdk = cls(env, env_creds=True, totp_login=bool(self.code_source))
        self._secure_token_files()
        return sdk

    def login(self, reason: str = "startup", force: bool = False):
        with self._lock:
            if force and self.sdk is not None:
                try:
                    self.sdk.reset_tokens()
                except Exception:
                    pass
            delay = 2.0
            for attempt in range(1, 4):
                self.attempts = attempt
                try:
                    self.sdk = self._login_once()
                    self.logged_in_at = time.time()
                    self.last_error = None
                    log.info("Nubra login ok (%s, %s)", self.s.nubra_env, reason)
                    return self.sdk
                except Exception as e:
                    # never include credentials: only the exception type and SDK message
                    self.last_error = f"{type(e).__name__}: {str(e)[:200]}"
                    log.error("Nubra login attempt %d/3 failed (%s): %s", attempt, reason, self.last_error)
                    if attempt < 3:
                        self._sleep(delay)
                        delay *= 3
            if self.alerter:
                self.alerter.alert("login", f"Nubra login failed 3 times ({reason}): {self.last_error}")
            raise AuthError(self.last_error or "login failed")

    def call(self, fn: Callable, *a, **kw):
        """Run an SDK call; on an auth error log in again (forced) and retry once.
        Within RELOGIN_COOLDOWN of the previous forced login the error is raised instead."""
        try:
            return fn(*a, **kw)
        except Exception as e:
            if not looks_like_auth_error(str(e)):
                raise
            if time.time() - self.last_forced < RELOGIN_COOLDOWN:
                raise
            self.last_forced = time.time()
            log.warning("auth error from Nubra, re-logging in")
            self.login("auth-error", force=True)
            return fn(*a, **kw)

    def status(self) -> dict:
        return {"logged_in": self.sdk is not None, "logged_in_at": self.logged_in_at,
                "last_error": self.last_error, "totp_auto": self.code_source is not None,
                "env": self.s.nubra_env}
