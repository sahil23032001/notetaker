#!/usr/bin/env python3
"""
Notetaker - a small Mac menu-bar meeting recorder.

  Ctrl + Option + R   start / stop recording   (change in Settings)

When you stop, Groq turns the audio into text and Gemini writes meeting notes
(with automatic fallbacks). Notes are Markdown files in ~/Documents/Meeting Notes
and show up in the Meetings window.
"""

import datetime
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np
import requests
from urllib.parse import quote
import rumps
import sounddevice as sd
import soundfile as sf
from pynput import keyboard

from ui_server import UIServer

try:  # permission-free system shortcut; falls back to watching keys (needs Input Monitoring)
    from hotkey_mac import CarbonHotkey
except Exception as _e:  # pragma: no cover
    CarbonHotkey = None
    print("System shortcut unavailable:", _e)

try:  # notetaker:// links (for the Shortcuts app, Siri, Raycast…)
    import url_links
except Exception as _e:  # pragma: no cover
    url_links = None
    print("notetaker:// links unavailable:", _e)

try:  # Notetaker's own window; falls back to a browser window if WebKit isn't available
    from native_window import NativeWindow
except Exception as _e:  # pragma: no cover
    NativeWindow = None
    print("Native window unavailable, using the browser:", _e)

APP_DIR = Path(__file__).resolve().parent
FROZEN = getattr(sys, "frozen", False)          # True inside Notetaker.app
SUPPORT_DIR = Path.home() / "Library" / "Application Support" / "Notetaker"
CONFIG_PATH = SUPPORT_DIR / "config.env"
LOG_PATH = Path.home() / "Library" / "Logs" / "Notetaker.log"

if FROZEN:  # no Terminal inside an app, so errors go to a log file
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    sys.stdout = sys.stderr = open(LOG_PATH, "a", buffering=1)
    print(f"\n--- Notetaker started {datetime.datetime.now():%Y-%m-%d %H:%M} ---")

# ----------------------------------------------------------------- settings

DEFAULTS = {
    # Free keys: Groq (speech -> text) and Gemini (writes the notes)
    "GROQ_API_KEY": "",
    "GEMINI_API_KEY": "",
    # Optional paid keys, used only if set
    "OPENAI_API_KEY": "",
    "ANTHROPIC_API_KEY": "",

    "TRANSCRIBE_ORDER": "groq,openai",               # first one with a key wins
    "SUMMARY_ORDER": "gemini,groq,claude,openai",    # tried in order until one works
    "GROQ_TRANSCRIBE_MODEL": "whisper-large-v3",     # most accurate for Hindi/Marathi
    "GEMINI_MODEL": "",                              # blank = pick newest Flash automatically
    "GROQ_SUMMARY_MODEL": "",                        # blank = pick automatically
    "OPENAI_TRANSCRIBE_MODEL": "gpt-transcribe",
    "CLAUDE_MODEL": "claude-sonnet-5-5",
    "OPENAI_SUMMARY_MODEL": "gpt-5-mini",
    "NOTES_DIR": "~/Documents/Meeting Notes",
    "KEEP_AUDIO": "yes",
    "AUTO_DELETE_AUDIO_DAYS": "0",                   # 0 = never
    "AUTO_DELETE_NOTES_DAYS": "0",                   # 0 = never
    "HOTKEY": "ctrl+alt+r",
    "INPUT_DEVICE": "",                        # blank = system default mic
    "UI_PORT": "8765",                         # local meetings window
    # Spelling hints for the transcriber: names and terms only, comma separated.
    # (Full sentences here get echoed back by Whisper when the audio is quiet.)
    "CONTEXT": ("NIT, RFP, BOQ, EMD, PBG, L1, H1, QCBS, GeM, CPPP, GFR, CVC, corrigendum, "
                "pre-bid meeting, technical bid, financial bid, Nagpur Municipal Corporation, Scribe"),
}
OLD_CONTEXT_START = "Work meeting in India about tenders"

SILENT_RMS = 0.0005      # below this (about -66 dBFS) the mic is effectively giving nothing


SETTINGS_KEYS = ["GROQ_API_KEY", "GEMINI_API_KEY", "SUMMARY_ORDER", "TRANSCRIBE_ORDER", "OPENAI_API_KEY",
                 "ANTHROPIC_API_KEY", "HOTKEY", "NOTES_DIR", "KEEP_AUDIO", "INPUT_DEVICE", "CONTEXT",
                 "AUTO_DELETE_AUDIO_DAYS", "AUTO_DELETE_NOTES_DAYS"]


def _read_env(p):
    out = {}
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def load_config():
    cfg = dict(DEFAULTS)
    files = [Path.home() / ".notetaker.env", CONFIG_PATH]
    if not FROZEN:
        files.insert(0, APP_DIR / "config.env")
    for p in files:
        if p.exists():
            cfg.update(_read_env(p))
    for k in DEFAULTS:  # real environment variables win
        if os.environ.get(k):
            cfg[k] = os.environ[k]
    if cfg["CONTEXT"].startswith(OLD_CONTEXT_START):   # upgrade the old sentence-style hint
        cfg["CONTEXT"] = DEFAULTS["CONTEXT"]
    return cfg


def save_config(cfg):
    """Settings live in ~/Library/Application Support/Notetaker/config.env."""
    SUPPORT_DIR.mkdir(parents=True, exist_ok=True)
    existing = _read_env(CONFIG_PATH) if CONFIG_PATH.exists() else {}
    existing.update({k: str(cfg.get(k, "")).replace("\n", " ") for k in SETTINGS_KEYS})
    lines = ["# Notetaker settings (edit in the app: 🎙 → Settings…)"]
    lines += [f"{k}={v}" for k, v in existing.items()]
    CONFIG_PATH.write_text("\n".join(lines) + "\n")
    os.chmod(CONFIG_PATH, 0o600)  # keys readable only by you


def hotkey_label(spec):
    return spec.replace("ctrl", "⌃").replace("alt", "⌥").replace("cmd", "⌘") \
        .replace("shift", "⇧").replace("+", "").upper()


def valid_hotkey(spec):
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    mods = [p for p in parts if p in ("ctrl", "alt", "cmd", "shift")]
    keys = [p for p in parts if p not in mods]
    return len(mods) >= 1 and len(keys) == 1 and keys[0] in MAC_KEYCODES


KEY_FIELDS = {  # UI field -> (config key, how to test it cheaply)
    "groq": ("GROQ_API_KEY", "https://api.groq.com/openai/v1/models",
             lambda k: {"Authorization": f"Bearer {k}"}),
    "gemini": ("GEMINI_API_KEY", "https://generativelanguage.googleapis.com/v1beta/models",
               lambda k: {"x-goog-api-key": k}),
    "openai": ("OPENAI_API_KEY", "https://api.openai.com/v1/models",
               lambda k: {"Authorization": f"Bearer {k}"}),
    "claude": ("ANTHROPIC_API_KEY", "https://api.anthropic.com/v1/models",
               lambda k: {"x-api-key": k, "anthropic-version": "2023-06-01"}),
}


def check_keys(cfg):
    """Quick, free check that each key works (lists models; no audio or text is sent)."""
    out = {}
    for field, (key_name, url, headers) in KEY_FIELDS.items():
        keys = keys_of(cfg, key_name)
        if not keys:
            out[field] = "missing"
            continue
        results = []
        for key in keys:
            try:
                r = requests.get(url, headers=headers(key), timeout=15)
                res = "ok" if r.ok else ("wrong key" if r.status_code in (400, 401, 403)
                                         else "limit reached" if r.status_code == 429 else f"error {r.status_code}")
            except Exception as e:
                res = f"no connection ({type(e).__name__})"
            if res == "ok":
                _cooldown.pop(key, None)
            results.append(res)
        if len(keys) == 1:
            out[field] = results[0]
        elif all(x == "ok" for x in results):
            out[field] = "ok"
            out[field + "_detail"] = f"all {len(keys)} keys working"
        else:
            out[field] = "ok" if "ok" in results else results[0]
            out[field + "_detail"] = ", ".join(f"key {i + 1}: {x}" for i, x in enumerate(results))
    return out


# ------------------------------------------------------------- small helpers

def notify(title, text):
    """Mac notification via AppleScript (works without an app bundle)."""
    safe = lambda s: s.replace("\\", "").replace('"', "'")
    subprocess.Popen(["osascript", "-e",
                      f'display notification "{safe(text)}" with title "{safe(title)}"'])


def move_to_trash(path):
    """Move to the Trash (recoverable) rather than deleting outright."""
    path = Path(path)
    if not path.exists():
        return
    try:
        from Foundation import NSFileManager, NSURL
        res = NSFileManager.defaultManager().trashItemAtURL_resultingItemURL_error_(
            NSURL.fileURLWithPath_(str(path)), None, None)
        if (res[0] if isinstance(res, tuple) else res) and not path.exists():
            return
    except Exception:
        pass
    trash = Path.home() / ".Trash"
    target, i = trash / path.name, 1
    while target.exists():
        target, i = trash / f"{path.stem} {i}{path.suffix}", i + 1
    shutil.move(str(path), str(target))


def file_time(p):
    """When a meeting/recording happened: from its file name, else its modified time."""
    m = re.match(r"(\d{4}-\d{2}-\d{2}) (\d{2})(\d{2})", p.name)
    if m:
        try:
            return datetime.datetime.strptime(m.group(1) + m.group(2) + m.group(3), "%Y-%m-%d%H%M").timestamp()
        except ValueError:
            pass
    return p.stat().st_mtime


def launched_at_login():
    """True if the Mac booted in the last 3 minutes (so we were started as a login item)."""
    try:
        out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True).stdout
        boot = int(re.search(r"sec = (\d+)", out).group(1))
        return time.time() - boot < 180
    except Exception:
        return False


def sound(name):
    p = f"/System/Library/Sounds/{name}.aiff"
    if os.path.exists(p):
        subprocess.Popen(["afplay", p])


# ------------------------------------------------------------------ hotkey

MAC_KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8,
    "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17,
    "o": 31, "u": 32, "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46,
}
K = keyboard.Key
MOD_KEYS = {
    "ctrl": {K.ctrl, K.ctrl_l, K.ctrl_r},
    "alt": {K.alt, K.alt_l, K.alt_r},
    "cmd": {K.cmd, K.cmd_l, K.cmd_r},
    "shift": {K.shift, K.shift_l, K.shift_r},
}


def start_hotkey(spec, callback):
    """Global hotkey matched on key codes, so Option/Shift can't change the letter."""
    parts = [p.strip().lower() for p in spec.split("+")]
    want_mods = {p for p in parts if p in MOD_KEYS}
    letter = [p for p in parts if p not in MOD_KEYS][0]
    want_vk = MAC_KEYCODES[letter]
    held, last = set(), [0.0]

    def mod_of(key):
        for name, keys in MOD_KEYS.items():
            if key in keys:
                return name
        return None

    def on_press(key):
        m = mod_of(key)
        if m:
            held.add(m)
        elif getattr(key, "vk", None) == want_vk and held == want_mods:
            if time.time() - last[0] > 1.0:  # ignore key-repeat
                last[0] = time.time()
                callback()

    def on_release(key):
        m = mod_of(key)
        if m:
            held.discard(m)

    listener = keyboard.Listener(on_press=on_press, on_release=on_release)
    listener.daemon = True
    listener.start()
    return listener


# ---------------------------------------------------------------- recorder

class Recorder:
    def __init__(self, device=None):
        self.device = int(device) if str(device).isdigit() else (device or None)
        self.q = queue.Queue()
        self.running = False
        self.started = None
        self.level = 0.0       # current loudness 0..1, shown as a meter
        self.peak = 0.0        # loudest moment so far
        self.warned = False

    def start(self, path):
        self.path = path
        try:
            rate = 16000
            sd.check_input_settings(device=self.device, samplerate=rate, channels=1)
        except Exception:
            rate = int(sd.query_devices(self.device, "input")["default_samplerate"])
        self.rate = rate
        self.file = sf.SoundFile(path, mode="w", samplerate=rate, channels=1, subtype="PCM_16")
        self.running = True
        self.writer = threading.Thread(target=self._write_loop, daemon=True)
        self.writer.start()
        self.stream = sd.InputStream(samplerate=rate, channels=1, dtype="int16",
                                     device=self.device, callback=self._cb)
        self.stream.start()
        self.started = time.time()

    def _cb(self, indata, frames, t, status):
        self.q.put(indata.copy())
        rms = float(np.sqrt(np.mean(np.square(indata.astype(np.float32))))) / 32768.0
        self.level = rms
        if rms > self.peak:
            self.peak = rms

    def _write_loop(self):
        while self.running or not self.q.empty():
            try:
                self.file.write(self.q.get(timeout=0.2))
            except queue.Empty:
                pass

    def stop(self):
        self.stream.stop()
        self.stream.close()
        self.running = False
        self.writer.join()
        self.file.close()
        return time.time() - self.started


# ------------------------------------------------------------ transcription

MAX_UPLOAD = 24_000_000  # Groq free tier and OpenAI both cap uploads at 25 MB


_cooldown = {}   # key -> time until which it is skipped (its limit is used up, or it was rejected)


def keys_of(cfg, name):
    """A setting can hold several keys separated by commas: the first is used, the rest are backups."""
    return [k for k in re.split(r"[\s,]+", cfg.get(name, "") or "") if k]


def _retry_wait(r):
    """Seconds the service asks us to wait, if it says."""
    try:
        return float(r.headers.get("retry-after"))
    except (TypeError, ValueError):
        pass
    m = re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', r.text)            # Gemini
    if m:
        return float(m.group(1))
    m = re.search(r"try again in (?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?", r.text)  # Groq
    if m and any(m.groups()):
        h, mi, se = m.groups()
        return int(h or 0) * 3600 + int(mi or 0) * 60 + float(se or 0)
    return None


def _post_keys(url, keys, build, tries=4):
    """POST with the first key that still has quota left.

    Short waits (per-minute limits) are waited out. When a key's limit is used up
    (daily limit, or a long wait), it is parked and the next key is tried automatically.
    """
    now = time.time()
    usable = [k for k in keys if _cooldown.get(k, 0) <= now]
    if not keys:
        raise RuntimeError("no key")
    if not usable:
        soonest = min(_cooldown[k] for k in keys)
        raise RuntimeError(f"every key has used up its limit (next one free in about "
                           f"{int((soonest - now) / 60) + 1} min)")
    r = None
    for key in usable:
        for attempt in range(tries):
            r = requests.post(url, timeout=600, **build(key))
            if r.status_code == 429:
                wait = _retry_wait(r)
                if attempt < tries - 1 and (wait is None and attempt == 0 or wait is not None and wait <= 60):
                    time.sleep((wait or 15) + 1)
                    continue
                _cooldown[key] = time.time() + (wait if wait and wait > 60 else 3600)
                print(f"Key …{key[-4:]} reached its limit; switching to the next key")
                break
            bad_key = r.status_code == 401 or (r.status_code == 400 and "api key" in r.text.lower())
            if bad_key:
                _cooldown[key] = time.time() + 600
                print(f"Key …{key[-4:]} was rejected; trying the next key")
                break
            if r.status_code in (500, 502, 503, 504) and attempt < tries - 1:
                time.sleep(5 * (attempt + 1))
                continue
            return r
    return r


def _get_first_working(url, keys, headers):
    last = None
    for key in [k for k in keys if _cooldown.get(k, 0) <= time.time()] or keys:
        r = requests.get(url, headers=headers(key), timeout=30)
        if r.ok:
            return r
        last = r
    last.raise_for_status()


HALLUCINATIONS = [
    r"thank(s| you) for watching[.!]?", r"please (like and )?subscribe[^.!?]*[.!?]?",
    r"subtitles? (by|from)[^.!?]*[.!?]?", r"transcri(bed|ption) by[^.!?]*[.!?]?",
    r"amara\.org[^.!?]*", r"see you (in the )?next video[.!]?",
]


def whisper_prompt(context):
    """Only the spelling list goes to Whisper, never instructions."""
    m = re.search(r"terms?:\s*(.+)", context, re.I | re.S)
    terms = (m.group(1) if m else context).strip()
    return terms[:400]


def _good_segments(js):
    """Drop the parts Whisper marks as probably-silence or that loop on repeat."""
    segs = js.get("segments")
    if not segs:
        return js.get("text", "")
    keep = []
    for sg in segs:
        if sg.get("no_speech_prob", 0) > 0.6 and sg.get("avg_logprob", 0) < -1.0:
            continue
        if sg.get("compression_ratio", 1) > 2.4:
            continue
        keep.append(sg.get("text", "").strip())
    return " ".join(keep)


def clean_transcript(text, context):
    """Remove Whisper's known filler, echoes of the spelling list, and repeated sentences."""
    for pat in HALLUCINATIONS:
        text = re.sub(pat, " ", text, flags=re.I)
    terms = {w.lower() for w in re.findall(r"[A-Za-z0-9]+", whisper_prompt(context))}
    terms |= {"speakers", "may", "mix", "common", "terms", "and", "english", "hindi", "marathi"}
    out, seen = [], {}
    for sent in re.split(r"(?<=[.!?])\s+", text):
        sent = sent.strip()
        raw = re.findall(r"[A-Za-z0-9]+", sent)
        words = [w.lower() for w in raw]
        if not words:
            continue
        termish = sum(w.lower() in terms or re.fullmatch(r"[A-Z0-9]{2,5}", w) is not None for w in raw)
        if len(words) >= 3 and termish / len(words) >= 0.7:
            continue  # the spelling list (or a garbled copy of it) read back to us
        key = " ".join(words)
        seen[key] = seen.get(key, 0) + 1
        if seen[key] > 1 and len(words) > 3:
            continue  # the same sentence again
        if out and key == out[-1][0]:
            continue
        out.append((key, sent))
    return " ".join(s for _, s in out).strip()


def _whisper_style(path, url, keys, models, cfg):
    """Groq and OpenAI share the same transcription API shape."""
    last = ""
    with open(path, "rb") as fh:
        audio = fh.read()
    for model in models:
        verbose = "groq.com" in url or model == "whisper-1"
        r = _post_keys(url, keys, lambda k, model=model, verbose=verbose: dict(
            headers={"Authorization": f"Bearer {k}"},
            files={"file": (Path(path).name, audio)},
            data={"model": model, "prompt": whisper_prompt(cfg["CONTEXT"]), "temperature": "0",
                  "response_format": "verbose_json" if verbose else "json"},
        ))
        if r.ok:
            js = r.json()
            text = _good_segments(js) if verbose else js.get("text", "")
            return clean_transcript(text, cfg["CONTEXT"])
        if r.status_code in (401, 403, 429) or (r.status_code == 400 and "api key" in r.text.lower()):
            raise RuntimeError(f"{url.split('/')[2]}: {r.status_code} {r.text[:150]}")
        last = f"{model}: {r.status_code} {r.text[:200]}"
    raise RuntimeError(last)


def _transcribe_chunk(path, cfg):
    errors = []
    for provider in [p.strip().lower() for p in cfg["TRANSCRIBE_ORDER"].split(",")]:
        try:
            if provider == "groq" and cfg["GROQ_API_KEY"]:
                return _whisper_style(
                    path, "https://api.groq.com/openai/v1/audio/transcriptions",
                    keys_of(cfg, "GROQ_API_KEY"),
                    [cfg["GROQ_TRANSCRIBE_MODEL"], "whisper-large-v3", "whisper-large-v3-turbo"], cfg), "Groq"
            if provider == "openai" and cfg["OPENAI_API_KEY"]:
                return _whisper_style(
                    path, "https://api.openai.com/v1/audio/transcriptions",
                    keys_of(cfg, "OPENAI_API_KEY"),
                    [cfg["OPENAI_TRANSCRIBE_MODEL"], "gpt-4o-transcribe", "whisper-1"], cfg), "OpenAI"
        except Exception as e:
            errors.append(f"{provider}: {e}")
    if not errors:
        raise RuntimeError("No transcription key set. Add GROQ_API_KEY to config.env")
    raise RuntimeError("Transcription failed. " + " | ".join(errors))


def transcribe(path, cfg, progress=lambda s: None):
    """Returns (transcript, provider_name). Long audio is split into ~10 minute parts."""
    try:
        info = sf.info(path)
    except Exception:
        info = None
    if info is None:  # e.g. .m4a that soundfile can't read: send as-is if small
        if os.path.getsize(path) > MAX_UPLOAD:
            raise RuntimeError("File too large and format not splittable. Convert it to .wav or .mp3.")
        progress("Transcribing…")
        return _transcribe_chunk(path, cfg)

    rate = info.samplerate
    chunk_sec = min(600, MAX_UPLOAD / (rate * 2) * 0.9)
    chunk_frames = int(chunk_sec * rate)
    parts, used, silent = [], set(), 0
    with sf.SoundFile(path) as f:
        n = max(1, math.ceil(f.frames / chunk_frames))
        for i in range(n):
            data = f.read(chunk_frames, dtype="int16")
            if len(data) == 0:
                break
            if data.ndim > 1:
                data = data.mean(axis=1).astype("int16")
            rms = float(np.sqrt(np.mean(np.square(data.astype(np.float32))))) / 32768.0
            if rms < SILENT_RMS:
                silent += 1
                continue  # nothing to hear: sending it only makes Whisper invent text
            tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False).name
            try:
                sf.write(tmp, data, rate, subtype="PCM_16")
                progress(f"Transcribing part {i + 1}/{n}…")
                text, who = _transcribe_chunk(tmp, cfg)
                parts.append(text)
                used.add(who)
            finally:
                os.remove(tmp)
    if silent and not used:
        raise RuntimeError("The recording is silent. Turn on Notetaker under System Settings → "
                           "Privacy & Security → Microphone, then quit and reopen Notetaker.")
    return "\n\n".join(p for p in parts if p), " + ".join(sorted(used))


# ----------------------------------------------------------------- summary

SUMMARY_PROMPT = """You turn raw meeting transcripts into clear, useful meeting notes.
The transcript has no speaker labels and may mix English, Hindi and Marathi. Write the notes in English.

Rules:
- Only use what is in the transcript. Never invent names, figures, dates or decisions.
- If something is unclear, write [unclear] instead of guessing.
- Keep it short and scannable.

Reply in exactly this format:

TITLE: <short meeting title, max 8 words>

## Summary
<3-5 sentence overview>

## Key points
- ...

## Decisions
- ... (write "None recorded" if none)

## Action items
- [ ] <task> — Owner: <name or [unclear]> — Due: <date or "not stated">

## Numbers, dates & references mentioned
- <amounts, EMD/PBG values, deadlines, tender/NIT numbers, clauses> (or "None")

## Open questions
- ... (or "None")
"""

_model_cache = {}


def _version_key(name):
    nums = re.findall(r"\d+(?:\.\d+)?", name)
    return tuple(float(n) for n in nums[:2]) if nums else (0,)


def _gemini_models(keys):
    """Newest text Flash models first, so model renames don't break the app."""
    if "gemini" in _model_cache:
        return _model_cache["gemini"]
    r = _get_first_working("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
                           keys, lambda k: {"x-goog-api-key": k})
    names = []
    for m in r.json().get("models", []):
        name = m["name"].split("/", 1)[-1]
        if "generateContent" not in m.get("supportedGenerationMethods", []):
            continue
        if not name.startswith("gemini") or "flash" not in name:
            continue
        if any(x in name for x in ("image", "tts", "live", "audio", "embedding", "thinking-exp")):
            continue
        names.append(name)
    stable = [n for n in names if "preview" not in n and "exp" not in n]
    pool = stable or names
    pool.sort(key=lambda n: (_version_key(n), "lite" not in n, "latest" in n), reverse=True)
    _model_cache["gemini"] = pool[:4]
    return _model_cache["gemini"]


def _gemini(transcript, cfg):
    keys = keys_of(cfg, "GEMINI_API_KEY")
    models = [cfg["GEMINI_MODEL"]] if cfg["GEMINI_MODEL"] else []
    try:
        models += [m for m in _gemini_models(keys) if m not in models]
    except Exception:
        if not models:
            raise
    last = ""
    for model in models:
        r = _post_keys(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent", keys,
            lambda k: dict(
                headers={"x-goog-api-key": k, "content-type": "application/json"},
                json={"systemInstruction": {"parts": [{"text": SUMMARY_PROMPT}]},
                      "contents": [{"role": "user", "parts": [{"text": "Transcript:\n\n" + transcript}]}]}),
            tries=2)
        if r.ok:
            cands = r.json().get("candidates", [])
            text = "".join(p.get("text", "") for c in cands[:1]
                           for p in c.get("content", {}).get("parts", []) if not p.get("thought"))
            if text.strip():
                return text, f"Gemini ({model})"
            last = f"{model}: empty reply"
            continue
        if r.status_code in (401, 429) or (r.status_code == 400 and "api key" in r.text.lower()):
            raise RuntimeError(f"Gemini: {r.status_code} {r.text[:150]}")
        last = f"{model}: {r.status_code} {r.text[:200]}"
    raise RuntimeError(last or "no Gemini model available")


def _groq_chat_models(keys):
    if "groq" in _model_cache:
        return _model_cache["groq"]
    r = _get_first_working("https://api.groq.com/openai/v1/models", keys,
                           lambda k: {"Authorization": f"Bearer {k}"})
    ids = [m["id"] for m in r.json().get("data", []) if m.get("active", True)]
    ids = [i for i in ids if not any(x in i for x in
                                     ("whisper", "tts", "guard", "playai", "orpheus", "distil", "compound", "prompt"))]
    prefer = ("gpt-oss-120b", "llama-4-maverick", "kimi-k2", "llama-3.3-70b", "qwen3-32b", "70b", "gpt-oss-20b")
    ranked = [i for p in prefer for i in ids if p in i]
    ranked = list(dict.fromkeys(ranked + ids))
    _model_cache["groq"] = ranked[:4]
    return _model_cache["groq"]


def _groq(transcript, cfg):
    keys = keys_of(cfg, "GROQ_API_KEY")
    models = [cfg["GROQ_SUMMARY_MODEL"]] if cfg["GROQ_SUMMARY_MODEL"] else []
    models += [m for m in _groq_chat_models(keys) if m not in models]
    last = ""
    for model in models:
        r = _post_keys(
            "https://api.groq.com/openai/v1/chat/completions", keys,
            lambda k, model=model: dict(
                headers={"Authorization": f"Bearer {k}"},
                json={"model": model, "temperature": 0.2,
                      "messages": [{"role": "system", "content": SUMMARY_PROMPT},
                                   {"role": "user", "content": "Transcript:\n\n" + transcript}]}),
            tries=2)
        if r.ok:
            return r.json()["choices"][0]["message"]["content"], f"Groq ({model})"
        if r.status_code in (401, 429):
            raise RuntimeError(f"Groq: {r.status_code} {r.text[:150]}")
        last = f"{model}: {r.status_code} {r.text[:200]}"
    raise RuntimeError(last or "no Groq model available")


def _claude(transcript, cfg):
    r = _post_keys(
        "https://api.anthropic.com/v1/messages", keys_of(cfg, "ANTHROPIC_API_KEY"),
        lambda k: dict(
            headers={"x-api-key": k, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json={"model": cfg["CLAUDE_MODEL"], "max_tokens": 4000, "system": SUMMARY_PROMPT,
                  "messages": [{"role": "user", "content": "Transcript:\n\n" + transcript}]}),
        tries=2)
    r.raise_for_status()
    return "".join(b.get("text", "") for b in r.json()["content"] if b.get("type") == "text"), "Claude"


def _openai(transcript, cfg):
    r = _post_keys(
        "https://api.openai.com/v1/chat/completions", keys_of(cfg, "OPENAI_API_KEY"),
        lambda k: dict(
            headers={"Authorization": f"Bearer {k}"},
            json={"model": cfg["OPENAI_SUMMARY_MODEL"],
                  "messages": [{"role": "system", "content": SUMMARY_PROMPT},
                               {"role": "user", "content": "Transcript:\n\n" + transcript}]}),
        tries=2)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"], "OpenAI"


SUMMARISERS = {
    "gemini": ("GEMINI_API_KEY", _gemini),
    "groq": ("GROQ_API_KEY", _groq),
    "claude": ("ANTHROPIC_API_KEY", _claude),
    "openai": ("OPENAI_API_KEY", _openai),
}


def summarise(transcript, cfg):
    """Returns (notes_markdown, provider_name). Falls through to the next provider on failure,
    e.g. when Gemini's free daily limit is used up."""
    errors = []
    for name in [p.strip().lower() for p in cfg["SUMMARY_ORDER"].split(",")]:
        if name not in SUMMARISERS:
            continue
        key_name, fn = SUMMARISERS[name]
        if not cfg.get(key_name):
            continue
        try:
            return fn(transcript, cfg)
        except Exception as e:
            errors.append(f"{name}: {str(e)[:150]}")
    if not errors:
        raise RuntimeError("No key for writing notes. Add GEMINI_API_KEY to config.env")
    raise RuntimeError(" | ".join(errors))


# -------------------------------------------------------------------- app

class NotetakerApp(rumps.App):
    def __init__(self):
        super().__init__("Notetaker", title="🎙", quit_button="Quit Notetaker")
        self.cfg = load_config()
        self.notes_dir = Path(os.path.expanduser(self.cfg["NOTES_DIR"]))
        (self.notes_dir / "audio").mkdir(parents=True, exist_ok=True)
        self.rec = None
        self.busy = 0
        self.status = "Ready"
        self.toggle_requested = False
        self.labels_dirty = False
        self.focus_meeting = ""   # meetings window jumps to this when set
        self.reopen_requested = False
        self.started_up = False
        self.window_request = None   # set from any thread; shown on the main thread
        self.native = None
        self.lock = threading.Lock()

        self.hk_label = hotkey_label(self.cfg["HOTKEY"])
        self.toggle_item = rumps.MenuItem(f"Start recording   {self.hk_label}", callback=lambda _: self.toggle())
        self.status_item = rumps.MenuItem("Ready")
        items = [rumps.MenuItem("Open Notetaker", callback=self.show_meetings),
                 self.toggle_item,
                 None,
                 rumps.MenuItem("Open notes folder", callback=self.open_folder),
                 rumps.MenuItem("Transcribe an audio file…", callback=self.pick_file),
                 rumps.MenuItem("Settings…", callback=self.show_settings)]
        if FROZEN:
            self.login_item = rumps.MenuItem("Open at login", callback=self.toggle_login)
            self.login_item.state = self._is_login_item()
            items.append(self.login_item)
        items += [None, self.status_item]
        self.menu = items
        self.ui = UIServer(self, int(self.cfg["UI_PORT"] or 8765))
        self.timer = rumps.Timer(self.tick, 0.5)
        self.timer.start()
        self.hotkey_listener = None
        self.carbon = None
        self.hotkey_status = "starting"
        self.hotkey_change = self.cfg["HOTKEY"]   # registered on the first tick (main thread)

        if not (self.cfg["GROQ_API_KEY"] or self.cfg["OPENAI_API_KEY"]):
            self.request_window("settings")  # first run: ask for keys
        elif not launched_at_login():
            self.request_window("")          # opened by you: show the home page
        threading.Thread(target=self._cleanup_loop, daemon=True).start()
        if url_links is not None:
            try:
                url_links.install(self.handle_link)   # before run(), so a link that launches us still works
            except Exception as e:
                print("Could not set up notetaker:// links:", e)

    # ---- settings (called from the meetings window)
    def settings_view(self):
        def hint(name):
            keys = keys_of(self.cfg, name)
            parts = []
            for k in keys:
                h = ("…" + k[-4:]) if len(k) > 8 else "set"
                left = _cooldown.get(k, 0) - time.time()
                if left > 0:
                    h += f" (limit reached, free in ~{int(left / 60) + 1} min)"
                parts.append(h)
            return ", ".join(parts)
        view = {f"{field}_key": hint(key_name) for field, (key_name, _, _) in KEY_FIELDS.items()}
        view.update({f"{field}_count": len(keys_of(self.cfg, key_name))
                     for field, (key_name, _, _) in KEY_FIELDS.items()})
        audio_dir = self.notes_dir / "audio"
        audio_bytes = sum(f.stat().st_size for f in audio_dir.glob("*") if f.is_file()) if audio_dir.exists() else 0
        return {
            **view,
            "auto_delete_audio_days": self.cfg["AUTO_DELETE_AUDIO_DAYS"],
            "auto_delete_notes_days": self.cfg["AUTO_DELETE_NOTES_DAYS"],
            "audio_mb": round(audio_bytes / 1e6),
            "meeting_count": len(list(self.notes_dir.glob("*.md"))),
            "summary_order": self.cfg["SUMMARY_ORDER"],
            "transcribe_order": self.cfg["TRANSCRIBE_ORDER"],
            "hotkey": self.cfg["HOTKEY"],
            "notes_dir": self.cfg["NOTES_DIR"],
            "keep_audio": self.cfg["KEEP_AUDIO"].lower() in ("yes", "true", "1"),
            "hotkey_status": self.hotkey_status,
            "context": self.cfg["CONTEXT"],
            "config_path": str(CONFIG_PATH),
            "log_path": str(LOG_PATH) if FROZEN else str(APP_DIR / "notetaker.log"),
        }

    def apply_settings(self, data):
        new = dict(self.cfg)
        for field, (key_name, _, _) in KEY_FIELDS.items():
            pasted = []
            for v in re.split(r"[\s,]+", data.get(field + "_key") or ""):
                v = v.strip("\"'")
                if v.upper().startswith(key_name + "="):   # pasted the whole line by mistake
                    v = v.split("=", 1)[1]
                if v and "=" not in v:
                    pasted.append(v)
            if pasted:
                if data.get(field + "_add"):        # "Add as backup": keep the ones already saved
                    pasted = keys_of(new, key_name) + pasted
                new[key_name] = ",".join(dict.fromkeys(pasted))
                for k in pasted:
                    _cooldown.pop(k, None)
            if data.get(field + "_remove"):
                new[key_name] = ""
        valid = {"gemini", "groq", "claude", "openai"}
        order = [x for x in str(data.get("summary_order", new["SUMMARY_ORDER"])).split(",") if x in valid]
        if order:
            new["SUMMARY_ORDER"] = ",".join(dict.fromkeys(order))
        t_order = [x for x in str(data.get("transcribe_order", new["TRANSCRIBE_ORDER"])).split(",")
                   if x in ("groq", "openai")]
        if t_order:
            new["TRANSCRIBE_ORDER"] = ",".join(dict.fromkeys(t_order))
        hk = (data.get("hotkey") or new["HOTKEY"]).strip().lower().replace(" ", "")
        if not valid_hotkey(hk):
            raise ValueError("Shortcut must be one or more of ctrl, alt, cmd, shift plus one letter, e.g. ctrl+alt+r")
        new["HOTKEY"] = hk
        nd = (data.get("notes_dir") or new["NOTES_DIR"]).strip()
        Path(os.path.expanduser(nd), "audio").mkdir(parents=True, exist_ok=True)
        new["NOTES_DIR"] = nd
        new["KEEP_AUDIO"] = "yes" if data.get("keep_audio", True) else "no"
        for field, key in (("auto_delete_audio_days", "AUTO_DELETE_AUDIO_DAYS"),
                           ("auto_delete_notes_days", "AUTO_DELETE_NOTES_DAYS")):
            if field in data:
                days = str(data[field]).strip()
                new[key] = days if days.isdigit() else "0"
        if data.get("context", "").strip():
            new["CONTEXT"] = " ".join(data["context"].split())

        save_config(new)
        old_hotkey = self.cfg["HOTKEY"]
        self.cfg.update(new)
        _model_cache.clear()
        self.notes_dir = Path(os.path.expanduser(nd))
        if hk != old_hotkey:
            self.hotkey_change = hk   # re-registered on the main thread
            self.hk_label = hotkey_label(hk)
            self.labels_dirty = True
        threading.Thread(target=self.auto_cleanup, daemon=True).start()
        return self.settings_view()

    # ---- deleting
    def delete_meeting(self, note_path, recording_only=False):
        """Move a meeting's recording (and, unless recording_only, its notes) to the Trash."""
        note_path = Path(note_path)
        text = note_path.read_text(errors="replace") if note_path.exists() else ""
        m = re.search(r"<!-- audio: (.+?) -->", text)
        audio = self.notes_dir / "audio" / m.group(1).strip() if m else None
        if self.rec and audio and str(audio) == self.rec.path:
            raise RuntimeError("That recording is still in progress")
        if audio and audio.exists():
            move_to_trash(audio)
        if recording_only:
            if m:
                note_path.write_text(text.replace(m.group(0), "").rstrip() + "\n")
        else:
            move_to_trash(note_path)

    def auto_cleanup(self):
        """Apply the auto-delete settings. Everything goes to the Trash, never deleted outright."""
        try:
            now = time.time()
            audio_days = int(self.cfg.get("AUTO_DELETE_AUDIO_DAYS") or 0)
            note_days = int(self.cfg.get("AUTO_DELETE_NOTES_DAYS") or 0)
            moved = 0
            if note_days:
                for note in self.notes_dir.glob("*.md"):
                    if now - file_time(note) > note_days * 86400:
                        self.delete_meeting(note)
                        moved += 1
            if audio_days:
                for a in (self.notes_dir / "audio").glob("*"):
                    if not a.is_file() or (self.rec and str(a) == self.rec.path):
                        continue
                    if now - file_time(a) > audio_days * 86400:
                        move_to_trash(a)
                        moved += 1
            if moved:
                print(f"Auto-delete moved {moved} item(s) to the Trash")
        except Exception as e:
            print("Auto-delete error:", e)

    def _cleanup_loop(self):
        while True:
            self.auto_cleanup()
            time.sleep(6 * 3600)

    # ---- clicking the app icon again shows the Meetings window
    def _install_reopen_handler(self):
        try:
            import objc
            from AppKit import NSApplication
            delegate = NSApplication.sharedApplication().delegate()
            app = self

            def applicationShouldHandleReopen_hasVisibleWindows_(self_, sender, flag):
                app.reopen_requested = True
                return True

            objc.classAddMethods(type(delegate), [objc.selector(
                applicationShouldHandleReopen_hasVisibleWindows_,
                selector=b"applicationShouldHandleReopen:hasVisibleWindows:",
                signature=b"Z@:@Z")])
        except Exception as e:
            print("Could not set up reopen handler:", e)

    def check_keys(self):
        return check_keys(self.cfg)

    def _app_path(self):
        return str(Path(sys.executable).resolve().parents[2])  # .../Notetaker.app

    def _is_login_item(self):
        r = subprocess.run(["osascript", "-e",
                            'tell application "System Events" to get the name of every login item'],
                           capture_output=True, text=True)
        return "Notetaker" in r.stdout

    def toggle_login(self, item):
        if item.state:
            script = 'tell application "System Events" to delete login item "Notetaker"'
        else:
            script = ('tell application "System Events" to make login item at end with properties '
                      f'{{path:"{self._app_path()}", hidden:true}}')
        subprocess.run(["osascript", "-e", script], capture_output=True)
        item.state = self._is_login_item()

    # hotkey thread -> main thread
    def request_toggle(self):
        self.toggle_requested = True

    def tick(self, _):
        if not self.started_up:          # first tick: the app's delegate exists now
            self.started_up = True
            self._install_reopen_handler()
        if self.reopen_requested:
            self.reopen_requested = False
            self.show_meetings()
        if self.hotkey_change:
            spec, self.hotkey_change = self.hotkey_change, None
            self._register_hotkey(spec)
        if self.window_request is not None:
            view, self.window_request = self.window_request, None
            self._show_window(view)
        if self.toggle_requested:
            self.toggle_requested = False
            self.toggle()
        if self.labels_dirty and not self.rec:
            self.labels_dirty = False
            self.toggle_item.title = f"Start recording   {self.hk_label}"
        if self.rec and not self.rec.warned and time.time() - self.rec.started > 6 \
                and self.rec.peak < SILENT_RMS:
            self.rec.warned = True
            notify("Notetaker isn't hearing anything",
                   "Turn on Notetaker in System Settings → Privacy & Security → Microphone")
        if self.rec:
            s = int(time.time() - self.rec.started)
            self.title = f"🔴 {s // 60:02d}:{s % 60:02d}"
        elif self.busy:
            self.title = "⏳"
        else:
            self.title = "🎙"
        self.status_item.title = self.status

    def toggle(self):
        if self.rec is None:
            self.start_recording()
        else:
            self.stop_recording()

    def start_recording(self):
        stamp = datetime.datetime.now()
        path = str(self.notes_dir / "audio" / f"{stamp:%Y-%m-%d %H%M%S}.wav")
        try:
            rec = Recorder(self.cfg["INPUT_DEVICE"])
            rec.start(path)
        except Exception as e:
            notify("Notetaker – mic error", str(e)[:150])
            return
        rec.stamp = stamp
        self.rec = rec
        self.toggle_item.title = f"Stop recording   {self.hk_label}"
        self.status = "Recording…"
        sound("Tink")

    def stop_recording(self):
        rec, self.rec = self.rec, None
        duration = rec.stop()
        self.toggle_item.title = f"Start recording   {self.hk_label}"
        sound("Pop")
        if duration < 3:
            os.remove(rec.path)
            self.status = "Ready"
            return
        notify("Notetaker", "Recording saved. Writing your notes…")
        threading.Thread(target=self.process, args=(rec.path, rec.stamp, duration), daemon=True).start()

    def process(self, audio_path, stamp, duration=None):
        with self.lock:
            self.busy += 1
        try:
            def progress(msg):
                self.status = msg

            transcript, heard_by = transcribe(audio_path, self.cfg, progress)
            if not transcript:
                raise RuntimeError("No speech detected")

            # save the transcript first so nothing is lost if the summary fails
            base = f"{stamp:%Y-%m-%d %H%M}"
            note_path = self.notes_dir / f"{base} - Meeting.md"
            note_path.write_text(f"# Meeting {stamp:%d %b %Y, %H:%M}\n\n## Full transcript\n\n{transcript}\n")

            self.status = "Writing notes…"
            try:
                summary, written_by = summarise(transcript, self.cfg)
                m = re.search(r"^TITLE:\s*(.+)$", summary, re.M)
                title = m.group(1).strip() if m else "Meeting"
                summary = re.sub(r"^TITLE:.*\n?", "", summary, flags=re.M).strip()
            except Exception as e:
                title, summary, written_by = "Meeting", f"> Notes could not be written: {e}", ""

            safe_title = re.sub(r'[\\/:*?"<>|]', "", title)[:60].strip() or "Meeting"
            final_path = self.notes_dir / f"{base} - {safe_title}.md"
            mins = f" · {round(duration / 60)} min" if duration else ""
            mins += f" · {heard_by}" + (f" + {written_by}" if written_by else "")
            final_path.write_text(
                f"# {title}\n*{stamp:%d %b %Y, %H:%M}{mins}*\n\n{summary}\n\n---\n\n"
                f"## Full transcript\n\n{transcript}\n"
            )
            if final_path != note_path and note_path.exists():
                note_path.unlink()

            in_audio_dir = Path(audio_path).parent == self.notes_dir / "audio"
            keep = self.cfg["KEEP_AUDIO"].lower() in ("yes", "true", "1")
            if in_audio_dir and keep:
                with open(final_path, "a") as fh:  # lets the meetings window play it
                    fh.write(f"\n<!-- audio: {Path(audio_path).name} -->\n")
            elif in_audio_dir:
                os.remove(audio_path)

            notify("Notetaker", f"Notes ready: {title}")
            self.focus_meeting = final_path.name
            if not self.window_visible():
                self.request_window(final_path.name)
            self.status = "Ready"
        except Exception as e:
            self.status = "Last job failed – audio kept"
            notify("Notetaker – failed", f"{str(e)[:120]} (audio kept in notes/audio)")
        finally:
            with self.lock:
                self.busy -= 1

    def show_meetings(self, _=None):
        self.request_window("")

    def show_settings(self, _=None):
        self.request_window("settings")

    # ---- notetaker:// links
    def handle_link(self, url):
        action = url.split("://", 1)[-1].strip("/").split("?")[0].lower()
        print("Link:", action)
        if action in ("toggle", "record", ""):
            self.request_toggle()
        elif action == "start":
            if self.rec is None:
                self.request_toggle()
        elif action == "stop":
            if self.rec is not None:
                self.request_toggle()
        elif action in ("open", "show", "home"):
            self.request_window("")
        elif action == "settings":
            self.request_window("settings")

    # ---- the shortcut
    def _register_hotkey(self, spec):
        if self.carbon:
            self.carbon.unregister()
        if self.hotkey_listener:
            self.hotkey_listener.stop()
            self.hotkey_listener = None
        problem = "not available"
        if CarbonHotkey is not None:
            try:
                if self.carbon is None:
                    self.carbon = CarbonHotkey(self.request_toggle)
                problem = self.carbon.register(spec, MAC_KEYCODES)
            except Exception as e:
                problem = str(e)
            if problem is None:
                self.hotkey_status = "ok"
                print(f"Shortcut {spec} is active")
                return
            if problem == "taken":
                self.hotkey_status = "taken"
                print(f"Shortcut {spec} is already used by another app")
                notify("Notetaker", f"{hotkey_label(spec)} is used by another app. Pick another shortcut in Settings.")
                return
        # backup: watch key presses (needs Input Monitoring permission)
        try:
            self.hotkey_listener = start_hotkey(spec, self.request_toggle)
            self.hotkey_status = "backup"
            print(f"Shortcut {spec} in backup mode ({problem}); needs Input Monitoring")
        except Exception as e:
            self.hotkey_status = "failed"
            print("Shortcut failed:", e)

    # ---- the Meetings window
    def request_window(self, view=""):
        """Safe from any thread: the window is shown on the next tick (main thread)."""
        self.window_request = view

    def window_visible(self):
        if self.native is not None:
            return self.native.visible()
        return self.ui.window_open()

    def _show_window(self, view):
        if NativeWindow is None:
            self.ui.open_window(view)
            return
        try:
            if self.native is None:
                self.native = NativeWindow()
                self.native.show(self.ui.url + ("#" + quote(view) if view else ""))
            else:
                self.focus_meeting = view or "home"   # the page switches to it
                self.native.show(self.ui.url)
        except Exception as e:
            print("Native window failed, using the browser:", e)
            self.native = None
            globals()["NativeWindow"] = None
            self.ui.open_window(view)

    def open_folder(self, _):
        subprocess.Popen(["open", str(self.notes_dir)])

    def pick_file(self, _):
        def run():
            r = subprocess.run(
                ["osascript", "-e",
                 'POSIX path of (choose file with prompt "Pick a meeting recording" of type {"public.audio"})'],
                capture_output=True, text=True)
            path = r.stdout.strip()
            if path:
                notify("Notetaker", "Transcribing file…")
                stamp = datetime.datetime.fromtimestamp(os.path.getmtime(path))
                self.process(path, stamp)
        threading.Thread(target=run, daemon=True).start()


if __name__ == "__main__":
    NotetakerApp().run()
