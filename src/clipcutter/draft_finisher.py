"""Background worker: publish YouTube Studio drafts once checks finish.

Handles both the Shorts and Videos tabs, clicks the Drafts filter chip,
and waits for rows to load before searching.
"""
from __future__ import annotations

import argparse
import re
import sys
import time

from playwright.sync_api import sync_playwright

PROFILE_DIR = r"C:\Users\kaisc\yt-auto"
CHECKS_DEADLINE = 420   # seconds to wait for "Checks complete"
RETRY_INTERVAL = 25     # seconds between publish attempts while checks run
ROW_SELECTOR = "ytcp-video-row, ytcp-video-row-model, ytcp-shorts-row"


def _log(msg: str) -> None:
    print(f"[draft_finisher] {msg}", flush=True)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _open_content(page) -> None:
    """Navigate to the Content page."""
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
    """Click a top tab in Content: Videos, Shorts, Live, etc."""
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
    """Click the 'Drafts' filter chip if present. Returns True if clicked."""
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
    """Wait for rows to render. Returns the row count."""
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
    """Find a row matching title (empty title = first row)."""
    needle = _norm(title_substring)[:25] if title_substring else ""
    rows = page.locator(ROW_SELECTOR)
    n = rows.count()
    if n == 0:
        return None
    for i in range(n):
        row = rows.nth(i)
        if not needle:
            return row
        try:
            txt = row.inner_text(timeout=2000)
        except Exception:
            continue
        if needle in _norm(txt):
            return row
    return None


def _debug_dump(page) -> None:
    try:
        cnt = page.locator(ROW_SELECTOR).count()
        _log(f"rows count={cnt} url={page.url}")
        titles = page.locator("#video-title, a#video-title, yt-formatted-string#video-title")
        _log(f"title elements={titles.count()}")
        for i in range(min(5, titles.count())):
            try:
                t = titles.nth(i).inner_text(timeout=1000)
                _log(f"title[{i}]={t[:80]!r}")
            except Exception:
                pass
        try:
            body = page.inner_text("body", timeout=3000)[:600].replace("\n", " | ")
            _log(f"body: {body}")
        except Exception:
            pass
    except Exception as e:
        _log(f"debug dump error: {e}")


def _open_row_editor(page, row) -> bool:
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
                page.wait_for_timeout(4000)
                return True
        except Exception:
            continue
    try:
        row.click(timeout=5000)
        page.wait_for_timeout(4000)
        return True
    except Exception:
        return False


def _wait_for_checks(page) -> bool:
    deadline = time.time() + CHECKS_DEADLINE
    while time.time() < deadline:
        try:
            body = page.inner_text("body", timeout=5000)
        except Exception:
            body = ""
        if re.search(r"Checks complete|No issues found", body, re.I):
            _log("checks complete")
            return True
        if re.search(r"Copyright issue|Community Guidelines", body, re.I):
            _log("checks flagged an issue")
            return True
        page.wait_for_timeout(5000)
    _log("checks timed out; proceeding")
    return False


def _set_visibility(page, privacy: str) -> None:
    label = {"unlisted": "Unlisted", "public": "Public", "private": "Private"}.get(privacy, "Unlisted")
    try:
        page.get_by_text(re.compile(r"Visibility", re.I)).first.click(timeout=5000)
        page.wait_for_timeout(1500)
        page.get_by_text(label, exact=True).first.click(timeout=5000)
        page.wait_for_timeout(800)
        done = page.get_by_role("button", name=re.compile(r"^(Done|Save)$", re.I)).last
        if done.count():
            done.click(timeout=5000)
        page.wait_for_timeout(1200)
        _log(f"visibility set to {label}")
    except Exception as e:
        _log(f"visibility step skipped: {e}")


def _dismiss_still_checking(page) -> bool:
    for name in ("^Got it$", "^OK$", "^Close$"):
        try:
            btn = page.get_by_role("button", name=re.compile(name, re.I)).last
            if btn.count() and btn.is_visible():
                btn.click(timeout=5000)
                _log("dismissed still-checking dialog")
                return True
        except Exception:
            continue
    return False


def _click_publish_until_done(page, max_attempts: int = 15) -> bool:
    for attempt in range(max_attempts):
        btn = page.get_by_role("button", name=re.compile(r"^(Publish|Save)$", re.I)).last
        if btn.count() == 0:
            _log("no Publish/Save button found")
            return False
        try:
            btn.wait_for(state="visible", timeout=10000)
            btn.click(timeout=10000)
            _log(f"clicked Publish (attempt {attempt + 1})")
        except Exception as e:
            _log(f"click failed: {e}")

        page.wait_for_timeout(3000)

        if _dismiss_still_checking(page):
            page.wait_for_timeout(RETRY_INTERVAL * 1000)
            continue

        try:
            confirm = page.get_by_role("button", name=re.compile(r"^Publish$", re.I)).last
            if confirm.count() and confirm.is_visible():
                confirm.click(timeout=5000)
                _log("clicked confirmation Publish")
                page.wait_for_timeout(2000)
        except Exception:
            pass

        page.wait_for_timeout(3000)
        return True
    return False


def _verify_published(page, title_substring: str) -> bool:
    """True if the video no longer appears as a draft in Shorts or Videos."""
    _open_content(page)
    for tab in ("Shorts", "Videos"):
        _click_tab(page, tab)
        filter_clicked = _click_drafts_filter(page)
        _wait_rows(page, timeout_ms=8000)
        row = _find_row(page, title_substring)
        if row is not None:
            if filter_clicked:
                _log(f"still listed in {tab} Drafts filter")
                return False
            try:
                txt = row.inner_text(timeout=2000)
            except Exception:
                txt = ""
            if re.search(r"\bDraft\b", txt, re.I):
                _log(f"still marked Draft in {tab}")
                return False
    _log("not present as a draft anymore ✓")
    return True


def finish_drafts(title_substring: str, privacy: str = "unlisted", max_minutes: int = 45) -> None:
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
                    _log("no matching draft found; dumping diagnostics")
                    _debug_dump(page)
                else:
                    _log("draft no longer present")
                break

            found_any = True
            _log(f"found draft row in {target_tab} tab")
            if not _open_row_editor(page, target_row):
                _log("could not open editor; retrying later")
                page.wait_for_timeout(RETRY_INTERVAL * 1000)
                continue

            _wait_for_checks(page)
            _set_visibility(page, privacy)

            ok = _click_publish_until_done(page)
            if not ok:
                _log("publish attempts did not succeed; retrying later")
                page.wait_for_timeout(RETRY_INTERVAL * 1000)
                continue

            page.wait_for_timeout(6000)

            if _verify_published(page, title_substring):
                _log("video is no longer a draft ✓")
                break

            _log("still showing as draft; will retry")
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
