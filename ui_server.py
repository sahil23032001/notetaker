"""
Meetings window for Notetaker: a small local web page served only on this Mac
(127.0.0.1), protected by a random token. Lists every meeting, shows notes,
transcript and audio, and has a Record / Stop button.
"""

import json
import os
import re
import secrets
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
from urllib.parse import parse_qs, quote, unquote, urlparse

HERE = Path(__file__).resolve().parent


def _resource(name):
    """Find bundled files whether running from source or inside Notetaker.app."""
    for base in (getattr(sys, "_MEIPASS", None), os.environ.get("RESOURCEPATH"), HERE,
                 Path(sys.executable).resolve().parent.parent / "Resources"):
        if base and (Path(base) / name).is_file():
            return Path(base) / name
    raise FileNotFoundError(name)


def _free_port(preferred):
    for port in (preferred, 0):
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", port))
            p = s.getsockname()[1]
            s.close()
            return p
        except OSError:
            s.close()
    raise RuntimeError("No free port")


def parse_note(path: Path, full=False):
    text = path.read_text(errors="replace")
    m = re.search(r"^# (.+)$", text, re.M)
    title = m.group(1).strip() if m else path.stem
    when = re.search(r"^\*(.+)\*\s*$", text, re.M)
    audio = re.search(r"<!-- audio: (.+?) -->", text)
    parts = re.split(r"^## Full transcript\s*$", text, maxsplit=1, flags=re.M)
    notes = parts[0]
    notes = re.sub(r"^# .+\n", "", notes, count=1).lstrip()
    notes = re.sub(r"^\*.+\*\s*\n", "", notes, count=1)
    notes = re.sub(r"\n-{3,}\s*$", "", notes.strip()).strip()
    transcript = parts[1] if len(parts) > 1 else ""
    transcript = re.sub(r"<!-- audio: .+? -->", "", transcript).strip()

    summary = re.search(r"## Summary\s*\n+(.+?)(\n## |\Z)", notes, re.S)
    snippet = (summary.group(1) if summary else notes or transcript)
    snippet = re.sub(r"(?m)^\s*(?:[-*]\s+(?:\[[ xX]\]\s*)?|>\s*|#+\s*)", "", snippet)
    snippet = re.sub(r"\s+", " ", re.sub(r"[*`]", "", snippet)).strip()[:160]

    ds = re.match(r"(\d{4}-\d{2}-\d{2}) (\d{2})(\d{2})", path.name)
    item = {
        "id": path.name,
        "title": title,
        "when": when.group(1).strip() if when else "",
        "date": ds.group(1) if ds else time.strftime("%Y-%m-%d", time.localtime(path.stat().st_mtime)),
        "time": f"{ds.group(2)}:{ds.group(3)}" if ds else "",
        "snippet": snippet,
        "open_actions": len(re.findall(r"^- \[ \]", notes, re.M)),
    }
    if full:
        item.update(notes=notes, transcript=transcript,
                    audio=audio.group(1).strip() if audio else "")
    return item, text


class UIServer:
    def __init__(self, app, port=8765):
        self.app = app
        self.token = secrets.token_urlsafe(16)
        self.port = _free_port(port)
        self.url = f"http://127.0.0.1:{self.port}/?t={self.token}"
        self.last_poll = 0.0
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            # ---- helpers
            def _ok_token(self):
                q = parse_qs(urlparse(self.path).query)
                return secrets.compare_digest(q.get("t", [""])[0], server.token) or \
                    secrets.compare_digest(self.headers.get("X-Token", ""), server.token)

            def _json(self, obj, code=200):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _note_path(self, name):
                name = unquote(name)
                if "/" in name or "\\" in name or not name.endswith(".md"):
                    return None
                p = server.app.notes_dir / name
                return p if p.is_file() else None

            # ---- routes
            def do_GET(self):
                if not self._ok_token():
                    return self._json({"error": "forbidden"}, 403)
                u = urlparse(self.path)
                q = parse_qs(u.query)
                try:
                    if u.path == "/":
                        body = _resource("meetings.html").read_bytes()
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    elif u.path == "/api/meetings":
                        needle = q.get("q", [""])[0].strip().lower()
                        out = []
                        for p in sorted(server.app.notes_dir.glob("*.md"), reverse=True):
                            item, text = parse_note(p)
                            if needle and needle not in text.lower():
                                continue
                            out.append(item)
                        self._json(out)
                    elif u.path.startswith("/api/meeting/"):
                        p = self._note_path(u.path[len("/api/meeting/"):])
                        if not p:
                            return self._json({"error": "not found"}, 404)
                        item, _ = parse_note(p, full=True)
                        if item["audio"] and not (server.app.notes_dir / "audio" / item["audio"]).is_file():
                            item["audio"] = ""
                        self._json(item)
                    elif u.path == "/api/settings":
                        self._json(server.app.settings_view())
                    elif u.path == "/api/status":
                        a = server.app
                        server.last_poll = time.time()
                        focus, a.focus_meeting = a.focus_meeting, ""
                        self._json({
                            "focus": focus,
                            "recording": a.rec is not None,
                            "elapsed": int(time.time() - a.rec.started) if a.rec else 0,
                            "level": round(min(1.0, (a.rec.level * 12) ** 0.5), 3) if a.rec else 0,
                            "silent": bool(a.rec and time.time() - a.rec.started > 5 and a.rec.peak < 0.0005),
                            "busy": a.busy,
                            "status": a.status,
                            "hotkey": a.hk_label,
                        })
                    elif u.path.startswith("/audio/"):
                        self._audio(unquote(u.path[len("/audio/"):]))
                    else:
                        self._json({"error": "not found"}, 404)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def do_POST(self):
                if not self._ok_token():
                    return self._json({"error": "forbidden"}, 403)
                u = urlparse(self.path)
                if u.path == "/api/settings":
                    try:
                        n = int(self.headers.get("Content-Length", 0))
                        data = json.loads(self.rfile.read(n) or b"{}")
                        return self._json({"ok": True, "settings": server.app.apply_settings(data)})
                    except Exception as e:
                        return self._json({"ok": False, "error": str(e)}, 400)
                if u.path == "/api/check-keys":
                    return self._json(server.app.check_keys())
                if u.path == "/api/open-log":
                    log = server.app.settings_view()["log_path"]
                    if os.path.exists(log):
                        subprocess.Popen(["open", "-R", log])
                    return self._json({"ok": True})
                if u.path == "/api/open-shortcuts":
                    subprocess.Popen(["open", "-a", "Shortcuts"])
                    return self._json({"ok": True})
                if u.path == "/api/open-privacy":
                    subprocess.Popen(["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent"])
                    return self._json({"ok": True})
                if u.path == "/api/closed":   # the window was closed
                    server.last_poll = 0.0
                    return self._json({"ok": True})
                if u.path.startswith("/api/delete/"):
                    p = self._note_path(u.path[len("/api/delete/"):])
                    if not p:
                        return self._json({"ok": False, "error": "Meeting not found"}, 404)
                    what = parse_qs(u.query).get("what", ["all"])[0]
                    try:
                        server.app.delete_meeting(p, recording_only=(what == "audio"))
                        return self._json({"ok": True})
                    except Exception as e:
                        return self._json({"ok": False, "error": str(e)}, 500)
                if u.path == "/api/toggle":
                    server.app.request_toggle()
                    return self._json({"ok": True})
                if u.path.startswith("/api/reveal/"):
                    p = self._note_path(u.path[len("/api/reveal/"):])
                    if p:
                        subprocess.Popen(["open", "-R", str(p)])
                        return self._json({"ok": True})
                if u.path.startswith("/api/open/"):
                    p = self._note_path(u.path[len("/api/open/"):])
                    if p:
                        subprocess.Popen(["open", str(p)])
                        return self._json({"ok": True})
                self._json({"error": "not found"}, 404)

            def _audio(self, name):
                if "/" in name or "\\" in name:
                    return self._json({"error": "bad name"}, 400)
                p = server.app.notes_dir / "audio" / name
                if not p.is_file():
                    return self._json({"error": "not found"}, 404)
                size = p.stat().st_size
                start, end = 0, size - 1
                rng = self.headers.get("Range")
                m = re.match(r"bytes=(\d*)-(\d*)", rng or "")
                if m:
                    if m.group(1):
                        start = int(m.group(1))
                        end = int(m.group(2)) if m.group(2) else size - 1
                    elif m.group(2):  # suffix range
                        start = max(0, size - int(m.group(2)))
                    end = min(end, size - 1)
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                else:
                    self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(end - start + 1))
                self.end_headers()
                with open(p, "rb") as f:
                    f.seek(start)
                    left = end - start + 1
                    while left > 0:
                        chunk = f.read(min(256 * 1024, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def window_open(self):
        # Browsers slow timers in background windows to about once a minute,
        # so a window counts as open until it hasn't checked in for 75 s or says it closed.
        return time.time() - self.last_poll < 75

    def _browser(self):
        for app in ("Google Chrome", "Microsoft Edge", "Brave Browser"):
            if Path(f"/Applications/{app}.app").exists():
                return app
        return None

    def open_window(self, view=""):
        """Show the Meetings window: reuse the open one, or open a new app-style window."""
        browser = self._browser()
        if self.window_open():
            self.app.focus_meeting = view or "home"   # the open window switches / comes forward
            if browser:
                subprocess.Popen(["open", "-a", browser])
            return
        self.last_poll = time.time()   # don't open twice if asked again straight away
        url = self.url + ("#" + quote(view) if view else "")
        if browser:
            subprocess.Popen(["open", "-na", browser, "--args", f"--app={url}",
                              "--window-size=1180,780"])
        else:
            subprocess.Popen(["open", url])
