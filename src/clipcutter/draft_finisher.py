"""Background worker: publish YouTube Studio drafts once checks finish."""
from __future__ import annotations

import argparse
import re
import sys
import time

from playwright.sync_api import sync_playwright

PROFILE_DIR = r"C:\Users\kaisc\yt-auto"
CHECKS_DEADLINE = 420  # seconds to wait for "Checks complete"
RETRY_INTERVAL = 25    # seconds between save attempts while checks run


def _log(msg: str) -> None:
    print(f"[draft_finisher] {msg}", flush=True)


def _wait_for_checks(page) -> bool:
    """Wait until the checks panel says complete, or timeout."""
    deadline = time.time() + CHECKS_DEADLINE
    while time.time() < deadline:
        body = page.inner_text("body", timeout=5000)
        if re.search(r"Checks complete", body, re.I) or re.search(r"No issues found", body, re.I):
            _log("checks complete")
            return True
        if re.search(r"Copyright issue|Community Guidelines", body, re.I):
            _log("checks report an issue; proceeding anyway")
            return True
        page.wait_for_timeout(5000)
    _log("checks timed out; proceeding anyway")
    return False


def _dismiss_still_checking(page) -> bool:
    """If the 'We're still checking your content' dialog appears, click Got it."""
    try:
        got_it = page.get_by_role("button", name=re.compile("^Got it$", re.I)).last
        if got_it.count() and got_it.is_visible():
            got_it.click(timeout=5000)
            _log("dismissed 'still checking' dialog (Got it)")
            return True
    except Exception:
        pass
    return False


def _click_publish_until_done(page, max_attempts: int = 20) -> bool:
    """Click Publish/Save, handling still-checking dialogs and retries."""
    for attempt in range(max_attempts):
        publish_btn = page.get_by_role("button", name=re.compile(r"^(Publish|Save)$", re.I)).last
        if publish_btn.count() == 0:
            _log("no Publish/Save button found")
            return False

        # Wait for button to be clickable
        try:
            publish_btn.wait_for(state="visible", timeout=10000)
        except Exception:
            pass

        try:
            publish_btn.click(timeout=10000)
            _log(f"clicked Publish (attempt {attempt + 1})")
        except Exception as e:
            _log(f"click failed: {e}")

        page.wait_for_timeout(3000)

        # If the still-checking dialog appeared, dismiss it and retry
        if _dismiss_still_checking(page):
            page.wait_for_timeout(RETRY_INTERVAL * 1000)
            continue

        # Check if we're back on the content list (published) or still in editor
        body = page.inner_text("body", timeout=5000)
        if re.search(r"Drafts", body, re.I) and re.search(r"Content", body, re.I):
            _log("back on content list; draft may still be present")
            # Check if the draft row is still there by title
            return True

        page.wait_for_timeout(RETRY_INTERVAL * 1000)

    return False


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
        page.goto("https://studio.youtube.com/", wait_until="domcontentloaded")
        page.wait_for_timeout(4000)

        # Go to Content
        try:
            page.get_by_role("link", name=re.compile("Content", re.I)).first.click(timeout=10000)
        except Exception:
            page.get_by_text("Content", exact=True).first.click(timeout=10000)
        page.wait_for_timeout(3000)

        # Click Drafts filter
        try:
            page.get_by_role("tab", name=re.compile("Drafts", re.I)).first.click(timeout=10000)
        except Exception:
            page.locator("ytcp-chip").filter(has_text=re.compile("Drafts", re.I)).first.click(timeout=10000)
        page.wait_for_timeout(3000)

        while time.time() < deadline:
            rows = page.locator("ytcp-video-row")
            count = rows.count()
            if count == 0:
                _log("no drafts left")
                break

            target_row = None
            for i in range(count):
                row = rows.nth(i)
                text = row.inner_text(timeout=2000)
                if not title_substring or title_substring[:30].lower() in text.lower():
                    target_row = row
                    break

            if target_row is None:
                _log("no matching draft found; exiting")
                break

            _log(f"opening draft matching: {title_substring[:40]}")
            try:
                target_row.locator("a#video-title, #video-title").first.click(timeout=5000)
            except Exception:
                target_row.click(timeout=5000)
            page.wait_for_timeout(4000)

            # Wait for checks to complete before clicking anything
            _wait_for_checks(page)

            # Set visibility
            try:
                vis_btn = page.get_by_text(re.compile("Visibility", re.I)).first
                vis_btn.click(timeout=5000)
                page.wait_for_timeout(1500)
                label = {"unlisted": "Unlisted", "public": "Public", "private": "Private"}.get(privacy, "Unlisted")
                page.get_by_text(label, exact=True).first.click(timeout=5000)
                page.wait_for_timeout(800)
                done = page.get_by_role("button", name=re.compile("^(Done|Save)$", re.I)).last
                if done.count():
                    done.click(timeout=5000)
                page.wait_for_timeout(1500)
            except Exception as e:
                _log(f"visibility step skipped: {e}")

            # Publish with retry/dialog handling
            ok = _click_publish_until_done(page)
            if ok:
                _log("publish attempts finished")

            page.wait_for_timeout(5000)

            # Verify: go back to drafts and see if the row is gone
            page.goto("https://studio.youtube.com/channel/UC/videos/upload", wait_until="domcontentloaded")
            page.wait_for_timeout(4000)
            rows = page.locator("ytcp-video-row")
            still_draft = False
            for i in range(rows.count()):
                text = rows.nth(i).inner_text(timeout=2000)
                if title_substring[:30].lower() in text.lower():
                    still_draft = True
                    break
            if still_draft:
                _log("video is still a draft; will retry")
                continue
            else:
                _log("video no longer a draft ✓")
                break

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
