"""TASK 3 acceptance (docs/SR_SPEC.md section 3) - Playwright, USE_MOCK scenario player.

    python -m pytest -m e2e                       # run
    set E2E_SHOTS=C:\\some\\folder                 # (optional) keep the screenshots there

Clicking the Support card opens the S/R drawer, at least 5 timed rows appear and every state chip has
the colour from web/src/lib/states.ts; clicking an S/R chip in the chain opens the same drawer.
Checked at 390 px (mobile, bottom sheet) and 1440 px (desktop, right drawer).
"""
import os
import re
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.e2e
playwright = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parents[2]


def _colours_from_states_ts() -> dict[str, str]:
    """state code -> 'rgb(r, g, b)' read from the single source of truth (states.ts)."""
    src = (ROOT / "web" / "src" / "lib" / "states.ts").read_text(encoding="utf-8")
    fills = dict(re.findall(r'(G\d|R\d): \{ fill: "(#[0-9A-Fa-f]{6})"', src))
    codes = dict(re.findall(r'([SR]_[A-Z_]+):\s+\{ label: "[^"]*", colour: "(G\d|R\d)"', src))
    rgb = lambda h: f"rgb({int(h[1:3], 16)}, {int(h[3:5], 16)}, {int(h[5:7], 16)})"
    return {code: rgb(fills[tok]) for code, tok in codes.items()}


def _assert_on_screen(page, width, height):
    """The drawer must actually be visible in the viewport (a DOM-only check once passed while the
    sheet was positioned thousands of px off-screen): its Close button and first row are on screen."""
    page.wait_for_timeout(400)                      # open animation
    for loc in (page.get_by_role("dialog").get_by_label("Close"), page.get_by_test_id("sr-path")):
        box = loc.bounding_box()
        assert box and 0 <= box["y"] and box["y"] + box["height"] <= height and 0 <= box["x"] < width, box


@pytest.mark.parametrize("width,height", [(390, 844), (1440, 900)], ids=["390px", "1440px"])
def test_drawer_from_card_and_chain_chip(server, shots, width, height):
    colours = _colours_from_states_ts()
    assert len(colours) == 14
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        mobile = width < 768
        page = browser.new_page(viewport={"width": width, "height": height}, is_mobile=mobile, has_touch=mobile)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.request.post(server + "/api/sr/scenario/restart", data="{}")
        page.goto(server + "/chain")
        page.get_by_text("Scenario player (mock)").click()
        page.wait_for_selector("[data-testid=sr-scenario-step]", timeout=30_000)

        # ---- 1. click the Support card -> drawer opens
        card = page.get_by_test_id("sr-card-support")
        card.scroll_into_view_if_needed()
        (card.tap if mobile else card.click)()
        drawer = page.get_by_test_id("sr-drawer")
        drawer.wait_for(timeout=10_000)
        _assert_on_screen(page, width, height)

        # ---- 2. at least 5 timed rows (the player produces events as it walks through the states)
        rows = page.locator("[data-testid=sr-event-row]")
        deadline = time.time() + 75
        while rows.count() < 5 and time.time() < deadline:
            page.wait_for_timeout(1000)
        assert rows.count() >= 5, f"only {rows.count()} rows"
        assert rows.first.get_attribute("data-kind") == "BASELINE"            # baseline pinned first
        for i in range(rows.count()):
            assert re.fullmatch(r"\d{2}:\d{2}:\d{2}", rows.nth(i).locator("td").first.inner_text().strip())

        # ---- 3. the right colours: every chip in the table and the path matches states.ts
        chips = drawer.locator("[data-testid=sr-state]")
        assert chips.count() >= 5
        for i in range(chips.count()):
            code = chips.nth(i).get_attribute("data-state")
            bg = chips.nth(i).evaluate("el => getComputedStyle(el).backgroundColor")
            assert bg == colours[code], (code, bg, colours[code])
        assert page.locator("[data-testid=sr-path] [data-testid=sr-state]").count() >= 2
        page.screenshot(path=str(shots / f"drawer_card_{width}.png"), full_page=False)

        # ---- 4. keyboard: close with Escape, reopen the Resistance card with Enter
        page.keyboard.press("Escape")
        drawer.wait_for(state="detached", timeout=5_000)
        page.get_by_test_id("sr-card-resistance").focus()
        page.keyboard.press("Enter")
        drawer.wait_for(timeout=5_000)
        assert "Resistance history" in page.get_by_role("dialog").get_attribute("aria-label")
        page.keyboard.press("Escape")
        drawer.wait_for(state="detached", timeout=5_000)

        # ---- 5. an S/R chip in the chain opens the same drawer
        # the chain is virtualised: only rows near the viewport exist, and the tagged rows sit around the
        # ATM - on a short phone screen scroll down (like a user would) until one is rendered
        chips_in_chain = page.locator("[data-testid=sr-chip]")
        for _ in range(60):
            if chips_in_chain.count():
                break
            page.mouse.wheel(0, 300) if not mobile else page.evaluate("window.scrollBy(0, 300)")
            page.wait_for_timeout(250)
        chip = chips_in_chain.first
        chip.wait_for(timeout=30_000)
        chip.scroll_into_view_if_needed()
        side = chip.get_attribute("data-side")
        (chip.tap if mobile else chip.click)()
        drawer.wait_for(timeout=10_000)
        expected = "Support history" if side == "S" else "Resistance history"
        assert expected in page.get_by_role("dialog").get_attribute("aria-label")
        _assert_on_screen(page, width, height)
        page.wait_for_timeout(1500)
        page.screenshot(path=str(shots / f"drawer_chip_{width}.png"), full_page=False)

        assert not errors, errors
        browser.close()
