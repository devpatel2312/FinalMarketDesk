"""Depth screen shows the whole book (Playwright, USE_MOCK: mock Binance books are 300 levels per side).

The ladder lists every level but draws only the rows in view (virtualised), and scrolls to the last level.
"""
import re

import pytest

pytestmark = pytest.mark.e2e
playwright = pytest.importorskip("playwright.sync_api")


@pytest.mark.parametrize("width,height", [(390, 844), (1440, 900)], ids=["390px", "1440px"])
def test_depth_ladder_full_book(server, shots, width, height):
    mobile = width < 768
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height}, is_mobile=mobile, has_touch=mobile)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        page.goto(f"{server}/crypto/depth?i=BINANCE:PERP:BTCUSDT")
        info = page.get_by_test_id("depth-levels")
        info.wait_for(timeout=30_000)
        page.wait_for_function("() => /Showing [0-9,]{3,} levels/.test(document.querySelector('[data-testid=depth-levels]').textContent)",
                               timeout=30_000)
        n = int(re.search(r"Showing ([\d,]+) levels", info.inner_text()).group(1).replace(",", ""))
        assert n >= 300, info.inner_text()
        assert "full Binance order book" in info.inner_text() and "recorded: top 1,000" in info.inner_text()
        drawn = page.locator("[data-testid=depth-row]").count()
        assert 0 < drawn < 80, f"ladder must be virtualised: {drawn} rows drawn for {n} levels"
        page.screenshot(path=str(shots / f"depth_crypto_{width}.png"))
        ladder = page.get_by_test_id("depth-ladder")
        ladder.evaluate("el => { el.scrollTop = el.scrollHeight; }")
        page.wait_for_timeout(300)
        last = page.locator("[data-testid=depth-row]").last.bounding_box()
        box = ladder.bounding_box()
        assert last and last["y"] < box["y"] + box["height"] + 1          # the deepest level is reachable

        page.goto(f"{server}/depth?i=NSE:RELIANCE")
        page.wait_for_function("() => /Showing 20 levels/.test(document.querySelector('[data-testid=depth-levels]')?.textContent || '')",
                               timeout=30_000)
        assert "every level Nubra sends" in page.get_by_test_id("depth-levels").inner_text()
        assert not errors, errors
        browser.close()
