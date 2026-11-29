"""Auto login: TOTP timing, retry/backoff, re-login on auth error, env validation."""
import types

import pyotp
import pytest

from app.auth import MIN_REMAINING, AuthError, NubraSession, TotpCodeSource, looks_like_auth_error, make_sdk_class
from app.settings import ConfigError, Settings, validate

SECRET = "JBSWY3DPEHPK3PXP"


class Clock:
    def __init__(self, t):
        self.t = t
        self.slept = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def test_totp_code_matches_pyotp_and_has_enough_time():
    clk = Clock(1_700_000_010.0)          # 20 s left in the window
    src = TotpCodeSource(SECRET, clock=clk, sleep=clk.sleep)
    assert src.code() == pyotp.TOTP(SECRET).at(1_700_000_010.0)
    assert clk.slept == []


def test_totp_waits_when_code_expires_in_under_5s():
    clk = Clock(1_700_000_037.0)          # window ends at ...040 -> 3 s left
    src = TotpCodeSource(SECRET, clock=clk, sleep=clk.sleep)
    code = src.code()
    assert clk.slept and clk.t >= 1_700_000_040.0
    assert 30 - (clk.t % 30) >= MIN_REMAINING
    assert code == pyotp.TOTP(SECRET).at(clk.t)


def test_totp_never_reuses_a_code():
    clk = Clock(1_700_000_010.0)
    src = TotpCodeSource(SECRET, clock=clk, sleep=clk.sleep)
    a = src.code()
    b = src.code()                        # same window -> must wait for the next one
    assert a != b or int(clk.t // 30) != int(1_700_000_010.0 // 30)
    assert int(clk.t // 30) == int(1_700_000_010.0 // 30) + 1


class FakeBase:
    def __init__(self, env, env_creds=False, totp_login=False):
        self.env, self.totp_login = env, totp_login
        self.login_result = self._InitNubraSdk__prompt_and_verify_totp("9999999999", "dev")

    def _InitNubraSdk__prompt_and_verify_totp(self, phone, x_device_id, max_attempts=3):
        raise AssertionError("interactive prompt must not run")

    def _totp_login(self, phone, device, code):
        return f"token-{code}"


def test_sdk_subclass_answers_totp_prompt():
    clk = Clock(1_700_000_010.0)
    cls = make_sdk_class(FakeBase, TotpCodeSource(SECRET, clock=clk, sleep=clk.sleep))
    sdk = cls("PROD", env_creds=True, totp_login=True)
    assert sdk.login_result == "token-" + pyotp.TOTP(SECRET).at(clk.t)


def test_rejected_code_retries_with_a_fresh_code():
    clk = Clock(1_700_000_010.0)
    codes = []

    class Rejecting(FakeBase):
        def _totp_login(self, phone, device, code):
            codes.append(code)
            if len(codes) == 1:
                raise ValueError("TOTP verification failed: 401")
            return "ok"

    cls = make_sdk_class(Rejecting, TotpCodeSource(SECRET, clock=clk, sleep=clk.sleep))
    assert cls("PROD").login_result == "ok"
    assert len(codes) == 2 and codes[0] != codes[1]


def _settings(tmp_path, monkeypatch, secret=""):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    return Settings(phone_no="9999999999", mpin="1234", totp_secret=secret, nubra_env="PROD")


def _module(fail_times, calls):
    class SDK:
        TOKEN_STORE = "auth_data.db"

        def __init__(self, env, env_creds=False, totp_login=False):
            calls.append(env)
            if len(calls) <= fail_times:
                raise ConnectionError("network down")

        def reset_tokens(self):
            calls.append("reset")

    return types.SimpleNamespace(InitNubraSdk=SDK, NubraEnv=types.SimpleNamespace(PROD="P", UAT="U"))


def test_login_retries_with_backoff_then_succeeds(tmp_path, monkeypatch):
    calls, sleeps = [], []
    sess = NubraSession(_settings(tmp_path, monkeypatch), sdk_module=_module(2, calls), sleep=sleeps.append)
    assert sess.login() is not None
    assert len(calls) == 3 and sleeps == [2.0, 6.0]


def test_login_alerts_after_three_failures(tmp_path, monkeypatch):
    alerts = []
    alerter = types.SimpleNamespace(alert=lambda k, m: alerts.append((k, m)))
    sess = NubraSession(_settings(tmp_path, monkeypatch), alerter, sdk_module=_module(9, []), sleep=lambda s: None)
    with pytest.raises(AuthError):
        sess.login()
    assert alerts and alerts[0][0] == "login"
    assert "9999999999" not in alerts[0][1] and "1234" not in alerts[0][1]


def test_relogin_on_auth_error(tmp_path, monkeypatch):
    calls = []
    sess = NubraSession(_settings(tmp_path, monkeypatch), sdk_module=_module(0, calls), sleep=lambda s: None)
    sess.login()
    state = {"n": 0}

    def api():
        state["n"] += 1
        if state["n"] == 1:
            raise RuntimeError("401 Unauthorized: Invalid Token")
        return "data"

    assert sess.call(api) == "data"
    assert "reset" in calls and calls.count("P") == 2


def test_non_auth_errors_are_not_retried(tmp_path, monkeypatch):
    sess = NubraSession(_settings(tmp_path, monkeypatch), sdk_module=_module(0, []), sleep=lambda s: None)
    sess.login()
    with pytest.raises(ValueError):
        sess.call(lambda: (_ for _ in ()).throw(ValueError("bad strike")))


def test_auth_error_detection():
    assert looks_like_auth_error("Invalid Token")
    assert looks_like_auth_error("HTTP 401")
    assert not looks_like_auth_error("timeout")


@pytest.mark.parametrize("kw,msg", [
    ({"phone_no": ""}, "PHONE_NO is missing"),
    ({"phone_no": "12345"}, "10-digit"),
    ({"mpin": "12"}, "exactly 4 digits"),
    ({"totp_secret": "123456"}, "Base32"),
    ({"nubra_env": "DEV"}, "PROD or UAT"),
])
def test_env_validation_messages(kw, msg):
    s = Settings(**{"phone_no": "9999999999", "mpin": "1234", "nubra_env": "PROD", **kw})
    with pytest.raises(ConfigError, match=msg):
        validate(s)


def test_mock_mode_needs_no_credentials():
    validate(Settings(use_mock=True))


def test_relogin_cooldown_prevents_login_storm(tmp_path, monkeypatch):
    calls = []
    sess = NubraSession(_settings(tmp_path, monkeypatch), sdk_module=_module(0, calls), sleep=lambda s: None)
    sess.login()

    def always_401():
        raise RuntimeError("401 Unauthorized")

    with pytest.raises(RuntimeError):
        sess.call(always_401)          # forced re-login once, retry still fails
    n = calls.count("P")
    with pytest.raises(RuntimeError):
        sess.call(always_401)          # within the cooldown: no new login
    assert calls.count("P") == n == 2


def test_default_http_timeout_is_applied(monkeypatch):
    import requests
    from app.auth import HTTP_TIMEOUT, install_http_timeout
    seen = {}

    def fake(self, method, url, **kw):
        seen["timeout"] = kw.get("timeout")
        return "ok"

    monkeypatch.setattr(requests.sessions.Session, "request", fake)
    install_http_timeout()
    requests.get("https://example.invalid/x")
    assert seen["timeout"] == HTTP_TIMEOUT
    requests.get("https://example.invalid/x", timeout=3)
    assert seen["timeout"] == 3
