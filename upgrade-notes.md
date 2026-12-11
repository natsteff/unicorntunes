# Upgrade UnicornTunes

Use the [deployment guide](DEPLOY.md) for a fresh installation. The notes below cover updating an existing installation, restoring backups, and release-specific changes.

## Safe updates, backups and rollback

Run deployment commands on the Docker host, in the directory containing the installation's existing `compose.yml` and `.env`. A GitHub source update alone does not update a running container: pull the published image and recreate the service. Keep the same Compose project, service, image configuration and data volume. Record the current numbered release before updating; `latest` can move.

Before an update, stop request handoff in the host desk. Lower the final speaker level if device maintenance is also planned. Back up `.env` and Compose configuration securely and take a consistent backup of **all** `/data` (database, configuration, tokens, host password, local-player key and pinned host keys). Stop the web container while copying; copying only a live SQLite file can miss journal/WAL data. For a standard existing Compose deployment, this example creates a private backup on the Docker host:

```sh
umask 077
ut_backup_dir="$(pwd)/unicorntunes-backup-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$ut_backup_dir/data"
cp compose.yml .env "$ut_backup_dir/"
docker compose stop foxtunes
ut_container_id=$(docker compose ps -aq foxtunes)
test -n "$ut_container_id" && docker cp "$ut_container_id:/data/." "$ut_backup_dir/data/"
```

Check that the copy succeeded and contains `web.sqlite3` and the expected private configuration before proceeding. If backup fails, stop here and restart the existing service with `docker compose start foxtunes`; resolve the backup failure before updating. Protect backups from other users, public shares and Git. The archive contains credentials. Preserve a known-good backup separately from the live volume.

Then update and verify:

```sh
docker compose pull foxtunes
docker compose up -d foxtunes
docker compose ps foxtunes
docker compose logs --tail=60 foxtunes
```

Review logs privately before sharing. Reload the browser once if it still shows the old release and confirm the version beneath the logo matches the intended release. Sign in, test the local connection if enabled, refresh Spotify devices, choose the correct player and explicitly start the session. Check one request and a source transition at a conservative speaker level. Container recreation preserves stored data but stops automatic handoff and expires host sessions by design. It need not stop audio already playing independently on the playback device.

For reproducible deployments, set `FOXTUNES_IMAGE` to a published numbered tag rather than `latest`. To roll back, stop the service, restore the prior image tag in `.env`, and restore its matching full data backup when migrations changed stored data. Use the Docker host's volume restore tools and preserve the container's non-root ownership (UID 10001). Restore into the existing intended volume with the service stopped; verify the target before replacing anything. Pull/recreate, verify the displayed version and explicitly restart handoff. An older image with a newer database is not a guaranteed safe rollback. Never use `docker compose down -v` for an update: it deletes the named data volume. See [deployment and persistence](DEPLOY.md#persistence-updates-and-rollback).

Docker updates do not update Soloist, the operating system or the restricted MPD agent. Follow the [agent update procedure](LOCAL_FILES.md#update-the-playback-device) for the required published agent version; review/download the versioned helper and run it as the existing audio user. The helper updates the agent without restarting MPD or Soloist; verify its reported version and test the host connection afterward. Keep the SSH key and host-key pin; do not disable host-key checking to resolve an address change. Back up device service/configuration and paired state privately before Soloist or system upgrades. Use the appropriate vendor binary, retain a working version, and schedule an audio interruption. Test reboot startup without first logging into the device. Do not overwrite a working service or pairing state merely to update the Docker image.

## Playback helper and sync previews (v0.8.54)

**Preview sync** can run during playback and may cause stutter while it reads checksums. Stop playback before **Force sync**. The bundled library helper now excludes the dedicated announcement cache, so update the library helper on the Parent and each Child before previewing a sync on this release.

Existing playback helpers need the one-time **--refresh-playback** setup before they can update from Player settings. Update both helpers on a linked player that uses announcements and participates in library sync. [Playback helper and announcements](LOCAL_FILES.md#timeline-announcements) · [Library helper setup](LOCAL_FILES.md#manage-and-sync-the-parent-library)

## Managed library helper updates (v0.8.53)

Parent/Child sync checks that the library helper on each participating player matches the running Docker release before copying or removing files. Existing players with the older library helper need a one-time setup from the numbered release checkout. The setup reuses the dedicated library key and keeps the separate playback helper in place. After that, Player settings can check and update the library helper or apply updates automatically when the player is idle. [Library helper setup](LOCAL_FILES.md#manage-and-sync-the-parent-library)

## Upgrade notes for v0.8.18–v0.8.24

Update the Docker app for guest browsing dialogs, playlist visibility and artwork improvements, printable QR flyers, expanded House Favorites actions, and the Host Desk and Guest Page logo switch. The Guest Page QR opens the guest address. The Host Desk QR dialog lets you select either address.

Load the updated page once after upgrading from an earlier build. Starting with v0.8.23, the installed Home Screen web app checks for a changed frontend when brought to the foreground and waits for pending requests or saves before reloading. Updating the container remains a separate operation.

## Upgrade notes for v0.8.15–v0.8.16

The authenticated End Session shortcut and per-player shortcut setup links are available after the Docker update. Follow the [Apple Shortcuts and NFC setup](SOLOIST_DEVICE_SETUP.md#end-session-from-apple-shortcuts). The linked player still needs the graceful shutdown helper and permission.

## Upgrade notes for v0.8.14

With background shuffle enabled and a playlist track count known, UnicornTunes varies the starting position at startup and after guest playback. The upcoming background list is withheld during guest playback. Verify the change on the installed player.

## Upgrade notes for v0.6.0

This upgrade fixes requested-only play history and performs a **one-time played-history and likes reset after a private SQLite backup**. It preserves requests, votes, guest profiles, favorites, enabled playlists, configuration and playback-copy files. History backups live in the persistent data volume as `web-history-backup-*.sqlite3`. Earlier handed-off requests without verifiable dispatch ownership are held for host reconciliation. Future history resets are available through the authenticated host configuration and also save a backup first.

The first request over background music starts immediately in a running session. A single **Like this song** button replaces the three reactions and remains separate from queue upvotes. Host playback-device diagnostics and explicit Soloist recovery require the v0.6.0 restricted-agent update; see [the local player guide](LOCAL_FILES.md#player-recovery-v060).

For source switching, volume comparison, reboot and multi-phone checks, follow the [deployment acceptance checklist](DEPLOYMENT_CHECKLIST.md). Use the same intended Spotify account for Soloist pairing and UnicornTunes authorization; verify both when migrating accounts.

## Upgrade notes for v0.7.0

Local loudness matching now uses cached analysis and automatic MPD volume on original files. Update the restricted playback-device agent, scan library changes, then explicitly enable automatic levels. New/changed files are analyzed, unchanged files skipped and removed cache entries pruned. Target/reference adjustments reuse measurements. The old generated-copy mode is disabled on upgrade; existing copies are retained but excluded from new playback. See [the loudness guide](LOCAL_FILES.md#cached-loudness-and-automatic-volume-v070).


## Upgrade notes for v0.8.0

The host desk now groups daily playback, music maintenance, room/gathering settings and setup/troubleshooting into separate tabs. Refresh the page after updating. This release fixes waiting requests over background music, adds saved background-context restoration after the last observed request end, and makes Pause/Resume and session controls state-aware. Background music must be a usable playlist/album/artist context; a standalone song or repeated Spotify upcoming entries do not supply one. Choose the context on the Playback tab after selecting your player.

Errors identify the failed Spotify operation without exposing tokens or response bodies. A repeated upcoming snapshot is retained and flagged as unreliable evidence of playback order; the underlying Spotify/Soloist duplication cause remains unconfirmed. Local tests do not establish deployed hardware behavior. Validate a Spotify → request → next request → background sequence on the installed player.

Spotify controls and the new host interface require the Docker update only. Resuming a paused **local MPD** track additionally needs restricted agent 7. Until that optional update, the host shows an explicit update message instead of replaying the file from its beginning. Run the versioned helper as the existing audio user on the playback device:

```sh
curl -fL https://raw.githubusercontent.com/natsteff/unicorntunes/v0.8.0/deploy/update-local-agent.sh -o /tmp/update-unicorntunes-agent.sh
# Review the downloaded script, then:
bash /tmp/update-unicorntunes-agent.sh
```

The helper reports `agent_version: 7` and does not restart Soloist/MPD or alter SSH permissions. Existing local playback and analysis remain compatible with agent 6. After updating, confirm the local connection, test Pause/Resume and check source transitions at a conservative volume.


## Spotify account and playback diagnostics (v0.8.1)

The authenticated host's Playback summary shows the Spotify **display name authorized for UnicornTunes**. Setup & troubleshooting includes its verification time and a Check account button. This is not independent verification of Soloist pairing; pair the playback device with the same intended account. No email or account ID is displayed. Successful lookups are cached for five minutes; failures for one minute. Changing or removing stored authorization invalidates the cache on the next check. An unsuccessful check shows Unable to verify instead of retaining a potentially misleading account name. Account lookups do not run on every playback poll and do not request new scopes.

Structured JSON diagnostics go to container stdout. Run `docker compose logs --since 15m foxtunes` to inspect recent events. Log fields include UTC time, a per-operation correlation ID, host playback actions, Spotify method/endpoint, mutation acceptance or HTTP failure status, elapsed time, observed track/device/playback changes, request IDs/states, dispatch holds and background restoration state. Successful unchanged polls are not logged; slow reads and repeated queue anomalies are logged with suppression. An accepted Spotify command is not proof of observed playback. Pauses without a corresponding host action remain observations, not proof of who issued them.

Under **Setup & troubleshooting → Playback diagnostics**, Download diagnostic report exports the most recent 200 events, up to five pre-failure snapshots and current sanitized state. Snapshots include up to 100 active requests. Reports omit account/guest names, song titles, search queries, raw Spotify bodies/errors, device names/addresses, tokens, cookies, passwords and SSH paths/keys. Track, context and player identifiers are salted hashes consistent within one running process. They change after restart. Reports still contain activity timestamps, internal request IDs and playback timing; review before sharing.

In-memory reports reset when the container restarts; Docker logs follow the existing Compose rotation limit (three files of 5 MB). Recreating/removing the container can discard its old Docker logs. Download a report or save reviewed logs **before** restarting/updating during an incident. These diagnostics do not collect raw Soloist/Pine64 journals, restart the player, retry failed playback commands or change request scheduling. Capture the report while the fault is present, then compare event correlation IDs, timestamps and the failed Spotify operation before choosing recovery actions.

## Upgrade notes for v0.8.3

Update the Docker app for the Host Desk Home Screen shortcut, background playlist picker, guest wording controls and audio settings. The host can choose a player or gathering playlist by name through **Browse Spotify playlists**. In Music library, **Use for background…** saves to the chosen scope. When no background is configured for the selected player and gathering, Playback shows a warning and a shortcut to the picker.

PulseAudio output volume and managed Soloist updates require restricted agent 8 on the linked Pine64. [Set up scheduled Soloist maintenance](SOLOIST_DEVICE_SETUP.md#scheduled-soloist-maintenance)

## Upgrade notes for v0.8.4

Update the Docker app for the improved background startup check, single per-player guest welcome and Room stats defaults. Background startup can show **Starting** while waiting for Spotify. The first request takes priority once startup is confirmed. Detailed confirmation errors remain in the signed-in Host Desk.

For amp-triggered startup, update the linked Pine64 to agent 9 using the versioned [agent helper](https://github.com/natsteff/unicorntunes/blob/v0.8.4/deploy/update-local-agent.sh). **Player settings → Start session on power-on** defaults to On. After a fresh boot the Docker server reads the Linux boot identity through the existing restricted SSH link, waits for the matching Soloist player and starts at most once for that boot. It leaves an existing session on another player in control and respects a host Pause or Stop after that boot. Install the agent and then power-cycle the player at the next normal use to test.

## Upgrade notes for v0.8.5

Update the Docker app for Host Desk autosave, the editing-player label, and the startup and final-request skip fixes. Settings save as you change them. The buttons that start or stop playback, apply live volume, share playlists, or perform maintenance are explicit actions.

**End Session** stops handoff, archives pending requests, and resets the gathering after the linked Pine64 accepts a graceful shutdown. For this action, update the UnicornTunes playback helper on the Pine64 and enable the exact shutdown command. Wait until the board shuts down before switching off the amp. [Pine64 shutdown setup](SOLOIST_DEVICE_SETUP.md#enable-graceful-shutdown)

## Upgrade notes for v0.8.6

Update the Docker app for the guest greeting, search jump and quick filters, mobile Host Desk install link, and compact Host Desk Playback search and queue. Player settings now has **Use the Main headline** and **Shuffle background playlist**. Shuffle defaults on for background playlists and is turned off before dispatching guest requests. Playback reads volume levels when the session starts.

After **End Session**, the Host Desk checks the linked Pine64’s reachability and reports its progress. A board becoming unreachable is not proof of a complete shutdown. Confirm the board has finished shutting down before switching off the amp. The v0.8.5 playback helper and shutdown permission remain sufficient.

## Upgrade notes for v0.8.7

Update the Docker app for the improved Artist Only catalog browser, guest request scroll, and shutdown progress. Artist Only shows matching Spotify artists and then their requestable tracks across available releases. The catalog loads in batches. Local artist matches are available through the local search action.

The generated player welcome highlights the player name in red. Spotify upcoming snapshots group consecutive duplicate listings without modifying Spotify’s queue.

End Session now shows the shutdown phase while it checks the linked Pine64. The existing helper and shutdown permission are sufficient. Confirm the board has finished shutting down before switching off the amp.

## Upgrade notes for v0.8.8

Update the Docker app on the UnicornTunes Docker host. Garage's existing playback helper supports this release. After the updated Host Desk shows v0.8.8, switch the Pine64's amp on and allow the linked player to start the session. Confirm Host Desk reports **Running**, then request a track to check automatic handoff from background music.

Power-on start waits for local playback readiness. A confirmed new boot clears the previous shutdown notice. Startup checks Spotify playback while its device comes online. Artist browsing shows **Top matches** when available and keeps the full catalog available below.

## Existing installation: repository / directory rename

The repository is now `https://github.com/natsteff/unicorntunes`. A directory rename must retain the existing Compose project identity. The supplied Compose file explicitly sets `name: foxtunes`, preserving the original `foxtunes-foxtunes-1` container and `foxtunes_foxtunes_data` volume regardless of the checkout directory name. Service/volume keys and FOXTUNES_* settings are retained for compatibility; the public URL is configurable, with unicorntunes.nate used in new examples. Changing repository/image names does not migrate or erase runtime data.

After moving the checkout to `/opt/unicorntunes` yourself, run:

```sh
cd /opt/unicorntunes
git remote set-url origin https://github.com/natsteff/unicorntunes.git
git pull --ff-only
sed -i 's|^FOXTUNES_IMAGE=.*|FOXTUNES_IMAGE=ghcr.io/natsteff/unicorntunes:latest|' .env
docker compose -f compose.yml -f compose.build.yml config --volumes
docker compose -f compose.yml -f compose.build.yml up -d --build
```

Keep the existing `.env` and volume. Do not run `down -v`. If a shell or `.env` already sets `COMPOSE_PROJECT_NAME`, it overrides the file: ensure it is `foxtunes` for this existing installation. Do not use `-p unicorntunes` with the existing data. A separate future installation can intentionally use a different `-p` project with its own data. The old GHCR package is not renamed or removed; this release publishes to the new `unicorntunes` image path. Existing `.env` files must update FOXTUNES_IMAGE explicitly, because they override the Compose default.


## Playlist browsing permissions (v0.3.0+)

After upgrading, reconnect Spotify once to grant `playlist-read-private` and `playlist-read-collaborative`. Use the trusted HTTPS flow or the [HTTP/loopback fallback](DEPLOY.md#spotify-login-http--loopback-fallback). Refreshing a previously granted token does not expand its permissions. In the host desk, use Guest playlist selection to enable playlists after contents access is verified. Enabling a private playlist shares its returned metadata/tracks with guest browsers. Spotify may restrict item access to owned/collaborative playlists. Local-file rows are informational; no local-file sync/download is performed.
