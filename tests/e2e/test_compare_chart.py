"""TASK 6 acceptance - compare chart (Playwright, USE_MOCK).

    python -m pytest -m e2e tests/e2e/test_compare.py

Add the NIFTY near-month future and the NIFTY index by search, switch to Difference (A - B), check the
legend's difference = A - B, change the range, pan / zoom (older data is loaded lazily), save a preset and
load it after a reload; a futures chip on the chain opens the same comparison. 390 px and 1440 px.
"""
import re

import pytest

pytestmark = pytest.mark.e2e
playwright = pytest.importorskip("playwright.sync_api")

NUM = re.compile(r"[−+-]?[\d,]+\.\d+")


def _num(s: str) -> float:
    return float(s.replace(",", "").replace("−", "-").replace("+", ""))


def _add(page, query, pick):
    page.get_by_test_id("compare-search").fill(query)
    hit = page.locator(f"[data-testid=compare-hit]{pick}").first
    hit.wait_for(state="attached", timeout=15_000)
    iid = hit.get_attribute("data-id")
    hit.dispatch_event("mousedown")
    return iid


def _legend(page):
    items = page.locator("[data-testid=compare-legend-item]")
    vals = [_num(NUM.findall(items.nth(i).inner_text())[0]) for i in range(items.count())]
    diff = page.get_by_test_id("compare-legend-diff")
    d = _num(NUM.findall(diff.inner_text())[0]) if diff.count() else None
    return vals, d


@pytest.mark.parametrize("width,height", [(390, 844), (1440, 900)], ids=["390px", "1440px"])
def test_compare_future_vs_index(server, shots, width, height):
    mobile = width < 768
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": width, "height": height}, is_mobile=mobile, has_touch=mobile)
        page = ctx.new_page()
        errors, reqs = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda r: "/api/compare/candles" in r.url and reqs.append(r.url))

        # ---- add NIFTY near-month FUT (Nov expired on 24 Nov 2026 in the mock calendar: DEC is near month) + NIFTY index
        page.goto(f"{server}/compare")
        fut = _add(page, "NIFTY:FUT", "[data-id^='NSE:NIFTY:FUT:']")
        page.locator("[data-testid=compare-chip]").first.wait_for()
        _add(page, "NIFTY", "[data-id='NSE:NIFTY']")
        chips = page.locator("[data-testid=compare-chip]")
        page.wait_for_function("() => document.querySelectorAll('[data-testid=compare-chip]').length === 2")
        assert [chips.nth(i).get_attribute("data-id") for i in range(2)] == [fut, "NSE:NIFTY"]
        page.wait_for_function("() => document.querySelectorAll('[data-testid=compare-legend-item]').length === 2", timeout=20_000)
        page.wait_for_function("() => /\\d/.test(document.querySelector('[data-testid=compare-legend-item]')?.textContent || '')", timeout=20_000)

        # ---- Difference mode: the pane below + the legend's A - B equals the two values
        page.get_by_role("radio", name="Difference").click()
        page.get_by_test_id("compare-legend-diff").wait_for(timeout=10_000)
        (a, b), d = _legend(page)
        assert d == pytest.approx(a - b, abs=0.011), (a, b, d)
        assert d > 0                                                     # the future trades at a premium in the mock
        page.get_by_role("radio", name="%").click()
        (a, b), d = _legend(page)
        assert d == pytest.approx((a - b) / b * 100, abs=0.011)
        page.get_by_role("radio", name="Points").click()

        # ---- change the range: 5D at 5m
        before = len(reqs)
        page.locator("[data-testid=compare-range] [data-range='5d']").click()
        page.wait_for_function("() => location.search.includes('range=5d')")
        page.wait_for_timeout(1500)
        assert "tf=5m" in page.url and len(reqs) > before
        assert not page.locator("[data-testid=compare-error]").count()

        # ---- pan / zoom: zoom out and drag towards older data -> older candles are fetched lazily
        page.get_by_test_id("compare-chart").scroll_into_view_if_needed()      # below the controls on a phone
        page.wait_for_timeout(300)
        canvas = page.locator("[data-testid=compare-chart] canvas").first
        box = canvas.bounding_box()
        first_from = min(int(re.search(r"from=(\d+)", u).group(1)) for u in reqs[before:])
        cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 3
        page.mouse.move(cx, cy)
        page.mouse.wheel(0, 600)                                         # zoom
        older = lambda: any(int(re.search(r"from=(\d+)", u).group(1)) < first_from for u in reqs[before:])
        for _ in range(160):                                             # ~1,750 five-minute bars to pan through
            page.mouse.move(cx, cy)
            page.mouse.down()
            page.mouse.move(cx + box["width"] * 0.45, cy, steps=10)      # drag right = back in time
            page.mouse.up()
            page.wait_for_timeout(100)
            if older():
                break
        assert any(int(re.search(r"from=(\d+)", u).group(1)) < first_from for u in reqs[before:]), "no lazy load of older data"
        # crosshair: the legend follows the cursor
        stamp = page.get_by_test_id("compare-legend").inner_text().split(" IST")[0]
        page.mouse.move(box["x"] + box["width"] * 0.3, cy)
        page.wait_for_timeout(300)
        assert page.get_by_test_id("compare-legend").inner_text().split(" IST")[0] != stamp
        page.screenshot(path=str(shots / f"compare_diff_{width}.png"))
        assert not page.locator("[data-testid=compare-error]").count(), page.locator("[data-testid=compare-error]").all_inner_texts()

        # ---- presets: save, reload an empty page, load it back
        page.get_by_test_id("compare-preset-name").fill("Fut vs index")
        page.get_by_test_id("compare-preset-save").click()
        page.goto(f"{server}/compare")
        page.get_by_label("Load preset").select_option("Fut vs index")
        page.wait_for_function("() => document.querySelectorAll('[data-testid=compare-chip]').length === 2")
        assert "ov=diff" in page.url and "range=5d" in page.url

        # ---- a futures chip on the option chain opens the same comparison
        page.goto(f"{server}/chain?s=NIFTY")
        chip = page.locator("[data-testid=future-chip]").first
        chip.wait_for(timeout=20_000)
        (chip.tap if mobile else chip.click)()
        page.wait_for_url(re.compile(r"/compare\?"), timeout=10_000)
        assert "ov=diff" in page.url and "NSE%3ANIFTY" in page.url
        page.get_by_test_id("compare-legend-diff").wait_for(timeout=20_000)
        page.screenshot(path=str(shots / f"compare_from_chip_{width}.png"))

        assert not errors, errors
        browser.close()
