"""The real SDK login against a pretend Nubra: a login only logs in, and the contract lists are downloaded once a day."""
from __future__ import annotations

import types

import pytest
import requests

from app import refdata
from app.auth import AuthError, NubraSession
from app.settings import Settings

SECRET = "JBSWY3DPEHPK3PXP"


class Answer:
    def __init__(self, status, body):
        self.status_code, self.body, self.text = status, body, str(body)

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


class Nubra:
    """Counts the requests. pin: the answers to the MPIN, the last one stays."""

    def __init__(self):
        self.asked, self.pin, self.totp, self.lists = [], [200], 201, {"NSE": 2, "BSE": 2, "MCX": 2}

    def request(self, session, method, url, **kw):
        path = url.split("nubra.io", 1)[1]
        self.asked.append(path.split("/refdata/refdata/")[0] + ("refdata" if "refdata" in path else ""))
        if path == "/totp/login":
            return Answer(self.totp, {"auth_token": "a"})
        if path == "/verifypin":
            code = self.pin.pop(0) if len(self.pin) > 1 else self.pin[0]
            return Answer(code, {"session_token": f"s{len(self.asked)}"})
        if path == "/userinfo":
            return Answer(200, {"env_info": {"market_ws_url": "wss://market"}, "version_info": {"status": "ACTIVE"}})
        if "/refdata/" in path:
            ex = path.split("exchange=")[1] if "exchange=" in path else "NSE"
            rows = [{"ref_id": i, "stock_name": f"{ex}{i}", "zanskar_name": "x", "derivative_type": "OPT", "asset": "NIFTY", "exchange": ex, "option_type": "CE",
                     "expiry": 20991231, "strike_price": 2500000, "tick_size": 5, "lot_size": 75, "asset_type": "INDEX_FO"} for i in range(self.lists[ex])]
            return Answer(200, {"refdata": rows})
        raise AssertionError(f"not needed for a login: {path}")


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.chdir(tmp_path)                                  # the SDK reads ./.env
    nubra = Nubra()
    clock = [1_700_000_010.0]                                    # waiting for the next TOTP code takes no time

    def new():
        x = NubraSession(Settings(phone_no="9999999999", mpin="1234", totp_secret=SECRET, nubra_env="PROD"), sleep=lambda s: None)
        x.code_source._clock, x.code_source._sleep = lambda: clock[0], lambda s: clock.__setitem__(0, clock[0] + s)
        return x
    first = new()
    monkeypatch.setattr(requests.sessions.Session, "request", lambda self, method, url, **kw: nubra.request(self, method, url, **kw))
    return nubra, first, new


def test_a_login_only_logs_in_and_the_next_start_uses_it_again(rig):
    nubra, session, new = rig
    sdk = session.login()
    assert nubra.asked == ["/totp/login", "/verifypin", "/userinfo"] and sdk.WEBSOCKET_URL_BATCH == "wss://market"
    nubra.asked.clear()
    assert new().login() is not None and nubra.asked == ["/verifypin", "/userinfo"]            # app started again: the saved login


def test_the_contract_lists_are_downloaded_once_a_day(rig, monkeypatch):
    nubra, session, new = rig
    sdk = session.login()
    nubra.asked.clear()
    df = refdata.today(sdk)
    assert len(df) == 6 and nubra.asked == ["refdata"] * 3 and set(df["exchange"]) == {"NSE", "BSE", "MCX"} and "nubra_name" in df
    from nubra_python_sdk.refdata.instruments import InstrumentData
    assert len(InstrumentData(sdk).get_instruments_dataframe(exchange="BSE")) == 2
    assert len(refdata.today(sdk)) == len(refdata.today(new().login())) == 6 and nubra.asked.count("refdata") == 3          # memory, then disk
    sdk._get_instruments()                                                                    # asked for on purpose: new ones
    assert nubra.asked.count("refdata") == 6
    monkeypatch.setattr(refdata, "date", types.SimpleNamespace(today=lambda: __import__("datetime").date(2099, 1, 1)))
    refdata.today(sdk)
    assert nubra.asked.count("refdata") == 9                                                  # another day


def test_a_list_that_is_not_complete_is_not_saved(rig):
    nubra, session, new = rig
    nubra.lists["MCX"] = 0
    assert len(refdata.today(session.login())) == 4
    nubra.lists["MCX"] = 2
    assert len(refdata.today(new().login())) == 6


def test_a_forced_login_of_the_running_app_really_logs_in(rig):
    nubra, session, _ = rig
    session.login()
    nubra.asked.clear()
    session.login("daily", force=True)
    assert nubra.asked == ["/totp/login", "/verifypin", "/userinfo"]


def test_a_saved_login_that_is_no_longer_taken_is_renewed(rig):
    nubra, session, _ = rig
    session.login()
    nubra.asked.clear()
    nubra.pin = [401, 200]
    session.login("button")
    assert "/totp/login" in nubra.asked and session.status()["last_error"] is None


def test_a_refused_login_is_an_error_and_says_why(rig):
    nubra, session, _ = rig
    nubra.totp = 403
    with pytest.raises(AuthError, match="TOTP login failed.*403"):
        session.login()
    assert not session.status()["logged_in"]
