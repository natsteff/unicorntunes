#!/usr/bin/env bash
# Run as the audio user from the numbered UnicornTunes release source.
set -euo pipefail
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -f "$script_dir/authorize-local-player.py" ]; then
  echo 'Extract the full numbered UnicornTunes source release first. See LOCAL_FILES.md.' >&2
  exit 1
fi
exec python3 "$script_dir/authorize-local-player.py" --refresh-playback
