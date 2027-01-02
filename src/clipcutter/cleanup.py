"""Automatic cleanup: delete posted clips, clips older than N days, and orphaned .work VOD caches."""
from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path

STALE_DAYS_DEFAULT = 2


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


def mark_posted(out_dir: Path, file: str, platforms: list[str], delete_after: bool = False) -> None:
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
                        c["delete_after_post"] = delete_after
                        c["last_touched"] = now
                        break
            elif isinstance(data, dict):
                data["posted_at"] = now
                data["posted_platforms"] = platforms
                data["delete_after_post"] = delete_after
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

    # 3. Remove the downloaded VOD + sidecars (captions, live chat) in .work/downloads/.
    # Exact ID match, so one video's ID can't match another that merely contains it.
    dl_dir = work_root / "downloads"
    if dl_dir.exists() and vod_id:
        for p in list(dl_dir.iterdir()):
            slug = re.sub(r"[^A-Za-z0-9_-]+", "_", p.name.split(".")[0]).strip("_")[:60]
            if p.is_file() and slug.lower() == vod_id.lower():
                try:
                    size = p.stat().st_size
                    p.unlink()
                    freed += size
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

    # If the video can't be removed (e.g. open in another program), raise and keep
    # the metadata, so the clip stays listed and can be retried.
    mp4.unlink(missing_ok=True)
    stem = Path(file).stem
    for p in (meta, out_dir / f".tmp_{stem}.mp4", out_dir / f"{stem}.edit.mp4"):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass
    shutil.rmtree(out_dir / f"trim_work_{stem}", ignore_errors=True)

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
        # another output folder with the same VOD ID may still need the cache
        root = Path(cfg.get("output_dir", "output")).resolve()
        if any(i.parent.name == out_dir.name for i in root.rglob("index.json")):
            return 0
        freed = delete_vod_work(cfg, out_dir.name, known_video=known_video)
    return freed


def sweep_orphan_vods(cfg: dict, min_age_days: float) -> int:
    """Delete downloaded VODs and their work folders when no clip uses them any more
    (left by earlier bugs, failed runs, or runs that made no clips). Returns bytes freed."""
    work_root = Path(cfg.get("work_dir", ".work")).resolve()
    out_root = Path(cfg["output_dir"]).resolve()
    if not work_root.exists():
        return 0
    in_use = {i.parent.name.lower() for i in out_root.rglob("index.json")}

    vods: dict[str, list[Path]] = {}
    dl_dir = work_root / "downloads"
    if dl_dir.is_dir():
        for p in dl_dir.iterdir():
            if p.is_file():
                slug = re.sub(r"[^A-Za-z0-9_-]+", "_", p.name.split(".")[0]).strip("_")[:60]
                vods.setdefault(slug.lower(), []).append(p)
    for d in work_root.iterdir():
        # only folders that are clearly a VOD cache; leave anything else alone
        if d.is_dir() and d != dl_dir and (d.name.lower() in vods or any(d.glob("clip_*"))
                                            or (d / "audio16k.pcm").exists()):
            vods.setdefault(d.name.lower(), []).append(d)

    freed = 0
    cutoff = time.time() - min_age_days * 86400
    for vod_id, paths in vods.items():
        if not vod_id or vod_id in in_use:
            continue
        try:
            files = [f for p in paths for f in ([p] if p.is_file() else p.rglob("*")) if f.is_file()]
            # newest of modified/created: downloads can carry the upload date as "modified"
            if any(max(f.stat().st_mtime, f.stat().st_ctime) > cutoff for f in files):
                continue  # recent, possibly still being processed
        except OSError:
            continue
        for f in files:
            try:
                size = f.stat().st_size
                f.unlink()
                freed += size
            except OSError:
                pass  # in use; picked up next time
        for p in paths:
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
    return freed


def run_cleanup(cfg: dict, delete_posted: bool = True,
                stale_days: int = STALE_DAYS_DEFAULT) -> dict:
    """Delete posted clips (if enabled), clips older than `stale_days`, and orphaned VOD work caches."""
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
                # removed outside the app: drop the entry so the VOD can still be cleaned up
                try:
                    stats["freed_bytes"] += delete_clip_files(sub, f, cfg=cfg)
                except OSError:
                    pass
                continue

            # Age counts from when the clip was made. It is saved once, so a later
            # re-render doesn't restart the clock.
            created = c.get("created")
            if not created:
                created = c["created"] = mp4.stat().st_mtime
                try:
                    current = json.loads(idx.read_text(encoding="utf-8"))
                    for entry in current:
                        if entry.get("file") == f:
                            entry["created"] = created
                    idx.write_text(json.dumps(current, indent=2, ensure_ascii=False), encoding="utf-8")
                except Exception:
                    pass

            posted = bool(c.get("posted_at") and c.get("delete_after_post"))
            reason = None
            if delete_posted and posted:
                reason = "posted"
            elif float(created) < cutoff:
                reason = "stale"

            if reason:
                size = mp4.stat().st_size if mp4.exists() else 0
                try:
                    work_freed = delete_clip_files(sub, f, cfg=cfg)
                except OSError:
                    continue
                stats["deleted_files"] += 1
                stats["freed_bytes"] += size + work_freed
                if reason == "posted":
                    stats["deleted_posted"] += 1
                else:
                    stats["deleted_stale"] += 1

    stats["freed_bytes"] += sweep_orphan_vods(cfg, stale_days)
    return stats
