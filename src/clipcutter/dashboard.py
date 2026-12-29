"""A local HTML dashboard: creators, their videos, and every clip ready to post.

Includes built-in manual trim (+/- buttons) and a standalone local web server
that re-renders clips using local ffmpeg (no API keys required).
"""
from __future__ import annotations

import argparse
import html
import json
import mimetypes
import os
import re
import sqlite3
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

CSS = """
:root{--bg:#0b0b10;--card:#15151d;--line:#262633;--txt:#ececf1;--mut:#8b8b9a;--acc:#c8ff2e;--bad:#ff5470;--warn:#ffb020}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
header{padding:28px 24px 8px;max-width:1280px;margin:auto}h1{margin:0;font-size:28px;letter-spacing:-.5px}h1 span{color:var(--acc)}
.sub{color:var(--mut)}main{max-width:1280px;margin:auto;padding:8px 24px 60px}
h2{font-size:16px;margin:28px 0 12px;color:var(--mut);text-transform:uppercase;letter-spacing:1px}
.stats{display:flex;gap:12px;flex-wrap:wrap;margin-top:16px}.stat{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 16px;min-width:120px}
.stat b{display:block;font-size:24px}.stat small{color:var(--mut)}
.creators{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:12px}
.cr{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px}.cr a{color:var(--txt);text-decoration:none;font-weight:600}
.pill{display:inline-block;font-size:11px;padding:2px 8px;border-radius:99px;border:1px solid var(--line);color:var(--mut);margin-right:4px}
.ok{color:var(--acc);border-color:var(--acc)}.no{color:var(--warn);border-color:var(--warn)}.err{color:var(--bad);border-color:var(--bad)}
table{width:100%;border-collapse:collapse;background:var(--card);border-radius:12px;overflow:hidden}td,th{padding:9px 12px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{color:var(--mut);font-weight:500;font-size:12px}td a{color:var(--txt)}
.clips{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:16px}
.clip{background:var(--card);border:1px solid var(--line);border-radius:14px;overflow:hidden;display:flex;flex-direction:column}
.clip video{width:100%;aspect-ratio:9/16;background:#000;display:block}.clip .b{padding:10px 12px;display:flex;flex-direction:column;gap:6px}
.score{font-weight:800;color:var(--acc)}.cap{color:var(--mut);font-size:12px;word-break:break-word}
button{background:var(--acc);color:#000;border:0;border-radius:8px;padding:6px 10px;font-weight:700;cursor:pointer}
button:disabled{opacity:.5;cursor:wait}
.btn-sm{background:#262633;color:var(--txt);padding:4px 7px;font-size:12px;border-radius:6px}
.apply{background:var(--acc);color:#000;padding:6px 10px;font-size:12px;margin-top:2px}
.num{width:70px;background:#0b0b10;color:var(--txt);border:1px solid var(--line);border-radius:6px;padding:4px 6px;font-size:12px}
.trim{border-top:1px solid var(--line);margin-top:6px;padding-top:8px;display:flex;flex-direction:column;gap:6px}
.trim-row{display:flex;align-items:center;gap:4px;flex-wrap:wrap;font-size:12px;color:var(--mut)}
.status{font-size:12px;color:var(--mut)}
.empty{color:var(--mut);padding:20px;border:1px dashed var(--line);border-radius:12px}
@media(max-width:600px){header,main{padding-left:16px;padding-right:16px}td:nth-child(4),th:nth-child(4){display:none}}
"""

JS = """
document.querySelectorAll('[data-copy]').forEach(b=>b.onclick=()=>{
  navigator.clipboard.writeText(b.dataset.copy);
  b.textContent='copied ✓';
  setTimeout(()=>b.textContent='copy caption',1200);
});

function _clipCard(el){ return el.closest('.clip'); }

function adjustTrim(btn, delta, which){
  const card = _clipCard(btn);
  const inputs = card.querySelectorAll('.num');
  const sIn = inputs[0], eIn = inputs[1];
  let s = parseFloat(sIn.value || '0');
  let e = parseFloat(eIn.value || '0');
  if (which === 's') {
    s = Math.max(0, s + delta);
    if (s >= e) s = Math.max(0, e - 1);
    sIn.value = s.toFixed(2);
  } else {
    e = e + delta;
    if (e <= s) e = s + 1;
    eIn.value = e.toFixed(2);
  }
}

async function applyTrim(btn){
  const card = _clipCard(btn);
  const status = card.querySelector('.status');
  const inputs = card.querySelectorAll('.num');
  const start = parseFloat(inputs[0].value);
  const end = parseFloat(inputs[1].value);
  const outDir = card.dataset.outDir;
  const file = card.dataset.file;

  if (!(end > start)) {
    status.textContent = 'end must be > start';
    status.style.color = 'var(--bad)';
    return;
  }
  card.querySelectorAll('button').forEach(b => b.disabled = true);
  status.style.color = 'var(--mut)';
  status.textContent = 'rendering…';

  try {
    const res = await fetch('/api/trim', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({out_dir: outDir, file: file, start: start, end: end})
    });
    const text = await res.text();
    let data = {};
    try { data = JSON.parse(text); } catch (e) {}
    if (!res.ok || !data.ok) {
      throw new Error(data.error || text || ('HTTP ' + res.status));
    }
    status.textContent = 'done ✓';
    status.style.color = 'var(--acc)';
    const vid = card.querySelector('video');
    if (vid) {
      const base = vid.src.split('?')[0];
      vid.src = base + '?t=' + Date.now();
      vid.load();
    }
    setTimeout(() => location.reload(), 1200);
  } catch (err) {
    card.querySelectorAll('button').forEach(b => b.disabled = false);
    status.textContent = 'error: ' + err.message;
    status.style.color = 'var(--bad)';
  }
}
"""

_TRIM_LOCK = threading.Lock()


def _e(x) -> str:
    return html.escape(str(x if x is not None else ""))


def _ago(ts: float | None) -> str:
    if not ts:
        return "never"
    s = int(time.time() - ts)
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= n:
            return f"{s // n}{unit} ago"
    return "just now"


def _safe_float(x, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _norm_slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def _normalize_word(w: dict) -> dict | None:
    if not isinstance(w, dict):
        return None
    s = w.get("s", w.get("start"))
    e = w.get("e", w.get("end"))
    txt = w.get("w", w.get("word", w.get("text", "")))
    if s is None or e is None or not txt:
        return None
    return {"s": float(s), "e": float(e), "w": str(txt)}


def _words_from_obj(obj) -> list[dict]:
    if isinstance(obj, list):
        items = obj
    elif isinstance(obj, dict):
        items = None
        for key in ("words", "transcript", "segments"):
            if isinstance(obj.get(key), list):
                items = obj[key]
                break
        if items is None and isinstance(obj.get("transcript"), dict):
            t = obj["transcript"]
            if isinstance(t.get("words"), list):
                items = t["words"]
            elif isinstance(t.get("segments"), list):
                items = t["segments"]
        if items is None:
            items = []
    else:
        items = []

    out = []
    for item in items:
        if isinstance(item, dict):
            nw = _normalize_word(item)
            if nw:
                out.append(nw)
    out.sort(key=lambda x: x["s"])
    return out


def _load_clip_detail(out_dir: Path, file: str) -> dict:
    """Load clip_XX.json next to clip_XX.mp4 if present."""
    stem = Path(file).stem
    for name in (f"{stem}.json", f"{file}.json"):
        p = out_dir / name
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
    return {}


def _load_meta(out_dir: Path, clip: dict | None = None, file: str = "") -> dict:
    meta: dict = {}
    for name in ("meta.json", "info.json", "source.json"):
        p = out_dir / name
        if not p.exists():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                meta.update(data)
        except Exception:
            pass
    if file:
        detail = _load_clip_detail(out_dir, file)
        if detail:
            # keep existing meta keys, fill missing from clip detail
            for k, v in detail.items():
                meta.setdefault(k, v)
    if clip:
        for k in ("duration", "source", "source_path", "video_path", "width", "height", "video_width", "video_height"):
            if k in clip and k not in meta:
                meta[k] = clip[k]
    return meta


def _load_full_words(out_dir: Path, clip: dict) -> list[dict]:
    """Load the full video transcript words if available; else fall back to clip words."""
    # 1) Check clip_XX.json first
    f = clip.get("file")
    if f:
        detail = _load_clip_detail(out_dir, f)
        words = _words_from_obj(detail)
        if words:
            return words

    # 2) Check common transcript files
    for name in ("transcript.json", "words.json", "asr.json", "meta.json", "info.json"):
        p = out_dir / name
        if not p.exists():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        words = _words_from_obj(data)
        if words:
            return words

    # 3) Fallback: words stored directly on the index.json entry
    return _words_from_obj(clip.get("words") or [])


def _probe_video_info(video: Path) -> tuple[int, int, float]:
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height:format=duration",
                "-of", "json", str(video),
            ],
            text=True,
        )
        data = json.loads(out)
        streams = data.get("streams") or []
        w = int(streams[0].get("width", 1080)) if streams else 1080
        h = int(streams[0].get("height", 1920)) if streams else 1920
        dur = _safe_float((data.get("format") or {}).get("duration"), 0.0)
        return w, h, dur
    except Exception:
        return 1080, 1920, 0.0


def _find_source_video(cfg: dict, out_dir: Path, meta: dict) -> Path:
    """Locate the original source video used to render this clip."""
    # 1) Explicit path in metadata
    for key in ("source_path", "video_path", "local_file", "source", "video", "input"):
        val = meta.get(key)
        if val and Path(val).exists():
            return Path(val).resolve()

    # 2) Common filenames inside out_dir
    for name in ("source.mp4", "video.mp4", "input.mp4", "original.mp4", "src.mp4", "download.mp4"):
        p = out_dir / name
        if p.exists() and p.stat().st_size > 0:
            return p.resolve()

    # 3) Search repo .work/downloads by matching normalized slug
    out_root = Path(cfg.get("output_dir", "output")).resolve()
    repo_root = out_root.parent
    downloads_dirs = [
        repo_root / ".work" / "downloads",
        Path(cfg.get("cache_dir", "")) if cfg.get("cache_dir") else None,
        Path(cfg.get("work_dir", "")) if cfg.get("work_dir") else None,
        out_root / ".work" / "downloads",
    ]
    target_slug = _norm_slug(out_dir.name)
    for base in downloads_dirs:
        if not base or not base.exists():
            continue
        video_files = [
            p for p in base.iterdir()
            if p.is_file() and p.suffix.lower() in (".mp4", ".mkv", ".mov", ".webm", ".m4v")
        ]
        # exact/contains normalized slug match
        matches = [p for p in video_files if target_slug and target_slug in _norm_slug(p.stem)]
        if not matches:
            # fallback: match tail id part after "youtube_"
            tail = target_slug.split("youtube_", 1)[-1] if "youtube_" in target_slug else target_slug
            matches = [p for p in video_files if tail and tail in _norm_slug(p.stem)]
        if matches:
            matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            return matches[0].resolve()

    # 4) Fallback: any mp4 in out_dir that isn't a clip
    for p in out_dir.glob("*.mp4"):
        if "clip_" not in p.name.lower() and p.name.lower() not in ("source.mp4", "video.mp4"):
            return p.resolve()

    raise FileNotFoundError(
        f"Could not locate source video for {out_dir}. "
        f"Place source.mp4 in that folder or add a 'source_path' key in meta.json."
    )


def _update_clip_files(out_dir: Path, file: str, new_start: float, new_end: float, new_words: list[dict]) -> None:
    """Update index.json and clip_XX.json with new timestamps/words."""
    idx_path = out_dir / "index.json"
    if idx_path.exists():
        clips_list = json.loads(idx_path.read_text(encoding="utf-8"))
        for c in clips_list:
            if c.get("file") == file:
                c["start"] = round(new_start, 2)
                c["end"] = round(new_end, 2)
                if new_words:
                    c["words"] = new_words
                break
        tmp = idx_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(clips_list, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(idx_path)

    stem = Path(file).stem
    detail_path = out_dir / f"{stem}.json"
    if detail_path.exists():
        try:
            detail = json.loads(detail_path.read_text(encoding="utf-8"))
            if isinstance(detail, dict):
                detail["start"] = round(new_start, 2)
                detail["end"] = round(new_end, 2)
                if new_words:
                    detail["words"] = new_words
                detail_path.write_text(json.dumps(detail, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass


def trim_clip(
    cfg: dict,
    con: sqlite3.Connection,
    out_dir: str | Path,
    file: str,
    new_start: float,
    new_end: float,
    creators: list[dict] | None = None,
) -> dict:
    """Re-render one clip with manual start/end overrides (local ffmpeg only)."""
    out_dir_p = Path(out_dir).resolve()
    idx_path = out_dir_p / "index.json"
    if not idx_path.exists():
        raise FileNotFoundError(f"index.json not found in {out_dir_p}")

    clips_list = json.loads(idx_path.read_text(encoding="utf-8"))
    clip = next((c for c in clips_list if c.get("file") == file), None)
    if clip is None:
        raise ValueError(f"Clip file '{file}' not found in index.json")

    # Try DB row (optional)
    row = None
    try:
        row = con.execute("SELECT * FROM videos WHERE out_dir = ?", (str(out_dir),)).fetchone()
        if row is None:
            for r in con.execute("SELECT * FROM videos WHERE out_dir IS NOT NULL"):
                try:
                    if Path(r["out_dir"]).resolve() == out_dir_p:
                        row = r
                        break
                except Exception:
                    continue
    except Exception:
        row = None

    meta = _load_meta(out_dir_p, clip=clip, file=file)
    source_video = _find_source_video(cfg, out_dir_p, meta)
    probed_w, probed_h, probed_dur = _probe_video_info(source_video)

    width = int(meta.get("width") or meta.get("video_width") or probed_w)
    height = int(meta.get("height") or meta.get("video_height") or probed_h)

    dur = 0.0
    if row is not None and "duration" in row.keys():
        dur = _safe_float(row["duration"], 0.0)
    if dur <= 0:
        dur = _safe_float(meta.get("duration") or meta.get("video_duration") or meta.get("source_duration"), 0.0)
    if dur <= 0:
        dur = probed_dur

    new_start = max(0.0, _safe_float(new_start, _safe_float(clip.get("start"), 0.0)))
    new_end = _safe_float(new_end, _safe_float(clip.get("end"), new_start + 1.0))
    if dur > 0:
        new_end = min(dur, new_end)
    if new_end - new_start < 0.5:
        raise ValueError("Clip duration must be at least 0.5 seconds")

    all_words = _load_full_words(out_dir_p, clip)
    new_words = [w for w in all_words if new_start <= w["s"] < new_end]

    detail = _load_clip_detail(out_dir_p, file)
    updated_clip = dict(clip)
    for k, v in detail.items():
        if k not in updated_clip or updated_clip[k] in (None, "", [], {}):
            updated_clip[k] = v

    updated_clip["start"] = round(new_start, 2)
    updated_clip["end"] = round(new_end, 2)
    if new_words:
        updated_clip["words"] = new_words

    # Ensure render.py-required fields
    peak_val = _safe_float(updated_clip.get("peak"), 0.0)
    if peak_val <= 0:
        peak_val = (new_start + new_end) / 2.0
        updated_clip["peak"] = peak_val
    hook_start = _safe_float(updated_clip.get("hook_start"), 0.0)
    hook_dur = _safe_float(updated_clip.get("hook_dur"), 0.0)
    if hook_dur > 0 and hook_start <= 0:
        hook_dur = 0.0
    updated_clip["hook_start"] = hook_start
    updated_clip["hook_dur"] = hook_dur
    updated_clip.setdefault("hook", updated_clip.get("hook", "") or "")

    from . import render as render_mod

    work_dir = out_dir_p / f"trim_work_{Path(file).stem}"
    work_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir_p / file

    render_mod.render(
        clip=updated_clip,
        src_info={"width": width, "height": height, "duration": dur},
        video=source_video,
        cfg=cfg,
        out_path=out_path,
        work=work_dir,
        start_override=new_start,
        end_override=new_end,
    )

    _update_clip_files(out_dir_p, file, new_start, new_end, new_words)

    if creators is not None:
        build(cfg, con, creators)

    return {"ok": True, "start": updated_clip["start"], "end": updated_clip["end"], "file": file}


def _scan_output_clips(cfg: dict) -> list[dict]:
    """Scan output/*/index.json so clips created by `clipcutter serve` appear automatically."""
    out_root = Path(cfg.get("output_dir", "output")).resolve()
    clips = []
    seen = set()
    if not out_root.exists():
        return clips

    for idx in sorted(out_root.glob("*/index.json")):
        sub = idx.parent
        if sub.name.startswith("trim_work_"):
            continue
        try:
            items = json.loads(idx.read_text(encoding="utf-8"))
            if not isinstance(items, list):
                continue
        except Exception:
            continue

        for c in items:
            if not isinstance(c, dict) or not c.get("file"):
                continue
            file = c["file"]
            key = (str(sub.resolve()), file)
            if key in seen:
                continue
            seen.add(key)

            rel = os.path.relpath(sub / file, out_root).replace("\\", "/")
            c_copy = dict(c)
            c_copy["_path"] = rel
            c_copy["_out_dir"] = str(sub.resolve())
            c_copy.setdefault("_creator", sub.name)
            c_copy.setdefault("_video", sub.name)
            clips.append(c_copy)

    return clips


def build(cfg: dict, con: sqlite3.Connection, creators: list[dict]) -> Path:
    out_root = Path(cfg["output_dir"]).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    page = out_root / "dashboard.html"

    videos = []
    checks = {}
    try:
        videos = con.execute("SELECT * FROM videos ORDER BY first_seen DESC").fetchall()
        checks = {r["creator"]: r for r in con.execute("SELECT * FROM checks")}
    except Exception:
        videos = []
        checks = {}

    # 1) Clips from tracker DB (if any)
    clips = []
    seen = set()
    for v in videos:
        if v["status"] != "done" or not v["out_dir"]:
            continue
        sub = Path(v["out_dir"])
        idx = sub / "index.json"
        if not idx.exists():
            continue
        try:
            items = json.loads(idx.read_text(encoding="utf-8"))
        except Exception:
            continue
        for c in items:
            if not isinstance(c, dict) or not c.get("file"):
                continue
            key = (str(sub.resolve()), c["file"])
            if key in seen:
                continue
            seen.add(key)
            c["_path"] = os.path.relpath(sub / c["file"], out_root).replace("\\", "/")
            c["_creator"] = v["creator"]
            c["_video"] = v["title"]
            c["_out_dir"] = str(sub.resolve())
            clips.append(c)

    # 2) Auto-discovered clips from output/*/index.json
    for c in _scan_output_clips(cfg):
        key = (str(Path(c["_out_dir"]).resolve()), c["file"])
        if key in seen:
            continue
        seen.add(key)
        clips.append(c)

    clips.sort(key=lambda c: -(c.get("virality") or 0))

    n_clips = len(clips)
    n_done = sum(1 for v in videos if v["status"] == "done")
    n_queue = sum(1 for v in videos if v["status"] in ("new", "processing"))
    n_fail = sum(1 for v in videos if v["status"] == "failed")

    cr_html = []
    for c in creators:
        ck = checks.get(c["name"])
        mine = [v for v in videos if v["creator"] == c["name"]]
        perm = '<span class="pill ok">permission ✓</span>' if c.get("permission") else '<span class="pill no">no permission yet</span>'
        err = f'<span class="pill err">check failed</span>' if ck and ck["error"] else ""
        cr_html.append(
            f'<div class="cr"><a href="{_e(c["url"])}" target="_blank">{_e(c["name"])}</a><br>'
            f'<span class="pill">{_e(c.get("platform", ""))}</span>{perm}{err}'
            f'<div class="sub" style="margin-top:6px">{sum(1 for v in mine if v["status"] == "done")} clipped · '
            f'{sum(v["clips"] or 0 for v in mine)} clips · checked {_ago(ck["at"] if ck else None)}</div></div>'
        )

    rows = []
    for v in videos[:60]:
        if v["status"] == "skipped":
            continue
        cls = {"done": "ok", "failed": "err", "new": "", "processing": "no"}.get(v["status"], "")
        dur = f'{int(v["duration"] or 0) // 3600}h{int(v["duration"] or 0) % 3600 // 60:02d}m' if v["duration"] else ""
        rows.append(
            f'<tr><td><span class="pill {cls}">{_e(v["status"])}</span></td><td>{_e(v["creator"])}</td>'
            f'<td><a href="{_e(v["url"])}" target="_blank">{_e(v["title"])}</a>'
            f'{"<div class=cap>" + _e(v["error"]) + "</div>" if v["error"] else ""}</td>'
            f'<td>{dur}</td><td>{v["clips"] or ""}</td><td class="sub">{_ago(v["updated"])}</td></tr>'
        )

    clip_html = []
    for c in clips:
        cap = c.get("post_caption", "")
        start = _safe_float(c.get("start"), 0.0)
        end = _safe_float(c.get("end"), start + 1.0)
        out_dir = c.get("_out_dir", "")
        file = c.get("file", "")
        clip_html.append(
            f'<div class="clip" data-out-dir="{_e(out_dir)}" data-file="{_e(file)}">'
            f'<video src="{_e(c["_path"])}" controls preload="metadata" playsinline></video>'
            f'<div class="b"><div><span class="score">{c.get("virality", "–")}</span> '
            f'<span class="sub">virality · {_e(c["_creator"])}</span></div>'
            f'<b>{_e(c.get("hook", ""))}</b><div class="cap">{_e(cap)}</div>'
            f'<div><button data-copy="{_e(cap)}">copy caption</button> '
            f'<a class="sub" href="{_e(c["_path"])}" download>download</a></div>'
            f'<div class="trim">'
            f'<div class="trim-row"><span>Start</span>'
            f'<button class="btn-sm" onclick="adjustTrim(this,-5,\'s\')">-5s</button>'
            f'<button class="btn-sm" onclick="adjustTrim(this,-1,\'s\')">-1s</button>'
            f'<input class="num" type="number" step="0.25" value="{start:.2f}">'
            f'<button class="btn-sm" onclick="adjustTrim(this,1,\'s\')">+1s</button>'
            f'<button class="btn-sm" onclick="adjustTrim(this,5,\'s\')">+5s</button></div>'
            f'<div class="trim-row"><span>End</span>'
            f'<button class="btn-sm" onclick="adjustTrim(this,-5,\'e\')">-5s</button>'
            f'<button class="btn-sm" onclick="adjustTrim(this,-1,\'e\')">-1s</button>'
            f'<input class="num" type="number" step="0.25" value="{end:.2f}">'
            f'<button class="btn-sm" onclick="adjustTrim(this,1,\'e\')">+1s</button>'
            f'<button class="btn-sm" onclick="adjustTrim(this,5,\'e\')">+5s</button></div>'
            f'<button class="apply" onclick="applyTrim(this)">Re-render clip</button>'
            f'<span class="status"></span></div></div></div>'
        )

    body = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>ClipCutter Tracker</title>
<style>{CSS}</style></head><body>
<header><h1>clip<span>cutter</span> tracker</h1><div class="sub">updated {time.strftime('%d %b %Y, %H:%M')}</div>
<div class="stats"><div class="stat"><b>{len(creators)}</b><small>creators</small></div>
<div class="stat"><b>{n_done}</b><small>videos clipped</small></div><div class="stat"><b>{n_clips}</b><small>clips ready</small></div>
<div class="stat"><b>{n_queue}</b><small>in queue</small></div><div class="stat"><b>{n_fail}</b><small>failed</small></div></div></header>
<main>
<h2>Best clips (highest virality first)</h2>
{'<div class="clips">' + ''.join(clip_html) + '</div>' if clip_html else '<div class="empty">no clips yet: run <code>clipcutter track</code></div>'}
<h2>Creators</h2><div class="creators">{''.join(cr_html) or '<div class="empty">add one: clipcutter add &lt;channel url&gt;</div>'}</div>
<h2>Videos</h2><table><tr><th>status</th><th>creator</th><th>video</th><th>length</th><th>clips</th><th>updated</th></tr>{''.join(rows)}</table>
</main><script>{JS}</script></body></html>"""
    page.write_text(body, encoding="utf-8")
    return page.resolve()


def _load_creators(cfg: dict) -> list[dict]:
    if isinstance(cfg.get("creators"), list):
        return cfg["creators"]
    out_root = Path(cfg.get("output_dir", "output"))
    for name in ("creators.json", "channels.json"):
        for p in (out_root / name, Path(name)):
            if p.exists():
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(data, list):
                        return data
                except Exception:
                    pass
    return []


def _load_cfg_and_con():
    cfg = None
    try:
        from . import config as cfgmod
        for name in ("load", "load_config", "get_config"):
            if hasattr(cfgmod, name):
                cfg = getattr(cfgmod, name)()
                break
        if cfg is None:
            for attr in ("CONFIG", "DEFAULT_CONFIG", "DEFAULTS"):
                if hasattr(cfgmod, attr):
                    cfg = getattr(cfgmod, attr)
                    break
    except Exception:
        pass

    if cfg is None:
        for p in (Path("config.json"), Path("clipcutter.json")):
            if p.exists():
                try:
                    cfg = json.loads(p.read_text(encoding="utf-8"))
                    break
                except Exception:
                    pass

    if cfg is None:
        cfg = {
            "output_dir": str(Path("output").resolve()),
            "video": {"width": 1080, "height": 1920, "fps": 30, "bitrate": "6M"},
        }

    out_root = Path(cfg.get("output_dir", "output")).resolve()
    cfg["output_dir"] = str(out_root)
    out_root.mkdir(parents=True, exist_ok=True)

    db_candidates = []
    for key in ("db_path", "db", "database"):
        if cfg.get(key):
            db_candidates.append(Path(cfg[key]))
    db_candidates += [
        out_root / "tracker.db",
        out_root / "clipcutter.db",
        out_root / "db.sqlite",
        Path("tracker.db"),
    ]
    con = None
    for dbp in db_candidates:
        if dbp.exists():
            con = sqlite3.connect(dbp)
            break
    if con is None:
        con = sqlite3.connect(out_root / "tracker.db")
    con.row_factory = sqlite3.Row
    con.executescript("""
        CREATE TABLE IF NOT EXISTS videos (
            url TEXT PRIMARY KEY, creator TEXT, title TEXT, status TEXT,
            out_dir TEXT, duration REAL, clips INTEGER, error TEXT,
            first_seen REAL, updated REAL
        );
        CREATE TABLE IF NOT EXISTS checks (
            creator TEXT PRIMARY KEY, at REAL, error TEXT
        );
    """)
    return cfg, con


def serve_dashboard(
    cfg: dict,
    con: sqlite3.Connection,
    creators: list[dict] | None = None,
    host: str = "127.0.0.1",
    port: int = 8788,
) -> None:
    if creators is None:
        creators = _load_creators(cfg)

    out_root = Path(cfg["output_dir"]).resolve()
    build(cfg, con, creators)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send_json(self, code: int, obj: dict):
            data = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            parsed = urlparse(self.path)
            rel = unquote(parsed.path).lstrip("/")
            if rel in ("", "dashboard.html", "dashboard"):
                target = out_root / "dashboard.html"
                if not target.exists():
                    build(cfg, con, creators)
            else:
                target = (out_root / rel).resolve()
                if not target.is_relative_to(out_root):
                    self.send_error(403)
                    return
            if not target.exists() or not target.is_file():
                self.send_error(404)
                return
            ctype, _ = mimetypes.guess_type(str(target))
            if target.suffix.lower() == ".html":
                ctype = "text/html; charset=utf-8"
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            parsed = urlparse(self.path)
            if parsed.path != "/api/trim":
                self.send_error(404)
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length)
            try:
                payload = json.loads(raw.decode("utf-8"))
                out_dir = payload["out_dir"]
                file = payload["file"]
                start = float(payload["start"])
                end = float(payload["end"])
            except Exception as e:
                self._send_json(400, {"ok": False, "error": f"bad request: {e}"})
                return

            try:
                with _TRIM_LOCK:
                    result = trim_clip(
                        cfg=cfg,
                        con=con,
                        out_dir=out_dir,
                        file=file,
                        new_start=start,
                        new_end=end,
                        creators=creators,
                    )
                self._send_json(200, result)
            except Exception as e:
                self._send_json(500, {"ok": False, "error": str(e)})

    server = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{port}/dashboard.html"
    print(f"ClipCutter dashboard running at {url}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Serve ClipCutter interactive dashboard")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8788)
    args = ap.parse_args()
    cfg, con = _load_cfg_and_con()
    serve_dashboard(cfg, con, host=args.host, port=args.port)
