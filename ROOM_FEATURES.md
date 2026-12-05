# UnicornTunes room features (0.2.0)

## Guest identity and attribution

Phones remember a private guest identity for a year using an HttpOnly, SameSite cookie; the database stores a hash of its random token. Host authorization remains a separate, expiring session and is never restored by a guest cookie. Clearing cookies or using another device creates another identity. Display names are not authentication, and anonymous guests cannot be made cheat-proof without accounts.

The guest page asks for a name once. Skipping uses the literal `<Shy guy - name not provided>`. Unnamed host requests show `HOST - name not provided`. Requests and additional votes retain the name used when submitted. Changing your name affects future attribution. Your requests are highlighted and labelled in the shared queue. The requester contributes the initial vote and cannot vote twice. Existing requests receive their initial vote during migration; legacy names remain unknown.

Use **Setup & troubleshooting → Guest kiosk** in Host Desk to find the URLs for shared tablets. Open `/display` directly for the **Guest kiosk**, with touch-sized controls and a join QR. Open `/legacy` directly for **Guest kiosk for older iPads**, including the iPad 2. Open `/` for the regular Guest Page. On the shared tablet, open the desired URL in its browser before adding that page to the Home Screen. Both kiosks offer **Next guest** and reset identity after two idle minutes. Submitted requests stay in the queue. Sign out of Host Desk before leaving a shared tablet unattended. Guests can scan the join QR to keep their own identity on a personal device.

## Fair queue

Guests can have 20 waiting requests by default. A player can set a different limit, and an active gathering can override it. **How queue works, including bumping rules** shows the limit in effect and where it comes from. The cap counts waiting tracks only. Hosts can go over it by confirming each extra request. Host requests follow the same queue order as guest requests.


Fair mode defaults on. Each guest's first request per gathering gets a protected first turn. First turns are served in arrival order ahead of ordinary vote-ranked requests, except that every third selection takes the oldest waiting request. Subsequent requests are ranked by votes, with arrival order breaking ties.

One next request is reserved immediately and cannot be bumped by later votes or new arrivals. Reservations persist across restarts. Queue positions behind it show the projected selection order. The selection counter advances atomically when a request is committed for sending, before the Spotify operation. Failed/uncertain operations hold that selection for host reconciliation rather than retrying it.

The protected slot is the next **UnicornTunes request**, not a promise that it is the next item in Spotify's independent queue. Existing Spotify tracks can precede it. Host removal can cancel a waiting reservation, while handed-off requests require reconciliation. Turning fair mode off restores vote ranking behind the protected next request. For example, if Alex has ten requests and Sam adds a first request, the locked next track stays put. With Fair queue on, Sam’s first request moves ahead of ordinary requests, subject to the oldest-request turns. The host can skip the current track with **Next track** or remove any waiting request. Open the portrait flowchart from the queue help to see how the remaining positions are filled.

**New gathering** stops handoff, archives waiting requests, resets first-turn eligibility and the three-selection cycle, and starts a new Tonight period. It preserves history and the currently playing track. It refuses to reset while a handoff remains unresolved. Restarting the server never resets the gathering or resumes handoff automatically.

## Gathering profiles

Save named profiles in **Gathering Setup**, then choose one under **Playback → Player & session → Gathering profile**. Click **Start session** and confirm the new gathering. Power-on startup requires no profile selection.

A profile holds the background context, fair-queue and request rules, and guest theme and search shortcuts. The active gathering uses a copy. Editing or deleting the saved profile leaves the active copy and play history intact. **Use everyday settings** applies ordinary rules and preserves waiting requests and current Tonight stats. **Continue current gathering** resumes the active profile. Player blocklists apply across gatherings, with existing room-wide entries inherited until the player has its own saved lists.


Use **Guest Page controls** in a profile to show or hide Room stats, Search, House Favorites, Playlists, and Browse Local Files. All five default to visible. Use **Select all** or **Deselect all** to set them together. For a background-only gathering, choose background music and start a new gathering with all five off. **Host Desk → Playback → During playback** keeps all five shortcuts available so the host can still browse and request tracks.

Use **Playback → End Session** to close a running or stopped gathering. It clears remaining requests, resets the gathering and protected turns, and preserves history. On a standard Spotify Connect player it stops playback on the current session’s device. If Spotify cannot confirm playback stopped, the gathering still ends and Host Desk shows a warning. Linked players with a supported helper stop local playback before powering off. The shutdown notice stays visible while the check runs. Confirmed shutdown notices can be dismissed and expire after two minutes. An unverified shutdown warning remains until dismissed or resolved.

To turn off an idle linked player while a different player owns the session, choose it in **Playback** and use **Shut down selected player** beside **Move session here**. The current player keeps playing, and requests and gathering settings stay in place.

## Host configuration

Authenticated `/host` users can:

- Save named playback locations, select a player, and start/move the existing shared session there.
- Curate House Favorites from search. Saving a favorite does not request it. Guests can browse/request all favorites ordered by counted plays; the host can remove favorites.
- Set explicit-content filtering, maximum length, and repeat cooldown in a saved profile in Gathering Setup or for the current event under Playback → Current gathering settings. Set blocked track names/URIs and artist names in Player settings. Zero disables a numeric limit. Missing content ratings/durations fail closed when the respective restriction is enabled. Rules apply to favorites and are rechecked before dispatch. Newly blocked waiting songs remain visible for host removal; they cannot dispatch. Already handed-off Spotify songs cannot be recalled by a rule change.
- Set a theme banner and suggested searches. Themes are invitations, not automatically enforced genre restrictions.
- Customize all five text areas, select suggested wording, hide the eyebrow, or restore the original wording. All five original defaults are retained. Custom text is rendered as text, never HTML.
- Set the timezone used for month boundaries. Default: America/Chicago.

The header displays the build's actual version, supplied to Docker through APP_VERSION at release time. Source runs show `0.3.0-dev` unless UNICORNTUNES_VERSION is set.

## Observations, history, and stats

History starts when this version is installed; older listening is not invented. We record observed starts, plausible progress between fresh polls, host skips, end-near-finish transitions, and unknown outcomes. Seeks, long polling gaps, server downtime, and playback on another selected device do not earn listening credit. A counted play requires 30 observed seconds, or half the duration for a track shorter than 60 seconds. Counted does not mean completed or audibly verified. An end near the duration is labelled `ended-near-finish`, not proof of a full listen.

Room stats includes recent observations, Top 40 counted plays, additional upvotes, distinct-supporter crowd favorites, users ranked by plays or additional votes received, personal request history, a recap, weekly most-supported tracks, a monthly anthem, and a discovery spotlight. The spotlight is the played request with most additional votes and no earlier counted play in recorded history. Identical provided names are combined for user leaderboards; unnamed guests remain in history but are excluded from that leaderboard.

Tonight means the current host-started gathering, week means the last seven days, month means the current calendar month in the host's timezone, and All time covers retained data. Aggregate rankings cover the whole period; recent observations and personal history each show up to 100 entries. Recent history can be downloaded as text, and the recap copied for sharing. The current Like button allows one like per guest per observed requested play, independently of queue votes. A phone receives an in-page notice when its request becomes the protected next request.

## Playback health and Spotify upcoming

The guest view distinguishes requests open/paused, handoff status, playback pause, no active player, and stale observations. The host gets device/reconnection guidance and existing refresh/start/reconciliation controls. A collapsed read-only Spotify queue view uses one shared cache refreshed at most once per 30 seconds, not one API request per guest refresh. Errors retain the last successful timestamp rather than implying a fresh snapshot. These tracks have no guest votes or removal controls.

## Upgrade and validation

Use `ghcr.io/natsteff/unicorntunes:latest` or the numbered `0.2.0` tag. Existing volumes, credentials, queue and configuration are retained. Before migrating a database with requests, the application creates a private `web-pre-0.2.0.sqlite3` backup in the data directory. Host handoff starts stopped after restart.

Automated tests cover identity persistence, authorization, vote attribution, guaranteed turns, third-oldest selection, protected reservations, failed-operation holds, migration, music rules, favorites, stats, reactions, locations and observed play counts. Browser checks cover real Spotify search, guest onboarding, host configuration save, Room stats, and phone/tablet layouts. Audible long-run playback acceptance remains to be verified on the deployment.


## Host-selected playlists (0.3.0)

Hosts can browse their Spotify library, filter loaded pages, search Spotify playlists or open a playlist link/ID. Enabling a playlist verifies contents access and shares its metadata/tracks with guests; disabling it blocks further guest reads even while a cached page exists. Guests browse enabled playlists and request individual supported tracks through the existing queue. Local-file entries remain visible but cannot be requested until playback support is established.

Existing Spotify authorization must be renewed for playlist-read-private and playlist-read-collaborative. Spotify may limit track access to owned/collaborative playlists. Playlist discovery does not override that restriction. This feature provides no playlist downloads or MP3 transfer.


## Empty-queue recovery (0.3.1)

An enabled session remains ready after an observed track end. A fresh selected-device observation near the end followed by an elapsed, exhausted/empty playback state arms idle recovery. When a waiting request arrives, the worker starts the protected next request directly on the selected device; inserting it into Spotify's queue alone cannot restart an exhausted player. Acceptance still waits for observed playback, and uncertain starts are held without automatic retries.

Host Pause/Stop and mid-track pauses do not trigger recovery. Other active devices are not taken over; server restarts still require host Start. A stale observation is not treated as proof of exhaustion. Spotify polling cannot perfectly distinguish a manual stop exactly at the end from a natural ending. No automatic background playlist is selected when there are no requests.


## Requested-only history, first requests and likes (0.6.0)

Played history now requires a recorded dispatch attempt and observed playback on its selected device. A waiting request, a matching Spotify URI, background playback or an uncertain mutation is not sufficient. Queued Spotify starts must show a new/fresh playback transition; local starts additionally retain the owned MPD queue item ID. A repeated background playback of the same song is not attributed to its earlier request. Restarts do not create a second play for the same owned request or award downtime credit.

On the first upgrade to this version, the application backs up the SQLite database to a private `web-history-backup-*.sqlite3` file, then resets played history and likes. Requests, votes, profiles, House Favorites, shared playlists, queue fairness and configuration remain intact. Old handed-off requests that lack dispatch evidence are held for host reconciliation. Played rankings, recent history, play counts, repeat checks, recap play totals and favorite play sorting use only eligible requested plays. Request/vote statistics continue to use preserved user requests and votes. The host also has a backed-up history reset control for future use.

During a running session, the first request arriving to an empty request queue interrupts background music immediately on the next worker pass (normally within one second). It still respects the protected next request, host rules, the selected device and source-pause verification. It does not interrupt an actual requested track, an unresolved handoff, a host-stopped session or another active playback device.

The three positive reactions are replaced with **♥ Like this song** and its count. Each guest can like a requested play once; likes do not change queue order or add House Favorites. Legacy reaction API choices map to the same canonical like. Shared-tablet visitors can switch identity as before.

## Playback-device diagnosis and recovery (0.6.0)

With the optional restricted player connection configured, hosts can inspect Soloist service state, restart count, Spotify availability and categorized recent log hints. Raw journal lines, command lines, API keys and tokens are not returned. A running service and zero matching log messages do not establish a healthy Spotify connection or a root cause.

**Restart Soloist** is an explicit, confirmed host action against the fixed `soloist.service` user unit. It disables automatic handoff and refuses while a local track or unresolved handoff is present. It does not retry requests or automatically resume the session. After the player returns, refresh devices and start the session deliberately. There is no blind restart loop or takeover of another active device.
