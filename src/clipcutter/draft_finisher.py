"""Background worker: publish YouTube Studio drafts by clicking Next/Save/Publish
until the editor closes. Works for both Shorts and Videos tabs.

No assumptions about which dialog element the editor uses (Shorts drafts open
as a full-page editor, Videos drafts open in a dialog — the click-through loop
handles both).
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


def _editor_visible(page) -> bool:
    """True if we look like we're inside some editor (dialog or full-page /edit)."""
    try:
        if "/video/" in page.url and "/edit" in page.url:
            return True
        for sel in (
            "ytcp-uploads-dialog",
            "ytcp-video-details-dialog",
            "[role='dialog']",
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
    except Exception:
        return False


def _dismiss_blocking_dialogs(page) -> None:
    """Dismiss 'still checking' / 'are you sure' modals with Got it/OK if present."""
    for name in ("^Got it$", "^OK$", "^Close$"):
        try:
            b = page.get_by_role("button", name=re.compile(name, re.I)).last
            if b.count() and b.is_visible():
                b.click(timeout=3000)
                _log(f"dismissed dialog ({name})")
                page.wait_for_timeout(1500)
        except Exception:
            pass


def _click_next_enabled(page) -> str | None:
    """Find and click the next enabled action button. Returns its label or None."""
    for label in ("Next", "Save", "Publish", "Done", "Confirm", "Continue"):
        try:
            btns = page.get_by_role("button", name=re.compile(rf"^{label}$", re.I))
            n = btns.count()
            for i in range(n):
                b = btns.nth(i)
                try:
                    if not b.is_visible():
                        continue
                    if b.get_attribute("disabled") is not None:
                        continue
                    if b.get_attribute("aria-disabled") == "true":
                        continue
                    b.click(timeout=4000)
                    return label
                except Exception:
                    continue
        except Exception:
            continue
    return None


def _click_through_editor(page, max_passes: int = 15) -> bool:
    """Click Next/Save/Publish repeatedly until the editor goes away."""
    for pass_no in range(1, max_passes + 1):
        _dismiss_blocking_dialogs(page)

        label = _click_next_enabled(page)
        if label:
            _log(f"pass {pass_no}: clicked {label}")
            page.wait_for_timeout(2500)

            # Some flows show a second confirmation modal titled Publish
            try:
                conf = page.get_by_role("button", name=re.compile(r"^Publish$", re.I)).last
                if conf.count() and conf.is_visible():
                    conf.click(timeout=4000)
                    _log("clicked confirmation Publish")
                    page.wait_for_timeout(2500)
            except Exception:
                pass
        else:
            _log(f"pass {pass_no}: no enabled action button found")
            page.wait_for_timeout(2000)

        if not _editor_visible(page):
            _log("editor closed ✓")
            return True

    _log("click-through did not close the editor in time")
    return not _editor_visible(page)


def _verify_no_longer_draft(page, title_substring: str) -> bool:
    """After the editor closes, check Drafts filter in Shorts & Videos tabs."""
    _open_content(page)
    for tab in ("Shorts", "Videos"):
        _click_tab(page, tab)
        _click_drafts_filter(page)
        _wait_rows(page, timeout_ms=8000)
        row = _find_row(page, title_substring)
        if row is not None:
            _log(f"still present in {tab} Drafts")
            return False
    _log("not present as a draft anymore ✓")
    return True


def finish_drafts(title_substring: str, privacy: str = "unlisted", max_minutes: int = MAX_TOTAL_MINUTES) -> None:
    deadline = time.time() + max_minutes * 60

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

            page.wait_for_timeout(4000)

            if not _editor_visible(page):
                _log("editor did not open after row click; retrying")
                page.wait_for_timeout(RETRY_INTERVAL * 1000)
                continue

            _log("editor opened; clicking through…")
            ok = _click_through_editor(page)
            if not ok:
                _log("click-through failed; retrying later")
                page.wait_for_timeout(RETRY_INTERVAL * 1000)
                continue

            page.wait_for_timeout(5000)

            if _verify_no_longer_draft(page, title_substring):
                _log("video posted ✓")
                break

            _log("still showing as draft; retrying later")
            page.wait_for_timeout(RETRY_INTERVAL * 1000)

        ctx.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="")
    ap.add_argument("--privacy", default="unlisted")
    args = ap.parse_args()
    try:
        finish_drafts(args.title, args.privacy)
    except Exception as e:
        print(f"[draft_finisher] error: {e}", file=sys.stderr, flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
