<img src="assets/icon.svg" width="64" height="64" alt="">

# Advent Walk Remote

A phone remote for the Advent Walk playlist, playing through Spotify on a Mac.

- **Play / Pause** with a gentle fade.
- **Next / Back** get the next station's song ready *without* playing it.
- **Every song stops by itself** when it ends, and the next station is cued up.
- **Big volume controls**, and each station remembers its own volume.
- Tap any station in the list to jump to it (tap twice while music is playing).

## On the day — setup (about 2 minutes)

You need a Mac with the **Spotify app** installed and signed in, and speakers
plugged in.

1. **First time only**, open Terminal on the Mac and run:

   ```bash
   git clone https://github.com/TimothyKrell/advent-walk-playlist.git ~/advent-walk-playlist
   ```

   If macOS offers to install the "command line developer tools", click
   **Install**, wait for it to finish, then run the command again.

   If it has been set up before, update it instead:

   ```bash
   cd ~/advent-walk-playlist && git pull
   ```

2. In Finder, open the `advent-walk-playlist` folder in your home folder and
   double-click **Start Advent Walk Remote.command**.
   - A Terminal window opens. Leave it open.
   - The first time, macOS asks whether **Terminal may control Spotify**.
     Click **Allow**.
   - A browser page opens with a QR code.
3. On your phone, join the **same Wi-Fi** as the Mac and scan the QR code.
4. On iPhone, tap **Share → Add to Home Screen** for a full-screen app.

To stop, close the Terminal window (or press Ctrl+C in it).

## Before the event checklist

- In Spotify on the Mac, go to **Settings → Playback**:
  - turn **Crossfade** off,
  - turn **Autoplay** off.
- Set the Mac's volume high (around 80–100%) and set overall loudness on the
  speakers. The remote controls Spotify's own volume on top of that.
- Spotify Premium: open the playlist and turn on **Download**, so the music
  keeps playing even if the internet outside is unreliable.
- If the Mac is a laptop, keep it plugged in with the lid **open**. The remote
  keeps it from sleeping while it runs.
- During a rehearsal, set each station's volume on your phone. The remote
  saves those levels on that Mac in `levels.json`.
- **Right before the walk:** quit Spotify on the Mac (⌘Q) and open it again, so
  it starts fresh. Close the Spotify app on phones, so no phone is acting as a
  Spotify remote at the same time.
- Do a full run-through with the remote. The test tools switch at the bottom of
  the phone page lets you drag through songs to check endings quickly.
- After the walk, **quit the remote** (close its Terminal window) before playing
  other music. It is built to keep Spotify on the walk playlist.

## If the phone can't connect

- Check that both devices are on the same Wi-Fi. Many guest networks block
  phones from reaching other devices.
- **Easiest fix outdoors:** turn on your phone's **Personal Hotspot** and join
  it from the Mac. Then reload the QR page on the Mac and scan again.
- The QR page lists other addresses to try, including the `.local` name and
  Tailscale (works from anywhere if both devices are on Tailscale).
- If macOS asks to allow incoming connections for Python, click **Allow**.

## If Spotify won't respond

- **The phone says "Stuck – tap Play" or "Spotify didn't start":** tap Play
  once and wait a few seconds. The remote starts the song again by itself. If
  it still won't start, quit and reopen Spotify on the Mac, then tap Play.
- **No sound but the remote says Playing:** check that Spotify on the Mac is
  playing on the Mac itself, not another device (devices icon, bottom right of
  the Spotify window).
- macOS may have blocked control of Spotify. Go to **System Settings →
  Privacy & Security → Automation → Terminal** and turn on **Spotify**.
- Make sure Spotify is signed in and can play the playlist by hand.
- `remote.log` in this folder records every command and error.

## Changing stations or songs

Edit `stations.json`. Update the title and playlist URI, then set each station's
label, name, song, artist, duration in milliseconds (`durationMs`), artwork
path, and Spotify track URI. In the Spotify app, right-click a song and choose
**Share → Copy Song Link**. The ID after `/track/` goes in `spotify:track:<id>`.
Artwork lives in `static/art/`.

## How it works

`server.py` is a small web server (Python standard library only, so it runs
with the `python3` that macOS provides). It controls the Spotify desktop app
through AppleScript and checks playback several times a second.

In the last few seconds of a song, the remote watches for the position to
stop moving, the track to change, or the song to reach its listed end. It
silences the transition, checks that Spotify stays paused, then restores and
checks the volume. Spotify may already show the next title. The remote never
starts a song to preload it.

**Ready** means the next Play starts that station at 0:00 at its saved volume.
Only a mid-song pause or an intentional seek sets a position to resume from.
While a station is ready, playing other music in Spotify leaves the cue alone.

Play checks that the requested song's position advances. If it doesn't, the
remote retries once. The phone disables the button during this check so a
second tap can't immediately pause the song. For the first three seconds after
startup, the remote can correct an unexpected drop to zero once. Changing the
remote's volume cancels that check. If Spotify repeatedly ignores a pause, the
remote keeps it muted until Play.

Run `python3 -m unittest -v` to check playback logic with simulated Spotify
responses. This works without a Mac and leaves saved volumes alone. Before an
event, also rehearse on the playback Mac with the actual playlist. Verify that
each song stops, the next station stays ready at 0:00 during the break, and
the closing song leaves Spotify paused.

The phone page is plain HTML/JS in `static/`.

## Sound system (Behringer XR18)

`mixer/xair.py` is a tiny OSC client for Behringer X Air mixers (XR12/16/18):
`get`, `set` and `node` (text dump of a settings group). Set the mixer's IP
address in `MIXER` at the top. `mixer/build_snapshot.py` shows how the 2026
outdoor snapshot was built: inputs muted, the Computer (USB) channel panned
fully to the outdoor speaker, a low cut and gentle compression. Snapshots used
at the venue: slot 6 = normal setup backup, 7 = Advent Walk outside on the
left speaker, 8 = outside on the right, 9 = inside speaker only.

The Mac's audio is summed to mono (System Settings → Accessibility → Audio →
"Play stereo audio as mono"), so panning the music to one speaker loses
nothing.
