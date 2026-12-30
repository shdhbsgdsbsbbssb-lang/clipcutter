"""Background worker: publish YouTube Studio drafts once checks finish.

Handles Shorts + Videos tabs, opens the draft editor, selects and verifies
the requested visibility radio (Private/Unlisted/Public), clicks Done/Publish,
logs success, and closes the browser automatically.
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
CHECKS_WAIT_SECONDS = 180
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

    first_row = None
    for i in range(rows.count()):
        row = rows.nth(i)
        try:
            txt = row.inner_text(timeout=2000)
        except Exception:
            continue
        if first_row is None:
            first_row = row
        if needle:
            if needle in _norm(txt):
                return row
        else:
            if re.search(r"\bDraft\b", txt, re.I):
                return row
    return first_row if not needle else None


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


def _editor_open(page) -> bool:
    try:
        url = page.url
        if "udvid=" in url or ("/video/" in url and "/edit" in url):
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


def _wait_for_checks_if_needed(page, privacy: str) -> None:
    """Public visibility can be blocked while YouTube checks are still running."""
    if privacy != "public":
        return
    deadline = time.time() + CHECKS_WAIT_SECONDS
    while time.time() < deadline:
        try:
            body = page.inner_text("body", timeout=3000)
        except Exception:
            body = ""
        if re.search(r"Checks complete|No issues found", body, re.I):
            _log("checks complete")
            return
        page.wait_for_timeout(4000)
    _log("checks wait timed out; continuing")


def _is_radio_checked(el) -> bool:
    try:
        return bool(el.evaluate(
            "el => !!(el.checked || el.hasAttribute('checked') || "
            "el.getAttribute('aria-checked') === 'true' || "
            "(el.querySelector && el.querySelector('tp-yt-paper-radio-button') && "
            "el.querySelector('tp-yt-paper-radio-button').hasAttribute('checked')))"
        ))
    except Exception:
        return False


def _select_visibility(page, privacy: str) -> bool:
    label = {"unlisted": "Unlisted", "public": "Public", "private": "Private"}.get(
        privacy.lower(), "Unlisted"
    )
    _advance_to_visibility(page)
    _wait_for_checks_if_needed(page, privacy.lower())

    for attempt in range(1, 4):
        for sel in _radio_selectors(label):
            try:
                loc = page.locator(sel)
                if loc.count() == 0:
                    continue
                el = loc.first
                try:
                    el.scroll_into_view_if_needed(timeout=3000)
                except Exception:
                    pass

                # Try normal click, then force click, then inner radio container
                try:
                    el.click(timeout=5000)
                except Exception:
                    try:
                        el.click(timeout=5000, force=True)
                    except Exception:
                        try:
                            el.locator("#radioContainer").first.click(timeout=4000, force=True)
                        except Exception:
                            page.get_by_text(label, exact=True).first.click(timeout=4000, force=True)

                page.wait_for_timeout(1500)

                if _is_radio_checked(el):
                    _log(f"selected visibility radio: {label} (verified)")
                    return True

                # Also check if page text indicates selection or if Done became enabled
                try:
                    body = page.inner_text("body", timeout=2000)
                    if re.search(rf"{label}.*(Anyone|Everyone|Only you)", body, re.I):
                        # Radio clicked; check if error banner disappeared
                        if "You need to choose a visibility setting" not in body:
                            _log(f"selected visibility radio: {label} (banner cleared)")
                            return True
                except Exception:
                    pass
            except Exception:
                continue

        # Fallback exact text click
        try:
            txt_el = page.get_by_text(label, exact=True).first
            txt_el.click(timeout=5000, force=True)
            page.wait_for_timeout(1500)
            try:
                body = page.inner_text("body", timeout=2000)
                if "You need to choose a visibility setting" not in body:
                    _log(f"selected visibility via text: {label}")
                    return True
            except Exception:
                pass
        except Exception as e:
            _log(f"visibility attempt {attempt} failed for {label}: {e}")

        page.wait_for_timeout(2000)

    _log(f"could not verify visibility selection for {label}")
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


def _click_confirmation_if_present(page) -> None:
    for label in ("Publish", "Publish anyway", "Confirm", "Save", "OK", "Got it"):
        try:
            b = page.get_by_role("button", name=re.compile(rf"^{label}$", re.I)).last
            if b.count() and b.is_visible() and b.get_attribute("aria-disabled") != "true":
                b.click(timeout=4000)
                _log(f"clicked confirmation: {label}")
                page.wait_for_timeout(1500)
                return
        except Exception:
            continue


def _finish_editor(page, privacy: str) -> bool:
    if not _select_visibility(page, privacy):
        return False

    for _ in range(4):
        if _click_final_button(page):
            break
        page.wait_for_timeout(1500)
    else:
        _log("final button never became clickable")
        return False

    page.wait_for_timeout(2500)
    _click_confirmation_if_present(page)
    page.wait_for_timeout(2000)
    return True


def finish_drafts(title_substring: str, privacy: str = "unlisted", max_minutes: int = MAX_TOTAL_MINUTES) -> None:
    privacy = (privacy or "unlisted").strip().lower()
    if privacy not in ("public", "unlisted", "private"):
        privacy = "unlisted"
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

                _log(f"editor opened; setting visibility={privacy} and saving…")
                if not _finish_editor(page, privacy):
                    _log("could not finish editor; retrying later")
                    page.wait_for_timeout(RETRY_INTERVAL * 1000)
                    continue

                _log("video posted ✓")
                page.wait_for_timeout(1000)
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
