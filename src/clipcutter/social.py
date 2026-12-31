"""TikTok (inbox draft) and Instagram Reels publishing through the official APIs.

Credentials live in ~/.clipcutter/social.json:
  {"tiktok": {"client_key": "", "client_secret": "", "refresh_token": ""},
   "instagram": {"user_id": "", "access_token": ""}}

TikTok login (fills in refresh_token):  python -m clipcutter.social <redirect_uri>
"""
from __future__ import annotations

import json
import math
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

CONFIG = Path.home() / ".clipcutter" / "social.json"
TIKTOK = "https://open.tiktokapis.com/v2"
GRAPH = "https://graph.facebook.com/v27.0"
_TOKEN_LOCK = threading.Lock()


def _load() -> dict:
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _creds(name: str, *keys: str) -> dict:
    c = _load().get(name) or {}
    missing = [k for k in keys if not c.get(k)]
    if missing:
        raise RuntimeError(f"{name} is not set up: add {', '.join(missing)} under \"{name}\" in {CONFIG}")
    return c


def _request(url: str, method: str = "GET", data: bytes | None = None, headers: dict | None = None) -> dict:
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            body = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        path = urllib.parse.urlsplit(url).path
        raise RuntimeError(f"HTTP {e.code} from {path}: {e.read().decode('utf-8', 'replace')[:500]}") from None
    try:
        return json.loads(body) if body.strip() else {}
    except ValueError:
        return {}


def _form(url: str, fields: dict, headers: dict | None = None) -> dict:
    return _request(url, "POST", urllib.parse.urlencode(fields).encode(),
                    {"Content-Type": "application/x-www-form-urlencoded", **(headers or {})})


def _tiktok_token(grant: dict) -> str:
    """Get an access token and save the refresh token (TikTok may rotate it)."""
    c = _creds("tiktok", "client_key", "client_secret")
    res = _form(f"{TIKTOK}/oauth/token/",
                {"client_key": c["client_key"], "client_secret": c["client_secret"], **grant})
    if not res.get("access_token"):
        raise RuntimeError(f"TikTok login failed: {res.get('error_description') or res.get('error') or res}")
    if res.get("refresh_token"):
        cfg = _load()
        cfg.setdefault("tiktok", {})["refresh_token"] = res["refresh_token"]
        _write_json_atomic(CONFIG, cfg)
    return res["access_token"]


def _tiktok_api(path: str, token: str, body: dict) -> dict:
    res = _request(f"{TIKTOK}{path}", "POST", json.dumps(body).encode(),
                   {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"})
    err = res.get("error") or {}
    if err.get("code", "ok") != "ok":
        log_id = f" (log_id={err['log_id']})" if err.get("log_id") else ""
        raise RuntimeError(f"TikTok: {err.get('code')}: {err.get('message')}{log_id}")
    return res.get("data") or {}


def publish_tiktok(video: Path, wait: float = 300, poll: float = 5) -> dict:
    """Send the clip to the account's TikTok inbox. The user adds the caption and posts it in the app."""
    with _TOKEN_LOCK:
        refresh = _creds("tiktok", "client_key", "client_secret", "refresh_token")["refresh_token"]
        token = _tiktok_token({"grant_type": "refresh_token", "refresh_token": refresh})

    size = video.stat().st_size
    if size <= 0:
        raise RuntimeError(f"TikTok upload failed: video file is empty ({video})")

    chunk = size if size <= 64_000_000 else 10_000_000
    count = max(1, math.ceil(size / chunk))
    data = _tiktok_api("/post/publish/inbox/video/init/", token, {"source_info": {
        "source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk, "total_chunk_count": count}})

    upload_url = data.get("upload_url")
    publish_id = data.get("publish_id")
    if not upload_url or not publish_id:
        raise RuntimeError(f"TikTok init missing upload_url or publish_id: {data}")

    with video.open("rb") as f:
        for i in range(count):
            start = i * chunk
            part = f.read(chunk) if i < count - 1 else f.read()
            if not part:
                break
            _request(upload_url, "PUT", part, {
                "Content-Type": "video/mp4",
                "Content-Length": str(len(part)),
                "Content-Range": f"bytes {start}-{start + len(part) - 1}/{size}"})

    deadline = time.time() + wait
    while time.time() < deadline:
        try:
            st = _tiktok_api("/post/publish/status/fetch/", token, {"publish_id": publish_id})
        except urllib.error.URLError:
            time.sleep(poll)
            continue
        if st.get("status") in ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"):
            return {"platform": "tiktok", "id": publish_id, "status": "draft"}
        if st.get("status") == "FAILED":
            raise RuntimeError(f"TikTok rejected the video: {st.get('fail_reason')}")
        time.sleep(poll)
    raise RuntimeError("TikTok is still processing; check your TikTok inbox before retrying.")

def publish_tiktok_direct(
    video: Path,
    title: str,
    privacy_level: str = "SELF_ONLY",
    wait: float = 300,
    poll: float = 5,
) -> dict:
    """Directly publish a video to the TikTok profile (requires video.publish scope)."""
    with _TOKEN_LOCK:
        refresh = _creds("tiktok", "client_key", "client_secret", "refresh_token")["refresh_token"]
        token = _tiktok_token({"grant_type": "refresh_token", "refresh_token": refresh})

    size = video.stat().st_size
    if size <= 0:
        raise RuntimeError(f"TikTok upload failed: video file is empty ({video})")

    chunk = size if size <= 64_000_000 else 10_000_000
    count = max(1, math.ceil(size / chunk))
    data = _tiktok_api(
        "/post/publish/video/init/",
        token,
        {
            "post_info": {
                "title": title[:2200],
                "privacy_level": privacy_level,
                "brand_content_toggle": False,
                "brand_organic_toggle": False,
            },
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": chunk,
                "total_chunk_count": count,
            },
        },
    )
    upload_url = data.get("upload_url")
    publish_id = data.get("publish_id")
    if not upload_url or not publish_id:
        raise RuntimeError(f"TikTok direct init missing upload_url or publish_id: {data}")

    with video.open("rb") as f:
        for i in range(count):
            start = i * chunk
            part = f.read(chunk) if i < count - 1 else f.read()
            if not part:
                break
            _request(
                upload_url,
                "PUT",
                part,
                {
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(part)),
                    "Content-Range": f"bytes {start}-{start + len(part) - 1}/{size}",
                },
            )

    deadline = time.time() + wait
    while time.time() < deadline:
        try:
            st = _tiktok_api("/post/publish/status/fetch/", token, {"publish_id": publish_id})
        except urllib.error.URLError:
            time.sleep(poll)
            continue
        if st.get("status") == "PUBLISH_COMPLETE":
            return {"platform": "tiktok", "id": publish_id, "status": "published"}
        if st.get("status") == "FAILED":
            raise RuntimeError(f"TikTok rejected the video: {st.get('fail_reason')}")
        time.sleep(poll)
    raise RuntimeError("TikTok is still processing; check your profile before retrying.")
  
def publish_instagram(video: Path, caption: str, wait: float = 300, poll: float = 5) -> dict:
    """Publish a Reel (public) to an Instagram professional account."""
    c = _creds("instagram", "user_id", "access_token")
    token = c["access_token"]
    box = _form(f"{GRAPH}/{c['user_id']}/media", {
        "media_type": "REELS", "upload_type": "resumable", "caption": caption[:2200],
        "access_token": token})
    cid, size = box["id"], video.stat().st_size
    _request(box["uri"], "POST", video.read_bytes(), {
        "Authorization": f"OAuth {token}", "offset": "0", "file_size": str(size),
        "Content-Type": "application/octet-stream"})

    query = urllib.parse.urlencode({"fields": "status_code,status", "access_token": token})
    deadline = time.time() + wait
    while time.time() < deadline:
        st = _request(f"{GRAPH}/{cid}?{query}")
        if st.get("status_code") == "FINISHED":
            break
        if st.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram rejected the video: {st.get('status')}")
        time.sleep(poll)
    else:
        raise RuntimeError("Instagram did not finish processing in time; nothing was published.")

    media = _form(f"{GRAPH}/{c['user_id']}/media_publish", {"creation_id": cid, "access_token": token})
    return {"platform": "instagram", "id": media["id"], "status": "published"}


def tiktok_login(redirect_uri: str) -> None:
    c = _creds("tiktok", "client_key", "client_secret")
    state = secrets.token_urlsafe(16)
    print("Open this, approve, then paste the full address you land on:\n")
    print("https://www.tiktok.com/v2/auth/authorize/?" + urllib.parse.urlencode({
        "client_key": c["client_key"], "scope": "user.info.basic,video.upload,video.publish",
        "response_type": "code", "redirect_uri": redirect_uri, "state": state}))
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(input("\n> ").strip()).query)
    if q.get("state") != [state] or not q.get("code"):
        sys.exit("That address has no matching login code. Run the command again.")
    _tiktok_token({"grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": redirect_uri})
    print(f"Saved to {CONFIG}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python -m clipcutter.social <redirect_uri registered in your TikTok app>")
    tiktok_login(sys.argv[1])
