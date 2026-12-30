"""Background worker: publish YouTube Studio drafts once checks finish.

Handles Shorts + Videos tabs, selects the requested visibility radio
(Private/Unlisted/Public), clicks the final Done/Publish button, detects
success, logs completion, and automatically closes the browser.
"""
from __future__ import annotations

import argparse
import re
import sys
import time

from playwright.sync_api import sync_playwright

PROFILE_DIR = r"C:\Users\kaisc\yt-auto"
RETRY_INTERVAL = 25
MAX_TOTAL_MINUTES = 45
ROW_SELECTOR = "ytcp-video-row, ytcp-video-row-model, ytcp-shorts-row"


def _log(msg: str) -> None:
    print(f"[draft_finisher] {msg}", flush=True)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _open_content(page) -> None:
    page.goto("https://studio.youtube.com/", wait_until="domcontentloaded")
    page.wait_for_timeout(4000)
    for sel in (
        'a[href*="/videos"]',
        'ytcp-navigation-item:has-text("Content")',
        'a:has-text("Content")',
        'tp-yt-paper-item:has-text("Content")',
    ):
        try:
            page.locator(sel).first.click(timeout=5000)
            page.wait_for_timeout(3500)
            return
        except Exception:
            continue
    _log("could not find Content nav; staying on home")


def _click_tab(page, name: str) -> bool:
    for sel in (
        f'ytcp-tab:has-text("{name}")',
        f'tp-yt-paper-tab:has-text("{name}")',
        f'[role="tab"]:has-text("{name}")',
    ):
        try:
            el = page.locator(sel).first
            if el.count() and el.is_visible():
                el.click(timeout=5000)
                page.wait_for_timeout(3000)
                _log(f"opened {name} tab")
                return True
        except Exception:
            continue
    return False


def _click_drafts_filter(page) -> bool:
    for sel in (
        'ytcp-chip:has-text("Drafts")',
        'button:has-text("Drafts")',
        'ytcp-filter-chip:has-text("Drafts")',
        '[role="button"]:has-text("Drafts")',
    ):
        try:
            el = page.locator(sel).first
            if el.count() and el.is_visible():
                el.click(timeout=5000)
                page.wait_for_timeout(2500)
                _log("clicked Drafts filter")
                return True
        except Exception:
            continue
    return False


def _wait_rows(page, timeout_ms: int = 12000) -> int:
    try:
        page.wait_for_function(
            """() => document.querySelectorAll(
                'ytcp-video-row, ytcp-video-row-model, ytcp-shorts-row'
            ).length > 0""",
            timeout=timeout_ms,
        )
    except Exception:
        pass
    page.wait_for_timeout(1500)
    return page.locator(ROW_SELECTOR).count()


def _find_row(page, title_substring: str):
    needle = _norm(title_substring)[:25] if title_substring else ""
    rows = page.locator(ROW_SELECTOR)
    if rows.count() == 0:
        return None
    for i in range(rows.count()):
        row = rows.nth(i)
        try:
            txt = row.inner_text(timeout=2000)
        except Exception:
            continue
        if not needle:
            return row
        if needle in _norm(txt):
            return row
    return None


def _click_row(page, row) -> bool:
    for sel in (
        "a#video-title",
        "#video-title",
        "a#video-title-link",
        "yt-formatted-string#video-title",
    ):
        try:
            el = row.locator(sel).first
            if el.count():
                el.click(timeout=5000)
                return True
        except Exception:
            continue
    try:
        row.click(timeout=5000)
        return True
    except Exception:
        return False


def _is_published(page) -> bool:
    """True if YouTube shows a published/saved confirmation or editor URL is gone."""
    try:
        url = page.url
        if "udvid=" not in url and "/video/" not in url:
            return True
    except Exception:
        pass

    try:
        body = page.inner_text("body", timeout=3000)
    except Exception:
        body = ""

    patterns = (
        r"Video published",
        r"Your video has been published",
        r"Video is published",
        r"Video link",
        r"Video processing",
        r"Share video",
        r"Saved as (unlisted|public|private)",
        r"Checks complete",
    )
    for pat in patterns:
        if re.search(pat, body, re.I):
            _log(f"success indicator matched: {pat}")
            return True
    return False


def _editor_open(page) -> bool:
    """True only if the actual editor UI is still open."""
    if _is_published(page):
        return False

    try:
        url = page.url
        if "udvid=" in url:
            return True
        if "/video/" in url and "/edit" in url:
            return True
    except Exception:
        pass

    for sel in (
        "ytcp-uploads-dialog",
        "ytcp-video-details-dialog",
        "ytcp-video-editor",
    ):
        loc = page.locator(sel)
        for i in range(loc.count()):
            try:
                if loc.nth(i).is_visible():
                    return True
            except Exception:
                continue
    return False


def _dismiss_blocking_dialogs(page) -> None:
    for name in ("^Got it$", "^OK$", "^Close$"):
        try:
            b = page.get_by_role("button", name=re.compile(name, re.I)).last
            if b.count() and b.is_visible():
                b.click(timeout=3000)
                _log(f"dismissed dialog ({name})")
                page.wait_for_timeout(1200)
        except Exception:
            pass


def _radio_selectors(label: str) -> tuple[str, ...]:
    upper = label.upper()
    return (
        f'tp-yt-paper-radio-button[name="{upper}"]',
        f'ytcp-radio-button[name="{upper}"]',
        f'#{label.lower()}-radio-button',
        f'tp-yt-paper-radio-button:has-text("{label}")',
        f'ytcp-radio-button:has-text("{label}")',
        f'[role="radio"]:has-text("{label}")',
    )


def _visibility_radios_present(page) -> bool:
    for label in ("Unlisted", "Public", "Private"):
        for sel in _radio_selectors(label):
            try:
                if page.locator(sel).count() > 0:
                    return True
            except Exception:
                continue
    return False


def _click_visibility_tab(page) -> None:
    for sel in (
        'ytcp-step-header:has-text("Visibility")',
        'tp-yt-paper-tab:has-text("Visibility")',
        '[role="tab"]:has-text("Visibility")',
        '#visibility-tab',
        'ytcp-uploads-dialog :text-is("Visibility")',
        'ytcp-video-details-dialog :text-is("Visibility")',
    ):
        try:
            el = page.locator(sel).first
            if el.count() and el.is_visible():
                el.click(timeout=5000)
                page.wait_for_timeout(2000)
                _log("opened Visibility step")
                return
        except Exception:
            continue
    _log("could not find Visibility step tab")


def _advance_to_visibility(page, max_clicks: int = 6) -> None:
    for _ in range(max_clicks):
        if _is_published(page):
            return
        if _visibility_radios_present(page):
            _log("visibility radios are visible")
            return
        _click_visibility_tab(page)
        page.wait_for_timeout(1500)
        if _visibility_radios_present(page):
            return

        clicked = False
        for label in ("Next", "Continue", "Video elements", "Checks"):
            try:
                b = page.get_by_role("button", name=re.compile(rf"^{label}$", re.I)).first
                if (
                    b.count()
                    and b.is_visible()
                    and b.get_attribute("disabled") is None
                    and b.get_attribute("aria-disabled") != "true"
                ):
                    b.click(timeout=4000)
                    page.wait_for_timeout(2000)
                    clicked = True
                    _log(f"advanced via {label}")
                    break
            except Exception:
                continue
        if not clicked:
            page.wait_for_timeout(1500)


def _select_visibility(page, privacy: str) -> bool:
    label = {"unlisted": "Unlisted", "public": "Public", "private": "Private"}.get(
        privacy.lower(), "Unlisted"
    )
    _advance_to_visibility(page)

    for sel in _radio_selectors(label):
        try:
            el = page.locator(sel).first
            if el.count():
                try:
                    el.scroll_into_view_if_needed(timeout=3000)
                except Exception:
                    pass
                el.click(timeout=5000)
                page.wait_for_timeout(1200)
                _log(f"selected visibility radio: {label}")
                return True
        except Exception:
            continue

    try:
        page.get_by_text(label, exact=True).first.click(timeout=5000)
        page.wait_for_timeout(1200)
        _log(f"selected visibility via text: {label}")
        return True
    except Exception as e:
        _log(f"failed to select visibility {label}: {e}")
        return False


def _click_final_button(page) -> bool:
    selectors = (
        'ytcp-button#done-button',
        '#done-button',
        'ytcp-button#next-button',
    )
    for sel in selectors:
        try:
            el = page.locator(sel).first
            if el.count() and el.is_visible():
                disabled = el.get_attribute("disabled")
                aria = el.get_attribute("aria-disabled")
                if disabled is None and aria != "true":
                    el.click(timeout=5000)
                    _log(f"clicked final button via {sel}")
                    return True
        except Exception:
            continue

    for label in ("Publish", "Save", "Done"):
        try:
            btns = page.get_by_role("button", name=re.compile(rf"^{label}$", re.I))
            for i in range(btns.count()):
                b = btns.nth(i)
                if not b.is_visible():
                    continue
                if b.get_attribute("disabled") is not None:
                    continue
                if b.get_attribute("aria-disabled") == "true":
                    continue
                b.click(timeout=5000)
                _log(f"clicked final button: {label}")
                return True
        except Exception:
            continue
    return False


def _click_confirmation_if_present(page) -> bool:
    for label in ("Publish", "Publish anyway", "Confirm", "Save"):
        try:
            b = page.get_by_role("button", name=re.compile(rf"^{label}$", re.I)).last
            if b.count() and b.is_visible() and b.get_attribute("aria-disabled") != "true":
                b.click(timeout=4000)
                _log(f"clicked confirmation button: {label}")
                page.wait_for_timeout(2000)
                return True
        except Exception:
            continue
    return False


def _finish_editor(page, privacy: str) -> bool:
    if not _select_visibility(page, privacy):
        return False

    for attempt in range(1, 9):
        _dismiss_blocking_dialogs(page)

        if _is_published(page) or not _editor_open(page):
            _log("editor closed / published ✓")
            return True

        clicked = _click_final_button(page)
        if not clicked:
            _log(f"attempt {attempt}: final button not enabled yet; waiting")
            page.wait_for_timeout(2500)
            _select_visibility(page, privacy)
            continue

        page.wait_for_timeout(2500)
        _click_confirmation_if_present(page)
        page.wait_for_timeout(2500)

        if _is_published(page):
            _log("editor closed / published ✓")
            return True

        if not _editor_open(page):
            _log("editor closed ✓")
            return True

        # If a 'Video published' modal or toast is open, that's success even if URL still has udvid
        try:
            body = page.inner_text("body", timeout=2000)
            if re.search(r"published|processing|video link|share video", body, re.I):
                _log("published indicator present ✓")
                return True
        except Exception:
            pass

        page.wait_for_timeout(2000)

    return _is_published(page) or not _editor_open(page)


def finish_drafts(title_substring: str, privacy: str = "unlisted", max_minutes: int = MAX_TOTAL_MINUTES) -> None:
    deadline = time.time() + max_minutes * 60
    ctx = None

    try:
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                user_data_dir=PROFILE_DIR,
                channel="chrome",
                headless=False,
                args=["--disable-blink-features=AutomationControlled"],
            )
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            _open_content(page)

            found_any = False
            while time.time() < deadline:
                target_row = None
                target_tab = None
                for tab in ("Shorts", "Videos"):
                    _click_tab(page, tab)
                    _click_drafts_filter(page)
                    _wait_rows(page, timeout_ms=10000)
                    target_row = _find_row(page, title_substring)
                    if target_row is not None:
                        target_tab = tab
                        break

                if target_row is None:
                    if not found_any:
                        _log("no matching draft found; diagnostics:")
                        try:
                            _log(f"rows={page.locator(ROW_SELECTOR).count()} url={page.url}")
                            body = page.inner_text("body", timeout=3000)[:600].replace("\n", " | ")
                            _log(f"body: {body}")
                        except Exception:
                            pass
                    else:
                        _log("draft no longer present")
                    break

                found_any = True
                _log(f"found draft row in {target_tab} tab")

                if not _click_row(page, target_row):
                    _log("could not click row; retrying")
                    page.wait_for_timeout(RETRY_INTERVAL * 1000)
                    continue

                opened = False
                for _ in range(15):
                    page.wait_for_timeout(1000)
                    if _editor_open(page):
                        opened = True
                        break
                if not opened:
                    _log("editor did not open after row click; retrying")
                    page.wait_for_timeout(RETRY_INTERVAL * 1000)
                    continue

                _log("editor opened; selecting visibility and saving…")
                if not _finish_editor(page, privacy):
                    _log("could not finish editor; retrying later")
                    page.wait_for_timeout(RETRY_INTERVAL * 1000)
                    continue

                _log("video posted ✓")
                page.wait_for_timeout(1500)
                try:
                    ctx.close()
                except Exception:
                    pass
                return

            _log("finished without finding more drafts")
            try:
                ctx.close()
            except Exception:
                pass
    except Exception as e:
        print(f"[draft_finisher] error: {e}", file=sys.stderr, flush=True)
        try:
            if ctx is not None:
                ctx.close()
        except Exception:
            pass
        sys.exit(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="")
    ap.add_argument("--privacy", default="unlisted")
    args = ap.parse_args()
    finish_drafts(args.title, args.privacy)


if __name__ == "__main__":
    main()
