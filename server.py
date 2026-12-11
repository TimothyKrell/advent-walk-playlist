#!/usr/bin/env python3
"""Advent Walk Remote: a phone-friendly controller for Spotify on this Mac.

Runs a small web server on the local network. Open it on a phone to play,
pause, cue stations, and set volume. Spotify is driven via AppleScript, so the
Spotify desktop app must be installed and signed in on this Mac.

Only the Python standard library is used (works with the /usr/bin/python3 that
ships with macOS Command Line Tools).
"""

import json
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(ROOT, "static")
STATIONS_FILE = os.path.join(ROOT, "stations.json")
LEVELS_FILE = os.path.join(ROOT, "levels.json")
LOG_FILE = os.path.join(ROOT, "remote.log")
PORT = int(os.environ.get("PORT", "8787"))

# When a song is this close to its end, a tight watcher takes over and pauses
# it the instant the audio ends, so Spotify never rolls into the next track.
END_WATCH_S = 4.0
FADE_IN_S = 0.8
FADE_OUT_S = 1.5

with open(STATIONS_FILE, encoding="utf-8") as f:
    CONFIG = json.load(f)
STATIONS = CONFIG["stations"]
PLAYLIST = CONFIG["playlist"]
DEFAULT_VOLUME = int(CONFIG.get("defaultVolume", 70))
URI_TO_INDEX = {s["uri"]: i for i, s in enumerate(STATIONS)}


_log_lock = threading.Lock()


def log(msg):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}"
    with _log_lock:
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


class SpotifyError(Exception):
    pass


def _friendly_error(stderr):
    if "-1743" in stderr or "Not authorized" in stderr:
        return ("macOS blocked control of Spotify. Open System Settings > Privacy & "
                "Security > Automation and allow Terminal to control Spotify.")
    if "-600" in stderr or "isn't running" in stderr:
        return "Spotify isn't running. Open Spotify on the Mac."
    return stderr.strip() or "Spotify did not respond."


OTHER_DEVICE = (
    "Spotify on this Mac is playing on another device, so it can't be paused from here. "
    "In Spotify, click the devices icon (bottom right) and choose this Mac."
)

# AppleScript fragment: pause, and keep insisting until Spotify reports it.
PAUSE_VERIFIED = """
  pause
  set isPaused to false
  repeat 20 times
    delay 0.1
    if player state is not playing then
      set isPaused to true
      exit repeat
    end if
    pause
  end repeat
"""


class Spotify:
    """Thin AppleScript wrapper around the Spotify desktop app."""

    def __init__(self):
        self._watch_lock = threading.Lock()
        self._watch_proc = None

    def watch_end(self, uri, duration_s):
        """Block until the song ends, then pause it immediately.

        Spotify's reported duration runs about a second past the real end of
        the audio. At the real end the position freezes for ~0.9s before the
        next song starts, so we pause as soon as the position stops moving.
        Returns "ended", "rolled" (another song started), "stopped" (paused
        by someone else), "cancelled" or "timeout".
        """
        script = f"""
tell application "Spotify"
  set lastPos to -1
  set stalls to 0
  set p to 0
  repeat 300 times
    if (id of current track) is not "{uri}" then
      set sound volume to 0
      pause
      return "rolled"
    end if
    if player state is not playing then
      if ({duration_s:.3f} - p) < 3 then
        pause
        return "ended"
      end if
      return "stopped"
    end if
    set p to player position
    set remaining to {duration_s:.3f} - p
    if remaining < 0.2 then
      pause
      return "ended"
    end if
    if p is less than or equal to lastPos and remaining < 3 then
      set stalls to stalls + 1
      if stalls is greater than or equal to 3 then
        pause
        return "ended"
      end if
    else
      set stalls to 0
    end if
    set lastPos to p
    delay 0.03
  end repeat
  return "timeout"
end tell
"""
        try:
            proc = subprocess.Popen(
                ["osascript", "-"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True,
            )
        except OSError:
            raise SpotifyError("osascript not found. This remote only runs on a Mac.")
        with self._watch_lock:
            self._watch_proc = proc
        try:
            out, err = proc.communicate(script, timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return "timeout"
        finally:
            with self._watch_lock:
                self._watch_proc = None
        if proc.returncode != 0:
            if proc.returncode < 0:
                return "cancelled"
            raise SpotifyError(_friendly_error(err))
        return out.strip()

    def stop_watch(self):
        with self._watch_lock:
            if self._watch_proc and self._watch_proc.poll() is None:
                self._watch_proc.kill()

    def run(self, script, timeout=15.0):
        for attempt in (1, 2):
            try:
                proc = subprocess.run(
                    ["osascript", "-"], input=script, capture_output=True, text=True, timeout=timeout
                )
            except subprocess.TimeoutExpired:
                raise SpotifyError("Spotify took too long to respond.")
            except OSError:
                raise SpotifyError("osascript not found. This remote only runs on a Mac.")
            # macOS occasionally rejects the very first Apple Event of a new
            # process with -1743 even when permission is granted; retry once.
            if proc.returncode != 0 and "-1743" in proc.stderr and attempt == 1:
                log("osascript -1743, retrying once")
                time.sleep(0.5)
                continue
            break
        if proc.returncode != 0:
            log(f"osascript error: {proc.stderr.strip()}")
            raise SpotifyError(_friendly_error(proc.stderr))
        out = proc.stdout.strip()
        if out == "stuck":
            raise SpotifyError(OTHER_DEVICE)
        return out

    def status(self):
        out = self.run(
            """
if application "Spotify" is running then
  tell application "Spotify"
    set pState to player state as string
    set tId to ""
    set pPos to 0
    set pDur to 0
    try
      set tId to id of current track
      set pDur to duration of current track
      set pPos to player position
    end try
    return pState & tab & tId & tab & (pPos as string) & tab & (pDur as string)
  end tell
else
  return "notrunning"
end if
""",
            timeout=5.0,
        )
        if out == "notrunning":
            return {"state": "notrunning", "track": "", "position": 0.0, "duration": 0.0}
        parts = out.split("\t")
        while len(parts) < 4:
            parts.append("0")

        def num(s):
            try:
                return float(s.replace(",", "."))
            except ValueError:
                return 0.0

        return {
            "state": parts[0],
            "track": parts[1],
            "position": num(parts[2]),
            "duration": num(parts[3]) / 1000.0,
        }

    def ensure_running(self):
        if self.status()["state"] != "notrunning":
            return
        subprocess.run(["open", "-g", "-a", "Spotify"])
        for _ in range(60):
            time.sleep(0.5)
            if self.status()["state"] != "notrunning":
                time.sleep(2.5)  # give it a moment to finish starting up
                return
        raise SpotifyError("Spotify didn't open. Open it on the Mac and try again.")

    def load_paused(self, uri, volume):
        """Silently load a track at 0:00, paused, then restore the volume.

        If Spotify refuses to pause, the volume stays at 0 so nothing is heard.
        """
        self.ensure_running()
        self.run(
            f"""
tell application "Spotify"
  try
    set shuffling to false
    set repeating to false
  end try
  set sound volume to 0
  play track "{uri}" in context "{PLAYLIST}"
  repeat 80 times
    set isReady to false
    try
      if (id of current track) is "{uri}" and player state is playing then set isReady to true
    end try
    if isReady then exit repeat
    delay 0.05
  end repeat
  delay 0.25
{PAUSE_VERIFIED}
  if not isPaused then return "stuck"
  set player position to 0
  delay 0.2
{PAUSE_VERIFIED}
  if not isPaused then return "stuck"
  repeat 8 times
    if player position < 0.15 then exit repeat
    set player position to 0
    delay 0.15
  end repeat
  set sound volume to {int(volume)}
  return "ok"
end tell
""",
            timeout=15.0,
        )

    def play(self, volume, fade_in):
        if fade_in:
            steps = 12
            self.run(
                f"""
tell application "Spotify"
  set sound volume to 0
  play
  repeat with i from 1 to {steps}
    delay {FADE_IN_S / steps}
    set sound volume to round ({int(volume)} * i / {steps})
  end repeat
end tell
"""
            )
        else:
            # Starting a song from the top: make sure it really starts at 0:00.
            self.run(
                f'tell application "Spotify"\nset player position to 0\n'
                f'set sound volume to {int(volume)}\nplay\nend tell'
            )

    def fade_out_and_pause(self, volume):
        steps = 15
        self.run(
            f"""
tell application "Spotify"
  if player state is playing then
    repeat with i from {steps - 1} to 0 by -1
      set sound volume to round ({int(volume)} * i / {steps})
      delay {FADE_OUT_S / steps}
    end repeat
  end if
{PAUSE_VERIFIED}
  if not isPaused then return "stuck"
  set sound volume to {int(volume)}
  return "ok"
end tell
"""
        )

    def pause_now(self):
        self.run(
            f"""
tell application "Spotify"
{PAUSE_VERIFIED}
  if not isPaused then
    set sound volume to 0
    return "stuck"
  end if
  return "ok"
end tell
"""
        )

    def set_volume(self, volume):
        self.run(f'tell application "Spotify" to set sound volume to {int(volume)}')

    def seek(self, seconds):
        self.run(f'tell application "Spotify" to set player position to {seconds:.2f}')

    def silence_and_rewind(self, volume):
        self.run(
            f"""
tell application "Spotify"
  set sound volume to 0
{PAUSE_VERIFIED}
  if not isPaused then return "stuck"
  set player position to 0
  set sound volume to {int(volume)}
  return "ok"
end tell
"""
        )


class Controller:
    def __init__(self):
        self.spotify = Spotify()
        self.lock = threading.RLock()
        self.commands = queue.Queue()
        self.cued = 0
        self.levels = self._load_levels()
        self.snap = {"state": "unknown", "track": "", "position": 0.0, "duration": 0.0}
        self.snap_time = time.time()
        self.prev_snap = dict(self.snap)
        self.busy = None
        self.error = None
        self.error_from_poll = False
        self.notice = None
        self.notice_id = 0
        self.end_pending = False
        self.working = False
        self.walk_done = False

    # ----- persistence -------------------------------------------------
    def _load_levels(self):
        try:
            with open(LEVELS_FILE, encoding="utf-8") as f:
                data = json.load(f)
            return {k: int(v) for k, v in data.items() if k in URI_TO_INDEX}
        except (OSError, ValueError):
            return {}

    def _save_levels(self):
        tmp = LEVELS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.levels, f, indent=2)
        os.replace(tmp, LEVELS_FILE)

    def volume_for(self, i):
        return self.levels.get(STATIONS[i]["uri"], DEFAULT_VOLUME)

    # ----- public API ----------------------------------------------------
    def submit(self, cmd, arg=None):
        log(f"command: {cmd}" + ("" if arg is None else f" {arg}"))
        self.spotify.stop_watch()  # a user command takes over from the end-of-song watcher
        self.commands.put((cmd, arg))

    def set_volume(self, value):
        """Volume is applied immediately (not queued) so the slider feels live."""
        value = max(0, min(100, int(round(value))))
        with self.lock:
            i = self.cued
            self.levels[STATIONS[i]["uri"]] = value
            self._save_levels()
        try:
            if self.snap.get("track") == STATIONS[i]["uri"] and not self.busy:
                self.spotify.set_volume(value)
        except SpotifyError as e:
            self._fail(str(e))

    def state(self):
        with self.lock:
            snap = dict(self.snap)
            cued = self.cued
            on_station = snap["track"] == STATIONS[cued]["uri"]
            position = snap["position"] if on_station else 0.0
            if on_station and snap["state"] == "playing":
                position += time.time() - self.snap_time
            return {
                "title": CONFIG.get("title", "Advent Walk"),
                "stations": [
                    {
                        "label": s["label"],
                        "name": s["name"],
                        "song": s["song"],
                        "artist": s["artist"],
                        "art": s["art"],
                        "duration": s["durationMs"] / 1000.0,
                        "volume": self.volume_for(i),
                    }
                    for i, s in enumerate(STATIONS)
                ],
                "cued": cued,
                "spotify": snap["state"],
                "onStation": on_station,
                "position": position,
                "duration": snap["duration"] if on_station and snap["duration"] else STATIONS[cued]["durationMs"] / 1000.0,
                "volume": self.volume_for(cued),
                "busy": self.busy,
                "pending": self.working or not self.commands.empty(),
                "error": self.error,
                "notice": self.notice,
                "noticeId": self.notice_id,
                "walkDone": self.walk_done,
            }

    # ----- worker ----------------------------------------------------------
    def _fail(self, message, from_poll=False):
        if message != self.error:
            log(f"error: {message}")
        self.error = message
        self.error_from_poll = from_poll

    def _set_notice(self, text):
        self.notice = text
        self.notice_id += 1

    def _refresh(self):
        snap = self.spotify.status()
        with self.lock:
            self.prev_snap = self.snap
            self.snap = snap
            self.snap_time = time.time()
        return snap

    def _stop_current(self):
        snap = self._refresh()
        if snap["state"] == "playing":
            on_station = snap["track"] == STATIONS[self.cued]["uri"]
            vol = self.volume_for(self.cued) if on_station else DEFAULT_VOLUME
            self.spotify.fade_out_and_pause(vol)

    def _load(self, i, note=True):
        self.busy = f"Getting {STATIONS[i]['label']} ready…"
        self.cued = i
        self.walk_done = False
        self.spotify.load_paused(STATIONS[i]["uri"], self.volume_for(i))
        self._refresh()
        if note:
            s = STATIONS[i]
            self._set_notice(f"{s['label']} ready: {s['song']}")

    def _do(self, cmd, arg):
        if cmd == "play":
            snap = self._refresh()
            uri = STATIONS[self.cued]["uri"]
            if snap["state"] == "playing" and snap["track"] == uri:
                return
            if snap["track"] != uri or snap["state"] not in ("paused", "playing"):
                self._load(self.cued, note=False)
                snap = self.snap
            resume_mid_song = snap["position"] > 2.0
            self.busy = None
            self.walk_done = False
            self.spotify.play(self.volume_for(self.cued), fade_in=resume_mid_song)
        elif cmd == "pause":
            self._stop_current()
        elif cmd == "toggle":
            snap = self._refresh()
            if snap["state"] == "playing":
                self._stop_current()
            else:
                self._do("play", None)
        elif cmd == "next":
            if self.cued < len(STATIONS) - 1:
                self._stop_current()
                self._load(self.cued + 1)
        elif cmd == "prev":
            if self.cued > 0:
                self._stop_current()
                self._load(self.cued - 1)
        elif cmd == "restart":
            self._stop_current()
            self._load(self.cued)
        elif cmd == "seek":
            # Testing aid: jump to a point in the cued station's song.
            snap = self._refresh()
            if snap["track"] != STATIONS[self.cued]["uri"]:
                self._load(self.cued, note=False)
            duration = STATIONS[self.cued]["durationMs"] / 1000.0
            self.walk_done = False
            self.spotify.seek(max(0.0, min(float(arg), duration - 1.0)))
        elif cmd == "cue":
            i = int(arg)
            if 0 <= i < len(STATIONS):
                self._stop_current()
                self._load(i)
        elif cmd == "auto_end":
            finished = self.cued
            self.spotify.pause_now()
            self._refresh()
            if finished < len(STATIONS) - 1:
                self._load(finished + 1, note=False)
                nxt = STATIONS[finished + 1]
                self._set_notice(
                    f"{STATIONS[finished]['label']} finished. {nxt['label']} is ready: {nxt['song']}"
                )
            else:
                self.spotify.silence_and_rewind(self.volume_for(finished))
                self.walk_done = True
                self._set_notice("That was the last song. The walk is complete!")
        elif cmd == "recover":
            # Spotify slipped into another track. Silence it and treat that
            # track as cued (or re-cue the next station if it isn't ours).
            i = arg
            if i is None:
                if self.cued < len(STATIONS) - 1:
                    self._load(self.cued + 1)
                else:
                    self.spotify.pause_now()
                    self.walk_done = True
            else:
                self.cued = i
                self.spotify.silence_and_rewind(self.volume_for(i))
                self._set_notice(f"{STATIONS[i]['label']} ready: {STATIONS[i]['song']}")

    def worker(self):
        while True:
            cmd, arg = self.commands.get()
            self.working = True
            try:
                self._do(cmd, arg)
                self.error = None
            except SpotifyError as e:
                self._fail(str(e))
            except Exception as e:  # keep the worker alive no matter what
                self._fail(f"Unexpected error: {e}")
            finally:
                self.busy = None
                try:
                    self._refresh()
                except SpotifyError:
                    pass
                if cmd == "auto_end" or cmd == "recover":
                    self.end_pending = False
                self.working = False

    # ----- poller -----------------------------------------------------------
    def poller(self):
        while True:
            playing = self.snap.get("state") == "playing"
            time.sleep(0.25 if playing else 0.75)
            try:
                snap = self._refresh()
                if self.error and self.error_from_poll:
                    self.error = None
            except SpotifyError as e:
                self._fail(str(e), from_poll=True)
                continue
            if self.working or self.busy or not self.commands.empty() or self.end_pending:
                continue
            self._watch(snap)

    def _watch(self, snap):
        cued_uri = STATIONS[self.cued]["uri"]
        prev = self.prev_snap
        if snap["state"] == "playing":
            if snap["track"] == cued_uri:
                remaining = snap["duration"] - snap["position"]
                if snap["duration"] > 0 and remaining <= END_WATCH_S:
                    self._watch_end(cued_uri, snap["duration"])
            elif prev.get("track") == cued_uri and prev.get("state") == "playing":
                # Rolled past the end of our song into something else.
                log("rolled past the end without the watcher; recovering")
                self.end_pending = True
                self.submit("recover", URI_TO_INDEX.get(snap["track"]))
        elif snap["track"] in URI_TO_INDEX and snap["track"] != cued_uri:
            # Someone picked a station in the Spotify app itself; follow along.
            self.cued = URI_TO_INDEX[snap["track"]]

    def _watch_end(self, uri, duration):
        try:
            result = self.spotify.watch_end(uri, duration)
        except SpotifyError as e:
            self._fail(str(e), from_poll=True)
            return
        log(f"end watcher: {result}")
        if result == "ended":
            self.end_pending = True
            self.submit("auto_end")
        elif result == "rolled":
            self.end_pending = True
            try:
                self._refresh()
            except SpotifyError:
                pass
            self.submit("recover", URI_TO_INDEX.get(self.snap.get("track")))

    def adopt_current(self):
        """On startup, if Spotify is already on one of our tracks, start from it."""
        try:
            snap = self._refresh()
        except SpotifyError as e:
            self._fail(str(e), from_poll=True)
            return
        if snap["track"] in URI_TO_INDEX:
            self.cued = URI_TO_INDEX[snap["track"]]


# ----- networking helpers ------------------------------------------------------

def _cmd(args):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def connect_urls():
    """Addresses a phone can use to reach this Mac, best first."""
    primary = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        primary = s.getsockname()[0]
        s.close()
    except OSError:
        pass
    ips = re.findall(r"inet (\d+\.\d+\.\d+\.\d+)", _cmd(["ifconfig"]))
    lan, tailnet = [], []
    for ip in ips:
        a, b = (int(x) for x in ip.split(".")[:2])
        if ip.startswith("127.") or ip.startswith("169.254."):
            continue
        if a == 100 and 64 <= b <= 127:
            tailnet.append(ip)
        else:
            lan.append(ip)
    if primary in lan:
        lan.remove(primary)
        lan.insert(0, primary)
    urls = [{"url": f"http://{ip}:{PORT}/", "kind": "Wi-Fi / local network"} for ip in lan]
    host = _cmd(["scutil", "--get", "LocalHostName"])
    if host:
        urls.append({"url": f"http://{host}.local:{PORT}/", "kind": "Local name (backup)"})
    urls += [{"url": f"http://{ip}:{PORT}/", "kind": "Tailscale"} for ip in tailnet]
    return urls


# ----- HTTP --------------------------------------------------------------------

CONTROLLER = Controller()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=STATIC_DIR, **kwargs)

    def log_message(self, fmt, *args):
        pass

    def end_headers(self):
        path = urlparse(self.path).path
        if path.startswith("/api/") or path.endswith(".html") or path in ("/", "/connect"):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/state":
            return self._json(CONTROLLER.state())
        if path == "/api/urls":
            return self._json({"urls": connect_urls(), "port": PORT})
        if path == "/connect":
            self.path = "/connect.html"
        return super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        except ValueError:
            body = {}
        name = path[len("/api/"):] if path.startswith("/api/") else ""
        if name == "volume":
            CONTROLLER.set_volume(float(body.get("value", DEFAULT_VOLUME)))
        elif name in ("play", "pause", "toggle", "next", "prev", "restart"):
            CONTROLLER.submit(name)
        elif name == "cue":
            CONTROLLER.submit("cue", int(body.get("index", 0)))
        elif name == "seek":
            CONTROLLER.submit("seek", float(body.get("position", 0)))
        else:
            return self._json({"error": "unknown command"}, 404)
        return self._json(CONTROLLER.state())


def main():
    try:
        server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    except OSError:
        print(f"\nPort {PORT} is busy. Is Advent Walk Remote already running?")
        print(f"Open http://localhost:{PORT}/connect to check.\n")
        if "--no-browser" not in sys.argv:
            subprocess.run(["open", f"http://localhost:{PORT}/connect"])
        sys.exit(1)

    log(f"server started on port {PORT}")
    CONTROLLER.adopt_current()
    threading.Thread(target=CONTROLLER.worker, daemon=True).start()
    threading.Thread(target=CONTROLLER.poller, daemon=True).start()

    print("\n  Advent Walk Remote is running.\n")
    for u in connect_urls():
        print(f"    {u['url']:<38} {u['kind']}")
    print(f"\n  Scan the QR code at http://localhost:{PORT}/connect with your phone.")
    print("  Keep this window open during the walk. Press Ctrl+C to stop.\n")
    if CONTROLLER.error:
        print(f"  ! {CONTROLLER.error}\n")
    if "--no-browser" not in sys.argv:
        subprocess.run(["open", f"http://localhost:{PORT}/connect"])
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
