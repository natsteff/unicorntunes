<p align="center">
  <img src="web/foxtunes-logo.png" alt="UnicornTunes" width="600">
</p>

# UnicornTunes

## How it works

**Give everyone in the room a say in what plays next.** UnicornTunes turns your stereo into a shared jukebox for parties, listening rooms, and everyday gatherings. Guests scan a QR code to search Spotify, browse House Favorites and shared playlists, request tracks, and vote on what plays next. A fair queue gives each guest’s first request a protected turn, and background music keeps the room going between requests.

The **Docker web host** serves an app-like Guest Page that opens in a phone browser and can be added to the Home Screen. The same server provides the password-protected **Host Desk** on a phone or computer. From there, the host can choose a player, run the session, set request rules, share playlists, and check playback.

**You need a separate Spotify Connect playback device** to play music through the room’s speakers. We recommend running Spotify Soloist on a Pine64 or Raspberry Pi. Soloist also runs on supported Linux systems, Apple Silicon Macs, and x86-64 Windows PCs. You can also use any device with the Spotify app signed in to your playback account, as long as it appears in Spotify Connect. Optional features such as local-file playback and graceful shutdown require a compatible UnicornTunes playback helper. [Spotify Soloist downloads and supported platforms](https://developer.spotify.com/documentation/soloist/reference/downloads-and-updates)

<p align="center">
  <img src="docs/architecture.svg" alt="Browsers connect to the Docker web app; Spotify streams to Soloist and restricted SSH controls MPD on the separate playback device, which outputs to the speakers." width="440">
</p>

## Screenshots

Select any screenshot to view it at full size. The examples use demo tracks, names, and settings.

<table>
  <tr>
    <td align="center" valign="top"><strong>Guest Page on mobile</strong><br><a href="docs/images/readme/guest-mobile.png"><img src="docs/images/readme/guest-mobile.png" alt="Mobile Guest Page with Now Playing and the shared request queue" width="360"></a></td>
    <td align="center" valign="top"><strong>House Favorites</strong><br><a href="docs/images/readme/house-favorites-mobile.png"><img src="docs/images/readme/house-favorites-mobile.png" alt="House Favorites with play counts and request buttons" width="360"></a></td>
  </tr>
  <tr>
    <td align="center" valign="top"><strong>Search</strong><br><a href="docs/images/readme/search-mobile.png"><img src="docs/images/readme/search-mobile.png" alt="Song search with filters and request buttons" width="360"></a></td>
    <td align="center" valign="top"><strong>Playlists</strong><br><a href="docs/images/readme/playlists-mobile.png"><img src="docs/images/readme/playlists-mobile.png" alt="Playlists available to guests" width="360"></a></td>
  </tr>
  <tr>
    <td align="center" valign="top"><strong>Playlist tracks</strong><br><a href="docs/images/readme/playlist-tracks-mobile.png"><img src="docs/images/readme/playlist-tracks-mobile.png" alt="Tracks in a shared playlist with individual request buttons" width="360"></a></td>
    <td align="center" valign="top"><strong>Room stats · Top 40</strong><br><a href="docs/images/readme/top-40-mobile.png"><img src="docs/images/readme/top-40-mobile.png" alt="Room stats showing the Top 40 played view" width="360"></a></td>
  </tr>
  <tr>
    <td align="center" colspan="2" valign="top"><strong>Guest Page on desktop</strong><br><a href="docs/images/readme/guest-desktop.png"><img src="docs/images/readme/guest-desktop.png" alt="Desktop Guest Page with Now Playing and the request queue" width="740"></a></td>
  </tr>
</table>

### Host Desk Playback

<p align="center">
  <a href="docs/images/readme/host-playback.png"><img src="docs/images/readme/host-playback.png" alt="Host Desk Playback with a running demo session, player selection, and common playback controls" width="900"></a>
</p>

## Install

You need:

- A Docker host with Docker Compose and persistent storage.
- A separate Spotify Connect playback device paired or signed in to the same Spotify Premium account you authorize in UnicornTunes. We recommend using a dedicated Premium account if you have one available, such as a spare Premium Family account, to keep room playback separate from personal listening. To set up Soloist on Linux, follow the [dedicated player setup guide](SOLOIST_DEVICE_SETUP.md) or use the [player setup agent prompt](PLAYER_SETUP_AGENT_PROMPT.md).
- A Spotify Web API app and its Client ID. The Client ID, Soloist API key, and UnicornTunes host password serve different purposes.
- A URL your guests can reach. Use trusted HTTPS for browser-based Spotify authorization and Apple Shortcuts. A loopback authorization option is available for HTTP installations.

For pairing and troubleshooting, sign in to the Spotify desktop app with the playback account and use its device picker to test playback directly. Once setup is complete, you can close the desktop app for day-to-day use.

Follow the [Docker installation guide](DEPLOY.md) to configure the address, start the published image, retrieve the host password, and connect Spotify. For an existing installation, see [Upgrade notes](upgrade-notes.md) before replacing the container or changing the playback helper.

## Start a session

1. Power on the playback device and stereo. Confirm the paired player appears in Spotify and has working audio.
2. Open **Host Desk** at `/host` and sign in. In **Playback**, click **Refresh players**, then select the intended device.
3. To keep music playing between requests, choose a default in **Player settings → Default background music**. Browse Spotify playlists or enter a Spotify playlist, album, or artist link. **Playback → Current gathering settings** can override that choice for the current event.
4. In **Playback → Player & session**, leave **Use everyday settings** selected or choose a saved **Gathering profile**. Click **Start session**. If you chose a saved profile, confirm the new gathering. Confirm the status says **Running** and music is audible. If the player has no existing playback context or saved background music, add a request to give the session a track to start with.
5. Share the Guest Page URL or show its QR code. Guests can open the page in their browsers.

When background music is playing, guests can choose **Play Now** (the default) or **Let current track finish**. Both choices keep the normal request order. Once the last request ends, UnicornTunes can return to the configured background selection. Background playlist shuffle is configurable per player.

### Host Desk

| Tab | What you can do |
| --- | --- |
| **Playback** | Select or move the session, accept guest requests, see playback status, change live guest controls, monitor the **Active Timeline**, play announcements, and manage playback and the request queue. |
| **Music library** | Preview Spotify playlists, enable selected playlists for guests, browse local files, or open library scan and loudness settings. |
| **Gathering Setup** | Create, edit, clone, and delete gathering profiles. Set Guest Page visibility and build a Gathering Timeline. |
| **Player settings** | Set defaults for the selected player, configure audio and local playback, upload shared announcements, set a Player Alias Name, personalize the welcome heading, set request blocklists, and set up that player’s End Session shortcut and NFC tag. |
| **UnicornTunes settings** | Customize app-wide guest wording, room stats settings, and playlist visibility. |
| **Setup & troubleshooting** | Connect Spotify, check the player, download diagnostics, or generate a QR flyer. |

**Stop handoff** leaves current music playing. **Pause playback** also pauses the audio. **Resume playback** resumes audio. Use **Start session** to enable automatic request handoff again. **End Session** stops handoff, clears remaining requests, and resets the gathering. It works while a session is running or stopped. On standard Spotify Connect players it stops playback and leaves the device powered on. For a linked player that supports graceful shutdown, leave **Shut down player after ending session** checked to shut it down, or uncheck it to leave the player on. See [graceful shutdown setup](SOLOIST_DEVICE_SETUP.md#enable-graceful-shutdown) and [Apple Shortcuts and NFC](SOLOIST_DEVICE_SETUP.md#end-session-from-apple-shortcuts). Supported linked players can also [start a session after power-on](SOLOIST_DEVICE_SETUP.md#start-a-session-on-power-on).

**Clear queue** removes waiting requests. Uncheck **Stop currently playing track** to let the current track keep playing. Requests already handed off or awaiting verification stay available for review.

**Player Alias Name** shows the name reported by Spotify Connect until you save a custom name. The alias appears in UnicornTunes, including the default guest welcome. Save a blank field to return to the reported name.

### Request and Wi-Fi QR codes

The guest kiosk header has **Request from your phone** for the guest page. Configure a network under **UnicornTunes settings → Wi-Fi QR code** to show **Wi-Fi QR Code** in the Guest Page and Host Desk QR picker and as a separate button in the kiosk header. It also appears inside the ShopDesk mini player’s expanded panel. You can customize the popup title and instructions there. Visitors who can see the code can join the configured network.

### ShopDesk mini player

Open `/host?mode=shopdesk` on your UnicornTunes server for a compact view of the current track. Sign in to pause or resume playback, search tracks or artists, and choose **Play now** or **Add to queue**. The mini player uses the player already selected in Host Desk. **Resume** resumes audio. Use Host Desk to restart automatic request handoff.

### Reuse a gathering setup

Choose **Gathering Setup → New gathering profile** to save a recurring event such as Girls Night or Bourbon Night. A profile stores background music, fair queue, content and duration rules, repeat cooldown, the guest theme and suggested searches, Guest Page visibility, and an optional Timeline. Use **Clone** to create an editable copy of a saved profile. Leave its background blank to use the selected player’s usual choice. Profiles stay available until you delete them. Editing or deleting a profile leaves the active gathering and past Room stats intact.

In **Playback → Player & session**, choose a saved profile and click **Start session**. Confirm to archive waiting requests and reset Tonight stats and protected turns. Resolve any outstanding handoff first. **Use everyday settings** starts ordinary playback and keeps waiting requests. **Continue current gathering** resumes the active profile without resetting it. Changes under **Playback → Current gathering settings** apply to this event when a profile is active. Use **Playback → Live guest controls** to change which tools guests can see during the current gathering. Host shortcuts remain available under **During playback**.

Power-on auto-start and **Start session** work without a profile selection. Use **Player settings → Request blocklists** for track names, Spotify track URIs, and artist names that should be blocked across gatherings on that player. Existing blocklists remain the default for players without their own saved lists.

### Gathering Timeline

In **Gathering Setup**, open a profile, turn on **Enable Timeline**, and add actions for requests, Guest Page visibility, playback, designated tracks, or announcements. Save the profile and start a new gathering from it in **Playback**. The running gathering uses the Timeline it started with. Saved edits apply the next time you start a new gathering from that profile.

- **Time** sets when an action becomes eligible on the gathering’s start date in the configured timezone. Scheduled actions run in clock order. When two actions share a time, the editor order decides which runs first. Use **Preview execution order** to check it.
- **At scheduled time** allows an action to run mid-track. **After current track** waits for the track playing at the scheduled time to end or change, or runs when playback is already paused or idle.
- Leave **Time** blank for a manual action. In **Playback → Active Timeline**, use **Run action** when ready. The **Timing** choice applies to scheduled actions.

### Announcements

Use **Player settings → Announcements** to upload MP3s to the shared library. Play a clip from **Playback → Announcements** during a running session, including an everyday session. In the Timeline editor, choose **Upload announcement** or **Reuse announcement** to add a cue to a profile. Announcement playback requires a linked player with a compatible MPD helper. Google Cloud Text-to-Speech is optional for generating MP3s from text. [Playback helper setup](LOCAL_FILES.md#timeline-announcements) · [Google Cloud setup](DEPLOY.md#optional-google-cloud-announcement-audio)

## Share and listen

- **QR Codes** lets guests choose **Request from your phone** or **Wi-Fi QR Code** when Wi-Fi is configured. Host Desk also offers its own QR link, which requires host sign-in.
- **Setup & troubleshooting → Generate QR Code Flyer** downloads a color or black-and-white PDF with the guest URL and joining instructions. Print at actual size and trim to **5 inches wide by 8.5 inches tall**.
- Add the Guest Page or Host Desk to your phone's Home Screen. While signed in as host, use the UnicornTunes logo to switch between pages. The Home Screen app checks for updated frontend files when you bring it back to the foreground.
- Open `/display` directly for the **Guest kiosk** with larger controls and a guest QR. Use `/legacy` for **Guest kiosk for older iPads**. Find both URLs under **Setup & troubleshooting → Guest kiosk**. Both offer **Next guest** and reset the visitor after two idle minutes while retaining submitted requests and votes. Legacy iPad compatibility still needs on-device verification.

### Guest features

- Search Spotify by song, artist, album, or release year. Use **Artist Only** to choose an artist and browse tracks, or **Song Title Only** to narrow a search.
- Browse **House Favorites**, enabled **Playlists**, or **Browse Local Files** when an indexed local library is linked. Keep browsing while requesting tracks, then close the dialog to return to Now Playing and the queue.
- Choose a guest name, request songs, and vote on waiting requests. Your request starts with your vote. Guests can also **Like this song** during playback.
- Open **Room stats** for recent history, top tracks, trends, and a shareable recap. Eligible tracks can be requested from the stats. Signed-in hosts can add House Favorites from stats, Now Playing, search, local browsing, and playlists.
- When a gathering has a theme, suggested searches, or request restrictions, **Gathering Details** shows the shortcuts and active rules. Expand **See upcoming background tracks** for Spotify's preview when it is available. The request queue shows guest requests separately.
- **Coming up** shows the name and playback time of the latest confirmed announcement for the current gathering.

In fair mode, your first request per gathering gets a protected turn, every third selection goes to the oldest waiting request, and the selected next request is locked. **New gathering** resets event fairness and Tonight stats while preserving history. See [Room features](ROOM_FEATURES.md) for queue, guest identity, and play-count details.

### Share Spotify playlists

In **Music library → Playlists available to guests**, find playlists or open one by Spotify link. Use **Preview** to check track access and **Enable guest browsing** to share it. **Refresh enabled playlists** updates saved names and artwork. Enabling a private playlist shares its title and available tracks with guests.

By default, UnicornTunes limits the library to playlists the connected account owns or collaborates on. Followed playlists may appear in Spotify while their tracks remain unavailable to the app. See [Spotify authorization setup](DEPLOY.md#spotify-login-trusted-https) if you need to grant playlist permissions. The [upgrade notes](upgrade-notes.md#playlist-browsing-permissions-v030) cover reconnecting an older authorization.

## Optional local files

Set up [MPD and the restricted playback helper](LOCAL_FILES.md) to request music stored on the playback device. Once linked and indexed, local tracks can share the same request queue with Spotify. Local-only entries inside a Spotify playlist cannot be requested through Spotify.

For multiple linked players, use the **Local Music Manager** to upload batches to an idle Parent and sync its library to Child players. [Parent library setup and sync](LOCAL_FILES.md#manage-and-sync-the-parent-library)

After adding or replacing music, scan library changes. Optional loudness matching measures the original files and adjusts MPD volume per track. Changing the loudness target or calibration reference reuses existing measurements.

### Volume adjustment and distortion

- **Spotify volume** adjusts the selected Spotify Connect stream when the player supports it.
- **Local-file volume** controls MPD. With automatic loudness enabled, this sets the calibration reference.
- **Player output volume** affects all audio routed through the selected output. It requires a linked player and a compatible helper.
- Use the physical amp for everyday listening. Keep its level fixed while comparing Spotify with local files, and change one upstream control at a time. If you hear distortion, lower the last upstream level you raised.

See [device audio checks](SOLOIST_DEVICE_SETUP.md#inspect-and-calibrate-audio-levels) and the [loudness matching guide](LOCAL_FILES.md#cached-loudness-and-automatic-volume-v070).

## Troubleshooting and maintenance

For **Needs attention**, check which player is selected and whether audio is actually coming through the speakers. Open **Setup & troubleshooting** to verify the connected Spotify account, check player health, and download a diagnostic report while the problem is present. Review logs and reports before sharing. If a request is marked **Awaiting host review**, check the actual player before retrying or reconciling it.

The Docker data volume holds your settings, requests, favorites, history, and credentials. Keep private backups and preserve the existing volume when updating. A container restart requires a fresh host sign-in and leaves automatic handoff stopped until the session is started again. Maintain Soloist and the playback helper separately using the [device setup guide](SOLOIST_DEVICE_SETUP.md) and [upgrade notes](upgrade-notes.md#safe-updates-backups-and-rollback).

[Developer guide](developer.md)
