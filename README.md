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

## If the phone can't connect

- Check that both devices are on the same Wi-Fi. Many guest networks block
  phones from reaching other devices.
- **Easiest fix outdoors:** turn on your phone's **Personal Hotspot** and join
  it from the Mac. Then reload the QR page on the Mac and scan again.
- The QR page lists other addresses to try, including the `.local` name and
  Tailscale (works from anywhere if both devices are on Tailscale).
- If macOS asks to allow incoming connections for Python, click **Allow**.

## If Spotify won't respond

- **Pause doesn't work, or the remote says Spotify is playing on another
  device:** Spotify on the Mac is sending audio somewhere else through Spotify
  Connect, such as a phone or another computer. In Spotify on the Mac, click
  the devices icon at the bottom right and choose this Mac. (When this happens
  the remote turns the volume to 0, so the room still goes quiet.)
- macOS may have blocked control of Spotify. Go to **System Settings →
  Privacy & Security → Automation → Terminal** and turn on **Spotify**.
- Make sure Spotify is signed in and can play the playlist by hand.
- `remote.log` in this folder records every command and error.

## Changing stations or songs

Edit `stations.json`. Each entry has the station label and name, the song,
and the Spotify track URI. In the Spotify app, right-click a song and choose
**Share → Copy Song Link**. The ID after `/track/` goes in `spotify:track:<id>`.
Artwork lives in `static/art/`.

## How it works

`server.py` is a small web server (Python standard library only, so it runs
with the `python3` that macOS provides). It controls the Spotify desktop app
through AppleScript and checks playback several times a second.

Spotify reports each song as about a second longer than its audio. At the real
end the playback position freezes briefly before Spotify moves on. In a song's
last few seconds a tight watcher checks the position every ~40 ms and pauses as
soon as it stops moving, before the next song can start. The remote then
quietly loads the next station's song, muted, at 0:00. The phone page is plain
HTML/JS in `static/`.
