"""Background worker: publish YouTube Studio drafts once checks finish."""
from __future__ import annotations

import argparse
import re
import sys
import time

from playwright.sync_api import sync_playwright

PROFILE_DIR = r"C:\Users\kaisc\yt-auto"


def _log(msg: str) -> None:
    print(f"[draft_finisher] {msg}", flush=True)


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
            # Find a draft row matching title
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
            # Click the title/link to open editor
            try:
                target_row.locator("a#video-title, #video-title").first.click(timeout=5000)
            except Exception:
                target_row.click(timeout=5000)
            page.wait_for_timeout(4000)

            # Wait for Publish/Save button to become enabled
            publish_btn = page.get_by_role("button", name=re.compile(r"^(Publish|Save)$", re.I)).first
            if publish_btn.count() == 0:
                _log("Publish button not found; refreshing")
                page.reload(wait_until="domcontentloaded")
                page.wait_for_timeout(4000)
                continue

            try:
                page.wait_for_function(
                    "el => el && !el.disabled && el.getAttribute('aria-disabled') !== 'true'",
                    arg=publish_btn.element_handle(),
                    timeout=30000,
                )
            except Exception:
                _log("checks still running; waiting 20s then reloading")
                page.wait_for_timeout(20000)
                page.reload(wait_until="domcontentloaded")
                page.wait_for_timeout(4000)
                continue

            # Set visibility if needed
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

            # Click Publish/Save
            try:
                publish_btn.click(timeout=10000)
            except Exception:
                # Sometimes label changes to "Save"
                page.get_by_role("button", name=re.compile("Save", re.I)).first.click(timeout=10000)

            page.wait_for_timeout(3000)

            # Confirmation dialog if present
            try:
                confirm = page.get_by_role("button", name=re.compile("^Publish$", re.I)).last
                if confirm.count() and confirm.is_visible():
                    confirm.click(timeout=5000)
                    page.wait_for_timeout(2000)
            except Exception:
                pass

            _log("draft published (or submitted)")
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
