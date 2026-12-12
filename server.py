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

        Some tracks freeze briefly before their listed end, others roll
        straight into the next track. Silence the transition before pausing.
        The controller restores volume once the pause holds.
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
        set sound volume to 0
        pause
        return "ended"
      end if
      return "stopped"
    end if
    set p to player position
    set remaining to {duration_s:.3f} - p
    if remaining < 0.2 then
      set sound volume to 0
      pause
      return "ended"
    end if
    if p is less than or equal to lastPos and remaining < 3 then
      set stalls to stalls + 1
      if stalls is greater than or equal to 3 then
        set sound volume to 0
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
        return proc.stdout.strip()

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
    return pState & tab & tId & tab & (pPos as string) & tab & (pDur as string) & tab & (sound volume as string)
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
        while len(parts) < 5:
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
            "volume": int(num(parts[4])),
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

    def start_track(self, uri, volume, retry=False):
        """Start a station's song from the top, in the playlist, at its volume."""
        self.ensure_running()
        self.run(
            f"""
tell application "Spotify"
  try
    set shuffling to false
    set repeating to false
  end try
  {"pause" if retry else ""}
  {"delay 0.3" if retry else ""}
  set sound volume to {int(volume)}
  play track "{uri}" in context "{PLAYLIST}"
end tell
""",
            timeout=15.0,
        )

    def resume(self, volume, fade_in, from_top=False):
        """Continue the current song (fading in mid-song), or restart it from 0:00."""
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
            self.run(
                'tell application "Spotify"\n'
                + ("set player position to 0\n" if from_top else "")
                + f"set sound volume to {int(volume)}\nplay\nend tell"
            )

    def pause_or_mute(self, volume, fade):
        """Pause (with an optional fade). If Spotify ignores the pause, mute it
        instead so the room still goes quiet. Returns "paused" or "muted"."""
        steps = 15
        fade_script = f"""
  if player state is playing then
    repeat with i from {steps - 1} to 0 by -1
      set sound volume to round ({int(volume)} * i / {steps})
      delay {FADE_OUT_S / steps}
    end repeat
  end if""" if fade else ""
        return self.run(
            f"""
tell application "Spotify"{fade_script}
{PAUSE_VERIFIED}
  if not isPaused then
    set sound volume to 0
    return "muted"
  end if
  set sound volume to {int(volume)}
  return "paused"
end tell
"""
        )

    def set_volume(self, volume):
        self.run(f'tell application "Spotify" to set sound volume to {int(volume)}')

    def seek(self, seconds):
        self.run(f'tell application "Spotify" to set player position to {seconds:.2f}')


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
        self.muted = False          # a pause was ignored, so Spotify was muted instead
        self.stalled = False        # Spotify says "playing" but the song isn't moving
        self.check_volume_until = 0.0
        self.fresh = False          # a new cue starts at zero, even if Spotify rolled ahead
        self.stall_since = None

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
            self.check_volume_until = 0.0
            i = self.cued
            self.levels[STATIONS[i]["uri"]] = value
            self._save_levels()
        try:
            # While a station is only cued, Play applies the volume; don't touch Spotify now.
            if (self.snap.get("track") == STATIONS[i]["uri"] and not self.busy
                    and not self.fresh and not self.muted and not self.end_pending):
                self.spotify.set_volume(value)
        except SpotifyError as e:
            self._fail(str(e))

    def state(self):
        with self.lock:
            snap = dict(self.snap)
            cued = self.cued
            on_station = snap["track"] == STATIONS[cued]["uri"]
            duration = STATIONS[cued]["durationMs"] / 1000.0
            position = 0.0
            if on_station and not self.fresh:
                duration = snap["duration"] or duration
                position = snap["position"]
                if snap["state"] == "playing" and not self.muted:
                    position += time.time() - self.snap_time
            if (self.fresh or self.muted) and snap["state"] != "notrunning":
                snap["state"] = "paused"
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
                "onStation": self.fresh or on_station,
                "position": position,
                "duration": duration,
                "volume": self.volume_for(cued),
                "busy": self.busy,
                "pending": self.working or not self.commands.empty(),
                "error": self.error,
                "notice": self.notice,
                "noticeId": self.notice_id,
                "walkDone": self.walk_done,
                "stalled": self.stalled,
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

    # ----- helpers -----------------------------------------------------------
    def _station(self, i=None):
        return STATIONS[self.cued if i is None else i]

    def _is_moving(self, snap=None):
        """Spotify can claim "playing" while nothing plays. Trust the clock."""
        a = snap or self._refresh()
        if a["state"] != "playing":
            return False, a
        time.sleep(0.35)
        b = self._refresh()
        moving = b["state"] == "playing" and b["track"] == a["track"] and b["position"] > a["position"] + 0.05
        return moving, b

    def _wait_moving(self, uri, timeout):
        first = None
        end = time.time() + timeout
        while time.time() < end:
            snap = self._refresh()
            if snap["track"] == uri and snap["state"] == "playing":
                if first is None:
                    first = snap["position"]
                elif snap["position"] > first + 0.2:
                    return True
            time.sleep(0.25)
        return False

    def _pause_current(self, fade=True):
        """Pause whatever is playing. Never leaves things stuck: if Spotify
        ignores the pause it is muted, and the next Play restores the volume."""
        snap = self._refresh()
        if snap["state"] != "playing":
            return
        vol = self.volume_for(self.cued) if snap["track"] == self._station()["uri"] else DEFAULT_VOLUME
        if self.spotify.pause_or_mute(vol, fade) == "muted":
            self.muted = True
            log("Spotify ignored pause; muted it instead")

    def _ready(self, i, notice=None):
        """Mark station i as next up. Nothing is loaded into Spotify until Play."""
        self.cued = i
        self.walk_done = False
        self.fresh = True
        s = self._station()
        self._set_notice(notice or f"{s['label']} ready: {s['song']}")

    def _advance_after_end(self):
        finished = self.cued
        if finished < len(STATIONS) - 1:
            nxt = STATIONS[finished + 1]
            self._ready(finished + 1, f"{STATIONS[finished]['label']} finished. {nxt['label']} is ready: {nxt['song']}")
        else:
            self.walk_done = True
            self.fresh = True
            self._set_notice("That was the last song. The walk is complete!")

    def _settle_after_end(self):
        """Keep the transition silent until Spotify stays paused across two polls."""
        vol = self.volume_for(min(self.cued + 1, len(STATIONS) - 1))
        paused_samples = 0
        for _ in range(7):
            snap = self._refresh()
            if snap["state"] == "notrunning":
                return
            if snap["state"] == "playing":
                paused_samples = 0
                if snap["volume"]:
                    self.spotify.set_volume(0)
                if self.spotify.pause_or_mute(0, fade=False) == "muted":
                    log("Spotify ignored pause at the end, retrying")
            else:
                paused_samples += 1
                if paused_samples == 2:
                    self.spotify.set_volume(vol)
                    # Spotify can drop back to zero a second after changing tracks.
                    time.sleep(1.5)
                    continue
                if paused_samples > 2:
                    if snap["volume"] == 0 and vol > 1:
                        log("Volume dropped to zero after the end, restoring it")
                        self.spotify.set_volume(vol)
                    else:
                        self.muted = False
                        return
            time.sleep(0.3)
        self.spotify.set_volume(0)
        self.muted = True
        raise SpotifyError("Spotify would not stay paused. Muted until you tap Play.")

    def _play(self):
        st = self._station()
        uri, vol = st["uri"], self.volume_for(self.cued)
        duration = st["durationMs"] / 1000.0
        snap = self._refresh()
        self.walk_done = False
        self.busy = f"Starting {st['label']}…"
        on_station = snap["track"] == uri and snap["state"] in ("paused", "playing")
        resume = on_station and not self.fresh and 2.0 < snap["position"] < duration - 3.0
        if self.fresh and snap["state"] == "playing":
            # Stop background playback before applying the new station's volume.
            self.spotify.start_track(uri, vol, retry=True)
        elif on_station:
            self.spotify.resume(vol, fade_in=resume, from_top=not resume)
        else:
            self.spotify.start_track(uri, vol)
        if not self._wait_moving(uri, 4.0):
            log(f"{st['label']} didn't start; starting it again")
            self.spotify.start_track(uri, vol, retry=True)
            if not self._wait_moving(uri, 5.0):
                raise SpotifyError("Spotify didn't start the song. Tap Play to try again.")
            if resume:
                self.spotify.seek(snap["position"])
        # Only release the cue once the correct track is actually moving.
        self.fresh = self.muted = self.stalled = False
        self.check_volume_until = time.monotonic() + 3.0

    # ----- commands ------------------------------------------------------------
    def _do(self, cmd, arg):
        if cmd == "play":
            self._play()
        elif cmd == "pause":
            self._pause_current()
        elif cmd == "toggle":
            if not self.fresh and not self.muted:
                moving, snap = self._is_moving()
                if moving and snap["track"] == self._station()["uri"]:
                    self._pause_current()
                    return
            self._play()
        elif cmd == "next":
            if self.cued < len(STATIONS) - 1:
                self._pause_current()
                self._ready(self.cued + 1)
        elif cmd == "prev":
            if self.cued > 0:
                self._pause_current()
                self._ready(self.cued - 1)
        elif cmd == "cue":
            i = int(arg)
            if 0 <= i < len(STATIONS):
                self._pause_current()
                self._ready(i)
        elif cmd == "restart":
            self._pause_current()
            if self._refresh()["track"] == self._station()["uri"]:
                self.spotify.seek(0)
            self._ready(self.cued)
        elif cmd == "seek":
            # Testing aid: jump to a point in the station's song (starts it if needed).
            st = self._station()
            if self._refresh()["track"] != st["uri"] or self.muted:
                self._play()
            self.walk_done = False
            self.fresh = False
            self.spotify.seek(max(0.0, min(float(arg), st["durationMs"] / 1000.0 - 1.0)))
        elif cmd in ("auto_end", "recover"):
            # A song ended (recover: Spotify rolled past the end without the watcher).
            self.busy = "Finishing song…"
            try:
                self._settle_after_end()
            finally:
                self._advance_after_end()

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
                self.stall_since = None
                continue
            try:
                self._watch(snap)
            except SpotifyError as e:
                self._fail(str(e), from_poll=True)

    def _watch(self, snap):
        if self.fresh:
            # Leave unrelated playback alone until the user presses Play.
            self.stalled = False
            self.stall_since = None
            return
        cued_uri = self._station()["uri"]
        prev = self.prev_snap
        on_station = snap["track"] == cued_uri
        # "Playing" but the position isn't moving: tell the phone so Play can fix it.
        if snap["state"] == "playing" and on_station and snap["position"] == prev.get("position"):
            self.stall_since = self.stall_since or time.time()
        else:
            self.stall_since = None
        self.stalled = bool(self.stall_since and time.time() - self.stall_since > 3.0)

        if snap["state"] != "playing":
            return
        if on_station:
            remaining = snap["duration"] - snap["position"]
            if snap["duration"] > 0 and remaining <= END_WATCH_S:
                self._watch_end(cued_uri, snap["duration"])
            elif (not self.muted and snap.get("volume") == 0
                  and time.monotonic() < self.check_volume_until):
                # One correction for a delayed mute. Never override a slider change.
                self.check_volume_until = 0.0
                vol = self.volume_for(self.cued)
                if vol > 1:
                    log("Volume dropped to zero just after Play, restoring it")
                    self.spotify.set_volume(vol)
        elif (prev.get("track") == cued_uri and prev.get("state") == "playing"
              and prev.get("duration", 0) - prev.get("position", 0) < 6):
            # Rolled past the end of our song into the next one.
            log("rolled past the end without the watcher; recovering")
            self.end_pending = True
            self.submit("recover")
        elif snap["track"] in URI_TO_INDEX:
            # Someone started a station from the Spotify app itself; follow along.
            self.cued = URI_TO_INDEX[snap["track"]]
        # Anything else is music someone chose in Spotify: leave it alone.

    def _watch_end(self, uri, duration):
        result = self.spotify.watch_end(uri, duration)
        log(f"end watcher: {result}")
        if result in ("ended", "rolled"):
            self.end_pending = True
            self.submit("auto_end")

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
