"""TASK 4 acceptance - always-visible futures row (Playwright, USE_MOCK).

    python -m pytest -m e2e tests/e2e/test_futures_row.py

For NIFTY, BANKNIFTY, FINNIFTY and SENSEX the row under the top bar shows 3 futures, each with a
difference vs the index equal to future - index (read from the same render), green for premium.
Fixed-width chips (nothing jumps between updates); one horizontally scrollable row on a phone that is
visible without opening a menu; clicking a chip opens its chart. Crypto: perpetual + quarterlies.
Checked at 390 px and 1440 px; screenshots go to E2E_SHOTS.
"""
import re

import pytest

pytestmark = pytest.mark.e2e
playwright = pytest.importorskip("playwright.sync_api")

INDICES = ["NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX"]

READ_ROW = """() => {
  const num = (t) => { const s = (t || '').trim(); if (s === '--' || !s) return null;
    return parseFloat(s.replace(/[,\\s]/g, '').replace('\\u2212', '-').replace('\\u00b1', '')); };
  const spot = num(document.querySelector('[data-testid=futures-spot] b')?.textContent);
  const chips = [...document.querySelectorAll('[data-testid=future-chip]')].map((c) => ({
    id: c.dataset.id, tone: c.dataset.tone, missing: c.dataset.missing,
    label: c.querySelector('span span')?.textContent,
    price: num(c.querySelector('[data-testid=future-price]').textContent),
    basisShown: num(c.querySelector('[data-testid=future-basis] span').textContent.replace('Diff', '')),
    basisColor: getComputedStyle(c.querySelector('[data-testid=future-basis]')).color,
    width: c.getBoundingClientRect().width }));
  const up = getComputedStyle(document.documentElement).getPropertyValue('--up').trim();
  return { spot, chips, up };
}"""


def _hex_to_rgb(h: str) -> str:
    h = h.lstrip("#")
    return f"rgb({int(h[0:2], 16)}, {int(h[2:4], 16)}, {int(h[4:6], 16)})"


def _read_ready(page, n, timeout_s=30):
    for _ in range(timeout_s * 4):
        r = page.evaluate(READ_ROW)
        if r["spot"] is not None and len(r["chips"]) >= n and all(c["price"] is not None for c in r["chips"]):
            return r
        page.wait_for_timeout(250)
    raise AssertionError(f"futures row not ready: {r}")


@pytest.mark.parametrize("width,height", [(390, 844), (1440, 900)], ids=["390px", "1440px"])
def test_futures_row(server, shots, width, height):
    mobile = width < 768
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height}, is_mobile=mobile, has_touch=mobile)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        for sym in INDICES:
            page.goto(f"{server}/chain?s={sym}")
            page.get_by_test_id("futures-row").wait_for(timeout=20_000)
            r = _read_ready(page, 3)
            assert len(r["chips"]) == 3, (sym, r["chips"])
            labels = [c["label"] for c in r["chips"]]
            assert all(re.fullmatch(r"[A-Z]{3} FUT", l) for l in labels) and len(set(labels)) == 3, labels
            for c in r["chips"]:
                assert c["missing"] == ""
                # the difference shown = future - index, both as rendered in the same frame
                assert c["basisShown"] == pytest.approx(c["price"] - r["spot"], abs=0.011), (sym, c, r["spot"])
                assert c["tone"] == ("up" if c["basisShown"] > 0 else "down" if c["basisShown"] < 0 else "flat")
                if c["tone"] == "up" and r["up"].startswith("#"):
                    assert c["basisColor"] == _hex_to_rgb(r["up"])           # premium is green
            # fixed width: chips do not resize when prices update
            widths = [c["width"] for c in r["chips"]]
            page.wait_for_timeout(1500)
            assert [c["width"] for c in page.evaluate(READ_ROW)["chips"]] == widths

            if sym == "NIFTY":
                row = page.get_by_test_id("futures-row")
                page.wait_for_timeout(2000)            # let the chain auto-scroll to the ATM strike first
                box = row.bounding_box()
                assert 0 <= box["y"] and box["y"] + box["height"] <= height, \
                    f"futures row must stay visible without a menu (also after the chain scrolls): {box}"
                if mobile:
                    page.evaluate("window.scrollBy(0, 600)")      # still pinned after the user scrolls
                    page.wait_for_timeout(300)
                    box2 = row.bounding_box()
                    assert 0 <= box2["y"] < 20, box2
                    head = page.locator("text=STRIKE").first.bounding_box()
                    assert head["y"] >= box2["y"] + box2["height"] - 2, ("column header hidden under the row", head, box2)
                if mobile:
                    sw, cw = row.evaluate("el => [el.scrollWidth, el.clientWidth]")
                    assert sw > cw, "phone: one horizontally scrollable row"
                    assert len({round(page.locator('[data-testid=future-chip]').nth(i).bounding_box()["y"]) for i in range(3)}) == 1
                page.screenshot(path=str(shots / f"futures_nifty_{width}.png"), full_page=False)

        # crypto: perpetual + quarterly futures vs spot
        page.goto(f"{server}/crypto/chain?s=BTC")
        r = _read_ready(page, 3)
        labels = [c["label"] for c in r["chips"]]
        assert labels[0] == "PERP" and sum(l.endswith(" FUT") for l in labels) == 2, labels
        for c in r["chips"]:
            assert c["basisShown"] == pytest.approx(c["price"] - r["spot"], abs=0.011)
        page.screenshot(path=str(shots / f"futures_btc_{width}.png"), full_page=False)

        # a chip opens the compare chart (TASK 6): this future against the index, difference pane
        page.goto(f"{server}/chain?s=NIFTY")
        _read_ready(page, 3)
        chip = page.locator("[data-testid=future-chip]").nth(1)
        fid = chip.get_attribute("data-id")
        (chip.tap if mobile else chip.click)()
        page.wait_for_url(re.compile(r"/compare\?"), timeout=10_000)
        assert fid in page.url.replace("%3A", ":") and "ov=diff" in page.url

        # debug page lists the resolved keys with last tick times
        page.goto(f"{server}/debug/futures")
        page.locator("[data-testid=debug-futures-symbol][data-symbol=NIFTY]").wait_for(timeout=15_000)
        ids = page.locator("[data-testid=debug-futures-symbol][data-symbol=NIFTY] [data-testid=debug-future-row]").evaluate_all(
            "els => els.map(e => e.dataset.id)")
        assert sum(":FUT:" in i for i in ids) == 3, ids
        page.wait_for_timeout(2500)
        page.screenshot(path=str(shots / f"debug_futures_{width}.png"), full_page=False)

        assert not errors, errors
        browser.close()
