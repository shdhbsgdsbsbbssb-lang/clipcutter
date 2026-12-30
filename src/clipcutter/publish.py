"""Publish clips to YouTube and optional other platforms from the dashboard."""
from __future__ import annotations

import os
import platform
import subprocess
import sys
import threading
from pathlib import Path

_YT_LOCK = threading.Lock()

YOUTUBE_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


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

    cmd = [
        "youtube-uploader-extra",
        "upload",
        "--profile", profile,
        "--video", str(video_path),
        "--title", title[:100],
        "--description", description[:5000],
        "--visibility", privacy,
        "--timeout", "90000",
    ]
    if tags:
        cmd.extend(["--tags", ",".join(tags)])

    if platform.system() == "Windows":
        cmd = ["cmd", "/c", *cmd]

    with _YT_LOCK:
        result = subprocess.run(cmd, capture_output=True, text=True)
        combined = (result.stdout or "") + "\n" + (result.stderr or "")

        if result.returncode == 0:
            url = (result.stdout or "").strip().splitlines()[-1] if result.stdout else ""
            if url.startswith("http"):
                video_id = url.rsplit("=", 1)[-1] if "watch?v=" in url else url.rsplit("/", 1)[-1]
                return {"platform": "youtube", "id": video_id, "url": url}

        if "Timed out waiting for the video link" in combined and "uploading: 100%" in combined:
            fin_cmd = [
                sys.executable, "-m", "clipcutter.draft_finisher",
                "--title", title[:80],
                "--privacy", privacy,
            ]
            if wait_finisher:
                print(f"[publish] waiting for draft_finisher: {title[:50]}", flush=True)
                subprocess.run(fin_cmd, check=False)
            else:
                subprocess.Popen(
                    fin_cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            return {"platform": "youtube", "id": "pending", "url": "pending", "status": "queued_draft"}

        err = (result.stderr or result.stdout or "unknown error").strip()
        raise RuntimeError(f"YouTube upload failed: {err}")


def publish_creator_publish(
    platform: str,
    video_path: Path,
    title: str,
    description: str,
    tags: list[str] | None = None,
) -> dict:
    """Use the optional `creator-publish` library for TikTok / Instagram / etc."""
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
    """Dispatch to the right publisher. Raises on failure."""
    platform = platform.lower().strip()
    if platform == "youtube":
        return publish_youtube(
            video_path, title, description, tags, privacy,
            wait_finisher=wait_finisher,
        )
    if platform in ("tiktok", "instagram", "x", "threads", "linkedin", "facebook"):
        return publish_creator_publish(platform, video_path, title, description, tags)
    raise ValueError(f"Unsupported publish platform: {platform}")
