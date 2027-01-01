"""Publish clips to YouTube and optional other platforms from the dashboard."""
from __future__ import annotations

import os
import platform
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import social

_YT_LOCK = threading.Lock()

YOUTUBE_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def _utf8_env() -> dict:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def publish_youtube(
    video_path: Path,
    title: str,
    description: str = "",
    tags: list[str] | None = None,
    privacy: str = "unlisted",
    category_id: str = "22",
    wait_finisher: bool = False,
) -> dict:
    """Upload one video via youtube-uploader-extra, then finish draft in background (or wait)."""
    profile = r"C:\Users\kaisc\yt-auto"

    privacy_lower = (privacy or "unlisted").strip().lower()
    if privacy_lower not in ("public", "unlisted", "private"):
        privacy_lower = "unlisted"
    # youtube-uploader-extra matches Title Case (Public / Unlisted / Private);
    # lowercase falls back to unlisted.
    privacy_cli = privacy_lower.capitalize()

    cmd = [
        "youtube-uploader-extra",
        "upload",
        "--profile", profile,
        "--video", str(video_path),
        "--title", title[:100],
        "--description", description[:5000],
        "--visibility", privacy_cli,
        "--timeout", "90000",
    ]
    # youtube-uploader-extra does not support --tags; merge hashtags into description.
    if tags:
        extra = " ".join(t for t in tags if t and t not in (description or ""))
        if extra:
            cmd[cmd.index("--description") + 1] = (description + " " + extra)[:5000].strip()

    if platform.system() == "Windows":
        cmd = ["cmd", "/c", *cmd]

    env = _utf8_env()
    print(f"[publish] youtube upload {video_path.name} visibility={privacy_cli}", flush=True)

    with _YT_LOCK:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        combined = (result.stdout or "") + "\n" + (result.stderr or "")

        if result.returncode == 0:
            url = (result.stdout or "").strip().splitlines()[-1] if result.stdout else ""
            if url.startswith("http"):
                video_id = url.rsplit("=", 1)[-1] if "watch?v=" in url else url.rsplit("/", 1)[-1]
                return {"platform": "youtube", "id": video_id, "url": url}

        reached_visibility = (
            "Setting visibility" in combined
            or "Advancing to the visibility" in combined
            or "Filling in details" in combined
            or "uploading:" in combined
        )
        if "Timed out waiting for the video link" in combined and reached_visibility:
            time.sleep(2.0)
            fin_cmd = [
                sys.executable, "-m", "clipcutter.draft_finisher",
                "--title", title[:80],
                "--privacy", privacy_lower,
            ]
            if wait_finisher:
                print(f"[publish] waiting for draft_finisher ({privacy_lower}): {title[:50]}", flush=True)
                fin_res = subprocess.run(
                    fin_cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                )
                if fin_res.stdout:
                    print(fin_res.stdout.strip(), flush=True)
                if fin_res.stderr:
                    print(fin_res.stderr.strip(), file=sys.stderr, flush=True)
                if fin_res.returncode != 0:
                    err = (fin_res.stderr or fin_res.stdout or "draft_finisher failed").strip()
                    raise RuntimeError(f"Draft finisher failed: {err[-500:]}")
                time.sleep(2.0)
                return {"platform": "youtube", "id": "draft_done", "url": "draft_done", "status": "published"}
            else:
                subprocess.Popen(
                    fin_cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                )
                return {"platform": "youtube", "id": "pending", "url": "pending", "status": "queued_draft"}

        err = (result.stderr or result.stdout or "unknown error").strip()
        raise RuntimeError(f"YouTube upload failed: {err[-800:]}")


def publish_tiktok_autotok(
    video_path: Path,
    title: str,
    account: str | None = None,
    privacy: str = "public",
    fallback_inbox: bool = False,
) -> dict:
    """Publish directly to TikTok via the autotok CLI using a saved session."""
    acct = (account or os.environ.get("CLIPCUTTER_TIKTOK_ACCOUNT") or "").strip()
    if not acct:
        raise RuntimeError(
            "Set CLIPCUTTER_TIKTOK_ACCOUNT (or pass account=) after running `autotok login -n <name>`."
        )

    visibility = "1" if (privacy or "").strip().lower() == "private" else "0"
    cmd = [
        "autotok",
        "upload",
        "-u", acct,
        "-v", str(Path(video_path)),
        "-t", title[:2200],
        "--visibility", visibility,
    ]

    env = _utf8_env()
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
    except FileNotFoundError as exc:
        if fallback_inbox:
            return social.publish_tiktok(Path(video_path))
        raise RuntimeError(
            "autotok CLI not found. Install it with `uv tool install autotok` (or `uv add autotok`)."
        ) from exc

    combined = (res.stdout or "") + "\n" + (res.stderr or "")
    if res.returncode != 0:
        if fallback_inbox:
            return social.publish_tiktok(Path(video_path))
        raise RuntimeError(f"autotok upload failed: {combined.strip()[-800:]}")

    last_line = (res.stdout or "").strip().splitlines()[-1] if (res.stdout or "").strip() else ""
    return {
        "platform": "tiktok",
        "id": last_line or "autotok",
        "status": "published",
        "via": "autotok",
    }
def publish_instagram_instagrapi(
    video_path: Path,
    caption: str,
    session_file: Path | str | None = None,
) -> dict:
    """Upload a Reel directly to Instagram via instagrapi using a saved session."""
    from instagrapi import Client

    sess = Path(
        session_file
        or os.environ.get("CLIPCUTTER_IG_SESSION")
        or "ig_session.json"
    )
    if not sess.exists():
        raise RuntimeError(
            f"Instagram session file not found at {sess}. "
            "Generate one with cl.login(...) and cl.dump_settings('ig_session.json')."
        )

    cl = Client()
    cl.load_settings(str(sess))
    username = os.environ.get("CLIPCUTTER_IG_USERNAME")
    password = os.environ.get("CLIPCUTTER_IG_PASSWORD")
    if username and password:
        cl.login(username, password)
        cl.dump_settings(str(sess))

    media = cl.clip_upload(str(Path(video_path)), caption=caption[:2200])
    return {
        "platform": "instagram",
        "id": str(media.pk),
        "code": media.code,
        "url": f"https://www.instagram.com/reel/{media.code}/",
        "status": "published",
        "via": "instagrapi",
    }

def publish_creator_publish(
    platform: str,
    video_path: Path,
    title: str,
    description: str,
    tags: list[str] | None = None,
) -> dict:
    from creator_publish.publish import publish

    result = publish(
        platform,
        Path(video_path),
        title=title,
        description=description,
        hashtags=tags or [],
        dry_run=False,
    )
    return {"platform": platform, "result": result}


def publish_clip(
    platform: str,
    video_path: Path,
    title: str,
    description: str = "",
    tags: list[str] | None = None,
    privacy: str = "unlisted",
    wait_finisher: bool = False,
) -> dict:
    platform = platform.lower().strip()
    if platform == "youtube":
        return publish_youtube(
            video_path, title, description, tags, privacy,
            wait_finisher=wait_finisher,
        )
    if platform == "tiktok":
        extra = " ".join(t for t in tags or [] if t and t not in (description or ""))
        caption = f"{description or title} {extra}".strip()
        mode = (os.environ.get("CLIPCUTTER_TIKTOK_MODE") or "autotok").strip().lower()
        if mode == "inbox":
            return social.publish_tiktok(Path(video_path))
        if mode == "api_direct":
            privacy_map = {
                "public": "PUBLIC_TO_EVERYONE",
                "unlisted": "MUTUAL_FOLLOW_FRIENDS",
                "private": "SELF_ONLY",
            }
            tiktok_privacy = privacy_map.get((privacy or "private").strip().lower(), "SELF_ONLY")
            return social.publish_tiktok_direct(
                Path(video_path),
                title=caption,
                privacy_level=tiktok_privacy,
            )
        fallback = (os.environ.get("CLIPCUTTER_TIKTOK_FALLBACK_INBOX") or "").strip().lower() in ("1", "true", "yes")
        return publish_tiktok_autotok(
            Path(video_path),
            title=caption,
            privacy=privacy,
            fallback_inbox=fallback,
        )
    if platform == "instagram":
        if (privacy or "").strip().lower() != "public":
            raise ValueError("Instagram Reels always post publicly. Set Privacy to Public to publish there.")
        extra = " ".join(t for t in tags or [] if t and t not in description)
        caption = f"{description or title} {extra}".strip()
        return social.publish_instagram(Path(video_path), caption)
    if platform in ("x", "threads", "linkedin", "facebook"):
        return publish_creator_publish(platform, video_path, title, description, tags)
    raise ValueError(f"Unsupported publish platform: {platform}")
