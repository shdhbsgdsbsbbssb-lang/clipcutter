"""Publish clips to YouTube and optional other platforms from the dashboard."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

YOUTUBE_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def _youtube_service(client_secret_file: str, token_file: str):
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    creds = None
    if Path(token_file).exists():
        creds = Credentials.from_authorized_user_file(token_file, YOUTUBE_SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(client_secret_file, YOUTUBE_SCOPES)
            creds = flow.run_local_server(port=0)
        Path(token_file).write_text(creds.to_json(), encoding="utf-8")
    return build("youtube", "v3", credentials=creds)


def publish_youtube(
    video_path: Path,
    title: str,
    description: str = "",
    tags: list[str] | None = None,
    privacy: str = "unlisted",
    category_id: str = "22",
) -> dict:
    """Upload one video to YouTube via youtube-uploader-extra (browser automation)."""
    import platform
    import subprocess

    chrome_user_data = r"C:\Users\kaisc\AppData\Local\Google\Chrome\User Data"

    cmd = [
        "youtube-uploader-extra",
        "upload",
        "--profile", chrome_user_data,
        "--video", str(video_path),
        "--title", title[:100],
        "--description", description[:5000],
        "--visibility", privacy,
    ]
    if tags:
        cmd.extend(["--tags", ",".join(tags)])

    if platform.system() == "Windows":
        cmd = ["cmd", "/c", *cmd]

    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "unknown error").strip()
        raise RuntimeError(f"YouTube upload failed: {err}")

    url = (result.stdout or "").strip().splitlines()[-1] if result.stdout else ""
    if not url.startswith("http"):
        raise RuntimeError(f"Upload succeeded but no URL returned. Output: {result.stdout!r}")

    video_id = url.rsplit("=", 1)[-1] if "watch?v=" in url else url.rsplit("/", 1)[-1]
    return {"platform": "youtube", "id": video_id, "url": url}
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
) -> dict:
    """Dispatch to the right publisher. Raises on failure."""
    platform = platform.lower().strip()
    if platform == "youtube":
        return publish_youtube(video_path, title, description, tags, privacy)
    if platform in ("tiktok", "instagram", "x", "threads", "linkedin", "facebook"):
        return publish_creator_publish(platform, video_path, title, description, tags)
    raise ValueError(f"Unsupported publish platform: {platform}")
