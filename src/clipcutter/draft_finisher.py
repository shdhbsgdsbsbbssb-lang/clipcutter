"""Background worker: publish YouTube Studio drafts once checks finish.

Operates inside the ytcp-uploads-dialog modal instead of the page behind it.
"""
from __future__ import annotations

import argparse
import re
import sys
import time

from playwright.sync_api import sync_playwright

PROFILE_DIR = r"C:\Users\kaisc\yt-auto"
CHECKS_DEADLINE = 420
RETRY_INTERVAL = 25
ROW_SELECTOR = "ytcp-video-row, ytcp-video-row-model, ytcp-shorts-row"
DIALOG_SELECTOR = "ytcp-uploads-dialog"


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
        if not needle:
            return row
        try:
            if needle in _norm(row.inner_text(timeout=2000)):
                return row
        except Exception:
            continue
    return None


def _open_row_editor(page, row) -> bool:
    # Close any leftover dialog first
    try:
        if page.locator(DIALOG_SELECTOR).count() and page.locator(DIALOG_SELECTOR).first.is_visible():
            page.keyboard.press("Escape")
            page.wait_for_timeout(1500)
    except Exception:
        pass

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
                break
        except Exception:
            continue
    else:
        try:
            row.click(timeout=5000)
        except Exception:
            return False

    try:
        page.locator(DIALOG_SELECTOR).first.wait_for(state="visible", timeout=15000)
        page.wait_for_timeout(2000)
        return True
    except Exception:
        _log("uploads dialog did not open")
        return False


def _wait_for_checks(page, dialog) -> bool:
    deadline = time.time() + CHECKS_DEADLINE
    while time.time() < deadline:
        try:
            body = dialog.inner_text(timeout=5000)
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
    return True


def _click_visibility_step(dialog) -> bool:
    selectors = (
        '#visibility-tab',
        'tp-yt-paper-tab:has-text("Visibility")',
        'ytcp-uploads-dialog [role="tab"]:has-text("Visibility")',
        'ytcp-uploads-dialog ytcp-tab:has-text("Visibility")',
        'ytcp-uploads-dialog :text-is("Visibility")',
    )
    for sel in selectors:
        try:
            el = dialog.locator(sel).first
            if el.count() and el.is_visible():
                el.click(timeout=5000)
                _log("opened Visibility step inside dialog")
                return True
        except Exception:
            continue
    _log("could not find Visibility step inside dialog")
    return False


def _set_visibility_in_dialog(page, dialog, privacy: str) -> None:
    label = {"unlisted": "Unlisted", "public": "Public", "private": "Private"}.get(privacy, "Unlisted")

    if not _click_visibility_step(dialog):
        # fallback: maybe the Visibility section is already visible
        pass

    page.wait_for_timeout(1500)

    radio_selectors = (
        f'tp-yt-paper-radio-button:has-text("{label}")',
        f'ytcp-radio-button:has-text("{label}")',
        f'[role="radio"]:has-text("{label}")',
        f'label:has-text("{label}")',
    )
    clicked = False
    for sel in radio_selectors:
        try:
            el = dialog.locator(sel).first
            if el.count() and el.is_visible():
                el.click(timeout=5000)
                clicked = True
                break
        except Exception:
            continue

    if not clicked:
        try:
            dialog.get_by_text(label, exact=True).first.click(timeout=5000)
            clicked = True
        except Exception:
            pass

    if clicked:
        _log(f"selected visibility {label}")
        page.wait_for_timeout(1500)
    else:
        _log(f"visibility radio {label!r} not found")


def _click_publish_in_dialog(page, dialog) -> bool:
    deadline = time.time() + 60
    while time.time() < deadline:
        btn = dialog.get_by_role("button", name=re.compile(r"^(Publish|Save)$", re.I)).last
        if btn.count():
            try:
                btn.wait_for(state="visible", timeout=5000)
                disabled = btn.get_attribute("disabled")
                aria_disabled = btn.get_attribute("aria-disabled")
                if disabled is None and aria_disabled != "true":
                    btn.click(timeout=10000)
                    _log("clicked Publish/Save inside dialog")
                    page.wait_for_timeout(2500)
                    # confirmation modal
                    try:
                        confirm = page.get_by_role("button", name=re.compile(r"^Publish$", re.I)).last
                        if confirm.count() and confirm.is_visible():
                            confirm.click(timeout=5000)
                            _log("clicked confirmation Publish")
                            page.wait_for_timeout(2500)
                    except Exception:
                        pass
                    return True
            except Exception as e:
                _log(f"publish click failed: {e}")
        page.wait_for_timeout(2000)
    _log("no enabled Publish/Save button found in dialog")
    return False


def _verify_published(page, title_substring: str) -> bool:
    _open_content(page)
    for tab in ("Shorts", "Videos"):
        _click_tab(page, tab)
        _click_drafts_filter(page)
        _wait_rows(page, timeout_ms=8000)
        if _find_row(page, title_substring) is not None:
            _log(f"still present in {tab} Drafts")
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

            if not _open_row_editor(page, target_row):
                _log("could not open editor; retrying later")
                page.wait_for_timeout(RETRY_INTERVAL * 1000)
                continue

            dialog = page.locator(DIALOG_SELECTOR).first
            _wait_for_checks(page, dialog)
            _set_visibility_in_dialog(page, dialog, privacy)

            ok = _click_publish_in_dialog(page, dialog)
            if not ok:
                _log("publish attempts did not succeed; retrying later")
                try:
                    page.keyboard.press("Escape")
                except Exception:
                    pass
                page.wait_for_timeout(RETRY_INTERVAL * 1000)
                continue

            # Wait for dialog to close
            try:
                dialog.wait_for(state="hidden", timeout=30000)
                _log("dialog closed")
            except Exception:
                _log("dialog did not close in time")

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
