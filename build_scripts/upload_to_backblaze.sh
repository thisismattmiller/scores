#!/usr/bin/env bash
# Upload public-domain generated audio/MIDI/MusicXML/LRC assets to Backblaze B2 bucket 1930-pd-scores.
# Pass any year's split folder as $1 (e.g. ~/Data/1929-scores-split or ~/Data/1930-scores-split).
# Uses strict allowlist filters so ZERO HathiTrust/Google score scan images (*.jpg, *.png, _review*) are uploaded.

set -euo pipefail

BUCKET="${B2_BUCKET:-1930-pd-scores}"
SRC="${1:-$HOME/Data/1930-scores-split}"
EXTRA_ARGS=("${@:2}")

if [[ -z "${BACKBLAZE_KEY_ID:-}" || -z "${BACKBLAZE:-}" ]]; then
  echo "Error: both BACKBLAZE_KEY_ID and BACKBLAZE env vars must be set." >&2
  exit 1
fi

echo "[b2] Syncing public-domain assets (.mp3, .mid, .musicxml, .lrc) from $SRC -> b2:$BUCKET ..."
rclone copy "$SRC" ":b2:$BUCKET" \
  --b2-account "$BACKBLAZE_KEY_ID" \
  --b2-key "$BACKBLAZE" \
  --filter "- _review/**" \
  --filter "- _review_thumbs/**" \
  --filter "- _bundles/**" \
  --filter "+ *.mp3" \
  --filter "+ *.mid" \
  --filter "+ *.musicxml" \
  --filter "+ *.lrc" \
  --filter "- *" \
  --transfers 16 \
  --checkers 16 \
  --fast-list \
  --stats 30s \
  --stats-one-line \
  --stats-log-level NOTICE \
  --log-level NOTICE \
  ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"}
