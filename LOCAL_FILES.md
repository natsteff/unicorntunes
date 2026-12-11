# Local music playback

Soloist handles Spotify audio. A separate MPD user service on the same playback device handles uploaded music. MPD stays on loopback port 6601 and shares the user's PulseAudio output.

The host desk tests the connection and indexes the library. Guests can search Spotify and uploaded local tracks together, or select either source. Local results are marked **Local file** and use the same request, vote and fair-queue rules as Spotify results. Installing the connection does not start music or change Soloist.

First follow [the playback-device setup guide](SOLOIST_DEVICE_SETUP.md) to install MPD and create `unicorntunes-local.service`. Upload music under `$HOME/Music/UnicornTunes` on the playback device.

## Timeline announcements

For announcement playback, set up the current restricted MPD helper on each linked player. From the matching numbered source release, run this once as the audio user on an existing player:

```sh
python3 deploy/authorize-local-player.py --refresh-playback
```

Existing SSH keys and MPD services stay in place. In **Player settings → Playback helper**, choose **Check playback helper** to see the installed and bundled versions. Use **Update playback helper** when available and the selected player is idle. Managed updates use the existing playback connection and roll back if verification fails.

In **Gathering Setup**, choose **Upload announcement** to attach an MP3 to a
profile or **Reuse announcement** to select one from the announcement library.
Start that gathering on a linked player in **Playback**. The server transfers
temporary copies and confirms that MPD has indexed them. The **Test announcements
on the session player** section in Playback shows each clip’s status and
lets you test one over the existing Spotify audio. In the active Timeline,
timed actions run on the gathering's start date in the configured timezone.
Choose **At scheduled time** or **After current track**. Use **Run action** for
an entry with no time. Each action records its result. An unavailable clip is
skipped, and a pause following an announcement at the same time keeps Spotify
paused until a resume action.

Docker measures newly uploaded and generated MP3s and prepares a playback copy with peak headroom when it can match the level. The audio preview uses that copy when available. The originals are retained, and this runs independently of music-library scans. Temporary player copies are stored under `~/Music/UnicornTunes/__unicorntunes_announcements/` on helper 13 or newer.

## 1. Create a dedicated key on the Docker server

From the directory containing your Compose file, create the key once and reuse its public half for each managed player. `foxtunes` is the service name in the shipped Compose file. If your Compose file uses a different service name, substitute it below.

```sh
docker compose exec -T foxtunes sh -ec '
  key=/data/local-player.key
  if [ ! -e "$key" ]; then
    ssh-keygen -q -t ed25519 -N "" -f "$key"
  fi
  ssh-keygen -y -f "$key"
'
```

Copy the resulting **public** key line to a file named `unicorntunes-local.pub` on the player. Keep the private key in Docker’s data volume.

## 2. Authorize the key on the playback device

Download and extract the source archive for your deployed version from [the repository tags](https://github.com/natsteff/unicorntunes/tags). From the extracted source directory, run as the audio user that runs Soloist and MPD. Replace the input path with the location of your copied public key.

```sh
python3 deploy/authorize-local-player.py < "$HOME/unicorntunes-local.pub"
```

For a Parent or Child player, you can install both helpers in this step. Use the two separate public keys as described in [Parent library setup](#manage-and-sync-the-parent-library).

This installs a small agent under `$HOME/.local/lib/unicorntunes/`. Its SSH key can only invoke the agent; SSH shell, port forwarding and PTY are disabled. The agent accepts library/status/scan and bounded player commands, connecting only to local MPD. Do not open MPD's port to the LAN.

## 3. Pin the playback device's SSH host key

On the playback device, display its host fingerprint:

```sh
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

On the Docker server, set the address exactly as you will enter it in Host Desk. This example uses a private address and standard SSH port. Set a different port here if needed.

```sh
player_address=192.168.1.50
player_ssh_port=22
docker compose exec -T foxtunes sh -ec '
  ssh-keyscan -T 5 -p "$2" -t ed25519 "$1" > /data/local-player.candidate
  ssh-keygen -lf /data/local-player.candidate
' sh "$player_address" "$player_ssh_port"
```

Compare the fingerprint with the one read directly from the player. Once they match, add the verified entry while preserving pins for the other players.

```sh
docker compose exec -T foxtunes sh -ec '
  file=/data/local-player.known_hosts
  if [ "$2" = 22 ]; then target=$1; else target="[$1]:$2"; fi
  test -s /data/local-player.candidate
  touch "$file"
  if ssh-keygen -F "$target" -f "$file" >/dev/null; then
    ssh-keygen -R "$target" -f "$file"
  fi
  cat /data/local-player.candidate >> "$file"
  rm /data/local-player.candidate
' sh "$player_address" "$player_ssh_port"
```

If you change a player’s address or regenerate its SSH host keys, repeat the fingerprint check and update its pin. A Mac’s saved SSH keys and the Docker container’s pins are separate.

## 4. Test from the host desk

Refresh players in **Host Desk → Playback**, then choose the intended board in the **Player settings** dropdown. Open **Local-file player connection** and enter that board’s address, audio username, and SSH port. Enable the connection. Valid values save automatically, including the first connection and edits made while the player is offline. Wait for **Saved** before clicking **Test connection** when the player is online. If you uploaded music, click **Scan library changes** and check the indexed track count.

Repeat for each managed player by choosing it in **Playback** before editing its connection. Connections and local library indexes are saved per player. Powering on either linked player can start the shared session when the room is idle. A second player that powers on during playback leaves the session in place. Use **Move session** in Playback to switch deliberately. Finish or remove outstanding local requests before moving.

Prefer a stable hostname or DHCP reservation. Connection settings and keys persist in `/data`; the Mac is not required for normal operation. Back up that volume securely.

The default local volume of 50 is a trial setting. Without automatic levels, ReplayGain can use existing track tags. Use cached loudness analysis below for per-track automatic volume. Avoid treating a percentage as normalized loudness.

## Mixed playback

Start a session with the matching Spotify playback device selected. Local files are bound to that device, so selecting another location does not route its requests to the wrong speakers. A session can begin with a local request while Spotify is idle, provided the selected Spotify device is available.

When the next request is local, UnicornTunes waits for the current Spotify track to end. It confirms Spotify is paused before asking the dedicated MPD queue to play one file. Brief gaps or a short start of Spotify's next background track can occur while the end is observed. MPD has single-track mode enabled, so the application chooses the next request across both sources. After a local track ends, the next Spotify request starts directly on the selected Spotify device. With no requests left, playback remains idle; a newly requested track starts automatically on its own source. Background Spotify contexts are not automatically resumed.

**Pause playback** pauses the current source and disables automatic handoff. **Skip to next request** stops the owned local item before starting a replacement. **Stop session** disables further handoff while allowing the current track to continue. Restarting a session during a local track stops that track before activating Spotify. A server restart preserves local ownership but leaves automatic handoff disabled.

Unconfirmed starts, unexpected MPD item changes, early stops and Spotify device changes hold further dispatch for host review. A lost start response is not automatically retried. Reconciliation of an unresolved local request stops the owned MPD track before releasing it. If MPD is playing a different item, check it and stop it manually first. A local track too short to be observed, or missing duration metadata, may need host review at its end.

Local files use their available tags, with the filename as the title fallback. Spotify's playlist-local entries remain inspection-only: these are separate from the uploaded MPD library and are not matched by title. Content rules apply to both sources; when explicit content is blocked, local tracks with unknown content ratings are blocked as well.

### First playback test

1. Keep the local trial volume conservative and verify that the selected Spotify Connect device (for example, **UnicornPlayer - Garage**) is linked to the local player.
2. Search for a Spotify track, request it, then request one short uploaded file using **Local files only**.
3. Request another Spotify track after the local one. Listen for Spotify → local → Spotify, with no simultaneous audio.
4. Let the requests run out, then add another local or Spotify request and verify it starts.

The mixed source state machine is covered by automated tests. Audible transitions and volume balance still need validation on your playback hardware.


## Embedded artwork and local volume (v0.4.1)

Local covers are read from embedded MP3/other supported file tags via MPD's `readpicture` command. The web app serves them from its own origin and caches up to 64 MiB. JPEG, PNG, GIF and WebP pictures up to 16 MiB and 24 megapixels are supported and converted to 320-pixel JPEG thumbnails; missing or unsupported pictures use a music-note placeholder. Re-scan the library after replacing embedded artwork to clear the server cache; a browser image may remain cached for up to five minutes.

This requires an updated restricted agent on the playback device. Run as the existing audio user:

```sh
curl -fL https://raw.githubusercontent.com/natsteff/unicorntunes/v0.4.2/deploy/update-local-agent.sh -o /tmp/update-unicorntunes-agent.sh
bash /tmp/update-unicorntunes-agent.sh
```

The helper validates and atomically replaces only the installed agent; it does not restart MPD/Soloist, change SSH permissions, or start music. Its status output includes `agent_version: 3`. Then update the Docker image and refresh the page. Existing indexed tracks and queued local items can show artwork without being re-requested.

**Apply local volume** saves the chosen MPD level and, when an owned local track is active, applies it immediately after verifying ownership. It does not change Spotify's volume or the amplifier/sink settings. The original trial setting was 50; if local tracks are too quiet, raise the value gradually while listening, for example to 75, then compare with Spotify. This is a manual level adjustment, not per-track loudness normalization. Existing levels are preserved during upgrades; the app never silently raises every local track to maximum.


### Artwork size and error isolation (v0.4.2)

The original 2 MiB input limit rejected some larger embedded covers. The agent now accepts up to 16 MiB, and Docker generates small thumbnails without modifying the MP3 or its tags. Resizing runs on Docker, so the Pine64 needs no imaging package. Failures are cached per track; one bad or oversized image no longer blocks other covers. Host users can hover a missing-cover placeholder to see the returned error.

Update both the restricted agent and Docker, then refresh the page. This upgrade clears the old server artwork cache and uses a new image URL version, so old missing-image responses are not reused. Re-scan the library if you later change its embedded covers. If artwork is still missing, inspect that specific track rather than assuming the rest of the library is broken.


## Cached loudness and automatic volume (v0.7.0)

The playback device analyzes original files with FFmpeg and stores only measurements in a small JSON cache. Playback uses the original file with a calculated MPD software volume. No MP3 rewriting, tag changes, or new audio copies are involved.

### Update the playback device

Run as the existing audio user:

```sh
sudo apt-get install -y ffmpeg
curl -fL https://raw.githubusercontent.com/natsteff/unicorntunes/v0.7.0/deploy/update-local-agent.sh -o /tmp/update-unicorntunes-agent.sh
bash /tmp/update-unicorntunes-agent.sh
```

The agent reports version 6. Update Docker afterward. SSH reauthorization and Soloist restarts are unnecessary. The update asks obsolete copy preparation to stop after its current step. Existing generated copies remain on disk, excluded from search; they are not used for new playback. The old copy mode is disabled on upgrade and must be explicitly replaced with automatic levels after analysis.

### Scan and enable

1. Open **Host Desk → Player settings**, select the player, then expand **Local library scan & loudness matching** under **Volume controls**. Click **Scan library changes**.
2. This indexes additions/removals and starts incremental analysis. Unchanged size/mtime matches are skipped; changed or new files are analyzed, and removed entries are pruned. Identical content moved to a new filename can reuse its measured result. Repeated scans while busy queue the latest library snapshot. Progress continues after closing the browser.
3. Review progress and errors, then enable **Auto-adjust original-file volume from cached analysis**. The setting saves automatically. At least one valid measurement is required. Files still awaiting analysis cannot be requested in this mode; valid cached files remain available.
4. Compare representative local and Spotify tracks at a fixed amplifier/sink setting. Start with the −14 LUFS target and adjust the calibration reference as needed. Changing the target/reference uses the existing measurements immediately; it does not require another analysis scan.

After adding, changing or removing files, use **Scan library changes** again. This is an ongoing incremental scan, not a scan limited to initial setup. **Stop analysis** takes effect after the current FFmpeg step; a later scan resumes with valid cache entries skipped. Finish local playback before switching modes. Analysis and mode selection do not start music.

### Gain calculation and limitations

Each file needs one FFmpeg analysis pass plus a checksum read. Measurements live under `$HOME/.local/share/unicorntunes-local/loudness/measurements.json`, keyed by track identity with source size, modification time and checksum. Processing uses one filter thread at reduced CPU priority. A known duration of up to 30 minutes is required. Silence and unreadable files produce per-track errors.

The calculation accounts for [MPD 0.24.4's exponential software mixer curve](https://github.com/MusicPlayerDaemon/MPD/blob/v0.24.4/src/mixer/plugins/SoftwareMixerPlugin.cxx), as configured by the setup helper. A reference of 100 represents unity gain; it is not a command to play every track at 100. Each track receives its own level before playback, with ReplayGain disabled to avoid double adjustment. Live reference adjustment verifies ownership of the current MPD item.

Volume alone cannot amplify beyond MPD 100 or limit individual peaks. The calculation only attenuates and respects an estimated −1 dB true-peak ceiling. Tracks that cannot reach the target are listed with their limiting reason. Very quiet files may therefore remain quieter; no lossy file changes or hidden transcoding are performed. Digital measurements and the −14 LUFS starting target do not guarantee the installed Soloist and MPD outputs sound identical; compare them on the actual speakers.

Automated tests cover incremental reuse, changes/removals, gain and peak limits, original-file playback, ownership and real FFmpeg analysis without modifying source bytes.

## Player recovery (v0.6.0)

Update the restricted agent with the v0.6.0 helper to add `player_health.py`; the helper itself does not restart anything. **Check player health** reads fixed service fields, Spotify availability and categorized journal hints. It does not expose raw logs or credentials. **Restart Soloist** is a deliberate host action that can interrupt Spotify audio; the UI asks for confirmation, leaves handoff stopped and requires a fresh session start after device recovery. Local playback and uncertain/handed-off requests must be finished or reconciled first. The restricted command can restart only `soloist.service`, not arbitrary services or shell commands.

The reason for the intermittent device disappearance remains unconfirmed until diagnostic evidence is collected on the affected device. This provides a recovery path without requiring SSH for each occurrence.


## Resume paused local playback (v0.8.0)

The host's Pause button becomes Resume when playback is confirmed paused. Resuming audio does not enable automatic request handoff. Local MPD resume requires agent 7, which uses MPD's pause-off command without replacing the queue or restarting the file; existing agent 6 remains compatible with ordinary playback and analysis. Follow the [v0.8.0 upgrade instructions](upgrade-notes.md#upgrade-notes-for-v080) for the versioned helper. Spotify-only use needs no playback-device agent update.


### Check the three volume controls

Select the player in **Host Desk → Player settings**, then click **Refresh volume levels** under **Volume controls**. Check the reported levels again after applying a change.

| Control | What it affects | What to verify |
| --- | --- | --- |
| Spotify volume | Spotify Connect on the selected player | Apply the desired level and check Spotify’s readback. For a linked player, UnicornTunes reapplies the last level saved here after it reconnects following a reboot. |
| Local-file volume | MPD on the selected player | In fixed mode, the saved number is the MPD level used for local tracks. In automatic mode it is the saved calibration reference, and the current MPD level can differ by track. |
| Player output volume | All audio routed through the default PulseAudio output | Check the output name, reported level and mute status. PulseAudio controls persistence. Output control requires playback helper version 8 or later and `pactl` available for the audio user. |

For a listening check, keep the amplifier and Player output steady. Compare a Spotify track with a representative local track in fixed mode, then repeat with automatic matching enabled and valid cached measurements. Try a quiet local track and one flagged as peak-limited. Change the reference to balance the sources, then check both transitions in the request queue. Repeat on each player at a comfortable listening level. After reboot, refresh and check each of the three levels again.

## Manage and sync the Parent library

Assign one Parent and one or more Children in Player settings. The Local Music Manager can upload audio files to an idle Parent while another player plays. You can preview while playback is active. Reading checksums may cause playback to stutter. Stop playback before applying a sync. The preview reads relative paths and SHA-256 checksums on each player. It shows which Child files would change or be removed, required and available staging space on Docker and each Child, and which Parent files lack compatible loudness measurements. Use the link in the preview to run loudness analysis on the Parent. Force sync reports the current Child, files read from the Parent, transfer and verification, and index refresh. The completion report shows the results per Child.

Set up the separate library helper on the Parent and each Child as the audio user. From the Docker Compose directory, generate the dedicated library key as the container user and print its public key:

```sh
docker compose exec -T foxtunes sh -eu -c '
  key=/data/local-library.key
  if [ ! -f "$key" ]; then
    umask 077
    ssh-keygen -q -t ed25519 -N "" -f "$key"
  fi
  ssh-keygen -y -f "$key"
'
```

Save the printed **public** library key as `unicorntunes-library.pub` on each player. For an existing installation, use the same public key already authorized on that player. From a checkout of the same numbered release as Docker, run this as the audio user:

```sh
python3 deploy/authorize-local-player.py --library-only < unicorntunes-library.pub
```

For a new linked player, supply the playback public key followed by the separate library public key to `--with-library` to set up both helpers in one step. A player with a legacy library helper needs the one-time `--library-only` setup to enable managed updates.

In **Player settings → Library role**, use **Check helper version** and **Update library helper** for a linked player. You can opt in to **Update library helper automatically when idle** per player. Managed updates use the numbered Docker release and require the player to reach GitHub over HTTPS. The helper verifies the downloaded files against the Docker release and keeps the previous installation if verification fails.

Keep the playback key and verified host-key pins in place. On the Docker host, confirm the app version under the logo matches the release used to install the helper. For an older app version, follow the [Docker update procedure](DEPLOY.md#persistence-updates-and-rollback).

1. In **Host Desk → Player settings**, select the player. Under **Local-file player connection**, run **Test connection**. Do this if the playback connection has never been tested or if Host Desk asks you to select a verified linked player, even when the player already has a Parent or Child role.
2. Under **Local music library**, click **Check helper version** and wait for **Library helper matches this release**. If **Verify library helper** is visible, run it before assigning Parent or Child. Verification can run during playback after confirmation. If the checksum reads cause stuttering, stop playback before retrying. Existing roles stay saved during these checks.
3. Once both players pass, select the Parent and click **Preview sync** in **Local Music Manager** to review the proposed changes. Stop playback before choosing **Force sync**.


Open **Manage Parent files** in the preview to remove an individual file from the Parent. Select up to 64 audio files, up to 256 MiB per file and 1 GiB per batch. If you use a reverse proxy, its request body limit must allow the intended batch size. Duplicate filenames are reported while the remaining files continue. After a batch, UnicornTunes refreshes the index. Once you have finished uploading, open **Local library scan & loudness matching** and select **Scan library changes** to start analysis. Selecting the Parent loads **Indexed music** and retrieves available filenames. Use **Refresh indexed music** to reread the saved list, and **Check drive space** to query the players separately.

Review each Child’s additions, replacements and removals before choosing **Force sync**. If a Child is unavailable or lacks space, you can wait or explicitly sync the remaining Children and preview again later to retry the pending ones. Separately check each player’s output and local volume calibration after syncing.

The helper keeps replaced and removed files in the affected player’s `~/Music/UnicornTunes/.unicorntunes-recovery/backup-*/` directories. To recover, stop playback, use the backup’s `changes.json` to identify affected paths, restore the originals to their relative paths, and rescan that player. The backup directories consume space on the player. Retain them until you verify the sync. Update the playback helper so the recovery directory is excluded from local-file search and analysis.
