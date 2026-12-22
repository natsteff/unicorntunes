# Set up a dedicated UnicornTunes player

UnicornTunes runs on a Docker host. A separate player runs Spotify Soloist and sends audio to your stereo. Start with Spotify playback, then add the managed connection if you want local files, power-on start, or graceful shutdown. One UnicornTunes installation can save several player connections and runs one shared queue and one active session.

## 1. Set up the board and audio

Use an OS image built for your board. The setup has been exercised on Pine64 with Armbian. For a **Raspberry Pi 3**, start with a fresh **64-bit Raspberry Pi OS Lite (Debian Trixie)** image and Soloist’s Linux ARM64 build. Spotify tests that build primarily on the Raspberry Pi 3 Model A+ with Trixie. The complete UnicornTunes setup below still needs a run on our Pi 3. [Raspberry Pi OS documentation](https://www.raspberrypi.com/documentation/computers/os.html) · [Spotify’s Linux requirements](https://developer.spotify.com/documentation/soloist/tutorials/getting-started#linux)

1. In the imager or OS setup, give the board a unique hostname, create a non-root audio user, and enable SSH. Run Soloist and the optional MPD service as the same user throughout this guide.
2. Connect the board to the LAN and reserve a stable address in your router. Ethernet is useful during setup. For Wi-Fi, confirm the board reaches the network on its own before disconnecting Ethernet. Keep the Spotify app you’ll pair from on the same local network.
3. Sign in as the audio user and check the OS, userspace architecture, and addresses.

   ```sh
   cat /etc/os-release
   uname -m
   dpkg --print-architecture
   ip -br addr
   sudo loginctl enable-linger "$(id -un)"
   ```

   On Debian-family systems, use the ARM64 build for `arm64` userspace and the ARM32 build for supported ARMv7 `armhf` userspace. Use the x86-64 build for `amd64`. The board model or kernel architecture alone can be misleading when the OS uses 32-bit userspace. The bundled update helper downloads ARM64 builds. Use the manual update procedure on other architectures. [Spotify Soloist downloads](https://developer.spotify.com/documentation/soloist/reference/downloads-and-updates)

4. Connect the intended HDMI, analog, or DAC output, with the amplifier low. Check the default audio sink as the audio user. For a Debian-family Lite image without an audio server, the PulseAudio route matches the reference MPD setup:

   ```sh
   sudo apt-get update
   sudo apt-get install --no-install-recommends pulseaudio pulseaudio-utils alsa-utils curl
   systemctl --user enable --now pulseaudio.socket
   pactl info
   pactl list short sinks
   ```

   If the OS already uses PipeWire, keep its existing setup and verify the PulseAudio-compatible endpoint with `pactl info` before adding MPD. If the default sink is wrong, use `pactl set-default-sink SINK_NAME` with the actual sink listed above. Test audio with `paplay /path/to/test.wav`, using a WAV file you copied to the player, before troubleshooting Spotify. [Spotify Soloist audio output](https://developer.spotify.com/documentation/soloist/concepts/overview#audio-output)

## 2. Install Spotify Soloist

Generate a Soloist API key using a Spotify Premium account and download the archive for your OS from Spotify. The Soloist key starts the player. UnicornTunes uses its own Spotify Web API Client ID and OAuth authorization on the Docker host. Pair the player with the same Spotify account authorized in UnicornTunes. [Spotify Soloist getting started](https://developer.spotify.com/documentation/soloist/tutorials/getting-started) · [Official downloads](https://developer.spotify.com/documentation/soloist/reference/downloads-and-updates)

Run as the audio user. This example downloads the official ARM64 archive. For other systems, use the matching archive from Spotify’s download page.

```sh
soloist_download=$(mktemp -d)
cd "$soloist_download"
curl -fL -o soloist.tar.gz https://soloist-builds.spotifycdn.com/soloist_release_arm64.tar.gz
tar -xzf soloist.tar.gz
install -d -m 700 "$HOME/.local/bin" "$HOME/.config/soloist" "$HOME/.config/systemd/user"
install -m 755 ./soloist "$HOME/.local/bin/soloist"
"$HOME/.local/bin/soloist" --version
```

Create `~/.config/soloist/service.env` as a private file:

```sh
if [ ! -e "$HOME/.config/soloist/service.env" ]; then
  install -m 600 /dev/null "$HOME/.config/soloist/service.env"
fi
nano "$HOME/.config/soloist/service.env"
```

Add the following line, replacing the placeholder with your Soloist key. For an existing install, edit the existing file instead of recreating it.

```ini
SOLOIST_API_KEY=YOUR_SOLOIST_API_KEY
```

Create `~/.config/systemd/user/soloist.service` with a device name unique to this board. Use this template on a fresh install. Keep an existing working unit and its private state paths during upgrades.

```ini
[Unit]
Description=Spotify Soloist
After=pipewire.service pipewire-pulse.service pulseaudio.service

[Service]
Type=simple
UMask=0077
EnvironmentFile=%h/.config/soloist/service.env
ExecStart=%h/.local/bin/soloist --device-name "UnicornPlayer - Kitchen" --api-key ${SOLOIST_API_KEY} --data-dir %h/.local/share/soloist --cache-dir %h/.cache/soloist --cache-size 256
Restart=on-failure
RestartSec=5
RestartPreventExitStatus=10

[Install]
WantedBy=default.target
```

### Wait for clock synchronization before starting Soloist

On a systemd Linux player, confirm automatic time synchronization is enabled with `timedatectl status`. If this player uses an NTP service that reports through systemd and synchronization is disabled, enable it using `sudo timedatectl set-ntp true`.

From the UnicornTunes checkout, run as the Soloist service user. This applies to both new and existing players.

```sh
install -D -m 644 deploy/soloist.service.d/10-clock-sync.conf \
  "$HOME/.config/systemd/user/soloist.service.d/10-clock-sync.conf"
systemctl --user daemon-reload
```

Soloist checks the system clock before starting. If synchronization takes longer than 60 seconds, systemd retries the startup. The drop-in takes effect at the next service start. For an existing player, apply it on the next normal power cycle or restart Soloist when ready to interrupt playback.

For a new install, start and enable the service.

```sh
systemctl --user enable --now soloist.service
systemctl --user is-active soloist.service
```

Soloist’s local WebSocket interface can stay disabled for UnicornTunes. Keep the environment file and process arguments private. The key is passed to the executable, so redact it if sharing service diagnostics. [Soloist command-line reference](https://developer.spotify.com/documentation/soloist/reference/command-line)

## 3. Pair and test Spotify playback

We recommend a dedicated Spotify Premium account for UnicornTunes. Use it for both the player pairing and UnicornTunes authorization. Keep the Spotify desktop app signed in to that account if you want a convenient way to check Spotify Connect and test playback during setup or troubleshooting. You can close the desktop app during normal operation.

1. Open Spotify on a phone or computer on the same LAN, signed in to the account authorized in UnicornTunes.
2. Play a catalog track, open Spotify’s device picker, and select the new player by name. Listen for audio on the board’s stereo.
3. Open **Host Desk → Playback → Refresh players** and select the new player. Click **Start session** when ready. If another session is running, **Move session here** transfers it and keeps the shared queue.
4. On the Guest Page, request one Spotify track and check that it plays on the selected board. Reboot the player once and confirm Soloist starts without an SSH login. Manual session start is available with Spotify Connect alone.

If Host Desk shows **reachable, missing from Spotify**, the linked player responded over its managed connection. The Spotify account authorized in UnicornTunes did not list it. Check **Setup & troubleshooting → Connected Spotify account** and the Soloist user service’s journal. If login failed before the clock synchronized, wait until `timedatectl show --property=NTPSynchronized --value` returns `yes`, then restart Soloist and refresh players. Install the [clock synchronization drop-in](#wait-for-clock-synchronization-before-starting-soloist) for future boots. If the current boot is still waiting for login, use Soloist’s pairing flow as the audio user with the service’s existing data directory and the account authorized in UnicornTunes. [Spotify Soloist authentication](https://developer.spotify.com/documentation/soloist/concepts/authentication)

Refresh players after pairing. If you test playback from another Spotify app on the same account, selecting the board can move audio away from a session already playing elsewhere.

## 4. Add the managed connection

For power-on start, managed shutdown, output controls, or local-file requests, install the [MPD service below](#install-optional-mpd-and-the-playback-helper) and follow [the Docker-to-player SSH setup](LOCAL_FILES.md). You can leave the music directory empty if you only want the managed controls.

Select the board in the **Player settings** dropdown and open **Local-file player connection**. Enter its stable address, the audio username, and the SSH port. Enable the connection and wait for **Saved**. Valid settings save automatically, including the first connection and changes while the player is offline. Click **Test connection** when the board is online. Use **Scan library changes** only if you added local files.

Confirm **Player settings → Power-on behavior → Start session on power-on**, and pick a default background playlist for that player if you want music to start with no requests. See [power-on validation](#start-a-session-on-power-on) and [graceful shutdown setup](#enable-graceful-shutdown).

## Add another board or recover a cloned player

Use a clean OS image for a different board family, such as Raspberry Pi after Pine64. For a same-board clone, check the following on the **copy** before putting both on the LAN:

- Give the copy its own hostname and IP. A cloned static Wi-Fi profile may still match the original USB adapter’s MAC-derived interface name. Check `ip -br link` and update the profile for the actual adapter before disconnecting Ethernet.
- Give it unique SSH **host keys**. Verify and pin the new public host key from the Docker host. Preserve the original player's pin. The container's dedicated login key can be authorized on each board through the restricted helper.
- Give Soloist a fresh device identity. A different display name alone can leave a cloned ID intact. If one player replaces another in Refresh players, stop Soloist on the copy, move its data directory to a private backup, and start it with a fresh directory. Use the actual configured `--data-dir`. For the template above, run as the audio user:

  ```sh
  systemctl --user stop soloist.service
  backup=$(mktemp -d "$HOME/.soloist-clone-backup.XXXXXX")
  chmod 700 "$backup"
  mv "$HOME/.local/share/soloist" "$backup/"
  systemctl --user start soloist.service
  ```

  Pair the copy again in Spotify. A fresh data directory is Spotify’s documented way to reset the identity. Keep the backup private. [Soloist data storage](https://developer.spotify.com/documentation/soloist/concepts/overview#data-and-cache-storage)

Bring both players online and refresh Host Desk. Both should have separate entries. Select each in turn and verify its SSH address and connection before moving playback. The app stores settings by Spotify device ID, so after repairing a clone collision, restore the original player’s address if it was overwritten while both names shared one ID.

## Update Spotify Soloist

Spotify says Soloist builds expire after 90 days. Check the installed executable with `./soloist --version` from its directory and record the version and build timestamp for each board. Plan the next update from the build timestamp so a newly downloaded older build does not reset the maintenance clock. [Spotify Soloist overview](https://developer.spotify.com/documentation/soloist)

1. Download a newer archive for the player’s architecture from Spotify. Extract it separately and compare the new executable’s version and build timestamp with the installed one. [Official downloads](https://developer.spotify.com/documentation/soloist/reference/downloads-and-updates)
2. Schedule a brief playback interruption. Keep a private backup of the current executable, service configuration and stored pairing state. Preserve the audio user, the existing service options and the advertised device name.
3. Replace the executable at the existing service path and restart `soloist.service` in the audio user’s systemd session. Check `systemctl --user is-active soloist.service` and record the new build information.
4. Refresh players in the Host desk and verify that the player appears and plays audibly. If the update fails, restore the previous executable if its build is still valid. Otherwise use a newer supported build and check the existing service and pairing state.

## Scheduled Soloist maintenance

On a linked ARM64 Linux player, download the source for your deployed UnicornTunes release. As the audio user, run `bash deploy/update-local-agent.sh` and `bash deploy/enable-soloist-maintenance.sh`. The user timer checks weekly and stages a newer official ARM64 build within 30 days of expiry. Ensure the audio user’s services run independently of SSH login. To check staging immediately, run `systemctl --user start unicorntunes-soloist-stage.service`.

In **Host Desk → Player settings**, choose the linked player and open **Soloist updates**. Select **Read update status** to see the installed and staged builds. Check, stage, and apply all target the selected settings player.

Enable **Apply staged updates when this player is idle** separately for each player. Set the shared hour and expiry warning under **UnicornTunes settings → Soloist maintenance schedule**. The Docker worker checks opted-in players during that hour using the configured timezone. A player with active playback or unavailable status is deferred. Another player can keep playing while an idle player is updated.

When a session starts automatically or manually, UnicornTunes reads the linked player’s installed Soloist expiry in the background. **Warn before expiry (days)** defaults to 14. The Host Desk shows the expiry date when the build enters that window or has already expired. This warning threshold is independent of the staging window and maintenance hour.

The updater preserves the service and paired data, backs up the executable and verifies the restarted user service. The Host desk reports whether Spotify discovery was observed. Confirm audible playback after applying a build.

## Automatic Spotify discovery recovery

Install playback helper 15 or newer on each linked player to enable automatic recovery. When a reachable player is missing from consecutive successful Spotify device listings, UnicornTunes checks that playback can safely remain idle. The helper checks that the boot identity is unchanged, the clock is synchronized, MPD is stopped, and the PulseAudio output has no active inputs. UnicornTunes requests at most one Soloist restart per player boot and checks whether the same Spotify device returns. Host Desk shows whether recovery is waiting, succeeded, or needs attention.

The [clock synchronization drop-in](#wait-for-clock-synchronization-before-starting-soloist) prevents the known stale-clock login failure at boot. Use the Host Desk playback-helper update or the [manual helper update procedure](LOCAL_FILES.md#update-the-playback-device) to install the recovery support on existing devices.

## Service diagnostics

Use your own unit name in place of PLAYER_UNIT:

```sh
systemctl --user list-units --all '*soloist*'
systemctl --user show PLAYER_UNIT -p ActiveState -p SubState -p NRestarts
journalctl --user -u PLAYER_UNIT -n 30 --no-pager
```

`ws: not available` means the optional WebSocket interface is disabled. UnicornTunes's current Spotify control path uses the Web API and does not require that socket. Do not expose Soloist's unauthenticated control socket to browsers or the LAN.

Inspect journal messages locally, then review/redact before sharing. Empty filtered logs do not establish successful authentication or absence of a problem. Restarting the player interrupts its audio; use deliberate restarts for diagnosis rather than a blind recovery loop.

## Install optional MPD and the playback helper

MPD and the restricted SSH helper provide the managed connection used by local playback, power-on start, and shutdown. Install them on each board where you want those features.

For a small library, designate a folder under the service user's home:

```sh
mkdir -p "$HOME/Music/UnicornTunes"
```

Upload several test MP3s with useful title/artist/album tags. Confirm the files and audio server are available to the service user.

Check existing tools before installing anything:

```sh
command -v mpd
command -v mpc
```

On a new Debian-family installation without an existing MPD setup:

```sh
sudo apt-get update
sudo apt-get install --no-install-recommends mpd mpc python3
sudo systemctl disable --now mpd.service mpd.socket
mpd --version
```

The package's default system service is disabled because this trial uses a dedicated user service sharing the user's PulseAudio session. On a machine already using MPD, preserve its configuration and service rather than blindly disabling it.

Prepared helper: [setup-local-player.sh](deploy/setup-local-player.sh). Run it as the audio/soloist service user after reviewing it. It has been used on the trial playback device. It:

- Checks for MPD/mpc and the pulse output plugin.
- Uses the designated music folder and dedicated per-user configuration/state directories.
- Binds MPD only to loopback port 6601.
- Creates a dedicated user service without editing Soloist or starting music.
- Refuses to overwrite an existing trial configuration.

After setup, pause Soloist before playing one local file. Stop MPD before resuming Spotify. Verify both routes audibly and after reboot, with no overlap or unexpected autoplay.

Finish the [restricted SSH connection setup](LOCAL_FILES.md), including the separate host-key pin for this board.

## Local-file and playlist limitations

Spotify can return local-file playlist metadata without supplying playable audio to Soloist. The native iPhone-style transfer/download workflow has not been established for Soloist, and no playlist-download command is documented in its public controls. The current web app therefore displays local playlist entries as unverified and does not queue them.

The MPD trial plays files accessible on the playback device independently of Spotify. It is not an implementation of Spotify playlist downloads.

## Rebuild checklist

- [ ] OS, architecture, service user and network configuration recorded privately.
- [ ] Audio server and intended sink tested before configuring players.
- [ ] Soloist executable, version, private unit, state/cache paths and account pairing recorded.
- [ ] Normal catalog audio, web session start and request handoff verified.
- [ ] User-service/audio startup verified after reboot without interactive login.
- [ ] Optional MPD installation, configuration, audio and reboot checks verified before claiming support.
- [ ] Backups cover required configuration/state and local media; credentials excluded from public docs.


## Optional cached loudness analysis

Install `ffmpeg` on the playback device and use the v0.7.0 restricted-agent update. Follow [cached loudness and automatic volume](LOCAL_FILES.md#cached-loudness-and-automatic-volume-v070). Each library scan analyzes new/changed files, skips valid cached results and prunes removed entries. Playback adjusts MPD volume on original files; no audio copies are generated. The final source balance needs a listening comparison on the installed output.

## Start a session on power-on

Select the linked player in Playback. In **Player settings → Power-on behavior**, enable **Start session on power-on** and click **Check playback helper**. Set the player’s default background playlist. With the room idle, power on the player and speakers, then confirm **Running** and audible music without an SSH login or Spotify app open. Repeat for each player separately. Then power on a standby player during playback and confirm the active session stays put.

If Host Desk reports that MPD is active outside the session, check it on the selected board as the audio user with `mpc --host 127.0.0.1 --port 6601 status`. If the track is a leftover paused local request, stop it with `mpc --host 127.0.0.1 --port 6601 stop` and retry **Start session**. Review the status under **Power-on behavior** before retrying a cold boot.

## Enable graceful shutdown

Use the source for your deployed UnicornTunes release on the linked Linux player. Run `bash deploy/update-local-agent.sh` as the existing UnicornTunes audio user to update the playback helper. Then run the following as an administrator, substituting the actual audio user if it differs:

```sh
sudo bash deploy/enable-player-shutdown.sh foxtunes
```

The helper can schedule one fixed systemd power-off command. The configuration grants the audio user permission for that exact command. Existing forced-command SSH restrictions still apply. The shutdown is scheduled five seconds after acceptance so the Docker server can receive the acknowledgement before the board goes offline.

In **Host Desk → Playback**, select the linked session player and use **End Session**. Confirm the player name and queue reset. Wait for the board to power down before cutting power at the amp. End Session stops local playback and verifies it before sending the managed shutdown command. If shutdown is unconfirmed, UnicornTunes keeps the queue and shows the result in Host Desk. To power off an idle linked player while another plays, use **Shut down selected player** beside **Move session here**. The active session continues.

## Inspect and calibrate audio levels

A Spotify desktop app is not needed for routine playback. For PulseAudio installations, sign in as the existing audio service user on the playback device and inspect routing first:

```sh
pactl info
pactl list short sinks
pactl list sink-inputs
```

Identify Soloist's current stream and the output actually feeding the speakers; do not guess numeric IDs or apply changes to every stream. After substituting the inspected IDs, these are examples of separate controls:

```sh
pactl set-sink-input-volume SOLOIST_STREAM_ID 60%
pactl set-sink-volume OUTPUT_SINK_ID 65%
```

These commands change live levels; they do not install a persistent startup policy. Run them in the audio user's session, not an unrelated root audio session. Inspect `pactl list sink-inputs` and `pactl list sinks` again to verify the result. Recheck after restarting Soloist, changing outputs and rebooting. Use the installed Soloist version's `--help` and existing service configuration when reviewing startup volume; keep API keys and service arguments private.

In one installation, 95% Soloist stream volume produced audible distortion. A 60% stream with 65% analog output was accepted as a temporary listening balance. These are observations, not universal recommended levels or proof of reboot persistence. MPD's separate 50% manual trial setting did not control Spotify. Begin conservatively, raise one stage in small steps and compare several quiet and loud Spotify/local tracks. If distortion appears, lower the last upstream change before raising the amplifier. Avoid output boost above 100%; investigate routing, gain and hardware rather than stacking boosts. Establish a clean baseline before calibrating local loudness, then validate transitions in both directions. See the [cached loudness guide](LOCAL_FILES.md#cached-loudness-and-automatic-volume-v070).

## End Session from Apple Shortcuts

1. Open **Host Desk → Player settings**, choose the linked player, and open **Apple Shortcuts**. Choose **Create shortcut credential**. This requires a configured HTTPS public URL. Copy the shortcut URL and full Authorization header value while they are displayed.
2. In Apple Shortcuts, create **End UnicornTunes Session**. Add **Get Contents of URL** using the URL you copied. Set **Method** to **POST**. Under **Headers**, enter `Authorization` in **Key** and paste the full value, including `Bearer `, into **Text**. Leave **Request Body** on **JSON** with no fields. [See the request setup screenshot](docs/images/shortcuts-end-session.png). Its header value is a placeholder.
3. Use **Get Dictionary Value** to read `message` from the response and show it in a notification. To follow progress, while `phase` is `waiting`, wait about three seconds and use a separate **GET** action with the same URL and Authorization header. Stop polling when the phase changes or after about 90 seconds. Show the last message and check the Pine64 physically before switching off power. If a request errors or times out, check status with GET before trying another POST.
4. When you are ready to shut down the player, run the shortcut manually and verify that End Session works. Then go to **Shortcuts → Automation → + → NFC**, tap **Scan**, hold the iPhone near the tag, and select **Run Immediately**. Add **Run Shortcut** and select **End UnicornTunes Session**. After the player is back up, test the tag. Each iPhone needs its own automation setup. A configured phone can run it without a Host Desk sign-in. [See the finished NFC automation](docs/images/shortcuts-nfc-automation.jpg).

Each player has one End Session shortcut credential and one NFC tag setup. Use the same credential for the POST and status GET for that player. The POST ends a session only when its player owns that session. Creating a credential replaces the previous one for that player. Existing credentials for other players remain valid. Keep the credential out of the NFC tag, URL parameters, and shared screenshots. Use **Revoke credential** in Host Desk if a configured phone is lost.

To save setup links, open **Player settings → Apple Shortcuts**. Use **Copy iCloud Link** in Apple Shortcuts and save it as the **NFC End Session shortcut iCloud link**. You can also save an HTTPS **NFC tag setup guide link**. These links are visible to signed-in hosts. Consider using a placeholder credential in the shared copy. If you include a working credential, anyone who imports the shortcut and can reach UnicornTunes can run End Session, even without scanning the NFC tag.
