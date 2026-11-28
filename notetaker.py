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
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import requests
import rumps
import sounddevice as sd
import soundfile as sf
from pynput import keyboard

from ui_server import UIServer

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
    "HOTKEY": "ctrl+alt+r",
    "INPUT_DEVICE": "",                        # blank = system default mic
    "UI_PORT": "8765",                         # local meetings window
    "CONTEXT": (
        "Work meeting in India about tenders and procurement at a municipal "
        "corporation. Speakers may mix English, Hindi and Marathi. Common terms: "
        "NIT, RFP, BOQ, EMD, PBG, L1, H1, QCBS, GeM, CPPP, GFR, CVC, corrigendum, "
        "pre-bid meeting, technical bid, financial bid, Nagpur Municipal Corporation, Scribe."
    ),
}


SETTINGS_KEYS = ["GROQ_API_KEY", "GEMINI_API_KEY", "SUMMARY_ORDER", "TRANSCRIBE_ORDER", "OPENAI_API_KEY",
                 "ANTHROPIC_API_KEY", "HOTKEY", "NOTES_DIR", "KEEP_AUDIO", "INPUT_DEVICE", "CONTEXT"]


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
        key = cfg.get(key_name, "")
        if not key:
            out[field] = "missing"
            continue
        try:
            r = requests.get(url, headers=headers(key), timeout=15)
            out[field] = "ok" if r.ok else (
                "wrong key" if r.status_code in (400, 401, 403) else f"error {r.status_code}")
        except Exception as e:
            out[field] = f"no connection ({type(e).__name__})"
    return out


# ------------------------------------------------------------- small helpers

def notify(title, text):
    """Mac notification via AppleScript (works without an app bundle)."""
    safe = lambda s: s.replace("\\", "").replace('"', "'")
    subprocess.Popen(["osascript", "-e",
                      f'display notification "{safe(text)}" with title "{safe(title)}"'])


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


def _post_with_retry(url, tries=4, **kw):
    """POST, waiting and retrying on rate limits (429) and server hiccups."""
    for attempt in range(tries):
        r = requests.post(url, timeout=600, **kw)
        if r.status_code in (429, 500, 502, 503, 504) and attempt < tries - 1:
            wait = r.headers.get("retry-after")
            try:
                wait = float(wait)
            except (TypeError, ValueError):
                wait = 10 * (attempt + 1)
            time.sleep(min(wait, 90))
            continue
        return r
    return r


def _whisper_style(path, url, key, models, cfg):
    """Groq and OpenAI share the same transcription API shape."""
    last = ""
    for model in models:
        with open(path, "rb") as fh:
            data = fh.read()
        r = _post_with_retry(
            url,
            headers={"Authorization": f"Bearer {key}"},
            files={"file": (Path(path).name, data)},
            data={"model": model, "prompt": cfg["CONTEXT"], "response_format": "json"},
        )
        if r.ok:
            return r.json().get("text", "").strip()
        if r.status_code in (401, 403):
            raise RuntimeError(f"Key rejected ({url.split('/')[2]}): {r.text[:150]}")
        last = f"{model}: {r.status_code} {r.text[:200]}"
    raise RuntimeError(last)


def _transcribe_chunk(path, cfg):
    errors = []
    for provider in [p.strip().lower() for p in cfg["TRANSCRIBE_ORDER"].split(",")]:
        try:
            if provider == "groq" and cfg["GROQ_API_KEY"]:
                return _whisper_style(
                    path, "https://api.groq.com/openai/v1/audio/transcriptions",
                    cfg["GROQ_API_KEY"],
                    [cfg["GROQ_TRANSCRIBE_MODEL"], "whisper-large-v3", "whisper-large-v3-turbo"], cfg), "Groq"
            if provider == "openai" and cfg["OPENAI_API_KEY"]:
                return _whisper_style(
                    path, "https://api.openai.com/v1/audio/transcriptions",
                    cfg["OPENAI_API_KEY"],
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
    parts, used = [], set()
    with sf.SoundFile(path) as f:
        n = max(1, math.ceil(f.frames / chunk_frames))
        for i in range(n):
            data = f.read(chunk_frames, dtype="int16")
            if len(data) == 0:
                break
            if data.ndim > 1:
                data = data.mean(axis=1).astype("int16")
            tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False).name
            try:
                sf.write(tmp, data, rate, subtype="PCM_16")
                progress(f"Transcribing part {i + 1}/{n}…")
                text, who = _transcribe_chunk(tmp, cfg)
                parts.append(text)
                used.add(who)
            finally:
                os.remove(tmp)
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


def _gemini_models(key):
    """Newest text Flash models first, so model renames don't break the app."""
    if "gemini" in _model_cache:
        return _model_cache["gemini"]
    r = requests.get("https://generativelanguage.googleapis.com/v1beta/models",
                     headers={"x-goog-api-key": key}, params={"pageSize": 200}, timeout=30)
    r.raise_for_status()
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
    key = cfg["GEMINI_API_KEY"]
    models = [cfg["GEMINI_MODEL"]] if cfg["GEMINI_MODEL"] else []
    try:
        models += [m for m in _gemini_models(key) if m not in models]
    except Exception:
        if not models:
            raise
    last = ""
    for model in models:
        r = _post_with_retry(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            tries=2,
            headers={"x-goog-api-key": key, "content-type": "application/json"},
            json={"systemInstruction": {"parts": [{"text": SUMMARY_PROMPT}]},
                  "contents": [{"role": "user", "parts": [{"text": "Transcript:\n\n" + transcript}]}]},
        )
        if r.ok:
            cands = r.json().get("candidates", [])
            text = "".join(p.get("text", "") for c in cands[:1]
                           for p in c.get("content", {}).get("parts", []) if not p.get("thought"))
            if text.strip():
                return text, f"Gemini ({model})"
            last = f"{model}: empty reply"
            continue
        if r.status_code in (401, 403):
            raise RuntimeError("Gemini key rejected: " + r.text[:150])
        last = f"{model}: {r.status_code} {r.text[:200]}"
    raise RuntimeError(last or "no Gemini model available")


def _groq_chat_models(key):
    if "groq" in _model_cache:
        return _model_cache["groq"]
    r = requests.get("https://api.groq.com/openai/v1/models",
                     headers={"Authorization": f"Bearer {key}"}, timeout=30)
    r.raise_for_status()
    ids = [m["id"] for m in r.json().get("data", []) if m.get("active", True)]
    ids = [i for i in ids if not any(x in i for x in
                                     ("whisper", "tts", "guard", "playai", "orpheus", "distil", "compound", "prompt"))]
    prefer = ("gpt-oss-120b", "llama-4-maverick", "kimi-k2", "llama-3.3-70b", "qwen3-32b", "70b", "gpt-oss-20b")
    ranked = [i for p in prefer for i in ids if p in i]
    ranked = list(dict.fromkeys(ranked + ids))
    _model_cache["groq"] = ranked[:4]
    return _model_cache["groq"]


def _groq(transcript, cfg):
    key = cfg["GROQ_API_KEY"]
    models = [cfg["GROQ_SUMMARY_MODEL"]] if cfg["GROQ_SUMMARY_MODEL"] else []
    models += [m for m in _groq_chat_models(key) if m not in models]
    last = ""
    for model in models:
        r = _post_with_retry(
            "https://api.groq.com/openai/v1/chat/completions", tries=2,
            headers={"Authorization": f"Bearer {key}"},
            json={"model": model, "temperature": 0.2,
                  "messages": [{"role": "system", "content": SUMMARY_PROMPT},
                               {"role": "user", "content": "Transcript:\n\n" + transcript}]},
        )
        if r.ok:
            return r.json()["choices"][0]["message"]["content"], f"Groq ({model})"
        last = f"{model}: {r.status_code} {r.text[:200]}"
    raise RuntimeError(last)


def _claude(transcript, cfg):
    r = _post_with_retry(
        "https://api.anthropic.com/v1/messages", tries=2,
        headers={"x-api-key": cfg["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01",
                 "content-type": "application/json"},
        json={"model": cfg["CLAUDE_MODEL"], "max_tokens": 4000, "system": SUMMARY_PROMPT,
              "messages": [{"role": "user", "content": "Transcript:\n\n" + transcript}]},
    )
    r.raise_for_status()
    return "".join(b.get("text", "") for b in r.json()["content"] if b.get("type") == "text"), "Claude"


def _openai(transcript, cfg):
    r = _post_with_retry(
        "https://api.openai.com/v1/chat/completions", tries=2,
        headers={"Authorization": f"Bearer {cfg['OPENAI_API_KEY']}"},
        json={"model": cfg["OPENAI_SUMMARY_MODEL"],
              "messages": [{"role": "system", "content": SUMMARY_PROMPT},
                           {"role": "user", "content": "Transcript:\n\n" + transcript}]},
    )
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
        self.lock = threading.Lock()

        self.hk_label = hotkey_label(self.cfg["HOTKEY"])
        self.toggle_item = rumps.MenuItem(f"Start recording   {self.hk_label}", callback=lambda _: self.toggle())
        self.status_item = rumps.MenuItem("Ready")
        items = [self.toggle_item,
                 rumps.MenuItem("Show meetings", callback=self.show_meetings),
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
        self.hotkey_listener = start_hotkey(self.cfg["HOTKEY"], self.request_toggle)

        if not (self.cfg["GROQ_API_KEY"] or self.cfg["OPENAI_API_KEY"]):
            self.ui.open_window("settings")  # first run: ask for keys

    # ---- settings (called from the meetings window)
    def settings_view(self):
        def hint(k):
            v = self.cfg.get(k, "")
            return ("…" + v[-4:]) if len(v) > 8 else ("set" if v else "")
        view = {f"{field}_key": hint(key_name) for field, (key_name, _, _) in KEY_FIELDS.items()}
        return {
            **view,
            "summary_order": self.cfg["SUMMARY_ORDER"],
            "transcribe_order": self.cfg["TRANSCRIBE_ORDER"],
            "hotkey": self.cfg["HOTKEY"],
            "notes_dir": self.cfg["NOTES_DIR"],
            "keep_audio": self.cfg["KEEP_AUDIO"].lower() in ("yes", "true", "1"),
            "context": self.cfg["CONTEXT"],
            "config_path": str(CONFIG_PATH),
            "log_path": str(LOG_PATH) if FROZEN else str(APP_DIR / "notetaker.log"),
        }

    def apply_settings(self, data):
        new = dict(self.cfg)
        for field, (key_name, _, _) in KEY_FIELDS.items():
            v = re.sub(r"\s+", "", data.get(field + "_key") or "").strip("\"'")
            if v.upper().startswith(key_name + "="):   # pasted the whole line by mistake
                v = v.split("=", 1)[1]
            if v:  # blank = keep current key
                new[key_name] = v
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
        if data.get("context", "").strip():
            new["CONTEXT"] = " ".join(data["context"].split())

        save_config(new)
        old_hotkey = self.cfg["HOTKEY"]
        self.cfg.update(new)
        _model_cache.clear()
        self.notes_dir = Path(os.path.expanduser(nd))
        if hk != old_hotkey:
            self.hotkey_listener.stop()
            self.hotkey_listener = start_hotkey(hk, self.request_toggle)
            self.hk_label = hotkey_label(hk)
            self.labels_dirty = True
        return self.settings_view()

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
        if self.toggle_requested:
            self.toggle_requested = False
            self.toggle()
        if self.labels_dirty and not self.rec:
            self.labels_dirty = False
            self.toggle_item.title = f"Start recording   {self.hk_label}"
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
            if not self.ui.window_open():
                self.ui.open_window(final_path.name)
            self.status = "Ready"
        except Exception as e:
            self.status = "Last job failed – audio kept"
            notify("Notetaker – failed", f"{str(e)[:120]} (audio kept in notes/audio)")
        finally:
            with self.lock:
                self.busy -= 1

    def show_meetings(self, _=None):
        self.ui.open_window()

    def show_settings(self, _=None):
        self.ui.open_window("settings")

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
