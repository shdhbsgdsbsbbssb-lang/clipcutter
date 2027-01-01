"""Automatic cleanup: delete posted clips, clips untouched for N days, and orphaned .work VOD caches."""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

STALE_DAYS_DEFAULT = 14


def _meta_path(out_dir: Path, file: str) -> Path:
    return out_dir / f"{Path(file).stem}.json"


def _norm_slug(text: str) -> str:
    return "".join(ch for ch in str(text).lower() if ch.isalnum())


def touch_clip(out_dir: Path, file: str) -> None:
    """Record that the clip was just edited / downloaded / published."""
    now = time.time()
    detail = _meta_path(out_dir, file)
    if detail.exists():
        try:
            data = json.loads(detail.read_text(encoding="utf-8"))
            data["last_touched"] = now
            detail.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
    idx = out_dir / "index.json"
    if idx.exists():
        try:
            clips = json.loads(idx.read_text(encoding="utf-8"))
            for c in clips:
                if c.get("file") == file:
                    c["last_touched"] = now
                    break
            idx.write_text(json.dumps(clips, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass


def mark_posted(out_dir: Path, file: str, platforms: list[str]) -> None:
    now = time.time()
    for p in (_meta_path(out_dir, file), out_dir / "index.json"):
        if not p.exists():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list):
                for c in data:
                    if c.get("file") == file:
                        c["posted_at"] = now
                        c["posted_platforms"] = platforms
                        c["last_touched"] = now
                        break
            elif isinstance(data, dict):
                data["posted_at"] = now
                data["posted_platforms"] = platforms
                data["last_touched"] = now
            p.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass


def delete_vod_work(cfg: dict, vod_id: str, known_video: str | None = None) -> int:
    """Delete cached source video/audio/sections for a VOD in .work once all its clips are gone.
    Returns total bytes freed."""
    work_root = Path(cfg.get("work_dir", ".work")).resolve()
    freed = 0
    if not work_root.exists():
        return 0

    # 1. Remove explicit video path saved in clip metadata (only if inside work_dir)
    if known_video:
        try:
            kv = Path(known_video).resolve()
            if kv.exists() and kv.is_file() and work_root in kv.parents:
                freed += kv.stat().st_size
                kv.unlink()
        except OSError:
            pass

    # 2. Remove .work/<vod_id>/ (cached sections, audio16k.pcm, transcripts, overlay PNGs)
    if vod_id:
        vod_work = work_root / vod_id
        if vod_work.exists() and vod_work.is_dir():
            for f in vod_work.rglob("*"):
                if f.is_file():
                    try:
                        freed += f.stat().st_size
                    except OSError:
                        pass
            shutil.rmtree(vod_work, ignore_errors=True)

    # 3. Remove matching downloaded VOD + sidecar files (.json3, .live_chat.json, etc.) in .work/downloads/
    dl_dir = work_root / "downloads"
    if dl_dir.exists() and vod_id:
        target = _norm_slug(vod_id)
        tail = target.split("youtube", 1)[-1] if "youtube" in target else target
        for p in list(dl_dir.iterdir()):
            if not p.is_file():
                continue
            stem_slug = _norm_slug(p.name.split(".")[0])
            if (target and target in stem_slug) or (len(tail) >= 6 and tail in stem_slug):
                try:
                    freed += p.stat().st_size
                    p.unlink()
                except OSError:
                    pass

    return freed


def delete_clip_files(out_dir: Path, file: str, cfg: dict | None = None) -> int:
    """Delete a clip's mp4, metadata json, and index.json entry.
    If it was the last clip for that VOD and `cfg` is given, also delete the VOD's .work cache.
    Returns bytes freed from .work."""
    mp4 = out_dir / file
    meta = _meta_path(out_dir, file)
    known_video = None
    if meta.exists():
        try:
            known_video = json.loads(meta.read_text(encoding="utf-8")).get("video")
        except Exception:
            pass

    for p in (mp4, meta):
        try:
            if p.exists():
                p.unlink()
        except Exception:
            pass

    vod_finished = False
    idx = out_dir / "index.json"
    if idx.exists():
        try:
            clips = json.loads(idx.read_text(encoding="utf-8"))
            clips = [c for c in clips if c.get("file") != file]
            if clips:
                idx.write_text(json.dumps(clips, indent=2, ensure_ascii=False), encoding="utf-8")
            else:
                idx.unlink()
                vod_finished = True
        except Exception:
            pass

    try:
        if not any(out_dir.iterdir()):
            out_dir.rmdir()
            vod_finished = True
    except Exception:
        pass

    freed = 0
    if vod_finished and cfg is not None:
        freed = delete_vod_work(cfg, out_dir.name, known_video=known_video)
    return freed


def run_cleanup(cfg: dict, delete_posted: bool = True,
                stale_days: int = STALE_DAYS_DEFAULT) -> dict:
    """Delete posted clips (if enabled), clips untouched for `stale_days`, and orphaned VOD work caches."""
    out_root = Path(cfg["output_dir"]).resolve()
    now = time.time()
    cutoff = now - stale_days * 86400
    stats = {"deleted_posted": 0, "deleted_stale": 0, "deleted_files": 0, "freed_bytes": 0}

    if not out_root.exists():
        return stats

    for idx in out_root.rglob("index.json"):
        sub = idx.parent
        if any(p.startswith("trim_work_") for p in sub.parts) or sub == out_root:
            continue
        try:
            clips = json.loads(idx.read_text(encoding="utf-8"))
        except Exception:
            continue

        for c in list(clips):
            f = c.get("file")
            if not f:
                continue
            mp4 = sub / f
            if not mp4.exists():
                continue

            if not c.get("last_touched") and not c.get("posted_at"):
                touch_clip(sub, f)
                continue

            posted = bool(c.get("posted_at"))
            last = float(c.get("last_touched") or c.get("posted_at") or mp4.stat().st_mtime)

            reason = None
            if delete_posted and posted:
                reason = "posted"
            elif last < cutoff:
                reason = "stale"

            if reason:
                size = mp4.stat().st_size if mp4.exists() else 0
                work_freed = delete_clip_files(sub, f, cfg=cfg)
                stats["deleted_files"] += 1
                stats["freed_bytes"] += size + work_freed
                if reason == "posted":
                    stats["deleted_posted"] += 1
                else:
                    stats["deleted_stale"] += 1

    return stats
