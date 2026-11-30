"""TASK 5 acceptance - Columns panel (Playwright, USE_MOCK).

    python -m pytest -m e2e tests/e2e/test_columns.py

Default columns (CE OI Chg | CE OI | CE Volume | CE LTP | Strike | mirrored), then: open Columns ->
Select all fields -> the chain scrolls smoothly with 80+ columns per side pair (columns are virtualised,
the strike column stays visible, every column has a footer total, highlights apply beyond OI/Volume) ->
deselect groups / a field -> save a named preset -> reload -> the preset and the selection persist ->
rename + delete. At 390 px and 1440 px; screenshots go to E2E_SHOTS.
"""
import pytest

pytestmark = pytest.mark.e2e
playwright = pytest.importorskip("playwright.sync_api")

HEAD_IDS = "els => els.map(e => e.dataset.col)"


def _open_panel(page):
    page.get_by_test_id("columns-button").click()
    page.get_by_test_id("columns-panel").wait_for(timeout=5_000)


def _close_panel(page):
    page.keyboard.press("Escape")
    page.get_by_test_id("columns-panel").wait_for(state="detached", timeout=5_000)


@pytest.mark.parametrize("width,height", [(390, 844), (1440, 900)], ids=["390px", "1440px"])
def test_columns_panel(server, shots, width, height):
    mobile = width < 768
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": width, "height": height}, is_mobile=mobile, has_touch=mobile)
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"{server}/chain?s=NIFTY")
        head = page.get_by_test_id("chain-head")
        head.wait_for(timeout=30_000)

        # ---- default: CE OI Chg | CE OI | CE Volume | CE LTP | STRIKE | PE LTP | PE Volume | PE OI | PE OI Chg
        ids = head.locator("[data-col]").evaluate_all(HEAD_IDS)
        assert ids == ["oi_chg", "oi", "volume", "ltp", "ltp", "volume", "oi", "oi_chg"], ids

        # ---- open Columns, select all fields
        _open_panel(page)
        total = page.locator("[data-testid=columns-field]").count()
        assert total >= 80, total
        page.get_by_test_id("columns-select-all").click()
        assert page.locator("[data-testid=columns-shown-item]").count() == total
        assert page.locator("[data-testid=columns-field]:not(:checked)").count() == 0
        page.screenshot(path=str(shots / f"columns_panel_all_{width}.png"))
        _close_panel(page)

        # ---- the chain with every column: virtualised columns, sticky strike, smooth horizontal scroll
        body = page.get_by_test_id("chain-body")
        page.wait_for_timeout(800)
        rendered = head.locator("[data-col]").count()
        assert 0 < rendered < 2 * total, f"columns are virtualised: {rendered} of {2 * total} header cells rendered"
        page.evaluate("""() => { window.__long = []; new PerformanceObserver((l) => l.getEntries().forEach(
            (e) => window.__long.push(e.duration))).observe({ type: 'longtask', buffered: false }); }""")
        sw = body.evaluate("el => el.scrollWidth - el.clientWidth")
        assert sw > 5000, sw
        seen = set()
        for i in range(1, 25):                                    # scroll across the whole width
            body.evaluate(f"el => {{ el.scrollLeft = {sw * i / 24}; }}")
            page.wait_for_timeout(60)
            seen |= set(head.locator("[data-col]").evaluate_all(HEAD_IDS))
            strike = page.locator("[data-testid=chain-head] .strike-grad").bounding_box()
            assert strike and -1 <= strike["x"] and strike["x"] + strike["width"] <= width + 1, ("strike column must stay visible", strike)
        assert len(seen) >= total * 0.95, f"scrolling reached {len(seen)} of {total} columns"
        long_tasks = page.evaluate("window.__long")
        assert max(long_tasks or [0]) < 300, f"janky scroll: long tasks {sorted(long_tasks)[-5:]}"
        # footer total for every rendered column, labelled sum / avg / latest
        feet = page.locator("[data-testid=foot-cell]")
        assert feet.count() > 0
        aggs = set(feet.evaluate_all("els => els.map(e => e.dataset.agg)"))
        assert aggs <= {"sum", "avg", "latest"} and "avg" in aggs
        # highlight rules apply beyond OI / Volume (blue max in some other numeric column)
        body.evaluate(f"el => {{ el.scrollLeft = {sw / 2}; }}")
        page.wait_for_timeout(400)
        # the highest value of a column sits on one strike: look down the chain (few rows fit on a phone)
        marked = set()
        for _ in range(30):
            marked |= set(page.locator("[role=cell][data-mark=max]").evaluate_all(HEAD_IDS))
            if marked - {"oi", "volume"}:
                break
            page.mouse.wheel(0, 400)
            page.wait_for_timeout(150)
        assert marked - {"oi", "volume"}, marked
        page.screenshot(path=str(shots / f"chain_all_columns_{width}.png"))

        # ---- deselect: two whole groups and one field (via search), then save a preset
        _open_panel(page)
        for g in ("Change from day open", "Change from previous close"):
            page.locator(f"[data-testid=columns-group-toggle][data-group='{g}']").click()
        page.get_by_test_id("columns-search").fill("delta")
        page.locator("[data-testid=columns-field][data-key=delta]").click()
        page.get_by_test_id("columns-search").fill("")
        chosen = page.locator("[data-testid=columns-shown-item]").evaluate_all("els => els.map(e => e.dataset.key)")
        assert "delta" not in chosen and not [c for c in chosen if c.startswith(("dopen_", "dprev_"))]
        assert len(chosen) == total - 28 - 1
        page.get_by_test_id("columns-preset-name").fill("My scan")
        page.get_by_test_id("columns-preset-save").click()
        page.locator("[data-testid=columns-preset][data-name='My scan'][data-active='1']").wait_for(timeout=3_000)
        page.get_by_test_id("columns-reset").click()                 # switch away so applying it is visible after reload
        _close_panel(page)

        # ---- reload: preset persists (localStorage) and applies
        page.reload()
        head.wait_for(timeout=30_000)
        assert head.locator("[data-col]").evaluate_all(HEAD_IDS)[:4] == ["oi_chg", "oi", "volume", "ltp"]
        _open_panel(page)
        preset = page.locator("[data-testid=columns-preset][data-name='My scan']")
        preset.wait_for(timeout=3_000)
        preset.get_by_test_id("columns-preset-apply").click()
        assert page.locator("[data-testid=columns-shown-item]").evaluate_all("els => els.map(e => e.dataset.key)") == chosen
        assert preset.get_attribute("data-active") == "1"
        page.screenshot(path=str(shots / f"columns_preset_{width}.png"))

        # ---- rename and delete
        preset.get_by_test_id("columns-preset-rename").click()
        page.get_by_test_id("columns-preset-rename-input").fill("Scan v2")
        page.get_by_test_id("columns-preset-rename-save").click()
        renamed = page.locator("[data-testid=columns-preset][data-name='Scan v2']")
        renamed.wait_for(timeout=3_000)
        renamed.get_by_test_id("columns-preset-delete").click()
        assert page.locator("[data-testid=columns-preset][data-name='Scan v2']").count() == 0

        assert not errors, errors
        browser.close()
