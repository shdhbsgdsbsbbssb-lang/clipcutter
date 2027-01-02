"""A local HTML dashboard: creators, their videos, and every clip ready to post.

Includes manual trim (+/- buttons), subtitle language selection, YouTube .json3
caption recovery, single + batch publishing (YouTube + optional creator-publish),
and automatic cleanup (posted clips + clips older than 2 days).
"""
from __future__ import annotations

import argparse
import copy
import html
import json
import mimetypes
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    import numpy as np
except Exception:
    np = None

from . import cleanup as cleanup_mod
from . import publish as publish_mod
from . import writer as writer_mod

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
.clip.selected{border-color:var(--acc);box-shadow:0 0 0 1px var(--acc)}
.clip video{width:100%;aspect-ratio:9/16;background:#000;display:block}.clip .b{padding:10px 12px;display:flex;flex-direction:column;gap:6px}
.clip-head{display:flex;align-items:center;justify-content:space-between;gap:6px}
.sel-clip{width:16px;height:16px;accent-color:var(--acc);cursor:pointer;flex:0 0 auto}
.batch-bar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:12px 0 4px;padding:10px 14px;background:var(--card);border:1px solid var(--line);border-radius:12px}
.batch-bar .info{font-size:13px;color:var(--mut)}
#batchStatus{display:none;margin-top:10px;padding:10px 14px;background:var(--card);border:1px solid var(--acc);border-radius:10px;font-size:13px;color:var(--acc)}
#batchErrors{margin:8px 0 0;padding:8px 10px;background:#1a0b10;border:1px solid var(--bad);border-radius:8px;color:#ff9db0;font-size:12px;white-space:pre-wrap;word-break:break-word;max-height:200px;overflow:auto}
.score{font-weight:800;color:var(--acc)}.cap{color:var(--mut);font-size:12px;word-break:break-word}
button{background:var(--acc);color:#000;border:0;border-radius:8px;padding:6px 10px;font-weight:700;cursor:pointer}
button:disabled{opacity:.5;cursor:wait}
.btn-sm{background:#262633;color:var(--txt);padding:4px 7px;font-size:12px;border-radius:6px}
.apply{background:var(--acc);color:#000;padding:6px 10px;font-size:12px;margin-top:2px}
.num{width:70px;background:#0b0b10;color:var(--txt);border:1px solid var(--line);border-radius:6px;padding:4px 6px;font-size:12px}
.lang{background:#0b0b10;color:var(--txt);border:1px solid var(--line);border-radius:6px;padding:4px 6px;font-size:12px;max-width:100%}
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

function getSelectedCards(){
  return Array.from(document.querySelectorAll('.clip')).filter(c => {
    const cb = c.querySelector('.sel-clip');
    return cb && cb.checked;
  });
}

function updateSelCount(){
  const cards = Array.from(document.querySelectorAll('.clip'));
  let n = 0;
  cards.forEach(c => {
    const cb = c.querySelector('.sel-clip');
    if (cb && cb.checked) { n++; c.classList.add('selected'); }
    else { c.classList.remove('selected'); }
  });
  const countEl = document.getElementById('selCount');
  if (countEl) countEl.textContent = n + ' selected';
  const btn = document.getElementById('btnPublishSel');
  if (btn) btn.disabled = (n === 0);
  const del = document.getElementById('btnDeleteSel');
  if (del) del.disabled = (n === 0);
  const allCb = document.getElementById('selAll');
  if (allCb) allCb.checked = (cards.length > 0 && n === cards.length);
}

function toggleSelectAll(cb){
  document.querySelectorAll('.sel-clip').forEach(x => { x.checked = cb.checked; });
  updateSelCount();
}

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
  const langEl = card.querySelector('.lang');
  const lang = langEl ? langEl.value : 'original';
  const outDir = card.dataset.outDir;
  const file = card.dataset.file;
  const cutSilence = parseFloat(card.querySelector('.silence').value);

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
      body: JSON.stringify({out_dir: outDir, file: file, start: start, end: end, lang: lang, cut_silence: cutSilence})
    });
    const text = await res.text();
    let data = {};
    try { data = JSON.parse(text); } catch (e) {}
    if (!res.ok || !data.ok) {
      throw new Error(data.error || text || ('HTTP ' + res.status));
    }
    status.textContent = 'done ✓ (' + (data.words || '?') + ' words' + (cutSilence ? ', ' + data.removed + 's of silence cut' : '') + ')';
    status.style.color = 'var(--acc)';
    const vid = card.querySelector('video');
    if (vid) {
      const base = vid.src.split('?')[0];
      vid.src = base + '?t=' + Date.now();
      vid.load();
    }
    setTimeout(() => location.reload(), cutSilence ? 3500 : 1500);
  } catch (err) {
    card.querySelectorAll('button').forEach(b => b.disabled = false);
    status.textContent = 'error: ' + err.message;
    status.style.color = 'var(--bad)';
  }
}

let _pubMode = 'single';
let _pubCard = null;

function openPublish(btn){
  _pubMode = 'single';
  _pubCard = _clipCard(btn);
  const capEl = _pubCard.querySelector('.cap');
  document.getElementById('pubTitle').value = _pubCard.dataset.title;
  document.getElementById('pubDesc').value = capEl ? capEl.textContent : '';
  document.getElementById('pubPerClipWrap').style.display = 'none';
  document.getElementById('pubTitleWrap').style.display = 'block';
  document.getElementById('pubDescWrap').style.display = 'block';
  document.getElementById('pubStatus').textContent = '';
  document.getElementById('pubGo').disabled = false;
  document.getElementById('pubModal').style.display = 'flex';
}

function openBatchPublish(){
  const cards = getSelectedCards();
  if (!cards.length) return;
  _pubMode = 'batch';
  _pubCard = null;
  document.getElementById('pubPerClipWrap').style.display = 'block';
  document.getElementById('pubPerClip').checked = true;
  document.getElementById('pubTitle').value = '';
  document.getElementById('pubDesc').value = '';
  document.getElementById('pubStatus').textContent = 'Will publish ' + cards.length + ' clips sequentially.';
  document.getElementById('pubGo').disabled = false;
  document.getElementById('pubModal').style.display = 'flex';
}

function closePublish(){
  document.getElementById('pubModal').style.display = 'none';
}

async function submitPublish(){
  const status = document.getElementById('pubStatus');
  const platforms = Array.from(document.querySelectorAll('#pubModal input[name=platform]:checked')).map(cb => cb.value);
  if (!platforms.length) { status.textContent = 'Pick at least one platform'; return; }
  status.textContent = _pubMode === 'batch' ? 'Queueing batch…' : 'Publishing…';
  document.getElementById('pubGo').disabled = true;

  try {
    if (_pubMode === 'batch') {
      const cards = getSelectedCards();
      const items = cards.map(c => ({out_dir: c.dataset.outDir, file: c.dataset.file, creator: c.dataset.creator}));
      const res = await fetch('/api/publish_batch', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          clips: items,
          platforms: platforms,
          privacy: document.getElementById('pubPrivacy').value,
          delete_after: document.getElementById('pubDelete').checked,
          use_per_clip: document.getElementById('pubPerClip').checked,
          title: document.getElementById('pubTitle').value,
          description: document.getElementById('pubDesc').value
        })
      });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || 'batch start failed');
      closePublish();
      pollBatchStatus();
    } else {
      const res = await fetch('/api/publish', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          out_dir: _pubCard.dataset.outDir,
          file: _pubCard.dataset.file,
          platforms: platforms,
          title: document.getElementById('pubTitle').value,
          description: document.getElementById('pubDesc').value,
          privacy: document.getElementById('pubPrivacy').value,
          delete_after: document.getElementById('pubDelete').checked
        })
      });
      const data = await res.json();
      if (!data.ok) throw new Error(JSON.stringify(data.errors || data.error || 'publish failed'));
      const draft = (data.results || []).some(r => r.status === 'draft');
      status.textContent = 'Done ✓' + (draft ? ' TikTok: finish the post from your TikTok inbox.' : '') +
        (data.deleted ? ' (local file deleted)' : '');
      setTimeout(() => { closePublish(); location.reload(); }, draft ? 5000 : 1200);
    }
  } catch (e) {
    status.textContent = 'Error: ' + e.message;
    document.getElementById('pubGo').disabled = false;
  }
}

function _renderBatchErrors(errors){
  const parent = document.getElementById('batchStatus');
  let errBox = document.getElementById('batchErrors');
  if (!parent) return;
  if (!errBox) {
    errBox = document.createElement('div');
    errBox.id = 'batchErrors';
    parent.appendChild(errBox);
  }
  if (!errors || !errors.length) {
    errBox.style.display = 'none';
    errBox.textContent = '';
    return;
  }
  const lines = errors.map(e => {
    const file = e.file || 'batch';
    const plat = e.platform ? ' [' + e.platform + ']' : '';
    return file + plat + ': ' + (e.error || 'unknown error');
  });
  errBox.style.display = 'block';
  errBox.textContent = lines.join('\\n');
}

async function pollBatchStatus(){
  try {
    const r = await fetch('/api/publish_status');
    const s = await r.json();
    const el = document.getElementById('batchStatus');
    const txtEl = document.getElementById('batchStatusText') || el;
    if (!el) return;
    if (s.busy) {
      el.style.display = 'block';
      el.style.color = 'var(--acc)';
      txtEl.textContent = `Publishing ${s.done}/${s.total} — ${s.current || 'working…'}`;
      _renderBatchErrors(s.errors || []);
      setTimeout(pollBatchStatus, 2500);
    } else if (s.total > 0) {
      el.style.display = 'block';
      const hasErrors = (s.errors && s.errors.length) || (s.failed && s.failed > 0);
      el.style.color = hasErrors ? 'var(--bad)' : 'var(--acc)';
      const ok = s.succeeded != null ? s.succeeded : (s.total - (s.failed || 0));
      const bad = s.failed != null ? s.failed : ((s.errors || []).length ? 1 : 0);
      if (hasErrors) {
        txtEl.textContent = `Batch finished: ${ok} succeeded, ${bad} failed (${(s.errors || []).length} errors)`;
      } else {
        txtEl.textContent = `Batch finished: ${ok}/${s.total} published`;
      }
      _renderBatchErrors(s.errors || []);
      setTimeout(() => location.reload(), 4000);
    }
  } catch(e) {
    setTimeout(pollBatchStatus, 3000);
  }
}

async function cleanNow(){
  if (!confirm('Delete posted clips marked for deletion and clips older than 2 days?')) return;
  const res = await fetch('/api/cleanup', {method: 'POST'});
  const data = await res.json();
  alert('Deleted ' + (data.deleted_files || 0) + ' files, freed ' + Math.round((data.freed_bytes || 0) / 1e6) + ' MB');
  location.reload();
}

function releaseVideo(v){
  if (!v.getAttribute('src')) return;
  v.pause();
  v.removeAttribute('src');
  v.preload = 'none';
  v.load();
}

// Only videos on or near the screen hold any data.
function lazyVideos(){
  const io = new IntersectionObserver(entries => entries.forEach(en => {
    const v = en.target;
    if (en.isIntersecting) {
      if (!v.getAttribute('src')) { v.preload = 'metadata'; v.src = v.dataset.src; }
    } else if (!document.fullscreenElement) {
      releaseVideo(v);
    }
  }), {rootMargin: '200px'});
  document.querySelectorAll('video[data-src]').forEach(v => io.observe(v));
}

async function retitle(btn){
  const card = _clipCard(btn);
  btn.disabled = true;
  btn.textContent = 'writing…';
  try {
    const res = await fetch('/api/retitle', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({out_dir: card.dataset.outDir, file: card.dataset.file, creator: card.dataset.creator})
    });
    const data = await res.json();
    if (!data.ok) throw new Error(data.error);
    location.reload();
  } catch (e) {
    alert('New title failed: ' + e.message);
    btn.disabled = false;
    btn.textContent = 'New title';
  }
}

async function deleteCards(cards){
  if (!cards.length) return;
  if (!confirm('Permanently delete ' + cards.length + ' clip(s)? Deleting the last clip from a VOD also deletes the downloaded VOD.')) return;
  cards.forEach(c => releaseVideo(c.querySelector('video')));
  try {
    const res = await fetch('/api/delete', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({clips: cards.map(c => ({out_dir: c.dataset.outDir, file: c.dataset.file}))})
    });
    const data = await res.json();
    if (!data.ok) alert('Delete failed: ' + (data.error || data.errors.join('\\n')));
  } catch (e) {
    alert('Delete failed: ' + e.message);
  }
  location.reload();
}

document.addEventListener('DOMContentLoaded', () => {
  lazyVideos();
  updateSelCount();
  pollBatchStatus();
});
"""

_TRIM_LOCK = threading.Lock()

_BATCH_LOCK = threading.Lock()
_BATCH_STATE = {
    "busy": False,
    "total": 0,
    "done": 0,
    "succeeded": 0,
    "failed": 0,
    "current": "",
    "errors": [],
    "message": "idle",
    "finished_at": 0,
}

LANG_OPTIONS = [
    ("en", "English (en)"),
    ("original", "Original (as spoken)"),
    ("de", "German (de)"),
    ("es", "Spanish (es)"),
    ("fr", "French (fr)"),
    ("pt", "Portuguese (pt)"),
    ("it", "Italian (it)"),
    ("ja", "Japanese (ja)"),
    ("ko", "Korean (ko)"),
    ("zh", "Chinese (zh)"),
    ("hi", "Hindi (hi)"),
    ("hinglish", "Hinglish"),
    ("ru", "Russian (ru)"),
    ("ar", "Arabic (ar)"),
]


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


def _split_text_into_words(text: str, start: float, end: float) -> list[dict]:
    toks = [t for t in re.split(r"\s+", (text or "").strip()) if t]
    if not toks:
        return []
    span = max(0.5, end - start)
    total_chars = sum(max(1, len(t)) for t in toks)
    out = []
    cur = start
    for i, tok in enumerate(toks):
        frac = max(1, len(tok)) / total_chars
        dt = span * frac
        nxt = end if i == len(toks) - 1 else min(end, cur + max(0.15, dt))
        out.append({"w": tok, "s": round(cur, 3), "e": round(nxt, 3)})
        cur = nxt
    return out


def _parse_json3(path: Path, win_start: float, win_end: float) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    events = data.get("events") if isinstance(data, dict) else None
    if not isinstance(events, list):
        return []

    out: list[dict] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        t0_ms = ev.get("tStartMs")
        if t0_ms is None:
            continue
        t0 = t0_ms / 1000.0
        dur_ms = ev.get("dDurationMs") or 0
        t1 = t0 + max(0.05, dur_ms / 1000.0)
        segs = ev.get("segs")
        if not isinstance(segs, list) or not segs:
            continue

        has_offsets = any(isinstance(sg, dict) and sg.get("tOffsetMs") is not None for sg in segs)
        if has_offsets and len(segs) > 1:
            for i, sg in enumerate(segs):
                if not isinstance(sg, dict):
                    continue
                txt = str(sg.get("utf8", "")).strip()
                if not txt:
                    continue
                off = (sg.get("tOffsetMs") or 0) / 1000.0
                ws = t0 + off
                if i + 1 < len(segs) and isinstance(segs[i + 1], dict):
                    noff = (segs[i + 1].get("tOffsetMs") or dur_ms) / 1000.0
                    we = t0 + max(off + 0.05, noff)
                else:
                    we = max(ws + 0.05, t1)
                if we > win_start and ws < win_end:
                    out.append({"w": txt, "s": round(ws, 3), "e": round(we, 3)})
        else:
            full = " ".join(str(sg.get("utf8", "")) for sg in segs if isinstance(sg, dict)).strip()
            if not full:
                continue
            toks = full.split()
            if not toks:
                continue
            span = max(0.1, t1 - t0)
            tot = sum(max(1, len(tk)) for tk in toks)
            cur = t0
            for j, tk in enumerate(toks):
                dt = span * max(1, len(tk)) / tot
                nxt = t1 if j == len(toks) - 1 else min(t1, cur + max(0.08, dt))
                if nxt > win_start and cur < win_end:
                    out.append({"w": tk, "s": round(cur, 3), "e": round(nxt, 3)})
                cur = nxt

    out.sort(key=lambda x: x["s"])
    return [w for w in out if w["e"] > win_start - 0.3 and w["s"] < win_end + 0.3]


def _find_downloads_dir(cfg: dict, out_dir: Path) -> Path | None:
    out_root = Path(cfg.get("output_dir", "output")).resolve()
    repo_root = out_root.parent
    for base in (
        repo_root / ".work" / "downloads",
        out_root / ".work" / "downloads",
        Path(cfg.get("cache_dir", "")) if cfg.get("cache_dir") else None,
        Path(cfg.get("work_dir", "")) if cfg.get("work_dir") else None,
    ):
        if base and base.exists():
            return base.resolve()
    return None


def _load_json3_words(cfg: dict, out_dir: Path, start: float, end: float,
                      prefer_lang: str | None = None) -> list[dict]:
    dl = _find_downloads_dir(cfg, out_dir)
    if not dl:
        return []
    target_slug = _norm_slug(out_dir.name)
    tail = target_slug.split("youtube_", 1)[-1] if "youtube_" in target_slug else target_slug

    json3_files = sorted(dl.glob("*.json3"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not json3_files:
        return []

    matches = []
    for p in json3_files:
        stem_slug = _norm_slug(p.name.split(".")[0])
        if (tail and tail in stem_slug) or (target_slug and target_slug in stem_slug):
            matches.append(p)
    if not matches:
        return []

    def _rank(p: Path) -> tuple:
        name = p.name.lower()
        score = 0
        if prefer_lang == "en":
            if ".en" in name or "en-orig" in name or name.endswith(".en.json3"):
                score -= 2
            if "-orig" in name and ".en" not in name:
                score += 1
        elif prefer_lang == "de":
            if ".de" in name or "de-orig" in name:
                score -= 2
        else:
            if "-orig" in name or ".en" in name:
                score -= 1
        return (score, p.stat().st_mtime)

    matches.sort(key=_rank)
    for p in matches:
        words = _parse_json3(p, start, end)
        if len(words) >= 3:
            print(f"[dashboard] loaded {len(words)} words from {p.name}", flush=True)
            return words
    return []


def _load_clip_detail(out_dir: Path, file: str) -> dict:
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
            for k, v in detail.items():
                meta.setdefault(k, v)
    if clip:
        for k in ("duration", "source", "source_path", "video_path", "width", "height", "video_width", "video_height", "video"):
            if k in clip and k not in meta:
                meta[k] = clip[k]
    return meta


def _load_full_words(cfg: dict, out_dir: Path, clip: dict, prefer_lang: str | None = None) -> list[dict]:
    start = _safe_float(clip.get("start"), 0.0)
    end = _safe_float(clip.get("end"), 0.0)

    j3 = _load_json3_words(cfg, out_dir, start, end, prefer_lang=prefer_lang)
    if j3:
        return j3

    f = clip.get("file")
    if f:
        detail = _load_clip_detail(out_dir, f)
        words = _words_from_obj(detail)
        if words and not (start > 10 and all(w["e"] < start - 5 or w["s"] > end + 5 for w in words)):
            return words

    for name in ("transcript.json", "words.json", "asr.json", "meta.json", "info.json"):
        p = out_dir / name
        if not p.exists():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        words = _words_from_obj(data)
        if words and not (start > 10 and all(w["e"] < start - 5 or w["s"] > end + 5 for w in words)):
            return words

    words = _words_from_obj(clip.get("words") or [])
    if words and start > 10 and all(w["e"] < start - 5 or w["s"] > end + 5 for w in words):
        return []
    return words


def _probe_streams(video: Path) -> dict:
    """Return {'has_video','has_audio','width','height','duration'} for a media file."""
    result = {
        "has_video": False,
        "has_audio": False,
        "width": 0,
        "height": 0,
        "duration": 0.0,
    }
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error",
                "-show_entries",
                "stream=codec_type,width,height,duration:format=duration",
                "-of", "json", str(video),
            ],
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        data = json.loads(out)
    except Exception:
        return result

    streams = data.get("streams") or []
    for s in streams:
        ctype = s.get("codec_type")
        if ctype == "video" and not result["has_video"]:
            result["has_video"] = True
            result["width"] = int(s.get("width") or 0)
            result["height"] = int(s.get("height") or 0)
            if not result["duration"]:
                result["duration"] = _safe_float(s.get("duration"), 0.0)
        elif ctype == "audio":
            result["has_audio"] = True

    fmt_dur = _safe_float((data.get("format") or {}).get("duration"), 0.0)
    if fmt_dur > 0:
        result["duration"] = fmt_dur
    return result


def _has_audio_stream(video: Path) -> bool:
    return _probe_streams(video)["has_audio"]


def _has_video_stream(video: Path) -> bool:
    return _probe_streams(video)["has_video"]


def _probe_video_info(video: Path) -> tuple[int, int, float]:
    """Return (width, height, duration). Falls back to stream duration if format missing."""
    info = _probe_streams(video)
    w = info["width"] or 1080
    h = info["height"] or 1920
    return w, h, info["duration"]


def _resolve_candidate_path(val: str, out_dir: Path, repo_root: Path) -> Path | None:
    if not val:
        return None
    s = str(val).replace("\\", "/")
    for base in (Path.cwd(), repo_root, out_dir, repo_root.parent):
        p = Path(s)
        if p.is_absolute() and p.exists():
            return p.resolve()
        cand = (base / s).resolve()
        if cand.exists():
            return cand
    return None


def _find_source_video(cfg: dict, out_dir: Path, meta: dict, min_duration: float = 0.0) -> Path:
    """Locate the original full source video.

    Requires a video stream in the chosen file (audio-only files make ffmpeg
    fail with 'Stream specifier :v matches no streams'). If yt-dlp split video
    and audio into separate fragments, they are merged automatically.
    """
    out_root = Path(cfg.get("output_dir", "output")).resolve()
    repo_root = out_root.parent
    candidates: list[Path] = []

    def _add(p: Path | None):
        if not p:
            return
        try:
            rp = p.resolve()
            if rp.exists() and rp.is_file() and rp not in candidates:
                candidates.append(rp)
        except Exception:
            pass

    # 1) Paths referenced in clip/meta JSON
    for key in ("video", "source_path", "video_path", "local_file", "source", "input"):
        val = meta.get(key)
        if val:
            resolved = _resolve_candidate_path(val, out_dir, repo_root)
            _add(resolved)
            if resolved and resolved.name.endswith(".video.mp4"):
                merged = resolved.with_name(resolved.name.replace(".video.mp4", ".mp4"))
                _add(merged)

    # 2) Common filenames inside out_dir
    for name in ("source.mp4", "video.mp4", "input.mp4", "original.mp4", "src.mp4", "download.mp4"):
        _add(out_dir / name)

    # 3) Any mp4 in out_dir that isn't a rendered clip
    for p in out_dir.glob("*.mp4"):
        if "clip_" not in p.name.lower():
            _add(p)

    # 4) Matching files in .work/downloads (merged, .video.mp4, split yt-dlp fragments)
    dl = _find_downloads_dir(cfg, out_dir)
    if dl:
        target_slug = _norm_slug(out_dir.name)
        tail = target_slug.split("youtube_", 1)[-1] if "youtube_" in target_slug else target_slug
        for p in dl.iterdir():
            if not p.is_file():
                continue
            if p.suffix.lower() not in (".mp4", ".mkv", ".mov", ".webm", ".m4v", ".m4a", ".mp3", ".opus"):
                continue
            stem_slug = _norm_slug(p.stem)
            if (tail and tail in stem_slug) or (target_slug and target_slug in stem_slug):
                _add(p)

    if not candidates:
        raise FileNotFoundError(
            f"Could not locate source video for {out_dir}. "
            f"Place source.mp4 in that folder or add a 'source_path'/'video' key in meta.json."
        )

    scored = []
    for c in candidates:
        info = _probe_streams(c)
        scored.append((c, info))
        print(
            f"[dashboard] source candidate: {c.name} "
            f"video={info['has_video']} audio={info['has_audio']} "
            f"dur={info['duration']:.2f}s {info['width']}x{info['height']}",
            flush=True,
        )

    video_pool = [x for x in scored if x[1]["has_video"] and x[1]["duration"] > 0]
    if not video_pool:
        raise FileNotFoundError(
            f"No file with a video stream found for {out_dir}. "
            f"Looked in: " + ", ".join(x[0].name for x in scored) +
            ". Twitch/YouTube downloads sometimes split into video-only + audio-only "
            "fragments or save audio-only; re-run the clipper for this video so yt-dlp "
            "produces a merged video+audio file."
        )

    long_enough = [x for x in video_pool if x[1]["duration"] >= min_duration - 0.5]
    pool = long_enough or video_pool

    pool.sort(key=lambda x: (1 if x[1]["has_audio"] else 0, x[1]["duration"]), reverse=True)
    chosen_path, chosen_info = pool[0]

    if not chosen_info["has_audio"]:
        audio_candidates = [
            x[0] for x in scored
            if x[1]["has_audio"] and not x[1]["has_video"]
            and x[1]["duration"] >= chosen_info["duration"] * 0.9
        ]
        if audio_candidates:
            audio_src = audio_candidates[0]
            print(
                f"[dashboard] merging video-only {chosen_path.name} + audio {audio_src.name}",
                flush=True,
            )
            merged = out_dir / f"_merged_{chosen_path.stem}.mp4"
            try:
                subprocess.run(
                    [
                        "ffmpeg", "-v", "error", "-y",
                        "-i", str(chosen_path),
                        "-i", str(audio_src),
                        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                        "-shortest",
                        str(merged),
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                if merged.exists() and merged.stat().st_size > 1000:
                    print(f"[dashboard] merged source ready: {merged.name}", flush=True)
                    return merged.resolve()
            except Exception as e:
                print(f"[dashboard] merge failed, using video-only: {e}", file=sys.stderr, flush=True)
                try:
                    merged.unlink(missing_ok=True)
                except Exception:
                    pass

    if min_duration > 0 and chosen_info["duration"] < min_duration - 0.5:
        print(
            f"[dashboard] WARNING: longest source {chosen_path.name} is only "
            f"{chosen_info['duration']:.2f}s but clip needs up to {min_duration:.2f}s",
            file=sys.stderr,
            flush=True,
        )
    return chosen_path


def _update_clip_files(out_dir: Path, file: str, new_start: float, new_end: float,
                       new_words: list[dict], lang: str | None = None,
                      extra: dict | None = None) -> None:
    transcript = " ".join(w["w"] for w in new_words).strip() if new_words else None
    valid_words = [w for w in new_words if w["e"] > new_start - 0.5 and w["s"] < new_end + 0.5]

    idx_path = out_dir / "index.json"
    if idx_path.exists():
        clips_list = json.loads(idx_path.read_text(encoding="utf-8"))
        for c in clips_list:
            if c.get("file") == file:
                c["start"] = round(new_start, 2)
                c["end"] = round(new_end, 2)
                if valid_words:
                    c["words"] = valid_words
                    c["transcript"] = transcript
                if lang:
                    c["lang"] = lang
                c.update(extra or {})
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
                if valid_words:
                    detail["words"] = valid_words
                    detail["transcript"] = transcript
                if lang:
                    detail["lang"] = lang
                detail.update(extra or {})
                detail_path.write_text(json.dumps(detail, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass


def _extract_pcm_f32(video: Path, start: float, dur: float) -> "np.ndarray | None":
    if np is None:
        return None
    if not _has_audio_stream(video):
        print(f"[dashboard] skipping whisper: {video.name} has no audio stream", flush=True)
        return None
    try:
        raw = subprocess.check_output(
            [
                "ffmpeg", "-v", "error",
                "-ss", f"{max(0.0, start):.3f}", "-t", f"{max(0.1, dur):.3f}",
                "-i", str(video),
                "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "pipe:1",
            ]
        )
        if not raw:
            print(f"[dashboard] ffmpeg extracted 0 bytes from {video.name}", file=sys.stderr)
            return None
        return np.frombuffer(raw, dtype=np.float32).copy()
    except Exception as e:
        print(f"[dashboard] ffmpeg audio extract failed ({video.name}): {e}", file=sys.stderr)
        return None


def _transcribe_segment(cfg: dict, video: Path, start: float, end: float,
                        whisper_lang: str | None) -> list[dict]:
    from . import analyze

    pad = 0.5
    seg_start = max(0.0, start - pad)
    seg_end = end + pad
    dur = max(0.5, seg_end - seg_start)
    pcm = _extract_pcm_f32(video, seg_start, dur)
    if pcm is None or len(pcm) == 0:
        return []

    model = cfg.get("whisper_model") or "small"
    words = []
    for try_model in (model, "small", "base"):
        try:
            print(f"[dashboard] whisper try model={try_model} lang={whisper_lang} dur={dur:.2f}s", flush=True)
            words = analyze.transcribe_window(
                pcm, 0.0, float(len(pcm)) / 16000.0,
                try_model,
                whisper_lang,
            )
            if words and (len(words) >= 3 or dur < 5.0):
                break
            words = []
        except Exception as e:
            print(f"[dashboard] transcribe failed ({try_model}, lang={whisper_lang}): {e}", file=sys.stderr, flush=True)
            words = []

    out = []
    if not words:
        return out

    first_s = None
    for w in words:
        nw = _normalize_word(w)
        if nw:
            first_s = nw["s"]
            break

    already_abs = False
    if first_s is not None and start > 10:
        if abs(first_s - start) < abs(first_s):
            already_abs = True

    offset = 0.0 if already_abs else seg_start

    for w in words or []:
        nw = _normalize_word(w)
        if nw:
            nw["s"] = round(nw["s"] + offset, 3)
            nw["e"] = round(nw["e"] + offset, 3)
            out.append(nw)
    out.sort(key=lambda x: x["s"])
    filtered = [w for w in out if w["e"] > start - 0.2 and w["s"] < end + 0.2]
    if len(filtered) < 3 and (end - start) > 5.0:
        print(f"[dashboard] rejecting tiny transcription ({len(filtered)} words for {end-start:.1f}s)", flush=True)
        return []
    print(f"[dashboard] transcribed {len(filtered)} words (offset={offset:.2f})", flush=True)
    return filtered


def _google_translate_text(text: str, target_lang: str, source_lang: str = "auto", timeout: float = 8.0) -> str | None:
    if not text.strip():
        return ""
    try:
        qs = urllib.parse.urlencode({
            "client": "gtx",
            "sl": source_lang or "auto",
            "tl": target_lang,
            "dt": "t",
            "q": text,
        })
        url = "https://translate.googleapis.com/translate_a/single?" + qs
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        parts = []
        if isinstance(data, list) and data and isinstance(data[0], list):
            for seg in data[0]:
                if isinstance(seg, list) and seg and isinstance(seg[0], str):
                    parts.append(seg[0])
        out = "".join(parts).strip()
        return out or None
    except Exception as e:
        print(f"[dashboard] translate failed ({source_lang}->{target_lang}): {e}", file=sys.stderr)
        return None


def _chunk_words_for_translation(words: list[dict], max_words: int = 6) -> list[list[dict]]:
    chunks, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        gap = (nxt["s"] - w["e"]) if nxt else 999.0
        punct = bool(re.search(r"[.!?,;:]$", w["w"]))
        if len(cur) >= max_words or gap > 0.45 or punct:
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    return chunks


def _translate_words(words: list[dict], target_lang: str, source_lang: str = "auto") -> list[dict]:
    if not words or not target_lang or target_lang == "original":
        return words

    out = []
    for chunk in _chunk_words_for_translation(words):
        src_text = " ".join(w["w"] for w in chunk).strip()
        tr = _google_translate_text(src_text, target_lang, source_lang=source_lang)
        if not tr:
            out.extend(chunk)
            continue

        toks = [t for t in re.split(r"\s+", tr.strip()) if t]
        if not toks:
            out.extend(chunk)
            continue

        c_start = chunk[0]["s"]
        c_end = max(chunk[-1]["e"], c_start + 0.25)
        total_len = sum(max(1, len(t)) for t in toks)
        span = max(0.25, c_end - c_start)
        t_cur = c_start
        for j, tok in enumerate(toks):
            frac = max(1, len(tok)) / total_len
            dt = span * frac
            t_next = c_end if j == len(toks) - 1 else min(c_end, t_cur + max(0.12, dt))
            out.append({"w": tok, "s": round(t_cur, 3), "e": round(t_next, 3)})
            t_cur = t_next
    out.sort(key=lambda x: x["s"])
    return out


_DE_WORDS = {
    "der", "die", "das", "und", "ich", "nicht", "ist", "ein", "eine", "mit", "zu",
    "vielleicht", "täusche", "mich", "konzentrier", "dich", "folge", "weihnachtsnacht",
    "bruder", "darfst", "diesen", "spielen", "keine", "öffnen", "hör", "auf", "mann",
    "ach", "mein", "meine", "dein", "was", "wir", "ihr", "sie", "es", "bin", "bist",
    "haben", "hat", "wird", "werden", "kann", "können", "muss", "müssen", "warum",
    "wie", "wo", "wer", "jetzt", "noch", "schon", "sehr", "aber", "oder", "wenn",
}
_ES_WORDS = {"que", "los", "las", "una", "por", "para", "con", "como", "pero", "más", "esto", "eso", "muy"}
_FR_WORDS = {"les", "des", "une", "pour", "avec", "dans", "pas", "sur", "mais", "est", "que", "qui"}


def _detect_words_language(words: list[dict]) -> str:
    if not words:
        return "unknown"
    text = " ".join(str(w.get("w", "")) for w in words[:80])

    if re.search(r"[\u0900-\u097F]", text):
        return "hi"
    if re.search(r"[\u3040-\u30ff]", text):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", text):
        return "ko"
    if re.search(r"[\u4e00-\u9fff]", text):
        return "zh"
    if re.search(r"[\u0400-\u04FF]", text):
        return "ru"
    if re.search(r"[\u0600-\u06FF]", text):
        return "ar"

    toks = [re.sub(r"[^a-zA-Zà-ÿäöüß]", "", t.lower()) for t in text.split()]
    toks = [t for t in toks if t]

    de_hits = sum(1 for t in toks if t in _DE_WORDS)
    es_hits = sum(1 for t in toks if t in _ES_WORDS)
    fr_hits = sum(1 for t in toks if t in _FR_WORDS)

    if de_hits >= 2 and de_hits >= es_hits and de_hits >= fr_hits:
        return "de"
    if es_hits >= 2 and es_hits > de_hits and es_hits >= fr_hits:
        return "es"
    if fr_hits >= 2 and fr_hits > de_hits and fr_hits > es_hits:
        return "fr"

    latin = sum(1 for t in toks if re.fullmatch(r"[a-z]+", t))
    if toks and latin / max(1, len(toks)) >= 0.7:
        return "en"
    return "other"


def _prepare_words_for_language(
    cfg: dict,
    source_video: Path,
    new_start: float,
    new_end: float,
    existing_words: list[dict],
    fallback_text: str,
    lang: str,
) -> tuple[list[dict], str]:
    lang = (lang or "original").strip().lower()

    def _window_words():
        w = [x for x in existing_words if x["e"] > new_start - 0.5 and x["s"] < new_end + 0.5]
        if w:
            return w
        return _split_text_into_words(fallback_text, new_start, new_end)

    base = _window_words()
    detected = _detect_words_language(base)

    if lang == "original":
        if base:
            return base, "original"
        tr = _transcribe_segment(cfg, source_video, new_start, new_end, cfg.get("language") or None)
        return tr, "original"

    if lang == "hinglish":
        from . import translit
        if base:
            return [{**w, "w": translit.hinglish(w["w"])} for w in base], "hinglish"
        tr = _transcribe_segment(cfg, source_video, new_start, new_end, cfg.get("language") or None)
        return [{**w, "w": translit.hinglish(w["w"])} for w in tr], "hinglish"

    if lang == "en":
        if base and detected == "en":
            return base, "en"

        if base and detected not in ("en", "unknown"):
            translated = _translate_words(base, "en", source_lang=detected if detected != "other" else "auto")
            if translated:
                return translated, "en"
            return base, "en"

        tr = _transcribe_segment(cfg, source_video, new_start, new_end, "en")
        if tr:
            return tr, "en"

        if base:
            return base, "en"
        return [], "en"

    if base and detected == lang:
        return base, lang

    if base:
        src_lang = "en" if detected == "en" else ("auto" if detected in ("unknown", "other") else detected)
        translated = _translate_words(base, lang, source_lang=src_lang)
        if translated:
            return translated, lang
        return base, lang

    spoken = _transcribe_segment(cfg, source_video, new_start, new_end, None)
    if spoken:
        src_lang = _detect_words_language(spoken)
        translated = _translate_words(spoken, lang, source_lang="en" if src_lang == "en" else "auto")
        return translated or spoken, lang
    return [], lang


def _shift_words(words: list[dict], by: float) -> list[dict]:
    return [{**w, "s": round(w["s"] + by, 3), "e": round(w["e"] + by, 3)} for w in words]


def _trim_source(cfg: dict, out_dir: Path, clip: dict, file: str, meta: dict,
                 start: float, end: float) -> tuple[Path, float]:
    """Video to trim from, plus where it begins in the full stream.

    Uses the cached video if it covers [start, end]; otherwise downloads a new section."""
    from . import ingest, pipeline

    stem = Path(file).stem
    rec = {**clip, **_load_clip_detail(out_dir, file)}
    video, offset = None, 0.0
    if "start" in rec and "peak" in rec:
        video, offset = pipeline._clip_source(rec, out_dir, stem, cfg)
    if video:
        dur = _probe_video_info(video)[2]
        if start >= offset - 0.5 and end <= offset + dur + 0.5:
            return video, offset

    url = str(rec.get("source") or "")
    if url.startswith("http"):
        a, b = max(0.0, start - 3), end + 3
        dest = Path(cfg["work_dir"]).resolve() / out_dir.name / stem / f"section_{int(a)}_{int(b)}.mp4"
        print(f"[dashboard] downloading {a:.0f}-{b:.0f}s for the new length", flush=True)
        return ingest.download_section(url, a, b, dest), a

    if video:
        return video, offset
    return _find_source_video(cfg, out_dir, meta, min_duration=end), 0.0


def _loudest_second(video: Path, start: float, end: float) -> float:
    """Time (in the file) of the loudest second in [start, end]; the midpoint if audio can't be read."""
    pcm = _extract_pcm_f32(video, start, end - start)
    if pcm is not None and len(pcm):
        rate = max(1, int(len(pcm) / (end - start)))
        levels = [float((pcm[i:i + rate] ** 2).mean()) for i in range(0, len(pcm), rate)]
        return min(end, start + levels.index(max(levels)) + 0.5)
    return (start + end) / 2.0


def _silent_cuts(words: list[dict], start: float, end: float, min_gap: float) -> list[tuple[float, float]]:
    """(from, to) stretches with no talking for at least min_gap seconds."""
    spoken = []
    for w in sorted(words, key=lambda w: w["s"]):
        # captions often stretch a word until the next one starts, so cap its length
        s, e = max(start, w["s"]), min(end, w["e"], w["s"] + 1.2)
        if e > s:
            spoken.append((s, e))
    if not spoken:
        return []
    cuts, last = [], start
    for s, e in spoken + [(end, end)]:
        if s - last >= min_gap:
            a = last if last == start else last + 0.6   # let the line land
            b = s if s == end else s - 0.25             # resume just before talking
            if s == end:
                a = last + 1.5                          # keep a beat for the ending reaction
            if b - a > 0.5:
                cuts.append((a, b))
        last = max(last, e)
    return cuts


def _cut_video(cfg: dict, video: Path, cuts: list[tuple[float, float]], duration: float) -> None:
    """Remove the cuts from a rendered clip, with a quick dip to black at each join."""
    from . import system

    keep, pos = [], 0.0
    for a, b in cuts:
        if a - pos > 0.1:
            keep.append((pos, a))
        pos = b
    if duration - pos > 0.1:
        keep.append((pos, duration))
    parts, labels, d = [], "", 0.15
    for i, (a, b) in enumerate(keep):
        vf, af = f"trim={a:.3f}:{b:.3f},setpts=PTS-STARTPTS", f"atrim={a:.3f}:{b:.3f},asetpts=PTS-STARTPTS"
        if i > 0:
            vf += f",fade=t=in:st=0:d={d}"
            af += f",afade=t=in:st=0:d={d}"
        if i < len(keep) - 1:
            vf += f",fade=t=out:st={max(0, b - a - d):.3f}:d={d}"
            af += f",afade=t=out:st={max(0, b - a - d):.3f}:d={d}"
        parts += [f"[0:v]{vf}[v{i}]", f"[0:a]{af}[a{i}]"]
        labels += f"[v{i}][a{i}]"
    parts.append(f"{labels}concat=n={len(keep)}:v=1:a=1[v][a]")
    out = video.with_name(video.stem + ".cut.mp4")
    res = subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(video), "-filter_complex", ";".join(parts),
         "-map", "[v]", "-map", "[a]", *system.encoder_args(cfg["video"]["bitrate"]),
         "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        out.unlink(missing_ok=True)
        video.unlink(missing_ok=True)
        raise RuntimeError(f"cutting silence failed: {res.stderr[-800:]}")
    out.replace(video)


def trim_clip(
    cfg: dict,
    con: sqlite3.Connection,
    out_dir: str | Path,
    file: str,
    new_start: float,
    new_end: float,
    lang: str = "original",
    creators: list[dict] | None = None,
    cut_silence: float = 0.0,
) -> dict:
    out_dir_p = Path(out_dir).resolve()
    idx_path = out_dir_p / "index.json"
    if not idx_path.exists():
        raise FileNotFoundError(f"index.json not found in {out_dir_p}")

    clips_list = json.loads(idx_path.read_text(encoding="utf-8"))
    clip = next((c for c in clips_list if c.get("file") == file), None)
    if clip is None:
        raise ValueError(f"Clip file '{file}' not found in index.json")

    new_start = max(0.0, _safe_float(new_start, _safe_float(clip.get("start"), 0.0)))
    new_end = _safe_float(new_end, _safe_float(clip.get("end"), new_start + 1.0))
    if new_end - new_start < 0.5:
        raise ValueError(
            f"Clip duration must be at least 0.5 seconds "
            f"(got start={new_start:.2f}, end={new_end:.2f})"
        )

    meta = _load_meta(out_dir_p, clip=clip, file=file)
    # Clip times count from the start of the full stream. A downloaded section.mp4
    # starts at `offset` in that stream, so file time = stream time - offset.
    source_video, offset = _trim_source(cfg, out_dir_p, clip, file, meta, new_start, new_end)
    local_start, local_end = new_start - offset, new_end - offset
    probed_w, probed_h, probed_dur = _probe_video_info(source_video)

    stream_info = _probe_streams(source_video)
    if not stream_info["has_video"]:
        raise RuntimeError(
            f"Source video '{source_video.name}' has no video stream — it's audio-only. "
            f"Check .work/downloads for a merged video+audio file, or re-run the clipper "
            f"so yt-dlp produces one."
        )

    if probed_dur > 0 and probed_dur < local_end - 0.5:
        raise RuntimeError(
            f"Source video '{source_video.name}' is only {probed_dur:.2f}s long, "
            f"which ends at {offset + probed_dur:.2f}s in the stream, so it cannot "
            f"render up to {new_end:.2f}s. Try an earlier end time."
        )

    width = int(meta.get("width") or meta.get("video_width") or probed_w)
    height = int(meta.get("height") or meta.get("video_height") or probed_h)
    dur = probed_dur

    detail = _load_clip_detail(out_dir_p, file)
    fallback_text = str(detail.get("transcript") or clip.get("transcript") or "")

    prefer_lang = "en" if lang == "en" else (lang if lang not in ("original", "hinglish") else None)
    all_words = _load_full_words(cfg, out_dir_p, clip, prefer_lang=prefer_lang)
    print(
        f"[dashboard] trim {file}: start={new_start:.2f} end={new_end:.2f} lang={lang} "
        f"source={source_video.name} source_dur={dur:.2f} existing_words={len(all_words)}",
        flush=True,
    )

    new_words, eff_lang = _prepare_words_for_language(
        cfg=cfg,
        source_video=source_video,
        new_start=local_start,
        new_end=local_end,
        existing_words=_shift_words(all_words, -offset),
        fallback_text=fallback_text,
        lang=lang,
    )

    if not new_words:
        raise RuntimeError(
            "No caption words available for this clip. "
            "Check that .work/downloads has a .json3 caption file for this video, or re-run the main clipper once."
        )

    print(f"[dashboard] using {len(new_words)} words (effective lang={eff_lang})", flush=True)

    updated_clip = dict(clip)
    for k, v in detail.items():
        if k not in updated_clip or updated_clip[k] in (None, "", [], {}):
            updated_clip[k] = v

    updated_clip["start"] = round(new_start, 2)
    updated_clip["end"] = round(new_end, 2)
    updated_clip["words"] = new_words  # file time, for this render
    updated_clip["transcript"] = " ".join(w["w"] for w in new_words).strip()

    # Remember the original highlight, so trimming past it and back again restores it.
    orig_peak = _safe_float(detail.get("orig_peak", detail.get("peak", clip.get("peak"))), -1.0)
    peak_val = orig_peak
    if not new_start <= peak_val <= new_end:
        peak_val = _loudest_second(source_video, local_start, local_end) + offset
    updated_clip.setdefault("hook", updated_clip.get("hook", "") or "")

    from . import render as render_mod

    work_dir = out_dir_p / f"trim_work_{Path(file).stem}"
    work_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir_p / file

    render_cfg = copy.deepcopy(cfg)
    cap = dict(render_cfg.get("captions") or {})
    cap["enabled"] = True
    cap["words_per_chunk"] = int(cap.get("words_per_chunk") or 5)
    cap["size"] = int(cap.get("size") or 88)
    cap["y"] = int(cap.get("y") or 1480)
    cap["color"] = cap.get("color") or (255, 255, 255, 255)
    cap["highlight"] = cap.get("highlight") or (200, 255, 46, 255)
    cap["lang"] = "original"
    render_cfg["captions"] = cap
    render_cfg["style"] = render_cfg.get("style") or "genz"
    render_cfg["header"] = bool(render_cfg.get("header", True))
    if updated_clip.get("layout"):
        render_cfg["layout"] = updated_clip["layout"]
    else:
        render_cfg.setdefault("layout", "blur")
    if updated_clip.get("facecam"):
        render_cfg["facecam"] = updated_clip["facecam"]

    hook_cfg = {"zoom": 1.15, "boom": True, "text": True}
    hook_cfg.update(cfg.get("hook") or {})
    render_cfg["hook"] = hook_cfg
    # Same hook replay as the first render, unless it was switched off for this clip.
    opts = detail.get("edit") or {}
    hook_cfg["text"] = opts.get("hook_text", hook_cfg.get("text", True))
    hook_start = max(new_start, peak_val - 1.0)
    hook_dur = 0.0
    if opts.get("hook_replay", hook_cfg.get("enabled", True)):
        hook_dur = min(float(hook_cfg.get("seconds", 2.5)), new_end - hook_start)
    updated_clip.update(start=local_start, end=local_end, peak=peak_val - offset,
                        hook_start=hook_start - offset, hook_dur=hook_dur)
    render_cfg["video"] = {
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "bitrate": "6M",
        **(cfg.get("video") or {}),
    }

    tmp_out = out_dir_p / f".tmp_{Path(file).stem}.mp4"
    try:
        render_mod.render(
            clip=updated_clip,
            src_info={"width": width, "height": height, "duration": dur},
            video=source_video,
            cfg=render_cfg,
            out_path=tmp_out,
            work=work_dir,
        )
    except Exception:
        try:
            tmp_out.unlink(missing_ok=True)
        except Exception:
            pass
        raise

    removed = 0.0
    if cut_silence > 0:
        # original timings are more exact than translated ones
        speech = _shift_words(all_words, -offset) or new_words
        cuts = _silent_cuts(speech, local_start, local_end, cut_silence)
        if cuts:
            # clip time -> rendered time (the hook replay plays first)
            shift = hook_dur - local_start
            _cut_video(render_cfg, tmp_out, [(a + shift, b + shift) for a, b in cuts],
                       _probe_video_info(tmp_out)[2])
            removed = round(sum(b - a for a, b in cuts), 1)

    _, _, tmp_dur = _probe_video_info(tmp_out)
    if tmp_out.stat().st_size < 1000 or tmp_dur < 0.5:
        try:
            tmp_out.unlink(missing_ok=True)
        except Exception:
            pass
        raise RuntimeError(
            f"Render produced an empty clip (duration={tmp_dur:.2f}s). "
            f"Source: {source_video.name} ({dur:.2f}s), start={new_start:.2f}, end={new_end:.2f}"
        )

    tmp_out.replace(out_path)
    new_words = _shift_words(new_words, offset)  # back to stream time before saving

    _update_clip_files(out_dir_p, file, new_start, new_end, new_words, lang=eff_lang,
                       extra={"video": str(source_video), "offset": offset, "peak": peak_val,
                              "orig_peak": orig_peak if orig_peak >= 0 else peak_val})
    try:
        cleanup_mod.touch_clip(out_dir_p, file)
    except Exception:
        pass
    print(f"[dashboard] rendered {out_path.name} with {len(new_words)} caption words ({tmp_dur:.2f}s)", flush=True)

    if creators is not None:
        build(cfg, con, creators)

    return {
        "ok": True,
        "start": updated_clip["start"],
        "end": updated_clip["end"],
        "file": file,
        "lang": eff_lang,
        "words": len(new_words),
        "removed": removed,
    }


def _scan_output_clips(cfg: dict) -> tuple[list[dict], list[dict]]:
    """Scan output/**/index.json at any depth. Returns (clips, synthesized_videos)."""
    out_root = Path(cfg.get("output_dir", "output")).resolve()
    clips: list[dict] = []
    videos: list[dict] = []
    seen_clip_keys = set()
    seen_dirs = set()

    if not out_root.exists():
        return clips, videos

    for idx in sorted(out_root.rglob("index.json")):
        sub = idx.parent
        if any(part.startswith("trim_work_") for part in sub.parts):
            continue
        if sub == out_root:
            continue

        try:
            items = json.loads(idx.read_text(encoding="utf-8"))
            if not isinstance(items, list) or not items:
                continue
        except Exception:
            continue

        sub_res = sub.resolve()
        try:
            rel_parts = sub_res.relative_to(out_root).parts
        except Exception:
            rel_parts = (sub_res.name,)

        creator_from_path = rel_parts[0] if len(rel_parts) > 1 else sub_res.name
        video_name = rel_parts[-1]

        first_file = next((c.get("file") for c in items if isinstance(c, dict) and c.get("file")), "")
        detail = _load_clip_detail(sub_res, first_file) if first_file else {}

        creator = detail.get("creator") or creator_from_path
        title = detail.get("source_title") or detail.get("title") or detail.get("source") or video_name
        url = detail.get("source") or ""
        dur = _safe_float(detail.get("duration") or detail.get("video_duration"), 0.0)
        max_end = 0.0
        clip_count = 0

        for c in items:
            if not isinstance(c, dict) or not c.get("file"):
                continue
            clip_count += 1
            file = c["file"]
            max_end = max(max_end, _safe_float(c.get("end"), 0.0))
            key = (str(sub_res), file)
            if key in seen_clip_keys:
                continue
            seen_clip_keys.add(key)

            rel = os.path.relpath(sub_res / file, out_root).replace("\\", "/")
            c_copy = dict(c)
            c_copy["_path"] = rel
            c_copy["_out_dir"] = str(sub_res)
            c_copy.setdefault("_creator", creator)
            c_copy.setdefault("_video", title)
            clips.append(c_copy)

        if dur <= 0:
            dur = max_end

        try:
            latest_mtime = max(
                [idx.stat().st_mtime] + [p.stat().st_mtime for p in sub_res.glob("*") if p.is_file()]
            )
        except Exception:
            latest_mtime = time.time()

        if str(sub_res) not in seen_dirs:
            seen_dirs.add(str(sub_res))
            videos.append({
                "url": url,
                "creator": creator,
                "title": title,
                "status": "done",
                "out_dir": str(sub_res),
                "duration": dur,
                "clips": clip_count,
                "error": "",
                "first_seen": latest_mtime,
                "updated": latest_mtime,
                "_synthesized": True,
            })

    return clips, videos


def build(cfg: dict, con: sqlite3.Connection, creators: list[dict]) -> Path:
    out_root = Path(cfg["output_dir"]).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    page = out_root / "dashboard.html"

    db_videos: list[dict] = []
    checks: dict = {}
    try:
        for r in con.execute("SELECT * FROM videos ORDER BY first_seen DESC"):
            db_videos.append(dict(r))
        checks = {r["creator"]: dict(r) for r in con.execute("SELECT * FROM checks")}
    except Exception:
        db_videos = []
        checks = {}

    scan_clips, discovered_videos = _scan_output_clips(cfg)

    videos = list(db_videos)
    seen_out_dirs = set()
    for v in videos:
        od = v.get("out_dir")
        if od:
            try:
                seen_out_dirs.add(str(Path(od).resolve()))
            except Exception:
                pass
    for dv in discovered_videos:
        if dv["out_dir"] not in seen_out_dirs:
            videos.append(dv)
            seen_out_dirs.add(dv["out_dir"])

    clips = []
    seen_clip_keys = set()

    for v in videos:
        if v.get("status") != "done" or not v.get("out_dir"):
            continue
        sub = Path(v["out_dir"]).resolve()
        idx = sub / "index.json"
        if not idx.exists():
            continue
        try:
            items = json.loads(idx.read_text(encoding="utf-8"))
            if not isinstance(items, list):
                continue
        except Exception:
            continue

        try:
            rel_parts = sub.relative_to(out_root).parts
        except Exception:
            rel_parts = (sub.name,)
        creator_name = v.get("creator") or (rel_parts[0] if len(rel_parts) > 1 else sub.name)
        video_title = v.get("title") or rel_parts[-1]

        for c in items:
            if not isinstance(c, dict) or not c.get("file"):
                continue
            key = (str(sub), c["file"])
            if key in seen_clip_keys:
                continue
            seen_clip_keys.add(key)
            c["_path"] = os.path.relpath(sub / c["file"], out_root).replace("\\", "/")
            c["_creator"] = creator_name
            c["_video"] = video_title
            c["_out_dir"] = str(sub)
            clips.append(c)

    for c in scan_clips:
        key = (str(Path(c["_out_dir"]).resolve()), c["file"])
        if key in seen_clip_keys:
            continue
        seen_clip_keys.add(key)
        clips.append(c)

    clips.sort(key=lambda c: -(c.get("virality") or 0))

    creators_list = [dict(c) for c in (creators or []) if isinstance(c, dict) and c.get("name")]
    existing_creator_names = {c["name"] for c in creators_list}

    for v in videos:
        cname = v.get("creator")
        if cname and cname not in existing_creator_names:
            existing_creator_names.add(cname)
            url = v.get("url") or ""
            creators_list.append({
                "name": cname,
                "url": url,
                "platform": "youtube" if "youtube" in url.lower() else "",
                "permission": False,
            })

    for c in clips:
        cname = c.get("_creator")
        if cname and cname not in existing_creator_names:
            existing_creator_names.add(cname)
            creators_list.append({
                "name": cname,
                "url": "",
                "platform": "",
                "permission": False,
            })

    n_clips = len(clips)
    n_done = sum(1 for v in videos if v.get("status") == "done")
    n_queue = sum(1 for v in videos if v.get("status") in ("new", "processing"))
    n_fail = sum(1 for v in videos if v.get("status") == "failed")

    cr_html = []
    for c in creators_list:
        ck = checks.get(c["name"])
        mine = [v for v in videos if v.get("creator") == c["name"]]
        perm = '<span class="pill ok">permission ✓</span>' if c.get("permission") else '<span class="pill no">no permission yet</span>'
        err = f'<span class="pill err">check failed</span>' if ck and ck.get("error") else ""
        cr_url = c.get("url") or ""
        name_html = (
            f'<a href="{_e(cr_url)}" target="_blank">{_e(c["name"])}</a>'
            if cr_url else f'<b>{_e(c["name"])}</b>'
        )
        cr_html.append(
            f'<div class="cr">{name_html}<br>'
            f'<span class="pill">{_e(c.get("platform", ""))}</span>{perm}{err}'
            f'<div class="sub" style="margin-top:6px">{sum(1 for v in mine if v.get("status") == "done")} clipped · '
            f'{sum(int(v.get("clips") or 0) for v in mine)} clips · checked {_ago(ck.get("at") if ck else None)}</div></div>'
        )

    rows = []
    for v in videos[:60]:
        if v.get("status") == "skipped":
            continue
        cls = {"done": "ok", "failed": "err", "new": "", "processing": "no"}.get(v.get("status"), "")
        vdur = _safe_float(v.get("duration"), 0.0)
        dur = f'{int(vdur) // 3600}h{int(vdur) % 3600 // 60:02d}m' if vdur else ""
        err_txt = v.get("error") or ""
        rows.append(
            f'<tr><td><span class="pill {cls}">{_e(v.get("status", ""))}</span></td><td>{_e(v.get("creator", ""))}</td>'
            f'<td><a href="{_e(v.get("url", ""))}" target="_blank">{_e(v.get("title", ""))}</a>'
            f'{"<div class=cap>" + _e(err_txt) + "</div>" if err_txt else ""}</td>'
            f'<td>{dur}</td><td>{v.get("clips") or ""}</td><td class="sub">{_ago(v.get("updated"))}</td></tr>'
        )

    clip_html = []
    for c in clips:
        cap = c.get("post_caption", "")
        start = _safe_float(c.get("start"), 0.0)
        end = _safe_float(c.get("end"), start + 1.0)
        out_dir = c.get("_out_dir", "")
        file = c.get("file", "")
        cur_lang = str(c.get("lang") or "en").lower()
        lang_opts = []
        known_codes = {code for code, _ in LANG_OPTIONS}
        if cur_lang not in known_codes:
            cur_lang = "original"
        for code, label in LANG_OPTIONS:
            sel = " selected" if code == cur_lang else ""
            lang_opts.append(f'<option value="{_e(code)}"{sel}>{_e(label)}</option>')

        dl_url = (
            "/api/download?out_dir="
            + urllib.parse.quote(str(out_dir), safe="")
            + "&file="
            + urllib.parse.quote(str(file), safe="")
        )

        creator = "" if c["_creator"] == Path(out_dir).name else c["_creator"]
        post_title = writer_mod.with_creator(str(c.get("title") or c.get("hook") or Path(file).stem), creator)

        clip_html.append(
            f'<div class="clip" data-out-dir="{_e(out_dir)}" data-file="{_e(file)}" '
            f'data-title="{_e(post_title)}" data-creator="{_e(creator)}">'
            f'<video data-src="{_e(c["_path"])}" controls preload="none" playsinline></video>'
            f'<div class="b">'
            f'<div class="clip-head">'
            f'<label style="display:flex;align-items:center;gap:6px;cursor:pointer;font-size:12px;color:var(--mut);">'
            f'<input type="checkbox" class="sel-clip" onchange="updateSelCount()"> Select'
            f'</label>'
            f'<div><span class="score">{c.get("virality", "–")}</span> '
            f'<span class="sub">virality · {_e(c["_creator"])}</span></div>'
            f'</div>'
            f'<b>{_e(c.get("hook", ""))}</b><div class="cap">{_e(cap)}</div>'
            f'<div class="cap">Title: {_e(post_title)}</div>'
            f'<div><button data-copy="{_e(cap)}">copy caption</button> '
            f'<button class="btn-sm" onclick="openPublish(this)">Publish</button> '
            f'<button class="btn-sm" onclick="retitle(this)">New title</button> '
            f'<button class="btn-sm" onclick="deleteCards([_clipCard(this)])">Delete</button> '
            f'<a class="sub" href="{_e(dl_url)}" download>download</a></div>'
            f'<div class="trim">'
            f'<div class="trim-row"><span>Lang</span>'
            f'<select class="lang">{"".join(lang_opts)}</select></div>'
            f'<div class="trim-row"><span>Silence</span><select class="silence">'
            f'<option value="0">Keep all</option><option value="5">Cut gaps over 5s</option>'
            f'<option value="3">Cut gaps over 3s</option><option value="2">Cut gaps over 2s</option></select></div>'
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
<div class="stats"><div class="stat"><b>{len(creators_list)}</b><small>creators</small></div>
<div class="stat"><b>{n_done}</b><small>videos clipped</small></div><div class="stat"><b>{n_clips}</b><small>clips ready</small></div>
<div class="stat"><b>{n_queue}</b><small>in queue</small></div><div class="stat"><b>{n_fail}</b><small>failed</small></div></div>
<div style="margin-top:12px;"><button class="btn-sm" onclick="cleanNow()">Clean old clips (posted + older than 2 days)</button></div>
<div id="batchStatus"><span id="batchStatusText"></span><div id="batchErrors" style="display:none;"></div></div></header>
<main>
<h2>Best clips (highest virality first)</h2>
<div class="batch-bar">
  <label style="display:flex;align-items:center;gap:6px;cursor:pointer;">
    <input id="selAll" type="checkbox" onchange="toggleSelectAll(this)"> Select all
  </label>
  <span id="selCount" class="info">0 selected</span>
  <button id="btnPublishSel" onclick="openBatchPublish()" disabled>Publish selected</button>
  <button id="btnDeleteSel" class="btn-sm" onclick="deleteCards(getSelectedCards())" disabled>Delete selected</button>
</div>
{'<div class="clips">' + ''.join(clip_html) + '</div>' if clip_html else '<div class="empty">no clips yet: run <code>clipcutter track</code></div>'}
<h2>Creators</h2><div class="creators">{''.join(cr_html) or '<div class="empty">add one: clipcutter add &lt;channel url&gt;</div>'}</div>
<h2>Videos</h2><table><tr><th>status</th><th>creator</th><th>video</th><th>length</th><th>clips</th><th>updated</th></tr>{''.join(rows)}</table>
</main>

<div id="pubModal" style="display:none;position:fixed;inset:0;background:rgba(0,0,0,.65);z-index:999;align-items:center;justify-content:center;">
  <div style="background:#15151d;border:1px solid #262633;border-radius:14px;padding:18px;width:440px;max-width:92vw;">
    <h3 style="margin:0 0 10px;">Publish clip(s)</h3>
    <label style="display:block;font-size:12px;color:#8b8b9a;margin:8px 0 2px;">Platforms</label>
    <div style="display:flex;gap:12px;flex-wrap:wrap;">
      <label><input type="checkbox" name="platform" value="youtube" checked> YouTube</label>
      <label><input type="checkbox" name="platform" value="tiktok"> TikTok</label>
      <label><input type="checkbox" name="platform" value="instagram"> Instagram</label>
    </div>
    <div id="pubPerClipWrap" style="display:none;margin-top:10px;">
      <label style="display:flex;gap:6px;align-items:center;font-size:13px;">
        <input id="pubPerClip" type="checkbox" checked> Use each clip's own hook &amp; post caption
      </label>
    </div>
    <div id="pubTitleWrap">
      <label style="display:block;font-size:12px;color:#8b8b9a;margin:10px 0 2px;">Title</label>
      <input id="pubTitle" style="width:100%;background:#0b0b10;color:#ececf1;border:1px solid #262633;border-radius:6px;padding:6px;">
    </div>
    <div id="pubDescWrap">
      <label style="display:block;font-size:12px;color:#8b8b9a;margin:10px 0 2px;">Description</label>
      <textarea id="pubDesc" rows="3" style="width:100%;background:#0b0b10;color:#ececf1;border:1px solid #262633;border-radius:6px;padding:6px;"></textarea>
    </div>
    <label style="display:block;font-size:12px;color:#8b8b9a;margin:10px 0 2px;">Privacy</label>
    <select id="pubPrivacy" style="width:100%;background:#0b0b10;color:#ececf1;border:1px solid #262633;border-radius:6px;padding:6px;">
      <option value="unlisted">Unlisted</option>
      <option value="private">Private</option>
      <option value="public">Public</option>
    </select>
    <label style="display:flex;gap:6px;align-items:center;margin-top:12px;font-size:13px;">
      <input id="pubDelete" type="checkbox" checked> Delete local file after posting
    </label>
    <div id="pubStatus" style="font-size:12px;color:#8b8b9a;margin-top:10px;"></div>
    <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:14px;">
      <button class="btn-sm" onclick="closePublish()">Cancel</button>
      <button id="pubGo" class="apply" onclick="submitPublish()">Publish</button>
    </div>
  </div>
</div>

<script>{JS}</script></body></html>"""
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

        for fn in ("load", "load_config", "get_config", "get", "current", "config"):
            f = getattr(cfgmod, fn, None)
            if callable(f):
                try:
                    val = f()
                    if isinstance(val, dict):
                        cfg = val
                        break
                except Exception:
                    pass

        if cfg is None:
            for attr in ("CFG", "CONFIG", "DEFAULTS", "DEFAULT", "BASE", "BASE_CONFIG", "SETTINGS"):
                val = getattr(cfgmod, attr, None)
                if isinstance(val, dict):
                    cfg = val
                    break
    except Exception:
        pass

    if cfg is None:
        candidates = [
            Path("config.json"),
            Path("clipcutter.json"),
            Path.home() / ".clipcutter" / "config.json",
            Path.home() / ".clipcutter.json",
            Path.home() / ".config" / "clipcutter" / "config.json",
        ]
        appdata = os.environ.get("APPDATA")
        if appdata:
            candidates.append(Path(appdata) / "clipcutter" / "config.json")
        for p in candidates:
            if p.exists():
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        cfg = data
                        break
                except Exception:
                    pass

    if cfg is None:
        cfg = {
            "output_dir": str(Path("output").resolve()),
            "whisper_model": "small",
            "language": None,
            "style": "genz",
            "header": True,
            "layout": "blur",
            "video": {"width": 1080, "height": 1920, "fps": 30, "bitrate": "6M"},
            "captions": {
                "enabled": True,
                "words_per_chunk": 5,
                "size": 88,
                "y": 1480,
                "color": (255, 255, 255, 255),
                "highlight": (200, 255, 46, 255),
                "lang": "auto",
            },
            "hook": {"zoom": 1.15, "boom": True, "text": True},
        }

    cfg = copy.deepcopy(cfg)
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


def _batch_worker(payload: dict, cfg: dict, con: sqlite3.Connection, creators: list[dict]) -> None:
    """Sequential batch publisher: upload -> finish draft -> delete -> next clip."""
    clips = payload.get("clips") or []
    platforms = payload.get("platforms") or ["youtube"]
    privacy = payload.get("privacy") or "unlisted"
    delete_after = bool(payload.get("delete_after", True))
    use_per_clip = bool(payload.get("use_per_clip", True))
    global_title = payload.get("title") or ""
    global_desc = payload.get("description") or ""

    with _BATCH_LOCK:
        _BATCH_STATE.update({
            "busy": True,
            "total": len(clips),
            "done": 0,
            "succeeded": 0,
            "failed": 0,
            "current": "starting…",
            "errors": [],
            "message": "running",
            "finished_at": 0,
        })

    try:
        for idx, item in enumerate(clips, start=1):
            out_dir = Path(item.get("out_dir", "")).resolve()
            file = item.get("file", "")
            with _BATCH_LOCK:
                _BATCH_STATE["current"] = f"{file} ({idx}/{len(clips)})"

            mp4 = out_dir / file
            if not mp4.exists():
                with _BATCH_LOCK:
                    _BATCH_STATE["errors"].append({"file": file, "error": "clip file not found"})
                    _BATCH_STATE["failed"] += 1
                    _BATCH_STATE["done"] = idx
                continue

            detail = _load_clip_detail(out_dir, file)
            idx_entry = {}
            idx_path = out_dir / "index.json"
            if idx_path.exists():
                try:
                    for c in json.loads(idx_path.read_text(encoding="utf-8")):
                        if c.get("file") == file:
                            idx_entry = c
                            break
                except Exception:
                    pass

            if use_per_clip:
                creator = item.get("creator") or ""
                title = writer_mod.with_creator(str(
                    detail.get("title")
                    or detail.get("hook")
                    or idx_entry.get("title")
                    or idx_entry.get("hook")
                    or Path(file).stem
                ), creator)
                description = (
                    detail.get("post_caption")
                    or detail.get("description")
                    or idx_entry.get("post_caption")
                    or idx_entry.get("description")
                    or ""
                )
                tags = detail.get("hashtags") or idx_entry.get("hashtags") or []
            else:
                title = global_title or Path(file).stem
                description = global_desc
                tags = []

            posted_platforms = []
            drafts = []
            errors = []
            with _BATCH_LOCK:
                _BATCH_STATE["current"] = f"{file} — uploading…"

            for plat in platforms:
                try:
                    res = publish_mod.publish_clip(
                        plat,
                        mp4,
                        title=str(title)[:100],
                        description=str(description),
                        tags=list(tags) if tags else None,
                        privacy=privacy,
                        wait_finisher=True,
                    )
                    (drafts if res.get("status") == "draft" else posted_platforms).append(plat)
                except Exception as e:
                    err_msg = str(e)
                    print(f"[batch] {file} [{plat}] error: {err_msg}", file=sys.stderr, flush=True)
                    errors.append({"file": file, "platform": plat, "error": err_msg})
                    with _BATCH_LOCK:
                        _BATCH_STATE["errors"].append({"file": file, "platform": plat, "error": err_msg})

            with _BATCH_LOCK:
                if (posted_platforms or drafts) and not errors:
                    _BATCH_STATE["succeeded"] += 1
                else:
                    _BATCH_STATE["failed"] += 1

            if posted_platforms:
                try:
                    cleanup_mod.mark_posted(out_dir, file, posted_platforms,
                        delete_after and not errors and not drafts)
                except Exception:
                    pass

            if delete_after and not errors and not drafts and posted_platforms:
                try:
                    cleanup_mod.delete_clip_files(out_dir, file, cfg=cfg)
                except Exception:
                    pass

            with _BATCH_LOCK:
                _BATCH_STATE["done"] = idx
            if idx < len(clips):
                time.sleep(3.0)

        with _BATCH_LOCK:
            _BATCH_STATE["message"] = "done"
            _BATCH_STATE["finished_at"] = time.time()
    except Exception as e:
        with _BATCH_LOCK:
            _BATCH_STATE["errors"].append({"file": "batch", "error": str(e)})
            _BATCH_STATE["failed"] += 1
            _BATCH_STATE["message"] = f"error: {e}"
    finally:
        with _BATCH_LOCK:
            _BATCH_STATE["busy"] = False
            _BATCH_STATE["current"] = ""
        try:
            build(cfg, con, creators)
        except Exception:
            pass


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

    try:
        _stats = cleanup_mod.run_cleanup(cfg, delete_posted=True, stale_days=cleanup_mod.STALE_DAYS_DEFAULT)
        if _stats.get("deleted_files"):
            print(f"[cleanup] startup deleted {_stats}", flush=True)
            build(cfg, con, creators)
    except Exception as _e:
        print(f"[cleanup] startup error: {_e}", file=sys.stderr, flush=True)

    def _cleanup_loop():
        while True:
            time.sleep(6 * 3600)
            if _BATCH_STATE.get("busy"):
                continue
            try:
                _s = cleanup_mod.run_cleanup(cfg, delete_posted=True, stale_days=cleanup_mod.STALE_DAYS_DEFAULT)
                if _s.get("deleted_files"):
                    print(f"[cleanup] deleted {_s}", flush=True)
                    try:
                        build(cfg, con, creators)
                    except Exception:
                        pass
            except Exception as _e:
                print(f"[cleanup] error: {_e}", file=sys.stderr, flush=True)

    threading.Thread(target=_cleanup_loop, daemon=True).start()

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

            if parsed.path == "/api/download":
                qs = urllib.parse.parse_qs(parsed.query)
                out_dir_s = qs.get("out_dir", [""])[0]
                file_s = qs.get("file", [""])[0]
                if not out_dir_s or not file_s:
                    self.send_error(400)
                    return
                out_dir_p = Path(out_dir_s).resolve()
                target_file = (out_dir_p / file_s).resolve()
                if not target_file.exists() or not target_file.is_file():
                    self.send_error(404)
                    return
                if not target_file.is_relative_to(out_root):
                    self.send_error(403)
                    return
                try:
                    cleanup_mod.touch_clip(out_dir_p, file_s)
                except Exception:
                    pass
                self._send_file(target_file, "video/mp4",
                                {"Content-Disposition": 'attachment; filename="' + target_file.name + '"'})
                return

            rel = unquote(parsed.path).lstrip("/")
            if rel in ("", "dashboard.html", "dashboard"):
                try:
                    build(cfg, con, creators)
                except Exception:
                    pass
                target = out_root / "dashboard.html"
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
            self._send_file(target, ctype or "application/octet-stream")

        def _send_file(self, path: Path, ctype: str, extra: dict | None = None):
            """Stream a file in small chunks, honoring Range requests."""
            size = path.stat().st_size
            start, end, code = 0, size - 1, 200
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
            if m and (m[1] or m[2]):
                if m[1]:
                    start = int(m[1])
                    end = min(int(m[2]), size - 1) if m[2] else size - 1
                else:
                    start = max(0, size - int(m[2]))
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                code = 206
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            if code == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            try:
                pos = start
                while pos <= end:
                    # reopen per chunk: a stalled player must not lock the file (Windows)
                    with path.open("rb") as fh:
                        fh.seek(pos)
                        chunk = fh.read(min(262144, end - pos + 1))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    pos += len(chunk)
            except (ConnectionError, FileNotFoundError):
                pass

        def do_POST(self):
            parsed = urlparse(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""

            if parsed.path == "/api/cleanup":
                if _BATCH_STATE.get("busy"):
                    self._send_json(409, {"ok": False, "error": "batch publish in progress"})
                    return
                try:
                    stats = cleanup_mod.run_cleanup(cfg, delete_posted=True, stale_days=cleanup_mod.STALE_DAYS_DEFAULT)
                    try:
                        build(cfg, con, creators)
                    except Exception:
                        pass
                    self._send_json(200, {"ok": True, **stats})
                except Exception as e:
                    self._send_json(500, {"ok": False, "error": str(e)})
                return

            if parsed.path == "/api/delete":
                if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                    self.send_error(415)
                    return
                if _BATCH_STATE.get("busy"):
                    self._send_json(409, {"ok": False, "error": "batch publish in progress"})
                    return
                try:
                    items = json.loads(raw.decode("utf-8"))["clips"]
                    deleted, errors = 0, []
                    with _TRIM_LOCK:
                        for item in items:
                            out_dir = Path(item["out_dir"]).resolve()
                            file = str(item["file"])
                            try:
                                if not out_dir.is_relative_to(out_root) or out_dir == out_root:
                                    raise ValueError("folder is outside the output directory")
                                listed = json.loads((out_dir / "index.json").read_text(encoding="utf-8"))
                                if Path(file).name != file or not any(c.get("file") == file for c in listed):
                                    raise ValueError("clip not found")
                                cleanup_mod.delete_clip_files(out_dir, file, cfg=cfg)
                                deleted += 1
                            except (OSError, ValueError) as e:
                                errors.append(f"{file}: {e}")
                    build(cfg, con, creators)
                    self._send_json(200, {"ok": not errors, "deleted": deleted, "errors": errors})
                except Exception as e:
                    self._send_json(500, {"ok": False, "error": str(e)})
                return

            if parsed.path == "/api/retitle":
                try:
                    item = json.loads(raw.decode("utf-8"))
                    out_dir = Path(item["out_dir"]).resolve()
                    if not out_dir.is_relative_to(out_root):
                        raise ValueError("folder is outside the output directory")
                    with _TRIM_LOCK:
                        idx_path = out_dir / "index.json"
                        clips_list = json.loads(idx_path.read_text(encoding="utf-8"))
                        clip = next(c for c in clips_list if c.get("file") == item["file"])
                        rec = {**clip, **_load_clip_detail(out_dir, item["file"])}
                        meta = writer_mod.write(
                            str(rec.get("transcript") or ""), [], cfg, seed=time.time_ns(),
                            title=str(rec.get("source_title") or ""),
                            creator=item.get("creator") or rec.get("creator") or "")
                        new = {"title": meta["title"], "description": meta["description"],
                               "hashtags": meta["hashtags"]}
                        if not rec.get("campaign"):   # campaign captions are fixed by the brief
                            new["post_caption"] = f"{meta['description']} {' '.join(meta['hashtags'])}".strip()
                        clip.update(new)
                        idx_path.write_text(json.dumps(clips_list, indent=2, ensure_ascii=False), encoding="utf-8")
                        detail_path = out_dir / f"{Path(item['file']).stem}.json"
                        if detail_path.exists():
                            detail = json.loads(detail_path.read_text(encoding="utf-8"))
                            detail.update(new)
                            detail_path.write_text(json.dumps(detail, indent=2, ensure_ascii=False), encoding="utf-8")
                    build(cfg, con, creators)
                    self._send_json(200, {"ok": True, "writer": meta["writer"], **new})
                except Exception as e:
                    self._send_json(500, {"ok": False, "error": str(e) or "clip not found"})
                return

            if parsed.path == "/api/publish_batch":
                if _BATCH_STATE.get("busy"):
                    self._send_json(409, {"ok": False, "error": "batch publish already running"})
                    return
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except Exception as e:
                    self._send_json(400, {"ok": False, "error": f"bad request: {e}"})
                    return
                clips = payload.get("clips") or []
                if not clips:
                    self._send_json(400, {"ok": False, "error": "no clips selected"})
                    return
                threading.Thread(
                    target=_batch_worker,
                    args=(payload, cfg, con, creators),
                    daemon=True,
                ).start()
                self._send_json(200, {"ok": True, "queued": len(clips)})
                return

            if parsed.path == "/api/publish":
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except Exception as e:
                    self._send_json(400, {"ok": False, "error": f"bad request: {e}"})
                    return
                try:
                    out_dir = Path(payload["out_dir"]).resolve()
                    file = payload["file"]
                    platforms = payload.get("platforms") or ["youtube"]
                    title = payload.get("title") or ""
                    description = payload.get("description") or ""
                    tags = payload.get("tags") or []
                    privacy = payload.get("privacy") or "unlisted"
                    delete_after = bool(payload.get("delete_after", True))
                    mp4 = out_dir / file
                    if not mp4.exists():
                        self._send_json(404, {"ok": False, "error": "clip file not found"})
                        return

                    results = []
                    errors = []
                    posted_platforms = []
                    drafts = []
                    for plat in platforms:
                        try:
                            res = publish_mod.publish_clip(
                                plat, mp4, title=title, description=description,
                                tags=tags, privacy=privacy,
                                wait_finisher=False,
                            )
                            results.append(res)
                            (drafts if res.get("status") == "draft" else posted_platforms).append(plat)
                        except Exception as e:
                            errors.append({"platform": plat, "error": str(e)})

                    if posted_platforms:
                        cleanup_mod.mark_posted(out_dir, file, posted_platforms,
                        delete_after and not errors and not drafts)

                    deleted = False
                    if delete_after and not errors and not drafts and posted_platforms:
                        try:
                            cleanup_mod.delete_clip_files(out_dir, file, cfg=cfg)
                            deleted = True
                        except OSError as e:
                            print(f"[dashboard] delete failed, will retry: {e}", file=sys.stderr)

                    try:
                        build(cfg, con, creators)
                    except Exception:
                        pass

                    self._send_json(200, {
                        "ok": not errors,
                        "results": results,
                        "errors": errors,
                        "deleted": deleted,
                    })
                except Exception as e:
                    print(f"[dashboard] publish error: {e}", file=sys.stderr, flush=True)
                    self._send_json(500, {"ok": False, "error": str(e)})
                return

            if parsed.path != "/api/trim":
                self.send_error(404)
                return

            try:
                payload = json.loads(raw.decode("utf-8"))
                out_dir = payload["out_dir"]
                file = payload["file"]
                start = float(payload["start"])
                end = float(payload["end"])
                lang = str(payload.get("lang") or "original")
            except Exception as e:
                self._send_json(400, {"ok": False, "error": f"bad request: {e}"})
                return

            try:
                with _TRIM_LOCK:
                    result = trim_clip(
                        cut_silence=_safe_float(payload.get("cut_silence"), 0.0),
                        cfg=cfg,
                        con=con,
                        out_dir=out_dir,
                        file=file,
                        new_start=start,
                        new_end=end,
                        lang=lang,
                        creators=creators,
                    )
                self._send_json(200, result)
            except Exception as e:
                print(f"[dashboard] trim error: {e}", file=sys.stderr, flush=True)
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
