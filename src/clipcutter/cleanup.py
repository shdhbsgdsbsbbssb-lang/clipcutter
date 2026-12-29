"""Automatic cleanup: delete posted clips and clips untouched for N days."""
from __future__ import annotations

import json
import time
from pathlib import Path

STALE_DAYS_DEFAULT = 14


def _meta_path(out_dir: Path, file: str) -> Path:
    return out_dir / f"{Path(file).stem}.json"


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


def delete_clip_files(out_dir: Path, file: str) -> None:
    mp4 = out_dir / file
    meta = _meta_path(out_dir, file)
    for p in (mp4, meta):
        try:
            if p.exists():
                p.unlink()
        except Exception:
            pass

    idx = out_dir / "index.json"
    if idx.exists():
        try:
            clips = json.loads(idx.read_text(encoding="utf-8"))
            clips = [c for c in clips if c.get("file") != file]
            if clips:
                idx.write_text(json.dumps(clips, indent=2, ensure_ascii=False), encoding="utf-8")
            else:
                idx.unlink()
        except Exception:
            pass

    try:
        if not any(out_dir.iterdir()):
            out_dir.rmdir()
    except Exception:
        pass


def run_cleanup(cfg: dict, delete_posted: bool = True,
                stale_days: int = STALE_DAYS_DEFAULT) -> dict:
    """Delete posted clips (if enabled) and clips untouched for `stale_days`."""
    out_root = Path(cfg["output_dir"]).resolve()
    now = time.time()
    cutoff = now - stale_days * 86400
    stats = {"deleted_posted": 0, "deleted_stale": 0, "deleted_files": 0, "freed_bytes": 0}

    if not out_root.exists():
        return stats

    for idx in out_root.glob("*/index.json"):
        sub = idx.parent
        if sub.name.startswith("trim_work_"):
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

            # First time we see a clip with no timestamp: start the clock now,
            # so an upgrade does not immediately wipe old existing clips.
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
                delete_clip_files(sub, f)
                stats["deleted_files"] += 1
                stats["freed_bytes"] += size
                if reason == "posted":
                    stats["deleted_posted"] += 1
                else:
                    stats["deleted_stale"] += 1

    return stats
