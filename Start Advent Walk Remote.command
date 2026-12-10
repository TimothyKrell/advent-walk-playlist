#!/bin/bash
# Double-click this file in Finder to start the Advent Walk remote.
cd "$(dirname "$0")" || exit 1
clear
echo "Starting Advent Walk Remote…"

# Open Spotify in the background if it isn't running yet.
if ! pgrep -xq Spotify; then
  open -g -a Spotify 2>/dev/null || echo "  ! Spotify isn't installed. Install it from spotify.com first."
fi

# Stop a copy that may still be running from earlier.
pkill -f "$PWD/server.py" 2>/dev/null && sleep 1

# caffeinate keeps the Mac from sleeping while the remote is running.
exec /usr/bin/caffeinate -ims /usr/bin/python3 "$PWD/server.py" "$@"
