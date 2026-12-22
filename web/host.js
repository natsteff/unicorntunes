/* Host-only navigation. Existing controls and handlers are retained when regrouped. */
function diagnosticFilename(generatedAt, timeZone) {
    const timestamp = new Date(generatedAt || Date.now());
    const parts = new Intl.DateTimeFormat('en-CA', {
        timeZone, year:'numeric', month:'2-digit', day:'2-digit',
        hour:'2-digit', minute:'2-digit', second:'2-digit', hourCycle:'h23'
    }).formatToParts(timestamp);
    const values = Object.fromEntries(parts.map(part => [part.type, part.value]));
    return `unicorntunes-diagnostics-${values.year}-${values.month}-${values.day}_${values.hour}-${values.minute}-${values.second}.json`;
}

const pendingSettingsSaves = new Set();
function bindSettingsAutosave(form, {status, scope=()=>'', read, apply, delay=650, controls, renderDraft, saved, rollback=false}){
    const drafts=new Map();
    const pending=new Map();
    let timer, saving=false;
    function trackPendingSave(){
        if(saving||pending.size)pendingSettingsSaves.add(form);
        else pendingSettingsSaves.delete(form);
    }
    function display(entry){
        if(entry&&scope()===entry.key)status.textContent=entry.status;
    }
    async function flush(){
        clearTimeout(timer);
        if(saving||!pending.size)return;
        const entry=pending.values().next().value;
        pending.delete(entry.key);
        if(!form.isConnected||!state.host){pending.clear();trackPendingSave();return;}
        saving=true;
        entry.status='Saving…';
        display(entry);
        try{
            const result=await apply(entry.value);
            if(drafts.get(entry.key)===entry){
                await refresh();
                if(drafts.get(entry.key)===entry){
                    drafts.delete(entry.key);
                    entry.status='Saved.';
                    if(scope()===entry.key)saved?.(result, entry.value);
                    display(entry);
                }
            }
        }catch(error){
            entry.status=error.message;
            if(rollback&&drafts.get(entry.key)===entry){
                drafts.delete(entry.key);
                if(scope()===entry.key)renderDraft?.(null);
            }
            display(entry);
            if(scope()!==entry.key)notify('A setting for the previous selection could not be saved.');
        }finally{
            saving=false;
            trackPendingSave();
            if(pending.size)flush();
        }
    }
    function queue(event, value){
        const key=scope();
        const entry={key,value:value??read(),status:'Waiting to save…'};
        drafts.set(key,entry);
        if(entry.value===null||(value===undefined&&form.checkValidity?.()===false)){
            pending.delete(key);
            trackPendingSave();
            entry.status='Check the highlighted fields before saving.';
            display(entry);
            return;
        }
        pending.set(key,entry);
        trackPendingSave();
        display(entry);
        clearTimeout(timer);
        if(event?.type==='change'&&event.target.matches('select,input[type=checkbox]')||!delay)flush();
        else timer=setTimeout(flush,delay);
    }
    for(const control of controls||[form]){
        const edit=event=>{
            if(event.type==='input'&&event.target.matches('select,input[type=checkbox]'))return;
            if(event.type==='change'&&!event.target.matches('select,input[type=checkbox]'))return;
            queue(event);
        };
        control.addEventListener('input',edit);
        control.addEventListener('change',edit);
    }
    form.addEventListener('submit',event=>{event.preventDefault();flush();});
    form.addEventListener('focusout',event=>{if(!form.contains(event.relatedTarget))flush();});
    return {draft:()=>drafts.get(scope())?.value, sync(){
        const draft=drafts.get(scope());
        if(draft)display(draft);
        else if(status.dataset.scope!==scope())status.textContent='';
        status.dataset.scope=scope();
    }, submit:value=>{queue(null,value);flush();}, flush};
}
function initializeHostDesk() {
    'use strict';
    if (window.renderHostDesk) return;
    const $ = id => document.getElementById(id);
    const controls = $('controls');
    let playerSettingsSelection='';
    const selectedDevice=()=>localSettingsDevice();
    const settingsOption=()=>Array.from($('devices').options).find(option=>option.value===selectedDevice());
    let shortcutBusy=false, shortcutDevice, shortcutGeneration=0;
    const saved = {};
    for (const id of ['room-host-tools','local-player-panel','host-playlist-tools','connection','devices','accepting','save','stop','refreshdevices','pause','skip','logout']) saved[id] = $(id);
    const spotifyLink = controls.querySelector('a[href="/api/host/spotify-login"]').parentElement;
    const volume = $('local-volume').closest('.local-field');
    const loudness = controls.querySelector('.local-loudness');
    const recovery = controls.querySelector('.player-recovery');
    const shell = document.createElement('div');
    shell.innerHTML = `
      <div class="host-help-links"><p id="host-start-reminder" class="muted"></p><a class="secondary host-guest-link" href="/">Guest page</a></div>
      <details id="host-start-guide" class="host-card"><summary>How to Start a Session</summary>
        <p><strong>Start automatically.</strong> With <strong>Start session on power-on</strong> enabled in Player settings, turn on the player and speakers. Garage has taken about a minute to start playing. Wait for <strong>Running</strong> before sending requests.</p>
        <p><strong>Start manually.</strong> If automatic start is off, refresh players, choose the room’s player, then select <strong>Start session</strong>. Check for Running and audible playback.</p>
        <p><strong>Restart the same gathering.</strong> Use <strong>Stop handoff</strong> to keep music playing, or <strong>Pause playback</strong> to stop the music. Then select <strong>Start session</strong>.</p>
        <p><strong>Optional: apply a gathering profile.</strong> In <strong>Playback → Player &amp; session</strong>, choose a saved profile, select <strong>Start session</strong>, and confirm the queue reset. Leave <strong>Use everyday settings</strong> selected for an ordinary start. Create and edit profiles in <strong>Gathering Setup</strong>. Power-on startup works as usual without a profile selection.</p>
        <button type="button" class="secondary" data-host-go="setup">Open Setup &amp; troubleshooting</button>
        <p class="host-shutdown-callout"><strong>Use End Session to close the gathering.</strong> If your linked Unicorn Player is shutting down, wait for it to finish before switching off the amp.</p>
      </details>
      <div id="host-soloist-expiry" class="host-shutdown-callout" hidden><p id="host-soloist-expiry-text" role="status"></p><button type="button" class="secondary" id="host-soloist-jump">Soloist updates</button></div>
      <div class="host-overview">
        <div><span class="host-eyebrow">SESSION STATUS</span><h3 id="host-state">Checking session…</h3><p id="host-now"></p><p id="host-next-step" role="status"></p></div>
        <div class="host-destination"><span class="host-eyebrow">CURRENT PLAYER</span><strong id="host-current-player">No player selected</strong><p id="host-observed-player" class="muted" hidden></p><span id="host-request-state"></span><p id="host-current-gathering"></p><p id="host-account-summary" class="muted">Spotify account: checking…</p></div>
      </div>
      <div class="host-navigation" role="tablist" aria-label="Host sections">
        <button id="host-tab-playback" type="button" role="tab" aria-controls="host-panel-playback" aria-selected="true">Playback</button>
        <button id="host-tab-music" type="button" role="tab" aria-controls="host-panel-music" aria-selected="false" tabindex="-1">Music library</button>
        <button id="host-tab-room" type="button" role="tab" aria-controls="host-panel-room" aria-selected="false" tabindex="-1">Gathering Setup</button>
        <button id="host-tab-player" type="button" role="tab" aria-controls="host-panel-player" aria-selected="false" tabindex="-1">Player settings</button>
        <button id="host-tab-application" type="button" role="tab" aria-controls="host-panel-application" aria-selected="false" tabindex="-1">UnicornTunes settings</button>
        <button id="host-tab-setup" type="button" role="tab" aria-controls="host-panel-setup" aria-selected="false" tabindex="-1">Setup &amp; troubleshooting</button>
      </div>
      <section id="host-panel-playback" class="host-panel" role="tabpanel" aria-labelledby="host-tab-playback" tabindex="0">
        <div class="host-panel-heading"><h3>Everyday playback</h3><p>Start requests, pause the music or skip a track. Setup is only needed when connecting or fixing a player.</p></div>
        <div class="host-playback-grid">
          <div class="host-card"><h4>Player &amp; session</h4><label for="devices">Use this playback device</label><div class="host-device-row"><div id="host-devices-slot"></div><div id="host-refresh-slot"></div></div>
            <p id="host-playback-account" class="muted"></p><label class="host-checkbox" for="accepting"><span id="host-accepting-slot"></span>Accept guest requests</label>
            <p class="muted">Choose Start or Move to apply a player selection. Guest request preferences save immediately.</p>
            <label for="host-gathering-choice">Gathering profile <span class="muted">(optional)</span></label>
            <select id="host-gathering-choice" aria-describedby="host-gathering-help"><option value="">Use everyday settings</option></select>
            <p class="muted" id="host-gathering-help">Create or edit profiles in the <strong>Gathering Setup</strong> tab.</p>
            <p id="host-pending" role="status" hidden></p><div class="host-help-links host-start-actions"><div id="host-start-slot"></div><button id="host-shutdown-standby" type="button" class="secondary" hidden>Shut down selected player</button></div><p id="host-start-help" class="muted"></p>
            <p id="host-standby-status" class="host-shutdown-callout" role="status"></p><button id="host-standby-dismiss" type="button" class="secondary" hidden>Dismiss shutdown notice</button>
          </div>
          <div class="host-card"><h4>During playback</h4>
            <div class="host-action-row"><div id="host-pause-slot"></div><p id="host-pause-help">Pause audio and stop automatic request handoff.</p></div>
            <div class="host-action-row"><div id="host-skip-slot"></div><p>Play the next request; if none is waiting, advance Spotify.</p></div>
            <div class="host-action-row"><button id="host-play-announcements" type="button" class="secondary">Announcements</button><p>Play a clip on the current linked player.</p></div>
            <dialog id="host-announcement-picker" aria-labelledby="host-announcement-picker-title">
              <h3 id="host-announcement-picker-title">Announcements</h3>
              <label for="host-announcement-clip">Clip</label><select id="host-announcement-clip"></select>
              <p id="host-announcement-feedback" role="status"></p>
              <div class="buttons"><button type="button" id="host-announce-now">Play announcement</button>
                <form method="dialog"><button class="secondary">Close</button></form></div>
            </dialog>
            <div class="host-action-row"><button id="host-clear-queue" type="button" class="secondary">Clear queue</button><p>Remove waiting requests and optionally stop playback.</p></div>
            <p id="host-clear-queue-status" role="status" hidden></p>
            <dialog id="host-clear-queue-dialog" aria-labelledby="host-clear-queue-title">
              <h3 id="host-clear-queue-title">Clear the request queue?</h3>
              <p>Waiting requests will be removed. The gathering and play history will be kept.</p>
              <label class="host-checkbox"><input id="host-clear-stop-track" type="checkbox" checked> Stop currently playing track</label>
              <p id="host-clear-queue-help" class="muted"></p>
              <form method="dialog" class="buttons">
                <button class="secondary" value="cancel" autofocus>Cancel</button>
                <button class="host-danger" value="clear">Clear queue</button>
              </form>
            </dialog>
            <div class="host-action-row"><div id="host-stop-slot"></div><p>Stop automatic handoff. Music already playing continues.</p></div>
            <div class="host-action-row"><button id="host-end-session" type="button" class="host-danger">End Session</button><div>
              <p id="host-end-help">Clear remaining requests and reset the gathering.</p>
              <label id="host-end-shutdown-choice" class="host-checkbox" hidden><input id="host-end-shutdown" type="checkbox" checked> Shut down player after ending session</label>
            </div></div><p id="host-end-status" class="host-shutdown-callout" role="status"></p><button id="host-end-dismiss" type="button" class="secondary" hidden>Dismiss shutdown notice</button>
            <div class="buttons host-guest-tools" aria-label="Host browsing shortcuts">
              <button type="button" class="secondary" data-host-guest-tool="search">Search</button>
              <button type="button" class="secondary" data-host-guest-tool="favorites">House Favorites</button>
              <button type="button" class="secondary" data-host-guest-tool="playlists">Playlists</button>
              <button type="button" class="secondary" data-host-guest-tool="local">Browse Local Files</button>
              <button type="button" class="secondary" data-host-guest-tool="stats">Room stats</button>
            </div>
          </div>
        </div>
        <p id="host-background-status" role="status"></p>
        <div id="host-background-warning" class="host-card" hidden><p>No background music selected for this configuration. Choose a playlist to keep music playing after requests run out.</p><button type="button" class="secondary" data-background-pick="player">Choose a playlist</button></div>
        <p id="host-announcement-playback-status" role="status" hidden></p>
        <section id="host-announcement-test" class="host-card" hidden>
          <h4>Test announcements on the session player</h4>
          <div id="host-announcement-test-list"></div>
          <p id="host-announcement-test-status" role="status"></p>
        </section>
        <section id="host-timeline-run" class="host-card" hidden>
          <h4>Active Timeline</h4>
          <div id="host-timeline-run-items"></div>
          <p id="host-timeline-run-status" role="status"></p>
        </section>
        <details id="host-live-guest" class="host-card" hidden>
          <summary>Live guest controls</summary>
          <form id="host-live-guest-form" class="host-settings-form">
            <div id="host-live-guest-fields"></div>
            <button type="submit" class="secondary">Apply guest controls</button>
            <p id="host-live-guest-status" role="status"></p>
          </form>
        </details>
        <div class="host-help-links" id="host-playback-shortcuts"><button type="button" class="secondary" data-host-volume>Volume controls</button><button type="button" class="secondary" data-host-go="player">Player settings</button><button type="button" class="secondary" data-host-go="setup">Player setup &amp; connection help</button></div>
        <details class="host-card" id="host-current-gathering-settings">
          <summary>Current gathering settings</summary>
        <div class="host-card"><h4>Background music for this gathering</h4><p>Overrides the selected player’s default until you restore it or start a new gathering.</p>
        <button type="button" class="secondary" data-background-pick="gathering">Browse Spotify playlists</button><form class="host-settings-form" id="host-gathering-background"><label for="host-override-uri">Spotify link or URI</label><input id="host-override-uri" type="text" maxlength="200" aria-describedby="host-gathering-background-name"><p id="host-gathering-background-name" class="background-selection"></p><button id="host-restore-background" type="button" class="secondary">Restore player default</button></form><p id="host-gathering-background-status" role="status"></p></div>
        <div id="host-room-slot"></div>
        </details>
      </section>
      <section id="host-panel-music" class="host-panel" role="tabpanel" aria-labelledby="host-tab-music" tabindex="0" hidden>
        <div class="host-panel-heading"><h3>Music library</h3><p>Choose playlists for guests and maintain the local library.</p></div>

        <button id="host-library-browse" type="button" class="secondary" aria-describedby="host-library-browse-player">Browse Local Files</button>
        <p id="host-library-browse-player" class="muted" role="status"></p><div id="host-playlists-slot"></div>
        <button type="button" class="secondary" data-host-volume>Local library scan &amp; loudness matching</button>
      </section>
      <section id="host-panel-room" class="host-panel" role="tabpanel" aria-labelledby="host-tab-room" tabindex="0" hidden>
        <div class="host-panel-heading"><h3>Gathering Setup</h3><p>Save a playlist, rules, and theme for events you host again. Choose a profile in Playback when you’re ready to start a new gathering.</p>
          <div class="buttons"><button type="button" id="host-add-gathering-profile">New gathering profile</button></div></div>
        <div class="host-card"><h4>Existing Gathering Profiles</h4>
          <div id="host-gathering-profiles"></div>
        </div>
        <section id="host-profile-editor" class="host-card" aria-labelledby="host-profile-title" hidden>
          <div class="sectionhead"><h3 id="host-profile-title">Gathering profile</h3><button type="button" id="host-profile-close" class="secondary">Cancel</button></div>
          <form id="host-profile-form" class="host-settings-form">
            <div id="host-profile-fields" class="config-grid"></div>
            <button type="submit">Save profile</button><p id="host-profile-status" role="status"></p>
          </form>
        </section>
      </section>
      <section id="host-panel-player" class="host-panel" role="tabpanel" aria-labelledby="host-tab-player" tabindex="0" hidden>
        <div class="host-panel-heading"><h3>Player settings</h3><p><strong id="host-editing-player">No player selected</strong></p><label for="host-settings-device">Choose a player to configure</label>
          <select id="host-settings-device"></select><p class="muted" id="host-settings-availability" role="status"></p>
          <button id="host-hide-device" type="button" class="secondary">Hide Device</button>
          <details id="host-hidden-devices"><summary>Hidden devices</summary><ul id="host-hidden-device-list"></ul></details>
          <p id="host-device-management-status" role="status"></p></div>
        <nav id="host-player-sections" class="buttons" aria-label="Player settings sections">
          <button type="button" class="secondary" data-player-section="host-player-library">Local library</button>
          <button type="button" class="secondary" data-player-section="host-audio-levels">Volume</button>
          <button type="button" class="secondary" data-player-section="host-player-requests">Requests</button>
          <button type="button" class="secondary" data-player-section="host-player-identity">Name &amp; welcome</button>
          <button type="button" class="secondary" data-player-section="host-player-shortcuts">Apple Shortcuts</button>
          <button type="button" class="secondary" data-player-section="host-soloist-card">Soloist</button>
        </nav>
        <div class="host-card" id="host-player-library"><h4>Local music library</h4>
          <form id="host-library-role-form" class="host-settings-form">
            <label for="host-library-role">Library role</label>
            <select id="host-library-role"><option value="solitary">Solitary</option><option value="parent">Parent</option><option value="child">Child</option></select>
            <p class="muted" id="host-library-role-help"></p>
            <button id="host-library-verify" class="secondary" type="button" hidden>Verify library helper</button>
            <div id="host-library-helper-controls" hidden>
              <div class="buttons">
                <button id="host-library-helper-check" type="button" class="secondary">Check helper version</button>
                <button id="host-library-helper-update" type="button" class="secondary" hidden>Update library helper</button>
              </div>
              <label class="host-inline-toggle"><input id="host-library-helper-auto" type="checkbox">Update library helper automatically when idle</label>
              <p id="host-library-helper-status" role="status"></p>
            </div>

            <p id="host-library-child-help" class="muted" hidden></p>
            <p id="host-library-role-status" role="status"></p>
          </form>
          <details class="host-maintenance"><summary>Local library scan &amp; loudness matching</summary><div id="host-loudness-slot"></div></details>
          <section id="host-library-manager" hidden aria-labelledby="host-library-manager-title">
            <h5 id="host-library-manager-title">Local Music Manager</h5>
            <button id="host-library-read" type="button" class="secondary">Check drive space</button>
            <p id="host-library-status" role="status"></p>
            <ul id="host-library-players"></ul>
            <details><summary>Indexed music</summary>
              <button id="host-library-refresh-index" type="button" class="secondary">Refresh indexed music</button>
              <p id="host-library-index-status" class="muted" role="status"></p>
              <ul id="host-library-tracks"></ul>
            </details>
            <div class="host-library-actions">
              <button id="host-library-preview" type="button" class="secondary" aria-describedby="host-library-preview-warning">Preview sync</button>
              <a href="#host-loudness-slot" id="host-library-analysis-link">Open library scan and loudness analysis</a>
            </div>
            <form id="host-library-upload" class="host-settings-form">
              <label for="host-library-file">Upload audio files</label>
              <input id="host-library-file" type="file" multiple accept=".aac,.aiff,.alac,.ape,.flac,.m4a,.mp3,.ogg,.opus,.wav,.wma" aria-describedby="host-library-upload-help" required>
              <button type="submit" class="secondary">Upload</button>
              <p id="host-library-upload-help" class="muted" role="status"></p>
            </form>
            <button id="host-library-force" type="button" hidden>Force sync</button>
            <p id="host-library-preview-warning" class="muted" hidden>Playback may stutter while the sync preview checks files.</p>
            <p id="host-library-preview-status" role="status"></p>
            <div id="host-library-preview-results"></div>
          </section>
        </div>
        <div class="host-card" id="host-announcement-upload-card"><h4>Announcements</h4>
          <p>MP3s uploaded here go into the shared announcement library. Use Announcements in Playback to play them on the current linked player.</p>
        </div>
        <div class="host-card" id="host-player-requests"><h4>Guest request rules</h4>
          <form id="host-player-waiting-limit" class="host-settings-form">
            <label for="host-waiting-limit">Waiting requests per guest</label>
            <input type="number" id="host-waiting-limit" min="1" max="1000">
            <p class="muted">Caps how many requests each guest can have waiting at once. Leave blank for 20. A gathering can override this limit.</p>
            <p id="host-waiting-limit-status" role="status"></p>
          </form>
          <form id="host-player-blocklists" class="host-settings-form">
            <label for="host-blocked-tracks">Blocked tracks (one per line)</label>
            <textarea id="host-blocked-tracks" aria-describedby="host-blocked-tracks-help"></textarea>
            <p class="muted" id="host-blocked-tracks-help">Enter an exact track name or Spotify track URI to block it from requests on this player.</p>
            <label for="host-blocked-artists">Blocked artists (one per line)</label>
            <textarea id="host-blocked-artists" aria-describedby="host-blocked-artists-help"></textarea>
            <p class="muted" id="host-blocked-artists-help">Enter an exact artist name to block requests for their tracks on this player. Both lists ignore capitalization and apply across gatherings.</p>
            <p id="host-blocklists-status" role="status"></p>
          </form>
        </div>
        <div class="host-card" id="host-player-shortcuts"><h4>Apple Shortcuts</h4>
          <form id="host-player-shortcut-links" class="host-settings-form">
            <label for="host-shortcut-import-link">NFC End Session shortcut iCloud link</label><input id="host-shortcut-import-link" type="url" maxlength="2048">
            <a id="host-open-shortcut-import" target="_blank" rel="noopener noreferrer" hidden>Open shared shortcut</a>
            <p class="muted">Consider excluding the shutdown credential before sharing. If you include it, anyone with the shortcut who can reach UnicornTunes can end this player’s session. Share only with trusted people, even on a LAN.</p>
            <label for="host-shortcut-guide-link">NFC tag setup guide link</label><input id="host-shortcut-guide-link" type="url" maxlength="2048">
            <a id="host-open-shortcut-guide" target="_blank" rel="noopener noreferrer" hidden>Open saved NFC setup guide</a>
            <p class="muted">Each iPhone scans the tag and links it to the imported shortcut once. <a href="https://github.com/natsteff/unicorntunes/blob/main/SOLOIST_DEVICE_SETUP.md#end-session-from-apple-shortcuts" target="_blank" rel="noopener noreferrer">See illustrated setup instructions</a>.</p>
          </form><p id="host-shortcut-links-status" role="status"></p>
          <p id="host-shortcut-player" class="muted"></p>
          <div class="buttons"><button id="host-shortcut-create" type="button" class="secondary">Create shortcut credential</button><button id="host-shortcut-revoke" type="button" class="secondary">Revoke credential</button></div>
          <p id="host-shortcut-status" role="status"></p>
          <div id="host-shortcut-credentials" hidden><div class="host-settings-form">
            <p>In Shortcuts, add Get Contents of URL with method POST. Set the Authorization header to the value below. Keep it private and assign the shortcut to the NFC tag in an iPhone automation.</p>
            <label for="host-shortcut-url">Shortcut URL</label><input id="host-shortcut-url" type="text" readonly>
            <label for="host-shortcut-auth">Authorization header value</label><input id="host-shortcut-auth" type="text" readonly autocomplete="off">
          </div></div>

        </div>
        <div class="host-card"><h4>Default background music</h4><p id="host-default-player"></p>
        <p id="host-default-name"></p><label class="host-inline-toggle"><input id="host-background-shuffle" type="checkbox"> Shuffle background playlist</label><p id="host-background-shuffle-status" role="status"></p><button type="button" class="secondary" data-background-pick="player">Browse Spotify playlists</button><form class="host-settings-form" id="host-background-form"><label for="host-background-uri">Spotify playlist, album or artist link or URI</label><input id="host-background-uri" type="text" maxlength="200"></form><p id="host-default-status" role="status"></p></div>
        <div class="host-card" id="host-player-identity"><h4>Player name &amp; guest welcome</h4>
          <form id="host-player-alias-form" class="host-settings-form">
            <label for="host-player-alias">Player Alias Name</label>
            <input id="host-player-alias" type="text" maxlength="100" aria-describedby="host-player-alias-help">
            <p id="host-player-alias-help" class="muted">Use a friendly name in UnicornTunes. Clear the field to restore the Spotify Connect name.</p>

            <p id="host-player-alias-status" role="status"></p>
          </form>

          <label class="host-inline-toggle"><input type="checkbox" id="host-main-headline-mode"> Use the Main headline</label>
          <p id="host-headline-mode-status" role="status"></p>
          <div id="host-inherited-preview" hidden><strong>Headline Preview:</strong><p id="host-main-headline-preview" class="headline-preview"></p></div><form id="host-player-welcome-form" class="host-settings-form">
          <div class="headline-fields">
            <label for="host-player-welcome">Welcome for this player<input type="text" id="host-player-welcome" maxlength="300"></label>
            <label for="host-player-accent">Highlight in red for player headline<input type="text" id="host-player-accent" maxlength="300"></label>
            <div class="headline-preview-group"><strong>Headline Preview:</strong><p id="host-player-welcome-preview" class="headline-preview"></p></div>
          </div>
          <p class="muted">Leave blank to use the default welcome.</p><p id="host-player-welcome-current" class="muted"></p>
          <div class="buttons"><button type="button" class="secondary" id="host-player-welcome-restore">Reset to default</button></div>
        </form><p id="host-player-welcome-status" role="status"></p></div>
        <div class="host-card" id="host-power-card" hidden><h4>Power-on behavior</h4>
          <form id="host-player-power-form" class="host-settings-form">
            <label><input type="checkbox" id="host-player-power"> Start session on power-on</label>
            <p class="muted">When its amp boots the linked Unicorn Player, the player can start its own session once Soloist is available.</p>

          </form><p id="host-player-power-save-status" role="status"></p><p id="host-player-power-status" role="status"></p>
          <button id="host-helper-check" type="button" class="secondary">Check playback helper</button>
          <a href="https://github.com/natsteff/unicorntunes/blob/v0.8.5/README.md#upgrade-notes-for-v085">Playback helper update instructions</a>
          <p id="host-helper-status" role="status"></p>
        </div>
        <section id="host-audio-levels" class="host-card" tabindex="-1" aria-labelledby="host-volume-title">
          <h4 id="host-volume-title">Volume controls</h4>
          <p>Use Spotify and local-file levels to balance the sources. Player output affects both sources on this device. Use the amp for everyday listening volume.</p><p class="muted">Refresh to check the reported Spotify, MPD, and output levels. <a href="#host-loudness-slot" id="host-loudness-link">Open loudness matching</a>.</p>
          <p id="host-volume-device"></p>
          <button id="host-refresh-volumes" type="button" class="secondary">Refresh volume levels</button>
          <div class="host-volume-grid">
            <form id="host-spotify-volume-form">
              <h5>Spotify volume</h5><p class="muted" id="host-spotify-volume-help">Changes Spotify on the selected Connect player.</p>
              <label for="host-spotify-volume">Spotify level (0–100)</label><input id="host-spotify-volume" placeholder="Unavailable" type="number" min="0" max="100" step="1" required>
              <button type="submit" class="secondary">Apply Spotify volume</button><p id="host-spotify-volume-status" role="status"></p><p id="host-spotify-volume-levels" class="muted"></p>
            </form>
            <div id="host-volume-slot"><h5>Local-file volume</h5><p class="muted">Local files through MPD.</p><p id="host-local-volume-binding" role="status"></p></div>
            <form id="host-output-volume-form">
              <h5>Player output volume</h5><p class="muted">Changes all audio routed through the default PulseAudio output. PulseAudio controls persistence on the player.</p>
              <label for="host-output-volume">Output level (0–100)</label><input id="host-output-volume" placeholder="Not read yet" type="number" min="0" max="100" step="1" required>
              <button type="submit" class="secondary">Apply output volume</button><p id="host-output-volume-status" role="status"></p>
            </form>
          </div>
          <p class="muted">Use the stereo’s physical volume knob or remote for the final speaker level.</p>
        </section>
        <section class="host-card" id="host-soloist-card" hidden>
          <h4 id="host-soloist-heading" tabindex="-1">Soloist updates</h4>
          <p id="host-soloist-player"></p>
          <div class="buttons">
            <button type="button" class="secondary" data-soloist-action="status">Read update status</button>
            <button type="button" class="secondary" data-soloist-action="check">Check for update</button>
            <button type="button" class="secondary" data-soloist-action="stage">Download and stage</button>
            <button type="button" class="secondary" data-soloist-action="apply">Apply and restart</button>
          </div>
          <p id="host-soloist-update-status" role="status"></p>
          <form id="host-soloist-opt-in" class="host-settings-form">
            <label class="host-inline-toggle"><input type="checkbox" id="host-soloist-scheduled"> Apply staged updates when this player is idle</label>
            <p id="host-soloist-opt-in-status" role="status"></p>
          </form>
          <p class="muted">The optional player timer checks and stages new builds. Automatic installation uses the shared maintenance hour.
            <button type="button" class="secondary" data-host-go="application" id="host-soloist-settings-link">Open maintenance schedule</button>
          </p>
        </section>
        <div id="host-local-slot"></div>
        <div class="host-card" id="host-playback-helper-card" hidden>
          <h4>Playback helper</h4>
          <p id="host-playback-helper-versions" class="muted"></p>
          <div class="buttons">
            <button id="host-playback-helper-check" type="button" class="secondary">Check playback helper</button>
            <button id="host-playback-helper-update" type="button" class="secondary" hidden>Update playback helper</button>
          </div>
          <p id="host-playback-helper-status" role="status"></p>
        </div>
      </section>
      <section id="host-panel-application" class="host-panel" role="tabpanel" aria-labelledby="host-tab-application" tabindex="0" hidden>
        <div class="host-panel-heading"><h3>UnicornTunes settings</h3><p>Set the guest page wording and stats timezone.</p></div>
        <div id="host-app-settings-slot"></div>
        <section class="host-card">
          <h4>Wi-Fi QR code</h4>
          <p class="muted">Anyone who can view the kiosk QR code can join this network. Clear the network name and save to disable it.</p>
          <form id="host-guest-wifi" class="host-settings-form">
            <div class="host-setting-fields">
              <label for="host-wifi-ssid">Network name (SSID)<input id="host-wifi-ssid" type="text" maxlength="32"></label>
              <label for="host-wifi-security">Security
                <select id="host-wifi-security"><option value="WPA">WPA/WPA2 personal</option><option value="nopass">Open (no password)</option></select>
              </label>
            </div>
            <label for="host-wifi-password">Network password</label>
            <input id="host-wifi-password" type="password" autocomplete="new-password" maxlength="64" placeholder="Leave blank to keep the saved password">
            <label for="host-wifi-popup-title">Popup title</label>
            <input id="host-wifi-popup-title" type="text" maxlength="80">
            <label for="host-wifi-popup-instructions">Popup instructions</label>
            <textarea id="host-wifi-popup-instructions" maxlength="240" rows="2"></textarea>
            <p class="muted">Leave either popup field blank to use its default wording.</p>
            <button type="submit" class="secondary">Save Wi-Fi settings</button>
            <p id="host-wifi-status" role="status"></p>
          </form>
        </section>

        <div class="host-card"><h4>Spotify playlist visibility</h4>
          <label class="host-inline-toggle"><input type="checkbox" id="host-restrict-playlists"> Only show owned and collaborative Spotify playlists</label>
          <p class="muted">Followed-only playlists can have track-access errors or unreliable shuffle and background playback. Existing selections are retained.</p>
          <p id="host-playlist-visibility-status" role="status"></p>
        </div>
        <div class="host-card"><h4>House background playlist</h4><p>Used when the gathering and player have no background selection.</p>
        <p id="host-house-name"></p><button type="button" class="secondary" data-background-pick="house">Browse Spotify playlists</button>
        <form class="host-settings-form" id="host-house-form"><label for="host-house-uri">Spotify link or URI</label><input id="host-house-uri" type="text" maxlength="200"></form><p id="host-house-status" role="status"></p></div>
        <section class="host-card">
          <h4 id="host-soloist-schedule-heading" tabindex="-1">Soloist maintenance schedule</h4>
          <p>These defaults apply across linked players. Enable automatic installation for each player in Player settings.</p>
          <form id="host-soloist-schedule" class="host-settings-form">
            <div class="host-setting-fields">
              <label for="host-soloist-hour">Maintenance hour (0–23, UnicornTunes timezone)
                <input type="number" id="host-soloist-hour" min="0" max="23" value="3" required>
              </label>
              <label for="host-soloist-warn-days">Warn before expiry (days)
                <input type="number" id="host-soloist-warn-days" min="0" max="90" value="14" required>
              </label>
            </div>
            <p id="host-soloist-schedule-status" role="status"></p>
          </form>
        </section>
      </section>
      <section id="host-panel-setup" class="host-panel" role="tabpanel" aria-labelledby="host-tab-setup" tabindex="0" hidden>
        <div class="host-card"><h4>Guest kiosk</h4>
          <p>Open the URL directly on the shared tablet. To dedicate the tablet to the kiosk, add that page to its Home Screen.</p>
          <ul>
            <li><a href="/display" target="_blank" rel="noopener">Guest kiosk</a> (<code>/display</code>) for current tablets.</li>
            <li><a href="/legacy" target="_blank" rel="noopener">Guest kiosk for older iPads</a> (<code>/legacy</code>) for the lightweight interface.</li>
            <li><a href="/" target="_blank" rel="noopener">Guest Page</a> (<code>/</code>) for personal devices.</li>
          </ul>
        </div>
        <div class="host-panel-heading"><h3>Setup &amp; troubleshooting</h3><p>Check Spotify authorization and diagnose playback connections.</p></div>
        <div class="host-card">
          <h4>Announcement voices</h4>
          <p>Choose which voices appear in the Timeline and audition them on this device.</p>
          <form id="host-announcement-form" class="host-settings-form">
            <div id="host-announcement-voices"></div>
            <button type="submit" class="secondary">Save available voices</button>
          </form>
          <div id="host-announcement-preview"></div>
          <p id="host-announcement-setup-status" role="status"></p>
        </div>
        <div class="host-card"><h4>Generate QR Code Flyer</h4><p>Download a 5 × 8.5 inch portrait PDF with the guest address and QR code.</p>
          <div class="buttons"><a href="/api/host/qr-flyer.pdf" download="unicorntunes-qr-flyer.pdf">Color PDF</a><a href="/api/host/qr-flyer.pdf?format=bw" download="unicorntunes-qr-flyer-bw.pdf">Black-and-white PDF</a></div>
        </div>
        <div class="host-card" id="host-spotify-slot"><h4>Spotify authorization</h4><p class="muted">Use the same Spotify account as the playback device. Reconnect only when changing accounts, granting permissions or fixing authorization.</p></div>
        <div class="host-card"><h4>Connected Spotify account</h4><p id="host-account-details" role="status">Checking authorization…</p><p class="muted">This is UnicornTunes' authorized Spotify account. It does not independently verify Soloist pairing. Account checks are cached for up to five minutes.</p><button id="host-account-refresh" type="button" class="secondary">Check account</button></div><div class="host-card"><h4>Playback diagnostics</h4><p>Download recent actions, transitions and failures for troubleshooting. Credentials, account names and raw Spotify responses are omitted. Track/player identifiers are hashed. Reports cover recent activity since this container started.</p><button id="host-diagnostics-download" type="button" class="secondary">Download diagnostic report</button><p id="host-diagnostics-status" role="status"></p></div><div class="host-card" id="host-recovery-slot"></div><button type="button" class="secondary" data-host-go="player">Open player settings</button>
      </section>
      <div class="host-account-row"><a href="/">Open guest page ↗</a><div id="host-logout-slot"></div></div>`;
    controls.replaceChildren(shell);
    const put = (id, slot) => $(slot).append(saved[id]);
    put('devices','host-devices-slot');put('refreshdevices','host-refresh-slot');
    put('accepting','host-accepting-slot');put('save','host-start-slot');
    put('pause','host-pause-slot');put('skip','host-skip-slot');put('stop','host-stop-slot');
    put('logout','host-logout-slot');put('room-host-tools','host-room-slot');
    put('local-player-panel','host-local-slot');put('host-playlist-tools','host-playlists-slot');
    $('host-volume-slot').append(volume);$('host-loudness-slot').append(loudness);
    $('host-recovery-slot').append(recovery);$('host-spotify-slot').append(spotifyLink,saved.connection);
    $('local-player-panel').querySelector('summary').textContent='Local-file player connection';
    recovery.querySelector('h3').textContent='Player health & recovery';
    recovery.querySelector('p').textContent='Check health if the player disappears or cannot be controlled. Restarting Soloist may interrupt audio and leaves request handoff stopped.';
    $('refreshdevices').textContent='Refresh players';$('stop').textContent='Stop handoff';
    $('pause').textContent='Pause music';$('skip').textContent='Next track';
    $('logout').textContent='Sign out of host controls';
    const management=document.createElement('section');
    management.className='host-playback-library';
    window.mountHostPlayback = layout => management.append(layout);
    $('host-panel-playback').append(management);
    const locationsSlot=document.createElement('div');
    locationsSlot.id='host-locations-slot';
    $('host-panel-playback').append(locationsSlot);
    $('host-library-browse').onclick=()=>{
        select('playback');
        $('browse-local').click();
    };
    const guestToolButtons={search:'guest-search-jump',favorites:'open-favorites',playlists:'open-playlists',
                            local:'browse-local',stats:'open-stats'};
    controls.querySelectorAll('[data-host-guest-tool]').forEach(button=>{
        button.onclick=()=>$(guestToolButtons[button.dataset.hostGuestTool]).click();
    });
    function openLibraryAnalysis(event){
        event?.preventDefault();
        const panel=$('host-loudness-slot').closest('details');
        panel.open=true;
        panel.querySelector('summary').focus();
        panel.scrollIntoView({block:'nearest'});
    }
    $('host-loudness-link').onclick=openLibraryAnalysis;
    controls.querySelectorAll('[data-host-volume]').forEach(button=>{
        button.onclick=()=>{
            select('player');
            $('host-audio-levels').scrollIntoView({block:'start'});
            $('host-audio-levels').focus({preventScroll:true});
        };
    });
    const tabs = Array.from(controls.querySelectorAll('[role="tab"]'));
    function select(name, focus=false) {
        const openingMusic=name==='music'&&$('host-panel-music').hidden;
        for (const tab of tabs) {
            const selected=tab.id==='host-tab-'+name;
            tab.setAttribute('aria-selected',String(selected));tab.tabIndex=selected?0:-1;
            $(tab.getAttribute('aria-controls')).hidden=!selected;
            if(selected&&focus)tab.focus();
        }
        if(openingMusic&&state.host)loadHostPlaylists(true);
    }
    tabs.forEach((tab,index)=>{
        tab.onclick=()=>select(tab.id.slice('host-tab-'.length));
        tab.onkeydown=event=>{
            let next;
            if(event.key==='ArrowRight')next=(index+1)%tabs.length;
            if(event.key==='ArrowLeft')next=(index+tabs.length-1)%tabs.length;
            if(event.key==='Home')next=0;if(event.key==='End')next=tabs.length-1;
            if(next!==undefined){event.preventDefault();select(tabs[next].id.slice('host-tab-'.length),true);}
        };
    });
    controls.querySelectorAll('[data-host-go]').forEach(button=>{button.onclick=()=>select(button.dataset.hostGo,true);});
    window.clearHostSections=()=>{$('host-locations-panel')?.remove();$('host-app-config')?.remove();};
    window.mountHostSections=()=>{
        if($('host-locations-panel'))$('host-locations-slot').append($('host-locations-panel'));
        if($('host-app-config'))$('host-app-settings-slot').append($('host-app-config'));
    };
    $('host-soloist-jump').onclick=()=>{
        const device=state.device;
        playerSettingsSelection=device;
        playerSettingsInitialized=true;
        renderHostDesk(state,settingsDirty);
        select('player');
        $('host-soloist-heading').focus();
    };
    controls.querySelectorAll('[data-player-section]').forEach(button=>{
        button.onclick=()=>{
            const target=$(button.dataset.playerSection);
            const heading=target.querySelector('h4');
            heading.tabIndex=-1;
            heading.focus();
            target.scrollIntoView({block:'start'});
        };
    });
    $('host-soloist-settings-link').onclick=()=>{
        select('application');
        $('host-soloist-schedule-heading').focus();
    };
    window.showHostSection=select;
    $('save').setAttribute('aria-describedby','host-start-help');
    window.renderHostDesk=(current,dirty)=>{
        $('host-signed-in').hidden=!current.host;
        if(!current.host)clearShortcutCredential();
        if(!current.host){$('host-install').hidden=true;renderVolumeControls({});select('playback');accountLoaded=false;clearTimeout(accountTimer);showAccount({status:'unavailable'});return;}
        if(!accountLoaded)checkAccount();
        if(typeof offerHomeScreenInstall==='function')offerHomeScreenInstall(true);
        renderPlayerPicker(current);
        renderPlayerAliases(current);
        renderVolumeControls(current);
        renderShutdownProgress(current);
        renderStandbyShutdown(current);
        renderAnnouncementSetup(current.announcement_voices);
        renderAnnouncementTests(current);
        renderAnnouncementPicker(current);
        renderLiveTimeline(current);
        $('host-restrict-playlists').checked=current.restrict_playlists!==false;
        const expiry=current.soloist_expiry_warning;
        $('host-soloist-expiry').hidden=!expiry;
        $('host-soloist-expiry-text').textContent=expiry?
            'Soloist '+(expiry*1000<=Date.now()?'expired on ':'expires on ')+
            new Intl.DateTimeFormat(undefined,{dateStyle:'medium',timeZone:current.room?.timezone}).format(expiry*1000)+'.':'';
        const scheduleDraft=scheduleAutosave.draft();
        $('host-soloist-hour').value=scheduleDraft?.hour??current.soloist_update_schedule?.hour??3;
        $('host-soloist-warn-days').value=scheduleDraft?.warn_days??current.soloist_update_schedule?.warn_days??14;
        scheduleAutosave.sync();
        renderGuestWifi(current.guest_wifi_settings);
        const health=current.handoff||{}, running=!!current.enabled;
        $('host-state').textContent=health.status|| (running?'Running':'Stopped');
        const warning=health.status==='Needs attention'||!!current.error||!!health.stale;
        $('host-state').classList.toggle('host-needs-attention',warning);
        $('host-state').classList.toggle('is-running',running&&!warning);
        $('host-state').closest('.host-overview').classList.toggle('has-warning',warning);
        $('host-now').textContent=current.now?(current.now.playing?'Playing: ':'Paused: ')+current.now.name+(current.now.artists?' · '+current.now.artists:''): 'No current track reported.';
        const options=Array.from($('devices').options);
        $('host-current-player').textContent=options.find(option=>option.value===current.device)?.textContent|| (current.device?(current.player_names?.[current.device]||'Saved player')+' · refresh to check availability':'No player selected');
        const observed=current.observed_device;
        const observedName=options.find(option=>option.value===observed)?.dataset.name||current.player_names?.[observed]||'another Spotify device';
        $('host-observed-player').hidden=!(observed&&observed!==current.device);
        $('host-observed-player').textContent='Spotify reports playback on '+observedName+'.';
        $('host-request-state').textContent=current.accepting?'Guest requests open':'Guest requests paused';
        const next=current.error||health.reason||(health.stale?'Playback status is stale. Open Setup & troubleshooting to check player health.':!current.spotify_connected?'Connect Spotify in Setup & troubleshooting.':running?(health.idle?'Ready for the next request.':'Use Pause, Next track or Stop handoff below. No restart needed for each song.'):'Choose a player, then Start session. Any music already playing may continue.');
        $('host-next-step').textContent=next;
        const moving=!!current.device&&!!$('devices').value&&$('devices').value!==current.device;
        $('host-clear-queue').disabled=!current.device||$('host-clear-queue').dataset.busy==='true';
        const starting=health.status==='Starting';
        $('stop').disabled=!running&&!starting;
        $('pause').textContent=current.now&&!current.now.playing?'Resume playback':'Pause playback';
        $('pause').disabled=!current.now||health.stale;
        $('host-pause-help').textContent=current.now&&!current.now.playing?'Resume audio only. Start session separately to enable requests.':'Pause audio and stop automatic request handoff.';
        $('host-start-reminder').textContent=running?'Session running.':($('devices').value?'Check speakers and select Start session when ready.':'Power on the player and refresh the list.');
        const background=current.background_music||{};
        const selected=selectedDevice();
        const playbackDevice=$('devices').value||current.device;
        const browseOption=$('devices').selectedOptions[0];
        $('host-library-browse-player').textContent=browseOption?
            'Local library for '+(browseOption.dataset.name||browseOption.textContent)+' · selected in Playback.':
            'Choose a player in Playback to browse its local library.';
        const option=settingsOption();
        const name=option?.dataset.name;
        if(typeof renderLocalPlayer==='function')renderLocalPlayer();
        $('host-editing-player').textContent=name?'Editing: '+name:'No player selected';
        for(const section of $('host-panel-player').children){
            if(!section.contains($('host-settings-device')))section.toggleAttribute('inert',!selected);
        }
        const unavailable=!option||option.dataset.unavailable==='true';
        $('host-settings-availability').textContent=option?.dataset.availability==='spotify_missing'?
            'The linked player responds, but the authorized Spotify account has not listed it. Check Soloist login and pairing.':option&&unavailable?
            'Saved settings are available. Live controls require the player to appear in Spotify.':'';
        for(const id of ['local-test','local-scan','loudness-refresh','loudness-cancel','loudness-enabled','loudness-target',
            'loudness-output','host-helper-check','host-refresh-volumes']){
            $(id)?.toggleAttribute('inert',unavailable);
        }

        renderGatheringProfiles(current);
        renderPlayerBlocklists(current, selectedDevice());
        renderLibraryRole(current);
        renderPlaybackHelper(current);
        const limitDraft=waitingLimitEditor.draft();
        if(document.activeElement!==waitingLimitInput||$('host-waiting-limit-status').dataset.scope!==selectedDevice())waitingLimitInput.value=(limitDraft?limitDraft.waiting_limit:current.player_waiting_limits?.[selectedDevice()])??'';
        waitingLimitEditor.sync();
        renderPlayerCopy(current, selected);
        renderShortcutLinks(current, selected);
        renderSoloist(current, selected);
        shuffleControl.checked=shuffleAutosave.draft()?.enabled??(current.player_background_shuffle?.[selected]!==false);
        shuffleAutosave.sync();
        const currentOverride=background.override||{};
        const currentHouse=background.house||{};
        for(const [key,config] of Object.entries({player:background.defaults?.[selected],gathering:currentOverride,house:currentHouse})){
            const editor=backgroundEditors[key];
            editor.input.value=editor.autosave.draft()?.uri??config?.uri??'';
            editor.autosave.sync();
        }
        const playerDefault=background.defaults?.[selected]||{};
        $('host-default-name').textContent=playerDefault.name||'';
        const overrideInput=backgroundEditors.gathering.input.value;
        $('host-gathering-background-name').textContent=backgroundSelectionLabel(overrideInput,
            overrideInput===currentOverride.uri?currentOverride.name:'');
        $('host-house-name').textContent=currentHouse.name||'';
        $('host-default-player').textContent=name||'Choose a player to configure.';
        const playbackDefault=background.defaults?.[playbackDevice]||{};
        const effective=currentOverride.uri?currentOverride:playbackDefault.uri?playbackDefault:currentHouse;
        $('host-background-warning').hidden=!!effective.uri;
        const source=effective===currentOverride?'gathering override':effective===playbackDefault?'player default':'house background playlist';
        const restrictedBackground=current.restricted_background_playlists?.includes(effective.uri);
        $('host-background-status').textContent=(restrictedBackground?
            'The saved background playlist is hidden by the owned and collaborative playlist setting. The selection was kept. Choose an eligible playlist or change the setting.':null)||
            (current.device===playbackDevice&&(background.message||health.background_message))||
            (effective.uri?'Background music uses the '+source+(effective.name?' · '+effective.name:''):'');
        const startingGathering=Boolean(current.gathering_profiles?.[gatheringChoice.value]);
        const startingEveryday=!gatheringChoice.value&&Boolean(current.active_gathering?.id);
        $('host-gathering-choice').disabled=starting||window.hostStartPending;
        const playbackUnavailable=$('devices').selectedOptions[0]?.dataset.unavailable==='true';
        $('save').disabled=playbackUnavailable||starting||window.hostStartPending;
        $('save').textContent=(starting||window.hostStartPending)?'Starting…':(startingGathering||!running||startingEveryday)?'Start session':moving?'Move session here':dirty?'Apply & restart session':'Restart session';
        $('save').classList.toggle('secondary',running&&!dirty&&!moving&&!startingGathering&&!startingEveryday);
        $('save').hidden=running&&!dirty&&!moving&&!startingGathering&&!startingEveryday;
        $('host-pending').hidden=!dirty;
        $('host-pending').textContent='Changes not yet applied. '+(running?'Moving or restarting can affect playback.':'Start the session to apply them.');
        const recoveryMessage={
            waiting:'Waiting to confirm the player is missing from Spotify.',
            checking:'Checking the player’s clock and audio before retrying Soloist.',
            clock:'Waiting for the player’s clock to synchronize before retrying Soloist.',
            busy:'Soloist recovery will wait until playback is idle.',
            local_audio:'Soloist recovery is waiting for local playback to stop.',
            audio_output:'Soloist recovery is waiting until the output is idle and can be verified.',
            verifying:'Soloist restarted. Checking whether the same player returns to Spotify.',
            missing:'The player is still missing after recovery. Check Soloist login or pairing.',
            failed:'The Soloist recovery attempt failed. Check playback-device health.',
            helper:'Update this player’s playback helper to enable automatic recovery.'
        }[current.soloist_recovery?.[playbackDevice]];
        $('host-start-help').textContent=playbackUnavailable?(recoveryMessage||(browseOption?.dataset.availability==='spotify_missing'?
            'The player is reachable but missing from Spotify. Check its Soloist login and clock sync, then refresh players.':
            'This player is unavailable. Power it on and refresh players to start playback.')):startingGathering?'Start the selected gathering and reset Tonight stats and protected turns.':startingEveryday?'Use everyday rules and keep waiting requests.':running?(moving?'Move playback and future requests to the selected player.':'Session running. Choose another player above to move the session.'):'Activate the selected player and enable automatic requests. Shuffle and repeat are turned off.';
    };
    let accountTimer, accountLoading=false, accountLoaded=false;
    function showAccount(value){const label=value.status==='verified'?value.display_name:value.status==='not_connected'?'Not connected':'Unable to verify';$('host-account-summary').textContent='Spotify account: '+label;$('host-playback-account').textContent=value.status==='verified'?value.display_name:'';$('host-account-details').textContent=label+(value.verified_at?' · Verified '+new Date(value.verified_at*1000).toLocaleString():'');}
    async function checkAccount(){if(location.pathname!=='/host'){accountLoaded=false;return;}if(accountLoading)return;accountLoading=true;accountLoaded=true;clearTimeout(accountTimer);$('host-account-refresh').disabled=true;try{const value=await api('/api/host/account',{});if(window.hostDeskState?.host)showAccount(value);}catch(error){showAccount({status:'unavailable'});}finally{accountLoading=false;$('host-account-refresh').disabled=false;if(window.hostDeskState?.host)accountTimer=setTimeout(checkAccount,300000);}}
    $('host-account-refresh').onclick=checkAccount;
    $('host-diagnostics-download').onclick=async()=>{const b=$('host-diagnostics-download');b.disabled=true;try{const report=await api('/api/host/diagnostics',{});const url=URL.createObjectURL(new Blob([JSON.stringify(report,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download=diagnosticFilename(report.generated_at,state.room?.timezone);a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);$('host-diagnostics-status').textContent='Report downloaded. It contains recent diagnostic events; review before sharing.';}catch(error){$('host-diagnostics-status').textContent='Unable to download diagnostics. Sign in and try again.';}finally{b.disabled=false;}};
    const gatheringChoice=$('host-gathering-choice');
    const profileEditor=$('host-profile-editor');
    let profilesShown='', profileId='', profileCloneSource='', profileBackgroundName='', readProfileRules, readProfileVisibility, readProfileTimeline, profileOpenControl;
    gatheringChoice.onchange=()=>renderHostDesk(state,settingsDirty);
    function closeProfile(){
        window.speechSynthesis?.cancel();
        $('host-profile-fields').querySelectorAll('audio').forEach(audio=>audio.pause());
        profileEditor.hidden=true;
        profileOpenControl?.focus();
    }
    function renderGatheringProfiles(current){
        const profiles=current.gathering_profiles||{};
        $('host-current-gathering').textContent='Current gathering: '+(current.active_gathering?.name||'Everyday');
        const active=current.active_gathering?.id;
        const revision=JSON.stringify([profiles,active]);
        if(revision===profilesShown)return;
        profilesShown=revision;
        const previous=gatheringChoice.value;
        gatheringChoice.replaceChildren(new Option('Use everyday settings',''));
        const list=$('host-gathering-profiles');
        list.replaceChildren();
        for(const [id,profile] of Object.entries(profiles).sort((a,b)=>a[1].name.localeCompare(b[1].name))){
            gatheringChoice.add(new Option(profile.name,id));
            const row=el('div',undefined,'host-profile-row');
            const edit=el('button','Edit','secondary'), clone=el('button','Clone','secondary'), remove=el('button','Delete','secondary');
            edit.setAttribute('aria-label','Edit '+profile.name);
            clone.setAttribute('aria-label','Clone '+profile.name);
            remove.setAttribute('aria-label','Delete '+profile.name);
            edit.onclick=()=>openProfile(id);
            clone.onclick=()=>openProfile(id,true);
            remove.onclick=protectedAction(async()=>{
                if(!confirm('Delete “'+profile.name+'” from saved profiles? The current gathering and play history are kept.'))return;
                remove.disabled=true;
                try{await api('/api/host/gathering-profile',{id,remove:true});await refresh();}
                finally{remove.disabled=false;}
            });
            const actions=el('div',undefined,'host-profile-actions');
            actions.append(edit,clone,remove);
            row.append(el('strong',profile.name),actions);
            list.append(row);
        }
        if(active)gatheringChoice.add(new Option('Continue current gathering','continue-current'));
        if(profiles[previous]||active&&previous==='continue-current')gatheringChoice.value=previous;
        if(!list.childElementCount)list.append(el('p','No saved gathering profiles.','muted'));
    }

    function backgroundSelectionLabel(uri,name){
        const selection=uri.trim();
        if(!selection)return 'Uses the player default or house fallback.';
        const type=selection.match(/^(?:spotify:|https:\/\/open\.spotify\.com\/)(playlist|album|artist)[:/]/)?.[1];
        if(!type)return '';
        const typeName=type[0].toUpperCase()+type.slice(1);
        return name?'Selected '+typeName+' Name: '+name:'Spotify '+type+' link selected.';
    }

    function timelineTrackControls(seed){
        const wrapper=el('div',undefined,'profile-timeline-media');
        const form=el('div',undefined,'buttons');
        const input=el('input');
        input.type='search';
        input.setAttribute('aria-label','Find a Spotify track or local file');
        input.placeholder='Find a track or local file';
        const find=el('button','Find track','secondary');
        const test=el('button','Queue track for playback test','secondary');
        find.type=test.type='button';
        const results=el('div',undefined,'profile-timeline-results');
        const selection=el('p');
        const status=el('p',undefined,'muted');
        status.setAttribute('role','status');
        let uri=seed.track_uri||'', title=seed.track_title||'';
        function displaySelection(){
            selection.textContent=uri?'Selected: '+(title||uri):'Choose a Spotify track or a local file from the session player.';
            test.disabled=!uri;
        }
        displaySelection();
        find.onclick=async()=>{
            const q=input.value.trim();
            if(!q){status.textContent='Enter a track or artist name.';return;}
            find.disabled=true;
            results.replaceChildren();
            status.textContent='Searching…';
            try{
                const data=await api('/api/search?'+new URLSearchParams({q,source:'all',limit:'10'}));
                for(const song of data.items){
                    const text=[song.name,song.artists,song.source==='local'?'Local file':'Spotify'].filter(Boolean).join(' · ');
                    const button=el('button',text,'secondary');
                    button.type='button';
                    button.onclick=()=>{
                        uri=song.uri;
                        title=text.slice(0,200);
                        displaySelection();
                        test.focus();
                        results.replaceChildren();
                        status.textContent='';
                    };
                    results.append(button);
                }
                status.textContent=data.warning||(!data.items.length?'No matching tracks.':data.more?'Refine the search to see more matches.':'');
            }catch(error){status.textContent=error.message;}
            finally{find.disabled=false;}
        };
        input.onkeydown=event=>{if(event.key==='Enter'){event.preventDefault();find.click();}};
        test.onclick=async()=>{
            const device=state.device;
            const gathering=state.gathering;
            const player=state.player_names?.[device]||'the session player';
            if(!state.enabled||!device){status.textContent='Start a session in Playback first.';return;}
            if(!confirm('Queue '+(title||uri)+' for playback on '+player+'? This adds a regular request to the live queue.'))return;
            test.disabled=true;
            try{
                const payload={uri,device,gathering};
                let result=await api('/api/host/timeline-test-request',payload);
                while(result.confirmation){
                    if(!confirm('The waiting request limit has been reached. Add this test track anyway?'))return;
                    result=await api('/api/host/timeline-test-request',{...payload,approved_limit:result.confirmation});
                }
                status.textContent='Test track queued. Check Playback for its turn.';
                await refresh();
            }catch(error){status.textContent=error.message;}
            finally{test.disabled=false;}
        };
        form.append(input,find);
        wrapper.append(selection,form,results,test,status);
        return {wrapper,read:()=>({track_uri:uri,track_title:title})};
    }

    function voicePicker(label, selected, voices){
        const wrapper=el('label');
        const input=el('select');
        input.setAttribute('aria-label',label);
        wrapper.append(document.createTextNode(label),input);
        function update(value=input.value){
            const catalog=state.announcement_voices?.catalog||[];
            const options=voices();
            input.replaceChildren(new Option('Choose a voice',''));
            for(const item of options)input.add(new Option(item.name+' · '+item.language,item.id));
            if(value&&!options.some(item=>item.id===value)){
                const saved=catalog.find(item=>item.id===value);
                input.add(new Option((saved?.name||value)+' · Disabled in Setup',value));
            }
            input.value=value;
        }
        update(selected);
        input.addEventListener('focus',()=>update());
        return {wrapper,input,update};
    }

    function browserVoicePreview(picker,text){
        const buttons=el('div',undefined,'buttons');
        const preview=el('button','Preview voice','secondary');
        const stop=el('button','Stop preview','secondary');
        preview.type=stop.type='button';
        const status=el('p','Browser preview plays on this device.','muted');
        status.setAttribute('role','status');
        const speech=window.speechSynthesis;
        preview.disabled=!speech||!window.SpeechSynthesisUtterance;
        stop.disabled=preview.disabled;
        if(preview.disabled)status.textContent='Voice preview is unavailable in this browser.';
        preview.onclick=()=>{
            picker.update();
            const selected=state.announcement_voices?.catalog?.find(item=>item.id===picker.input.value);
            if(!selected){status.textContent='Choose a voice to preview.';return;}
            if(!text.value.trim()){text.focus();return;}
            const voice=speech.getVoices().find(item=>item.name===selected.name&&
                item.lang.replaceAll('_','-').toLowerCase()===selected.language.toLowerCase());
            if(!voice){
                status.textContent=selected.name+' is unavailable in this browser. Choose another voice or use its generated MP3 when available.';
                return;
            }
            speech.cancel();
            const sample=new SpeechSynthesisUtterance(text.value.trim());
            sample.voice=voice;
            sample.onend=()=>{status.textContent='Voice preview finished.';};
            sample.onerror=event=>{
                if(!['canceled','interrupted'].includes(event.error))status.textContent='This voice could not play.';
            };
            status.textContent='Playing browser preview…';
            speech.speak(sample);
        };
        stop.onclick=()=>{speech.cancel();status.textContent='Preview stopped.';};
        buttons.append(preview,stop);
        return {buttons,status};
    }

    function field(container, label, id, type, value){
        const wrapper=el('div');
        const caption=el('label',label);
        const input=el(type==='textarea'?'textarea':'input');
        caption.htmlFor=input.id=id;
        if(type!=='textarea')input.type=type;
        input.value=value;
        wrapper.append(caption,input);
        container.append(wrapper);
        return input;
    }

    let announcementSetupRevision='';
    function renderAnnouncementSetup(config){
        if(!config?.catalog)return;
        const revision=JSON.stringify(config);
        if(revision===announcementSetupRevision)return;
        announcementSetupRevision=revision;
        const list=$('host-announcement-voices');
        list.replaceChildren();
        for(const item of config.catalog){
            const label=el('label',undefined,'host-inline-toggle');
            const input=el('input');
            input.type='checkbox';
            input.value=item.id;
            input.checked=config.enabled.includes(item.id);
            label.append(input,document.createTextNode(item.name+' · '+item.language));
            list.append(label);
        }
        const container=$('host-announcement-preview');
        const draft=container.querySelector('textarea')?.value??'Welcome to UnicornTunes. The gathering is about to begin.';
        const previous=container.querySelector('select')?.value||config.catalog[0]?.id||'';
        container.replaceChildren();
        const sample=field(container,'Voice sample text','host-announcement-sample','textarea',draft);
        sample.maxLength=500;
        const picker=voicePicker('Preview voice',previous,()=>state.announcement_voices?.catalog||[]);
        const preview=browserVoicePreview(picker,sample);
        container.append(picker.wrapper,preview.buttons,preview.status);
    }

    $('host-announcement-form').onsubmit=async event=>{
        event.preventDefault();
        const button=event.currentTarget.querySelector('button');
        const status=$('host-announcement-setup-status');
        button.disabled=true;
        try{
            const enabled=[...$('host-announcement-voices').querySelectorAll('input:checked')].map(input=>input.value);
            await api('/api/host/announcement-voices',{enabled});
            await refresh();
            status.textContent='Available voices saved.';
        }catch(error){status.textContent=error.message;}
        finally{button.disabled=false;}
    };

    function timelineSpeechControls(seed){
        const wrapper=el('div',undefined,'profile-timeline-media');
        const textLabel=el('label','Announcement text');
        const text=el('textarea');
        text.maxLength=500;
        text.value=seed.announcement||'';
        textLabel.append(text);
        const enabledVoices=()=>{
            const config=state.announcement_voices;
            return config?.catalog.filter(item=>config.enabled.includes(item.id))||[];
        };
        const picker=voicePicker('Voice',seed.voice??enabledVoices()[0]?.id??'',enabledVoices);
        const preview=browserVoicePreview(picker,text);
        const generate=el('button','Generate MP3','secondary');
        generate.type='button';
        const audio=el('audio');
        audio.controls=true;
        audio.setAttribute('aria-label','Preview announcement playback');
        audio.preload='metadata';
        const approve=el('input');
        approve.type='checkbox';
        const approveLabel=el('label',undefined,'host-inline-toggle');
        approveLabel.append(approve,document.createTextNode('Approve this MP3'));
        const status=el('p',undefined,'muted');
        status.setAttribute('role','status');
        let audioId=seed.audio_id||'', busy=false;
        approve.checked=Boolean(audioId);
        function showAudio(){
            audio.hidden=approveLabel.hidden=!audioId;
            if(audioId)audio.src='/api/host/announcement-audio?'+new URLSearchParams({id:audioId});
            else{audio.removeAttribute('src');audio.load();}
        }
        showAudio();
        function updateGeneration(){
            const config=state.announcement_voices;
            const voice=enabledVoices().find(item=>item.id===picker.input.value);
            generate.disabled=busy||!config?.google_configured||!voice?.cloud_voice;
            status.textContent=!config?.google_configured?'Configure Google Cloud Text-to-Speech on the Docker server to generate MP3s.':
                !voice?'Choose a voice enabled in Setup.':
                !voice.cloud_voice?'This voice is available for browser preview only.':
                'Google Cloud voice for the MP3: '+voice.cloud_voice+'.';
        }
        function clearAudio(){
            if(!audioId)return;
            audioId='';
            approve.checked=false;
            showAudio();
        }
        picker.input.onchange=()=>{clearAudio();updateGeneration();};
        picker.input.addEventListener('focus',updateGeneration);
        text.oninput=clearAudio;
        updateGeneration();
        generate.onclick=async()=>{
            const voice=picker.input.value, announcement=text.value.trim();
            if(!announcement){text.focus();return;}
            busy=true;
            generate.disabled=true;
            status.textContent='Generating MP3…';
            let result='';
            try{
                const prepared=await api('/api/host/announcement-generate',{voice,announcement});
                if(voice===picker.input.value&&announcement===text.value.trim()){
                    if(audioId!==prepared.audio_id)approve.checked=false;
                    audioId=prepared.audio_id;
                    showAudio();
                    result='Listen to the generated MP3, then approve it before saving the profile.';
                }
            }catch(error){result=error.message;}
            finally{busy=false;updateGeneration();if(result)status.textContent=result;}
        };
        const voiceControls=el('div',undefined,'timeline-clip-controls');
        voiceControls.append(picker.wrapper,preview.buttons,generate);
        const mp3Controls=el('div',undefined,'timeline-clip-controls');
        mp3Controls.append(audio,approveLabel);
        wrapper.append(textLabel,voiceControls,preview.status,status,mp3Controls);
        return {wrapper,read:()=>({announcement:text.value,voice:picker.input.value,audio_id:approve.checked?audioId:''})};
    }

    function timelineAnnouncementFile(seed, reuse, shared=false){
        const wrapper=el('div',undefined,'profile-timeline-media');
        const audio=el('audio');
        audio.controls=true;
        audio.setAttribute('aria-label','Preview announcement playback');
        audio.preload='none';
        const status=el('p',undefined,'muted');
        const clipControls=el('div',undefined,'timeline-clip-controls');
        const clipName=el('span',undefined,'timeline-clip-name');
        const clipFilename=el('small',undefined,'muted timeline-clip-filename');
        const uploadOptions=el('details',undefined,'timeline-mp3-options');
        uploadOptions.append(el('summary','MP3 options'));
        const uploadControls=el('div',undefined,'timeline-clip-controls');
        status.setAttribute('role','status');
        let id=seed.audio_id||'', title=seed.audio_title||'', filename=seed.audio_filename||'', busy=false;
        function updateAudio(){
            audio.hidden=!id;
            clipName.hidden=!id;
            clipName.textContent=title;
            clipFilename.textContent=filename;
            clipFilename.hidden=!id||!filename;
            if(id)audio.src='/api/host/announcement-audio?'+new URLSearchParams({id});
            else{audio.removeAttribute('src');audio.load();}
        }
        audio.onerror=()=>{status.textContent='This announcement audio is unavailable. Choose another clip.';};
        updateAudio();
        const saveToLibrary=el('input');
        saveToLibrary.type='checkbox';
        if(reuse){
            const label=el('label','Saved announcement');
            const select=el('select');
            select.setAttribute('aria-label','Saved announcement');
            function options(){
                const library=state.announcement_library||{};
                select.replaceChildren(new Option('Choose an announcement',''));
                for(const [key,name] of Object.entries(library).sort((a,b)=>a[1].localeCompare(b[1])))
                    select.add(new Option(name,key));
                if(id&&!library[id])select.add(new Option(title+' · Previously saved',id));
                select.value=id;
            }
            options();
            select.onfocus=options;
            select.onchange=()=>{
                id=select.value;
                title=select.selectedOptions[0]?.textContent||'';
                filename=state.announcement_filenames?.[id]||'';
                status.textContent='';
                updateAudio();
            };
            label.append(select);
            clipControls.append(label,clipFilename,audio);
            wrapper.append(clipControls);
        }else{
            const label=el('label','Announcement MP3');
            const file=el('input');
            file.type='file';
            file.accept='.mp3,audio/mpeg';
            label.append(file);
            uploadControls.append(label);
            const upload=el('button','Upload MP3','secondary');
            upload.type='button';
            const source=el('button','Source Recommendations','secondary');
            source.type='button';
            source.onclick=()=>announcementSources.showModal();
            upload.onclick=async()=>{
                const clip=file.files[0];
                if(!clip){file.focus();return;}
                if(!clip.size||clip.size>2*1024*1024){status.textContent='Choose an MP3 up to 2 MiB.';return;}
                busy=true;
                upload.disabled=file.disabled=true;
                status.textContent='Uploading announcement…';
                try{
                    const response=await fetch('/api/host/announcement-upload',{method:'POST',
                        headers:{'Content-Type':'application/octet-stream','X-FoxTunes-CSRF':csrf},body:clip});
                    const result=await response.json();
                    if(!response.ok)throw Error(result.error||'Upload failed.');
                    id=result.audio_id;
                    filename=clip.name;
                    title=clip.name.replace(/\.mp3$/i,'').trim().slice(0,200)||'Announcement';
                    if(shared){
                        await api('/api/host/announcement-library-save',{audio_id:id,title,filename});
                        await refresh();
                    }
                    updateAudio();
                    if(!shared)uploadOptions.open=false;
                    status.textContent=shared?'Uploaded '+title+' to the shared library.':'MP3 uploaded. Save the profile to keep it.';
                }catch(error){status.textContent=error.message;}
                finally{busy=false;upload.disabled=file.disabled=false;}
            };
            const libraryLabel=el('label',undefined,'host-inline-toggle');
            libraryLabel.append(saveToLibrary,document.createTextNode('Save to announcement library'));
            const buttons=el('div',undefined,'buttons');
            buttons.append(upload,source);
            uploadControls.append(buttons);
            if(shared){
                wrapper.append(uploadControls,clipFilename,audio);
            }else{
                uploadOptions.open=!id;
                uploadOptions.append(uploadControls,libraryLabel);
                clipControls.append(clipName,clipFilename,audio,uploadOptions);
                wrapper.append(clipControls);
            }
        }
        wrapper.append(status);
        return {wrapper,read:()=>{
            if(busy)throw Error('Wait for the announcement upload to finish before saving.');
            return {audio_id:id,audio_title:title,audio_filename:filename,save_to_library:saveToLibrary.checked};
        }};
    }

    let announcementTestRevision='', announcementTesting=false;
    function renderAnnouncementTests(current){
        const playback=current.announcement_playback;
        const panel=$('host-announcement-test');
        panel.hidden=!playback?.device||playback.gathering!==current.gathering;
        const playbackStatus=$('host-announcement-playback-status');
        const skipped=panel.hidden?[]:Object.values(playback.entries).filter(message=>message.startsWith('Skipped:'));
        const feedback=panel.hidden?'':playback.notice||skipped[0]||'';
        playbackStatus.hidden=!feedback;
        playbackStatus.textContent=feedback;
        if(panel.hidden){announcementTestRevision='';return;}
        const revision=JSON.stringify([playback,current.enabled,announcementTesting]);
        if(revision===announcementTestRevision)return;
        announcementTestRevision=revision;
        const list=$('host-announcement-test-list');
        const status=$('host-announcement-test-status');
        list.replaceChildren();
        status.textContent=playback.notice||'';
        for(const [index,ready] of Object.entries(playback.entries)){
            const entry=current.active_gathering?.timeline?.entries?.[index];
            if(!entry)continue;
            const row=el('div',undefined,'host-action-row');
            const button=el('button','Play announcement','secondary');
            button.type='button';
            const title=entry.name||entry.audio_title||entry.announcement||'Announcement';
            button.setAttribute('aria-label','Play announcement: '+title);
            button.disabled=playback.playing||announcementTesting||!current.enabled||ready!=='Ready on the player';
            button.onclick=async()=>{
                announcementTesting=true;
                button.disabled=true;
                let notice='';
                try{
                    const result=await api('/api/host/announcement-play',{
                        index:Number(index),device:playback.device,gathering:playback.gathering});
                    notice=result.notice||'Checking announcement playback…';
                }catch(error){notice=error.message;}
                finally{
                    announcementTesting=false;
                    await refreshAfterPlaybackAction();
                    if(notice)status.textContent=notice;
                }
            };
            row.append(button,el('p',title+' · '+ready));
            list.append(row);
        }
    }

    const announcementSources=el('dialog');
    announcementSources.setAttribute('aria-label','Source Recommendations');
    const sourceList=el('ul');
    for(const [name,url] of [
        ['ElevenLabs','https://elevenlabs.io/pricing'],['Luvvoice','https://luvvoice.com/'],
        ['ttsMP3','https://ttsmp3.com/'],['Voicemaker','https://voicemaker.in/'],
    ]){
        const item=el('li'), link=el('a',name);
        link.href=url;link.target='_blank';link.rel='noopener noreferrer';
        item.append(link);sourceList.append(item);
    }
    const effects=el('a','Pixabay Sound Effects');
    effects.href='https://pixabay.com/sound-effects/';
    effects.target='_blank';effects.rel='noopener noreferrer';
    const dismissSources=el('button','Close','secondary');
    dismissSources.type='button';
    dismissSources.onclick=()=>announcementSources.close();
    announcementSources.append(el('h3','Source Recommendations'),el('h4','Text to speech'),sourceList,
        el('h4','Sound effects'),effects,dismissSources);
    controls.append(announcementSources);

    $('host-announcement-upload-card').append(timelineAnnouncementFile({},false,true).wrapper);
    const announcementPicker=$('host-announcement-picker');
    const announcementClip=$('host-announcement-clip');
    const announcementPlay=$('host-announce-now');
    const announcementFeedback=$('host-announcement-feedback');
    let announcementTarget, announcementPickerRevision='', playingSavedAnnouncement=false;
    function renderAnnouncementPicker(current){
        const canPlay=current.enabled&&current.local_players?.[current.device]?.enabled;
        $('host-play-announcements').disabled=!canPlay;
        if(!announcementPicker.open)return;
        if(!canPlay||current.device!==announcementTarget.device||current.gathering!==announcementTarget.gathering){
            announcementFeedback.textContent='Playback changed. Close and reopen Announcements.';
            announcementPlay.disabled=true;
            return;
        }
        const playback=current.announcement_playback||{};
        const library=current.announcement_library||{};
        const entries=current.active_gathering?.timeline?.entries||[];
        const revision=JSON.stringify([playback.entries,library,entries]);
        if(revision!==announcementPickerRevision){
            announcementPickerRevision=revision;
            const selected=announcementClip.value;
            const options=[];
            for(const [index,entry] of entries.entries()){
                if(playback.entries?.[index]!=='Ready on the player')continue;
                options.push(new Option((entry.name||entry.audio_title||'Announcement')+' · Ready on the player','cue:'+index));
            }
            for(const [id,title] of Object.entries(library).sort((a,b)=>a[1].localeCompare(b[1]))){
                const ready=playback.entries?.['library:'+id]==='Ready on the player'
                    ||entries.some((entry,index)=>entry.audio_id===id&&playback.entries?.[index]==='Ready on the player');
                options.push(new Option(title+' · '+(ready?'Ready on the player':'Transfers before playing'),'library:'+id));
            }
            announcementClip.replaceChildren(...options);
            if(options.some(option=>option.value===selected))announcementClip.value=selected;
            if(!options.length)announcementFeedback.textContent='No clips are available. Upload an MP3 in Player settings.';
        }
        announcementPlay.disabled=playingSavedAnnouncement||playback.playing||!announcementClip.value;
    }
    $('host-play-announcements').onclick=()=>{
        announcementTarget={device:state.device,gathering:state.gathering};
        announcementPickerRevision='';
        announcementFeedback.textContent='';
        announcementPicker.showModal();
        renderAnnouncementPicker(state);
    };
    announcementPlay.onclick=async()=>{
        const [kind,id]=announcementClip.value.split(':');
        playingSavedAnnouncement=true;
        announcementPlay.disabled=true;
        announcementFeedback.textContent='Preparing announcement…';
        try{
            const clip=kind==='cue'?{index:Number(id)}:{audio_id:id};
            const result=await api('/api/host/announcement-play-saved',{...announcementTarget,...clip});
            announcementFeedback.textContent=result.notice;
        }catch(error){announcementFeedback.textContent=error.message;}
        finally{
            playingSavedAnnouncement=false;
            await refreshAfterPlaybackAction();
            renderAnnouncementPicker(state);
        }
    };

    function guestVisibilityFields(wrapper,defaults){
        const toggles=el('div',undefined,'buttons');
        const inputs={};
        for(const [key,label] of Object.entries({stats:'Room stats',search:'Search',favorites:'House Favorites',
                                                  playlists:'Playlists',local_files:'Browse Local Files'})){
            const control=el('label',undefined,'host-inline-toggle');
            const input=el('input');
            input.type='checkbox';
            input.checked=defaults?.[key]!==false;
            inputs[key]=input;
            control.append(input,document.createTextNode(label));
            toggles.append(control);
        }
        const buttons=el('div',undefined,'buttons');
        for(const [label,checked] of [['Select all',true],['Deselect all',false]]){
            const button=el('button',label,'secondary');
            button.type='button';
            button.onclick=()=>{
                Object.values(inputs).forEach(input=>{input.checked=checked;});
                wrapper.dispatchEvent(new Event('change',{bubbles:true}));
            };
            buttons.append(button);
        }
        wrapper.append(toggles,buttons);
        return ()=>Object.fromEntries(Object.entries(inputs).map(([key,input])=>[key,input.checked]));
    }

    const timelineActions={open_requests:'Open guest requests',close_requests:'Close guest requests',
        guest_visibility:'Set guest controls',pause_playback:'Pause playback',resume_playback:'Resume playback',
        play_track:'Play designated track',speak_announcement:'Text-to-speech announcement',
        upload_announcement:'Upload announcement',reuse_announcement:'Reuse announcement'};
    let liveGuestRevision='', liveGuestDraft='', readLiveGuest, timelineRunRevision='', timelinePosting=false;
    const liveGuestFields=$('host-live-guest-fields');
    liveGuestFields.onchange=()=>{liveGuestDraft=String(state.gathering);};
    $('host-live-guest-form').onsubmit=async event=>{
        event.preventDefault();
        const status=$('host-live-guest-status'),button=event.currentTarget.querySelector('button[type=submit]');
        button.disabled=true;
        try{
            await api('/api/host/live-guest-controls',{gathering:state.gathering,guest_controls:readLiveGuest()});
            liveGuestDraft='';
            await refresh();
            status.textContent='Live guest controls applied.';
        }catch(error){status.textContent=error.message;}
        finally{button.disabled=false;}
    };

    function renderLiveTimeline(current){
        $('host-live-guest').hidden=!current.active_gathering?.id;
        const revision=JSON.stringify([current.gathering,current.guest_controls]);
        if(revision!==liveGuestRevision&&liveGuestDraft!==String(current.gathering)){
            liveGuestRevision=revision;
            liveGuestFields.replaceChildren();
            readLiveGuest=guestVisibilityFields(liveGuestFields,current.guest_controls);
        }
        const run=current.timeline_playback, panel=$('host-timeline-run');
        panel.hidden=!run?.results;
        if(panel.hidden){timelineRunRevision='';return;}
        const runRevision=JSON.stringify([run,current.device,timelinePosting]);
        if(runRevision===timelineRunRevision)return;
        timelineRunRevision=runRevision;
        const list=$('host-timeline-run-items');
        const rows=current.active_gathering.timeline.entries.map((entry,index)=>({entry,index}));
        rows.sort((a,b)=>(a.entry.time||'99:99').localeCompare(b.entry.time||'99:99')||a.index-b.index);
        list.replaceChildren();
        for(const {entry,index} of rows){
            const result=run.results[index], row=el('div',undefined,'host-action-row');
            const title=entry.name||timelineActions[entry.action];
            const status=result?[result.status,result.message].filter(Boolean).join(' · '):'Waiting';
            row.append(el('p',(entry.time||'Manual')+' · '+title+' · '+status));
            if(!entry.time&&!result){
                const button=el('button','Run action','secondary');
                button.type='button';
                button.setAttribute('aria-label','Run action: '+title);
                button.disabled=!run.active||timelinePosting;
                button.onclick=async()=>{
                    timelinePosting=true;
                    renderLiveTimeline(state);
                    const feedback=$('host-timeline-run-status');
                    try{
                        await api('/api/host/timeline-run',{device:current.device,gathering:run.gathering,index});
                        feedback.textContent='';
                    }catch(error){feedback.textContent=error.message;}
                    finally{timelinePosting=false;await refresh();renderLiveTimeline(state);}
                };
                row.append(button);
            }
            list.append(row);
        }
    }

    function timelineEditor(fields,saved){
        const section=el('fieldset',undefined,'profile-background profile-timeline');
        const toggleLabel=el('label',undefined,'host-inline-toggle');
        const enabled=el('input');
        enabled.type='checkbox';
        enabled.checked=saved?.enabled===true;
        toggleLabel.append(enabled,document.createTextNode('Enable Timeline'));
        const editor=el('div',undefined,'profile-timeline-editor');
        const list=el('ol',undefined,'profile-timeline-list');
        const add=el('button','Add action','secondary');
        add.type='button';
        const rows=[];
        let nextEntryId=0;
        const preview=el('ol');
        const order=el('details');
        order.append(el('summary','Preview execution order'),preview);
        function updateOrder(){
            for(const [index,row] of rows.entries()){
                row.heading.textContent='Action '+(index+1);
                row.up.disabled=index===0;
                row.down.disabled=index===rows.length-1;
            }
            add.disabled=rows.length>=50;
            const sorted=rows.map(row=>row.read(false)).sort((a,b)=>(a.time||'99:99').localeCompare(b.time||'99:99'));
            preview.replaceChildren(...sorted.map(item=>el('li',(item.time||'Manual')+' · '+
                (item.name||timelineActions[item.action])+(item.timing==='after_track'?' · After current track':''))));
        }
        function moveAction(item, destination){
            const origin=rows.indexOf(item);
            if(origin===destination||destination<0||destination>=rows.length)return;
            rows.splice(origin,1);
            rows.splice(destination,0,item);
            list.insertBefore(item.row,rows[destination+1]?.row||null);
            updateOrder();
        }
        function startDrag(event,item,handle){
            if(!event.isPrimary||event.button!==0)return;
            event.preventDefault();
            handle.focus();
            list.setPointerCapture(event.pointerId);
            const startX=event.clientX, startY=event.clientY;
            let y=startY, x=startX, frame;
            list.onpointermove=move=>{
                x=move.clientX;
                y=move.clientY;
                if(!frame&&Math.hypot(x-startX,y-startY)>=4){
                    item.row.classList.add('timeline-dragging');
                    frame=requestAnimationFrame(step);
                }
            };
            function finish(){
                cancelAnimationFrame(frame);
                list.onpointermove=list.onlostpointercapture=null;
                item.row.classList.remove('timeline-dragging');
                if(handle.isConnected)handle.focus();
            }
            list.onlostpointercapture=finish;
            function step(){
                if(!handle.isConnected){finish();return;}
                const edge=80;
                if(y<edge)window.scrollBy(0,-Math.min(28,(edge-y)/3));
                if(y>window.innerHeight-edge)window.scrollBy(0,Math.min(28,(y-window.innerHeight+edge)/3));
                const hit=document.elementFromPoint(x,y);
                const destination=rows.findIndex(candidate=>candidate.row.contains(hit));
                const target=rows[destination];
                if(target&&target!==item){
                    const bounds=target.row.getBoundingClientRect();
                    const towardEnd=destination>rows.indexOf(item);
                    if(towardEnd?y>bounds.top+bounds.height/2:y<bounds.top+bounds.height/2){
                        moveAction(item,destination);
                    }
                }
                frame=requestAnimationFrame(step);
            }
        }
        function appendAction(entry={}){
            const entryId=++nextEntryId;
            const row=el('li');
            const heading=el('h4');
            const inputs=el('div',undefined,'profile-timeline-fields');
            function control(key,label,input){
                input.id='timeline-'+entryId+'-'+key;
                const wrapper=el('div');
                const caption=el('label',label);
                caption.htmlFor=input.id;
                wrapper.append(caption,input);
                inputs.append(wrapper);
                return input;
            }
            const time=control('time','Time (optional)',el('input'));
            time.type='time';
            time.value=entry.time||'';
            const action=control('action','Action',el('select'));
            for(const [value,label] of Object.entries(timelineActions))action.add(new Option(label,value));
            action.value=entry.action||'open_requests';
            const timing=control('timing','Timing',el('select'));
            timing.add(new Option('At scheduled time','at_time'));
            timing.add(new Option('After current track','after_track'));
            timing.value=entry.timing||'at_time';
            const name=control('name','Name (optional)',el('input'));
            name.maxLength=100;
            name.value=entry.name||'';
            const description=control('description','Description (optional)',el('input'));
            description.maxLength=300;
            description.value=entry.description||'';
            const buttons=el('div',undefined,'buttons');
            const handle=el('button','⠿','secondary timeline-drag-handle');
            handle.type='button';
            handle.setAttribute('aria-label','Drag to reorder');
            handle.title='Drag to reorder, or use the arrow keys';
            const up=el('button','Move up','secondary');
            const down=el('button','Move down','secondary');
            const remove=el('button','Remove','secondary');
            up.type=down.type=remove.type='button';
            const trackMedia=timelineTrackControls(entry);
            const speechMedia=timelineSpeechControls(entry);
            const uploadMedia=timelineAnnouncementFile(entry.action==='upload_announcement'?entry:{},false);
            const reuseMedia=timelineAnnouncementFile(entry.action==='reuse_announcement'?entry:{},true);
            const guestPanel=el('div',undefined,'profile-timeline-media');
            const readGuest=guestVisibilityFields(guestPanel,entry.guest_controls);
            const media={play_track:trackMedia,speak_announcement:speechMedia,
                         upload_announcement:uploadMedia,reuse_announcement:reuseMedia,
                         guest_visibility:{wrapper:guestPanel,read:()=>({guest_controls:readGuest()})}};
            action.onchange=()=>{
                for(const [key,panel] of Object.entries(media)){
                    panel.wrapper.hidden=action.value!==key;
                    if(panel.wrapper.hidden)panel.wrapper.querySelector('audio')?.pause();
                }
                if(speechMedia.wrapper.hidden)window.speechSynthesis?.cancel();
                updateOrder();
            };
            action.onchange();
            time.onchange=timing.onchange=name.onchange=updateOrder;
            const item={row,heading,up,down,read:(includeMedia=true)=>({
                time:time.value,timing:timing.value,action:action.value,name:name.value,description:description.value,
                ...(includeMedia?media[action.value]?.read():{})
            })};
            function move(offset){
                moveAction(item,rows.indexOf(item)+offset);
                const control=offset<0?up:down;
                (control.disabled?handle:control).focus();
            }
            handle.onpointerdown=event=>startDrag(event,item,handle);
            handle.onkeydown=event=>{
                if(!['ArrowUp','ArrowDown'].includes(event.key))return;
                event.preventDefault();
                moveAction(item,rows.indexOf(item)+(event.key==='ArrowUp'?-1:1));
                handle.focus();
            };
            up.onclick=()=>move(-1);
            down.onclick=()=>move(1);
            remove.onclick=()=>{
                if(action.value==='speak_announcement')window.speechSynthesis?.cancel();
                row.querySelectorAll('audio').forEach(audio=>audio.pause());
                rows.splice(rows.indexOf(item),1);
                row.remove();
                updateOrder();
                add.focus();
            };
            buttons.append(handle,up,down,remove);
            const header=el('div',undefined,'timeline-action-header');
            header.append(heading,buttons);
            row.append(header,inputs,...Object.values(media).map(panel=>panel.wrapper));
            rows.push(item);
            list.append(row);
            updateOrder();
            return action;
        }
        for(const entry of saved?.entries||[])appendAction(entry);
        add.onclick=()=>appendAction().focus();
        enabled.onchange=()=>{
            editor.hidden=!enabled.checked;
            if(editor.hidden){
                window.speechSynthesis?.cancel();
                editor.querySelectorAll('audio').forEach(audio=>audio.pause());
            }
        };
        enabled.onchange();
        editor.append(el('p','Timed actions use the gathering timezone. Leave the time blank to run the action manually from the active Timeline.','muted'),list,add,order);
        section.append(el('legend','Timeline'),toggleLabel,editor);
        fields.append(section);
        return ()=>({enabled:enabled.checked,entries:rows.map(row=>row.read())});
    }

    function openProfile(id='',clone=false){
        const profile=state.gathering_profiles?.[id];
        profileOpenControl=document.activeElement;
        profileId=clone?'':id;
        profileCloneSource=clone?id:'';
        profileBackgroundName=profile?.background_name||'';
        const fields=$('host-profile-fields');
        fields.replaceChildren();
        const name=field(fields,'Profile name','host-profile-name','text',clone?'':profile?.name||'');
        name.required=true;
        name.maxLength=100;
        const background=el('fieldset',undefined,'profile-background');
        background.append(el('legend','Background music'));
        const selected=el('p',undefined,'background-selection');
        selected.id='host-profile-selection';
        selected.setAttribute('aria-live','polite');
        function describeBackground(){
            selected.textContent=backgroundSelectionLabel(uri.value,profileBackgroundName);
            clear.disabled=!uri.value.trim();
        }
        const actions=el('div',undefined,'buttons');
        const browse=el('button','Browse Spotify playlists','secondary');
        const clear=el('button','Use player default','secondary');
        browse.type=clear.type='button';
        actions.append(browse,clear);
        background.append(actions);
        const uri=field(background,'Spotify link or URI','host-profile-uri','text',profile?.uri||'');
        uri.maxLength=200;
        const hint=el('small','Paste a Spotify playlist, album, or artist link, or choose a playlist above.','muted');
        hint.id='host-profile-uri-help';
        uri.setAttribute('aria-describedby',selected.id+' '+hint.id);
        background.append(selected,hint);
        uri.oninput=()=>{
            profileBackgroundName='';
            describeBackground();
        };
        browse.onclick=()=>openBackgroundPlaylistPicker('gathering',null,playlist=>{
            uri.value='spotify:playlist:'+playlist.id;
            profileBackgroundName=playlist.name;
            describeBackground();
        });
        clear.onclick=()=>{
            uri.value='';
            uri.oninput();
            uri.focus();
        };
        describeBackground();
        fields.append(background);
        readProfileRules=gatheringRuleFields(fields,'profile-',profile?.rules||{...state.room,theme:''});
        const guestTools=el('fieldset',undefined,'config-wide profile-background');
        guestTools.append(el('legend','Guest Page controls'));
        readProfileVisibility=guestVisibilityFields(guestTools,profile?.guest_controls);
        fields.append(guestTools);
        readProfileTimeline=timelineEditor(fields,profile?.timeline);
        $('host-profile-title').textContent=clone?'Clone gathering profile':profile?'Edit gathering profile':'New gathering profile';
        $('host-profile-status').textContent='';
        profileEditor.hidden=false;
        name.focus();
    }
    $('host-add-gathering-profile').onclick=()=>openProfile();
    $('host-profile-close').onclick=closeProfile;
    $('host-profile-form').onsubmit=async event=>{
        event.preventDefault();
        const submit=event.currentTarget.querySelector('[type="submit"]');
        submit.disabled=true;
        try{
            await api('/api/host/gathering-profile',{id:profileId,name:$('host-profile-name').value,
                uri:$('host-profile-uri').value,background_name:profileBackgroundName,rules:readProfileRules(),
                guest_controls:readProfileVisibility(),timeline:readProfileTimeline(),clone_from:profileCloneSource});
            closeProfile();
            await refresh();
            notify('Gathering profile saved.');
        }catch(error){$('host-profile-status').textContent=error.message;}
        finally{submit.disabled=false;}
    };
    const aliasField=$('host-player-alias'), aliasStatus=$('host-player-alias-status');
    const aliasForm=$('host-player-alias-form');
    const aliasAutosave=bindSettingsAutosave(aliasForm,{
        status:aliasStatus,scope:selectedDevice,controls:[aliasField],
        read:()=>({device:selectedDevice(),name:aliasField.value}),
        apply:value=>api('/api/host/player-alias',value),
        saved:result=>{aliasField.value=result.name;}
    });
    let deviceManagementBusy=false;
    async function changeSavedPlayer(device, action){
        if(deviceManagementBusy)return;
        deviceManagementBusy=true;
        const status=$('host-device-management-status');
        status.textContent='';
        try{
            await api('/api/host/saved-player/'+action,{device,confirm:action==='delete'});
            if(action==='restore'){
                playerSettingsInitialized=true;
                playerSettingsSelection=device;
            }
            if(action==='delete')await loadDevices();
            await refresh();
        }catch(error){status.textContent=error.message;}
        finally{deviceManagementBusy=false;}
    }
    $('host-hide-device').onclick=()=>changeSavedPlayer(selectedDevice(),'hide');
    let playerSettingsInitialized=false;
    function renderPlayerPicker(current){
        const picker=$('host-settings-device');
        const visibility=current.player_settings_visibility||{};
        const options=Array.from($('devices').options).sort((a,b)=>
            a.dataset.reportedName.localeCompare(b.dataset.reportedName)||a.value.localeCompare(b.value));
        const hidden=[], entries=[];
        for(const option of options){
            const name=current.player_aliases?.[option.value]||option.dataset.reportedName;
            const suffix=option.dataset.availability==='spotify_missing'?' · Missing from Spotify':option.dataset.availability==='offline'?' · Offline':
                option.dataset.availability==='unknown'?' · Availability unknown':'';
            const browser=/^Web Player(?: \([^()]+\))?$/i.test(option.dataset.reportedName);
            if((visibility[option.value]??!browser)===false){
                const row=el('li',name+suffix+' ');
                const restore=el('button','Restore','secondary');
                restore.onclick=()=>changeSavedPlayer(option.value,'restore');
                row.append(restore);
                if(visibility[option.value]===false){
                    const remove=el('button','Delete entry','secondary');
                    remove.onclick=()=>{
                        if(confirm('Delete '+name+'’s saved connection, library index, and player settings? Music files stay on the player. Spotify may rediscover this device.'))
                            changeSavedPlayer(option.value,'delete');
                    };
                    row.append(remove);
                }
                hidden.push(row);
            }else entries.push(new Option(name+suffix,option.value));
        }
        if(!playerSettingsInitialized){
            const active=options.find(option=>option.dataset.active==='true'&&option.dataset.availability==='online'
                && entries.some(entry=>entry.value===option.value));
            if(active){
                playerSettingsSelection=active.value;
                playerSettingsInitialized=true;
            }
        }
        picker.replaceChildren(new Option('Choose a player',''),...entries);
        picker.value=entries.some(option=>option.value===playerSettingsSelection)?playerSettingsSelection:'';
        picker.disabled=!entries.length;
        $('host-hide-device').disabled=!picker.value||picker.value===current.device||picker.value===current.end_session_device;
        $('host-hidden-device-list').replaceChildren(...hidden);
        $('host-hidden-devices').hidden=!hidden.length;
    }
    function renderPlayerAliases(current){
        for(const option of $('devices').options){
            const reported=option.dataset.reportedName;
            if(!reported)continue;
            const name=current.player_aliases?.[option.value]||reported;
            option.dataset.name=name;
            const availability=option.dataset.availability;
            option.textContent=name+(availability==='spotify_missing'?' · reachable, missing from Spotify':availability==='offline'?' · offline':availability==='unknown'?' · availability unknown':
                option.dataset.active==='true'?' · active':'');
        }
        const option=settingsOption(), device=option?.value||'';
        const draft=aliasAutosave.draft();
        const value=draft?.name??option?.dataset.name??'';
        if(aliasField.value!==value)aliasField.value=value;
        aliasField.disabled=!device;
        aliasAutosave.sync();
    }

    const playbackHelperCheck=$('host-playback-helper-check'), playbackHelperUpdate=$('host-playback-helper-update');
    let playbackHelperTarget='', playbackHelperError='', playbackHelperBusy=false;
    function renderPlaybackHelper(current){
        const device=selectedDevice();
        const enabled=Boolean(localSettingsFor(device,current)?.enabled);
        $('host-playback-helper-card').hidden=!enabled;
        const maintenance=current.playback_helper_maintenance||{};
        const job=maintenance.players?.[device];
        const busy=playbackHelperBusy||['checking','updating'].includes(job?.phase);
        $('host-playback-helper-versions').textContent='Installed: '+(job?.installed_version??'Check version')+
            ' · Bundled: '+(maintenance.bundled_version??'Unavailable');
        playbackHelperCheck.disabled=busy;
        playbackHelperUpdate.hidden=!job?.can_update;
        playbackHelperUpdate.disabled=busy||(current.device===device&&(current.enabled||current.now?.playing));
        $('host-playback-helper-status').textContent=(playbackHelperTarget===device&&playbackHelperError)||
            (job?.phase==='checking'?'Checking the playback helper…':job?.phase==='updating'?'Updating the playback helper…':
            job?.message||(maintenance.bundle_available===false?'The Docker image is missing its playback helper bundle.':''));
    }
    async function playbackHelperAction(action){
        const device=selectedDevice();
        playbackHelperTarget=device;
        playbackHelperError='';
        playbackHelperBusy=true;
        renderPlaybackHelper(state);
        try{
            await api('/api/host/playback-helper-'+action,{device});
            await refresh();
        }catch(error){playbackHelperError=error.message;}
        finally{playbackHelperBusy=false;renderPlaybackHelper(state);}
    }
    playbackHelperCheck.onclick=()=>playbackHelperAction('check');
    playbackHelperUpdate.onclick=()=>playbackHelperAction('update');

    const blockedTracks=$('host-blocked-tracks'), blockedArtists=$('host-blocked-artists');
    const libraryRoleForm=$('host-library-role-form');
    const libraryRole=$('host-library-role');
    const libraryVerify=$('host-library-verify');
    const libraryRoleStatus=$('host-library-role-status');
    const helperCheck=$('host-library-helper-check'), helperUpdate=$('host-library-helper-update');
    const helperAutomatic=$('host-library-helper-auto'), helperStatus=$('host-library-helper-status');
    let helperActionDevice='', helperError='', helperBusy=false;
    let roleDevice='', roleSaving=false, uploadBusy=false;
    const roleAutosave=bindSettingsAutosave(libraryRoleForm,{
        status:libraryRoleStatus,scope:selectedDevice,controls:[libraryRole],rollback:true,
        read:()=>({device:selectedDevice(),role:libraryRole.value}),
        apply:value=>api('/api/host/local-library-role',value),
        renderDraft:()=>renderLibraryRole(state)
    });
    async function libraryHelperAction(action, options={}){
        const device=selectedDevice();
        helperBusy=true;
        helperActionDevice=device;
        helperError='';
        renderLibraryRole(state);
        try{
            await api('/api/host/library-helper-'+action,{device,...options});
            await refresh();
        }catch(error){helperError=error.message;}
        finally{helperBusy=false;renderLibraryRole(state);}
    }
    helperCheck.onclick=()=>libraryHelperAction('check');
    helperUpdate.onclick=()=>libraryHelperAction('update');
    helperAutomatic.onchange=()=>libraryHelperAction('auto',{enabled:helperAutomatic.checked});
    let libraryIndexDevice='', libraryIndexGeneration=0, previewRunningDevice='';
    function renderLibraryRole(current){
        const device=selectedDevice();
        if(roleDevice!==device){
            roleDevice=device;
            libraryRoleStatus.textContent='';
            $('host-library-status').textContent='';
            $('host-library-players').replaceChildren();
            $('host-library-tracks').replaceChildren();
            $('host-library-index-status').textContent='';
            $('host-library-preview-status').textContent='';
            $('host-library-preview-results').replaceChildren();
            $('host-library-force').hidden=true;
            $('host-library-file').value='';
        }
        const saved=current.local_library_roles?.[device]||'solitary';
        const enabled=Boolean(localSettingsFor(device,current)?.enabled);
        const verified=enabled&&current.local_library_verified?.[device]===true;
        const canVerify=enabled&&(saved!=='solitary'||current.playback_helpers_verified?.[device]===true);
        $('host-library-manager').hidden=saved!=='parent';
        $('host-library-preview-warning').hidden=!(current.enabled||current.now?.playing||
            current.handoff?.status==='Starting'||(device&&previewRunningDevice===device));
        const childHelp=$('host-library-child-help');
        const parentId=Object.keys(current.local_library_roles||{}).find(id=>current.local_library_roles[id]==='parent');
        const parentName=Array.from($('devices').options).find(option=>option.value===parentId)?.dataset.name||
            current.player_names?.[parentId]||'the Parent player';
        childHelp.hidden=saved!=='child';
        childHelp.textContent=parentId?'Select '+parentName+' in Player settings, then open Local Music Manager to preview sync and manage the shared library.':
            'Assign a Parent player to preview sync and manage the shared library in its Local Music Manager.';
        const parent=saved==='parent'?device:'';
        if(libraryIndexDevice!==parent){
            libraryIndexDevice=parent;
            libraryIndexGeneration++;
            if(parent)loadLibraryIndex(parent);
        }
        for(const option of libraryRole.options){
            option.hidden=option.value!=='solitary'&&!verified&&option.value!==saved;
            option.disabled=option.value!=='solitary'&&!verified;
        }
        libraryRole.value=roleAutosave.draft()?.role??saved;
        roleAutosave.sync();
        libraryRole.disabled=!device||roleSaving||(!verified&&saved==='solitary');
        libraryVerify.hidden=!canVerify||verified;
        libraryVerify.disabled=roleSaving||settingsOption()?.dataset.unavailable==='true';
        $('host-library-role-help').textContent=verified?
            'One Parent supplies the shared library. Children use the Parent’s library. Solitary players keep independent libraries.':
            canVerify?'Verify the library helper before assigning a shared library role or syncing.':
            saved==='solitary'?'This player is outside the shared library.':
            'Restore the managed connection or change this player’s role to Solitary before syncing.';
        const unavailable=settingsOption()?.dataset.unavailable==='true';
        const maintenance=current.library_helper_maintenance||{};
        const helper=maintenance.players?.[device];
        const helperPending=helperBusy||['checking','updating'].includes(helper?.phase);
        $('host-library-helper-controls').hidden=!canVerify;
        helperCheck.disabled=unavailable||helperPending;
        helperUpdate.hidden=!helper?.can_update;
        helperUpdate.disabled=unavailable||helperPending;
        if(!helperBusy||helperActionDevice!==device)helperAutomatic.checked=maintenance.automatic?.[device]===true;
        helperAutomatic.disabled=helperPending||maintenance.bundle_available===false;
        helperStatus.textContent=(helperActionDevice===device&&helperError)||
            (helper?.phase==='checking'?'Checking the library helper…':helper?.phase==='updating'?'Checking and updating the library helper…':
            helper?.message||(maintenance.bundle_available===false?'The Docker image is missing its library helper bundle.':unavailable?'Player availability has not been confirmed.':'Check the helper version before syncing.'));
        const uploadBlocked=unavailable||!verified||uploadBusy;
        $('host-library-file').disabled=$('host-library-upload').querySelector('button').disabled=uploadBlocked;
        $('host-library-upload-help').textContent=unavailable?
            'Upload unavailable while this player is offline or its availability is unknown.':
            !verified?'Verify this player’s library helper to choose and upload a file.':'';
        for(const id of ['host-library-preview','host-library-force','host-library-preview-results']){
            $(id).toggleAttribute('inert',!verified||unavailable);
        }
    }
    async function verifyLibrary(){
        const device=selectedDevice();
        roleSaving=true;
        renderLibraryRole(state);
        libraryRoleStatus.textContent='Checking the library helper…';
        try{
            let job=await api('/api/host/local-library-verify',{device});
            if(job.phase==='confirm_playback'){
                if(selectedDevice()!==device)return;
                const reason=job.playback==='unknown'?'Could not confirm this player is idle.':'This player is playing.';
                if(!confirm(reason+' Checking file checksums while it plays may cause stuttering or slow it down. If you notice a problem, pause playback on this player before trying again. Verify now?')){
                    libraryRoleStatus.textContent='';
                    return;
                }
                job=await api('/api/host/local-library-verify',{device,allow_playback:true});
            }
            while(job.phase==='running'&&selectedDevice()===device){
                await new Promise(resolve=>setTimeout(resolve,1500));
                job=await api('/api/host/local-library-verify-status',{device});
            }
            if(selectedDevice()!==device)return;
            if(job.phase!=='ready')throw Error(job.error||'The library helper could not be verified.');
            await refresh();
            if(selectedDevice()===device)libraryRoleStatus.textContent='Library helper verified.';
            return true;
        }catch(error){if(selectedDevice()===device)libraryRoleStatus.textContent=error.message;}
        finally{roleSaving=false;renderLibraryRole(state);}
    }
    libraryVerify.onclick=verifyLibrary;
    async function loadLibraryIndex(device){
        const generation=++libraryIndexGeneration;
        const current=()=>generation===libraryIndexGeneration&&device===selectedDevice();
        const status=$('host-library-index-status'), refreshButton=$('host-library-refresh-index');
        const tracks=$('host-library-tracks');
        refreshButton.disabled=true;
        status.textContent='Loading saved index…';
        try{
            let data=await api('/api/host/local-library-overview',{device,resolve_filenames:true});
            while(current()&&data.filename_job?.phase==='running'){
                status.textContent='Reading filenames for the saved index…';
                await new Promise(resolve=>setTimeout(resolve,1500));
                if(current())data=await api('/api/host/local-library-overview',{device});
            }
            if(!current())return;
            tracks.replaceChildren(...data.tracks.map(track=>{
                const metadata=[track.artists==='Unknown artist'?'':track.artists,track.name].filter(Boolean).join(' - ');
                return el('li',track.filename?track.filename+(metadata?' ('+metadata+')':''):
                    'Filename unavailable'+(metadata?' ('+metadata+')':''));
            }));
            const dated=data.index_verified_at?' · verified '+new Date(data.index_verified_at*1000).toLocaleString():
                ' · verification time unavailable';
            status.textContent=(data.tracks.length?data.tracks.length+' saved indexed tracks'+dated:'No files are indexed on this player yet.')+
                (data.index_needs_scan?' Scan the player to update the saved index.':'');
            if(data.tracks.some(track=>!track.filename))status.append(' '+(data.filename_job?.error||'Some indexed tracks have no filename metadata.'));
        }catch(error){
            if(current()){tracks.replaceChildren();status.textContent=error.message;}
        }finally{if(current())refreshButton.disabled=false;}
    }
    $('host-library-refresh-index').onclick=()=>loadLibraryIndex(selectedDevice());
    $('host-library-read').onclick=async event=>{
        const button=event.currentTarget, device=selectedDevice();
        button.disabled=true;
        const status=$('host-library-status');
        const active=()=>selectedDevice()===device;
        status.textContent='Checking drive space…';
        try{
            const data=await api('/api/host/local-library-overview',{device});
            if(!active())return;
            status.textContent='';
            const rows=$('host-library-players');
            rows.replaceChildren();
            const options=Array.from($('devices').options);
            for(const player of data.players){
                if(!active())return;
                const option=options.find(option=>option.value===player.device);
                const row=el('li',player.name);
                rows.append(row);
                const cached=data.space[player.device];
                const display=value=>value?Math.round(value.free_bytes/1024**2).toLocaleString()+
                    ' MiB free · checked '+new Date(value.checked_at*1000).toLocaleString():'Free space unavailable';
                row.textContent=player.name+' · '+(cached?'Cached: ':'')+display(cached);
                if(!option||option.dataset.unavailable==='true'){
                    row.append(' · '+(option?.dataset.availability==='offline'?'Offline':'Availability unknown'));
                    continue;
                }
                try{
                    const value=await api('/api/host/local-library-space',{device:player.device});
                    if(active())row.textContent=player.name+' · '+display(value);
                }catch(error){
                    if(active())row.append(' · '+error.message);
                }
            }
        }catch(error){
            if(active())status.textContent=error.message;
        }finally{button.disabled=false;}
    };

    $('host-library-analysis-link').onclick=openLibraryAnalysis;
    async function waitForLibraryJob(device, job, trackUpload=false){
        while(['running','syncing'].includes(job.phase)&&(trackUpload||selectedDevice()===device)){
            if(trackUpload&&selectedDevice()===device)$('host-library-preview-status').textContent=
                job.refreshing_index?'Refreshing indexed music…':'Uploading: '+(job.completed||0)+' of '+job.total+' files.';
            if(!trackUpload&&selectedDevice()===device&&job.progress){
                const {stage,child,completed,total}=job.progress;
                const status=$('host-library-preview-status');
                status.textContent=(child?child+' · ':'')+stage+'…';
                if(stage==='Reading Parent files'&&total){
                    status.append(' '+completed+' of '+total+' read, '+(total-completed)+' remaining. ');
                    const meter=el('progress');
                    meter.max=total;
                    meter.value=completed;
                    meter.setAttribute('aria-label','Files read from Parent');
                    status.append(meter);
                }
            }
            await new Promise(resolve=>setTimeout(resolve,1500));
            job=await api('/api/host/local-library-preview-status',{device});
        }
        return job;
    }
    function showLibraryOutcome(job){
        if(job.phase!=='finished')throw Error(job.error||'The library operation did not finish.');
        const status=$('host-library-preview-status');
        status.textContent=job.warning||(job.upload?'Upload batch finished.':
            job.pending?'Sync finished with pending Children.':'Library operation finished.');
        if(job.elapsed_seconds!==undefined)status.append(' Elapsed time '+job.elapsed_seconds+' seconds.');
        if(job.remind_analysis)status.append(' When you’re done uploading, open library scan and loudness analysis and choose Scan library changes.');
        const results=$('host-library-preview-results');
        results.replaceChildren();
        for(const row of job.results){
            const detail=job.upload?(row.error||'Uploaded'):[
                row.added===undefined?'':row.added+' added, '+row.replaced+' replaced, '+row.removed+' removed',
                row.skipped===undefined?'':row.skipped+' unchanged',row.error?'Pending: '+row.error:'',
                row.warning||'',row.backup?'Recovery copy: '+row.backup:''].filter(Boolean).join(' · ');
            results.append(el('p',row.name+' · '+detail));
        }
    }
    let libraryPreview;
    $('host-library-force').onclick=async event=>{
        const button=event.currentTarget, device=selectedDevice(), preview=libraryPreview;
        if(!preview||preview.device!==device)return;
        const partial=preview.children.some(child=>child.error||!child.enough_space);
        if(!confirm(partial?'Sync only reachable Children with enough space? The others will remain pending. Review the listed removals before continuing.':
            'Mirror the Parent library to the Children? The files listed for replacement or removal will be moved to recovery storage.'))return;
        button.hidden=true;
        const status=$('host-library-preview-status');
        status.textContent='Syncing libraries…';
        try{
            const job=await waitForLibraryJob(device,await api('/api/host/local-library-sync',
                {device,preview:preview.id,confirm:true,allow_pending:partial}));
            if(selectedDevice()===device)showLibraryOutcome(job);
        }catch(error){if(selectedDevice()===device)status.textContent=error.message;}
    };
    $('host-library-upload').onsubmit=async event=>{
        event.preventDefault();
        const input=$('host-library-file'), device=selectedDevice();
        if(!input.files.length||!device||input.disabled)return;
        const status=$('host-library-preview-status');
        const files=Array.from(input.files);
        const valid=files.filter(file=>file.size>0&&file.size<=256*1024**2);
        const excluded=files.filter(file=>!valid.includes(file)).map(file=>({name:file.name,error:'Each file must be between 1 byte and 256 MiB.'}));
        if(!valid.length||valid.length>64||valid.reduce((size,file)=>size+file.size,0)>1024**3){
            status.textContent='Choose up to 64 audio files, with a maximum of 256 MiB each and 1 GiB per batch.';
            return;
        }
        $('host-library-force').hidden=true;
        uploadBusy=true;
        renderLibraryRole(state);
        pendingWrites++;
        status.textContent='Sending '+valid.length+(valid.length===1?' file…':' files…');
        try{
            const query=new URLSearchParams({device,batch:'1'});
            const manifest=JSON.stringify(valid.map(file=>({name:file.name,size:file.size})))+'\n';
            const response=await fetch('/api/host/local-library-upload?'+query,{method:'POST',
                headers:{'Content-Type':'application/octet-stream','X-FoxTunes-CSRF':csrf},
                body:new Blob([manifest,...valid],{type:'application/octet-stream'})});
            const started=await response.json();
            if(!response.ok)throw Error(started.error||'The upload failed.');
            const job=await waitForLibraryJob(device,started,true);
            if(selectedDevice()===device){
                if(job.results)job.results.push(...excluded);
                showLibraryOutcome(job);
                if(job.elapsed_seconds!==undefined)status.append(' Elapsed time '+job.elapsed_seconds+' seconds.');
        if(job.remind_analysis)loadLibraryIndex(device);
                input.value='';
            }
        }catch(error){if(selectedDevice()===device)status.textContent=error.message;}
        finally{pendingWrites--;uploadBusy=false;renderLibraryRole(state);}
    };
    $('host-library-preview').onclick=async event=>{
        const button=event.currentTarget, device=selectedDevice();
        const status=$('host-library-preview-status'), results=$('host-library-preview-results');
        button.disabled=true;
        previewRunningDevice=device;
        renderLibraryRole(state);
        $('host-library-force').hidden=true;
        results.replaceChildren();
        status.textContent='Reading file checksums…';
        try{
            const job=await waitForLibraryJob(device,await api('/api/host/local-library-preview',{device}));
            if(selectedDevice()!==device)return;
            if(job.phase!=='ready')throw Error(job.error||'The preview is unavailable.');
            libraryPreview=job;
            $('host-library-force').hidden=!job.children.some(child=>!child.error&&child.enough_space);
            status.textContent='Preview complete.';
            function fileList(label, files){
                const details=el('details');
                details.append(el('summary',label+' ('+files.length+')'));
                const list=el('ul');
                for(const path of files)list.append(el('li',path));
                details.append(list);
                return details;
            }
            if(job.missing_measurements.length){
                const analysis=el('button','Open Parent loudness analysis','secondary');
                analysis.type='button';
                analysis.onclick=openLibraryAnalysis;
                results.append(el('p','We recommend running loudness analysis on the Parent before syncing so Children can reuse its measurements. If you sync now, you may need to analyze the missing files on both the Parent and its Children.'),
                    analysis,fileList('Parent files missing compatible measurements',job.missing_measurements));
            }
            if(!job.children.length)results.append(el('p','No Child players assigned.'));
            if(job.parent_files.length){
                const files=el('details');
                files.append(el('summary','Manage Parent files ('+job.parent_files.length+')'));
                for(const path of job.parent_files){
                    const row=el('p',path+' '), remove=el('button','Delete file','secondary');
                    remove.onclick=async()=>{
                        if(!confirm('Remove '+path+' from the Parent library? A recovery copy will be kept.'))return;
                        remove.disabled=true;
                        $('host-library-force').hidden=true;
                        status.textContent='Removing file…';
                        try{
                            const started=await api('/api/host/local-library-delete',{device,path,confirm:true});
                            const outcome=await waitForLibraryJob(device,started);
                            if(selectedDevice()===device)showLibraryOutcome(outcome);
                        }catch(error){if(selectedDevice()===device)status.textContent=error.message;}
                        finally{remove.disabled=false;}
                    };
                    row.append(remove);
                    files.append(row);
                }
                results.append(files);
            }
            for(const child of job.children){
                const row=el('section');
                row.append(el('h6',child.name));
                if(child.error)row.append(el('p','Pending. '+child.error));
                else{
                    row.append(fileList('Would add',child.added),fileList('Would replace',child.replaced),
                        fileList('Child-only files that would be removed',child.removed),
                        el('p',child.unchanged+' unchanged. '+(child.enough_space?'Enough space for staging.':'Not enough free space to stage these files.')));
                }
                const sizes=new Intl.NumberFormat();
                if(child.required_bytes!==undefined)row.append(el('p',
                    'Child staging needs '+sizes.format(child.required_bytes)+' bytes with '+sizes.format(child.free_bytes)+' available.'));
                if(child.docker_required_bytes!==undefined)row.append(el('p',
                    'Docker staging needs '+sizes.format(child.docker_required_bytes)+' bytes with '+sizes.format(child.docker_free_bytes)+' available.'));
                results.append(row);
            }
        }catch(error){if(selectedDevice()===device)status.textContent=error.message;}
        finally{previewRunningDevice='';button.disabled=false;renderLibraryRole(state);}
    };

    const waitingLimitInput=$('host-waiting-limit');
    const waitingLimitEditor=bindSettingsAutosave($('host-player-waiting-limit'),{
        status:$('host-waiting-limit-status'),scope:selectedDevice,
        read:()=>({device:selectedDevice(),waiting_limit:waitingLimitInput.value?waitingLimitInput.valueAsNumber:null}),
        apply:value=>api('/api/host/player-waiting-limit',value)
    });
    const blocklistStatus=$('host-blocklists-status');
    const blocklistEditor=bindSettingsAutosave($('host-player-blocklists'),{
        status:blocklistStatus,scope:selectedDevice,
        read:()=>{
            const device=selectedDevice();
            const lines=input=>input.value.split('\n').map(line=>line.trim()).filter(Boolean);
            return device?{device,blocked_tracks:lines(blockedTracks),blocked_artists:lines(blockedArtists)}:null;
        },
        apply:value=>api('/api/host/player-blocklists',value)
    });
    function renderPlayerBlocklists(current,device){
        const lists=blocklistEditor.draft()||current.player_blocklists?.[device]||current.room||{};
        for(const [input,key] of [[blockedTracks,'blocked_tracks'],[blockedArtists,'blocked_artists']]){
            const value=(lists[key]||[]).join('\n');
            if(document.activeElement!==input||blocklistStatus.dataset.scope!==device)input.value=value;
            input.disabled=!device;
        }
        blocklistEditor.sync();
    }

    const backgroundEditors={};
    for(const [form,id,kind,status] of [
        ['host-background-form','host-background-uri','player','host-default-status'],
        ['host-gathering-background','host-override-uri','gathering','host-gathering-background-status'],
        ['host-house-form','host-house-uri','house','host-house-status']
    ]){
        const input=$(id);
        const read=()=>({uri:input.value,device:selectedDevice(),scope:kind,
                         ...(kind==='gathering'?{gathering:state.gathering}:{})});
        const autosave=bindSettingsAutosave($(form),{status:$(status),read,
            scope:()=>kind==='player'?selectedDevice():kind==='gathering'?String(state.gathering):kind,
            apply:value=>api('/api/host/background',value)});
        backgroundEditors[kind]={input,read,autosave};
    }
    $('host-restrict-playlists').onchange=async event=>{
        const checkbox=event.currentTarget, status=$('host-playlist-visibility-status');
        checkbox.disabled=true;
        try{
            await api('/api/host/playlist-restriction',{enabled:checkbox.checked});
            await refresh();
            if(!$('host-panel-music').hidden)await loadHostPlaylists(true);
            status.textContent='Playlist visibility saved.';
        }catch(error){checkbox.checked=state.restrict_playlists!==false;status.textContent=error.message;}
        finally{checkbox.disabled=false;}
    };
    const shortcutImport=$('host-shortcut-import-link'), shortcutGuide=$('host-shortcut-guide-link');
    const shortcutLinkPlayer=selectedDevice;
    const shortcutLinksAutosave=bindSettingsAutosave($('host-player-shortcut-links'),{
        status:$('host-shortcut-links-status'),scope:shortcutLinkPlayer,
        read:()=>({device:shortcutLinkPlayer(),shortcut:shortcutImport.value,guide:shortcutGuide.value}),
        apply:value=>api('/api/host/player-shortcut-links',value)
    });
    function renderShortcutLinks(current, device){
        if(shortcutDevice!==device){
            shortcutDevice=device;
            shortcutGeneration++;
            clearShortcutCredential();
        }
        const configured=current.shutdown_shortcut_players?.includes(device);
        const linked=!!localSettingsFor(device,current)?.enabled;
        $('host-shortcut-player').textContent=linked?
            (configured?'Shortcut credential configured for this player.':'No shortcut credential configured for this player.'):
            'Link this player to enable End Session shortcuts.';
        $('host-shortcut-create').disabled=shortcutBusy||!linked||location.protocol!=='https:';
        $('host-shortcut-revoke').disabled=shortcutBusy||!configured;
        const saved=Object.hasOwn(current.player_shortcut_links||{},device)?current.player_shortcut_links[device]:{};
        const draft=shortcutLinksAutosave.draft()||saved;
        for(const [key,input,link] of [['shortcut',shortcutImport,$('host-open-shortcut-import')],
                                      ['guide',shortcutGuide,$('host-open-shortcut-guide')]]){
            input.disabled=!device;
            if(input.value!==(draft[key]||''))input.value=draft[key]||'';
            link.hidden=!saved[key];
            if(saved[key])link.href=saved[key];
            else link.removeAttribute('href');
        }
        shortcutLinksAutosave.sync();
    }
    const welcome=$('host-player-welcome'), welcomeAccent=$('host-player-accent');
    const power=$('host-player-power');
    const welcomeStatus=$('host-player-welcome-status'), powerStatus=$('host-player-power-save-status');
    const welcomeAutosave=bindSettingsAutosave($('host-player-welcome-form'),{
        status:welcomeStatus,scope:selectedDevice,
        read:()=>({device:selectedDevice(),welcome:welcome.value,accent:welcomeAccent.value}),
        apply:value=>api('/api/host/player-welcome',value)
    });
    const powerAutosave=bindSettingsAutosave($('host-player-power-form'),{
        status:powerStatus,scope:selectedDevice,delay:0,rollback:true,
        read:()=>({device:selectedDevice(),enabled:power.checked}),
        apply:value=>api('/api/host/player-auto-start',value),
        renderDraft:()=>{power.checked=state.player_auto_start?.[selectedDevice()]!==false;}
    });
    const mainMode=$('host-main-headline-mode'), shuffleControl=$('host-background-shuffle');
    function bindPlayerToggle(input,status,path){
        return bindSettingsAutosave(input.closest('.host-card'),{
            controls:[input],status:$(status),scope:selectedDevice,delay:0,rollback:true,
            read:()=>({device:selectedDevice(),enabled:input.checked}),apply:value=>api(path,value),
            renderDraft:()=>renderHostDesk(state,settingsDirty)
        });
    }
    const modeAutosave=bindPlayerToggle(mainMode,'host-headline-mode-status','/api/host/player-headline-mode');
    const shuffleAutosave=bindPlayerToggle(shuffleControl,'host-background-shuffle-status','/api/host/player-background-shuffle');
    function renderPlayerCopy(current, selected){
        const name=settingsOption()?.dataset.name;
        for(const control of [welcome,welcomeAccent,mainMode,power,shuffleControl,$('host-player-welcome-restore')])
            control.disabled=!selected;
        const value=current.player_welcomes?.[selected];
        const inherited=name?'Welcome to '+name:'';
        const draft=welcomeAutosave.draft();
        welcome.value=draft?.restore?inherited:draft?.welcome??(value||inherited);
        mainMode.checked=modeAutosave.draft()?.enabled??!!current.player_main_headline?.[selected];
        $('host-player-welcome-form').hidden=mainMode.checked;
        const preview=$('host-main-headline-preview');
        $('host-inherited-preview').hidden=!mainMode.checked;
        const heading=current.room?.copy?.headline||'', accent=current.room?.headline_accent||'';
        if(typeof renderHeadline==='function')renderHeadline(preview,heading||'Main headline is blank.',accent,
            heading==='What should we play next?'&&!accent);
        modeAutosave.sync();
        welcomeAccent.value=draft?.restore?(name||''):draft?.accent??(value?.trim()?(current.player_accents?.[selected]||''):(name||''));
        const powerCard=$('host-power-card');
        powerCard.hidden=!localSettingsFor(selected,current)?.enabled;
        if(powerCard.dataset.device!==selected){
            powerCard.dataset.device=selected;
            $('host-helper-status').textContent='';
        }
        power.checked=powerAutosave.draft()?.enabled??(current.player_auto_start?.[selected]!==false);
        $('host-player-welcome-current').textContent='Default: '+(inherited||'Unavailable')+' · Current: '+(value||inherited||'Unavailable');
        $('host-player-power-status').textContent=current.boot_start_status?.[selected]?.message||'';
        welcomeAutosave.sync();powerAutosave.sync();
        updatePlayerPreview();
    }
    function updatePlayerPreview(){
        if(typeof renderHeadline==='function')renderHeadline($('host-player-welcome-preview'),welcome.value,welcomeAccent.value);
    }
    for(const field of [welcome,welcomeAccent])field.addEventListener('input',updatePlayerPreview);
    $('host-player-welcome-restore').onclick=()=>welcomeAutosave.submit({device:selectedDevice(),restore:true});
    $('host-helper-check').onclick=async event=>{
        const button=event.currentTarget, device=selectedDevice();
        const status=$('host-helper-status');
        button.disabled=true;
        status.textContent='Checking the playback helper…';
        try{
            const result=await api('/api/host/playback-helper',{device});
            if(device===selectedDevice())status.textContent=(result.ready?'Power-on start is ready.':'Playback helper update needed.')+
                ' '+(result.shutdown_supported?'Graceful shutdown is supported.':'Update the helper for graceful shutdown.')+
                (result.version?' Installed helper version: '+result.version+'.':'');
            await refresh();
        }catch(error){if(device===selectedDevice())status.textContent=error.message;}
        finally{button.disabled=false;}
    };
    function clearShortcutCredential(){
        $('host-shortcut-credentials').hidden=true;
        $('host-shortcut-url').value='';
        $('host-shortcut-auth').value='';
        $('host-shortcut-status').textContent='';
    }
    for(const action of ['create','revoke']){
        $('host-shortcut-'+action).onclick=async()=>{
            const device=selectedDevice(), generation=shortcutGeneration;
            if(action==='create'&&state.shutdown_shortcut_players?.includes(device)&&
                !confirm('Replace the credential and disconnect any shortcuts using it?'))return;
            shortcutBusy=true;
            $('host-shortcut-create').disabled=$('host-shortcut-revoke').disabled=true;
            clearShortcutCredential();
            try{
                const result=await api('/api/host/shutdown-shortcut/'+action,{device});
                if(!state.host||generation!==shortcutGeneration)return;
                if(action==='create'){
                    $('host-shortcut-url').value=result.url;
                    $('host-shortcut-auth').value='Bearer '+result.token;
                    $('host-shortcut-credentials').hidden=false;
                }
                $('host-shortcut-status').textContent=action==='create'?
                    'Copy the credential now. It is shown only once.':'Shortcut credential revoked.';
            }catch(error){if(generation===shortcutGeneration)$('host-shortcut-status').textContent=error.message;}
            finally{shortcutBusy=false;await refresh();}
        };
    }
    let shutdownRefreshTimer, endHelperCheck;
    function endTarget(current){
        return current.end_session_device||current.device;
    }
    function endShutdownCapability(current, device, check){
        const config=localSettingsFor(device,current);
        if(device!==current.device||!config?.enabled){
            endHelperCheck=null;
            return null;
        }
        const key=JSON.stringify([device,config.host,config.port,config.user]);
        if(check&&(endHelperCheck?.key!==key||(endHelperCheck.retryAt&&Date.now()>=endHelperCheck.retryAt))){
            const pending={key, pending:true, supported:false};
            endHelperCheck=pending;
            api('/api/host/playback-helper',{device}).then(result=>{
                pending.supported=result.shutdown_supported===true;
            }).catch(()=>{pending.retryAt=Date.now()+30000;}).finally(()=>{
                pending.pending=false;
                if(endHelperCheck===pending)renderShutdownProgress(state);
            });
        }
        return endHelperCheck?.key===key?endHelperCheck:null;
    }
    function renderShutdownProgress(current){
        const button=$('host-end-session'), status=$('host-end-status');
        const choice=$('host-end-shutdown');
        const device=endTarget(current);
        const scope=JSON.stringify([device,current.gathering,current.enabled,current.handoff?.status==='Starting']);
        if(status.dataset.scope!==scope){
            status.dataset.scope=scope;
            delete status.dataset.error;
            choice.checked=true;
        }
        const savedProgress=current.shutdown_progress?.[device];
        const progress=!current.enabled&&savedProgress?.scope!=='standby'?savedProgress:null;
        renderShutdownDismiss('host-end-dismiss', device, progress);
        const recorded=current.ended_session;
        const ended=!current.enabled&&current.handoff?.status!=='Starting'&&Boolean(device)&&recorded?.device===device&&
            recorded.gathering===current.gathering&&!current.queue?.length;
        const busy=button.dataset.busy==='true';
        const ending=busy||progress?.phase==='waiting';
        const complete=!ending&&ended&&!recorded.pause_warning;
        const capability=endShutdownCapability(current,device,!ending&&!complete);
        const reported=Array.from($('devices').options).find(option=>option.value===device)?.dataset.availability;
        const canShutdown=capability?.supported===true&&(reported==='online'||reported==='spotify_missing');
        const hasSessionWork=current.enabled||current.handoff?.status==='Starting'||current.queue?.length||
            current.active_gathering?.id||current.now?.source==='local'||(current.now?.playing&&current.observed_device===device);
        button.disabled=!device||ending||complete||capability?.pending===true||!(hasSessionWork||canShutdown);
        choice.disabled=button.disabled;
        $('host-end-shutdown-choice').hidden=!canShutdown||ending||complete;
        button.textContent=ending?'Ending Session…':complete?'Session Ended':'End Session';
        button.classList.toggle('is-ending',ending);
        button.classList.toggle('is-ended',complete);
        button.setAttribute('aria-busy',String(ending));
        $('host-end-help').textContent=capability?.pending?'Checking whether this player supports managed shutdown…':
            'Stop playback, clear remaining requests, and reset the gathering.';
        if(status.dataset.error!=='true'){
            status.textContent=progress?.message?.replaceAll('Pine64',current.player_names?.[device]||'Unicorn Player')
                ||(busy?'Ending session…':ended?recorded.message||'Session ended.':'');
        }
        if(ending)scheduleShutdownRefresh();
    }
    function scheduleShutdownRefresh(){
        if(!shutdownRefreshTimer){
            shutdownRefreshTimer=setTimeout(async()=>{
                shutdownRefreshTimer=null;
                if(state.host)await refresh();
            },1200);
        }
    }
    function renderShutdownDismiss(id, device, notice){
        const button=$(id);
        button.hidden=!['offline','unknown'].includes(notice?.phase);
        button.onclick=button.hidden?null:protectedAction(async()=>{
            await api('/api/host/dismiss-shutdown',{device,accepted_at:notice.accepted_at});
            await refresh();
        });
    }
    let standbyCheck=null, standbyBusy='', standbyError=null;
    function renderStandbyShutdown(current){
        const option=$('devices').selectedOptions[0], device=option?.value;
        const button=$('host-shutdown-standby');
        const progress=current.shutdown_progress?.[device];
        const notice=progress?.scope==='standby'?progress:null;
        const status=$('host-standby-status');
        status.textContent=notice?.message||(standbyBusy===device?'Requesting shutdown…':
            standbyError&&standbyError.device===device?standbyError.message:'');
        renderShutdownDismiss('host-standby-dismiss',device,notice);
        if(notice?.phase==='waiting')scheduleShutdownRefresh();
        const config=localSettingsFor(device,current);
        const eligible=Boolean(device&&config?.enabled&&device!==current.device&&device!==endTarget(current)&&
            option.dataset.active==='false'&&option.dataset.unavailable!=='true'&&!notice&&!standbyBusy);
        if(!eligible){
            standbyCheck=null;
            button.hidden=true;
            return;
        }
        const key=JSON.stringify([device,config.host,config.port,config.user]);
        if(standbyCheck?.key!==key){
            const check={key, supported:false};
            standbyCheck=check;
            api('/api/host/playback-helper',{device}).then(result=>{
                if(standbyCheck===check){check.supported=result.shutdown_supported===true;renderStandbyShutdown(state);}
            }).catch(()=>{});
        }
        button.hidden=!standbyCheck.supported;
    }
    $('host-shutdown-standby').onclick=async()=>{
        const device=$('devices').value;
        const name=$('devices').selectedOptions[0]?.dataset.name||'the selected player';
        const owner=state.player_names?.[endTarget(state)]||'the current player';
        const detail=state.enabled?' The session will continue on '+owner+'.':'';
        if(!device||!confirm('Shut down '+name+'?'+detail))return;
        standbyBusy=device;
        standbyError=null;
        renderStandbyShutdown(state);
        try{await api('/api/host/shutdown-standby',{device,confirm:true});}
        catch(error){standbyError={device,message:error.message};}
        finally{standbyBusy='';await refresh();}
    };
    const clearQueueButton=$('host-clear-queue');
    const clearQueueDialog=$('host-clear-queue-dialog');
    const clearStopTrack=$('host-clear-stop-track');
    const clearQueueStatus=$('host-clear-queue-status');
    let clearQueueTarget;
    clearQueueButton.onclick=()=>{
        if(!state.device)return;
        clearQueueTarget={device:state.device,gathering:state.gathering};
        clearQueueDialog.returnValue='';
        clearStopTrack.checked=true;
        const option=Array.from($('devices').options).find(item=>item.value===state.device);
        const name=option?.dataset.name||state.player_names?.[state.device]||'the session player';
        const help=$('host-clear-queue-help');
        help.textContent='This stops playback on '+name+' and pauses automatic handoff.';
        help.hidden=false;
        clearQueueDialog.showModal();
    };
    clearStopTrack.onchange=()=>$('host-clear-queue-help').hidden=!clearStopTrack.checked;
    clearQueueDialog.onclose=async()=>{
        if(clearQueueDialog.returnValue!=='clear')return;
        clearQueueButton.dataset.busy='true';
        clearQueueButton.disabled=true;
        clearQueueStatus.hidden=false;
        clearQueueStatus.textContent='Clearing waiting requests…';
        try{
            const result=await api('/api/host/clear-queue',{...clearQueueTarget,confirm:true,stop_track:clearStopTrack.checked});
            const removed=result.removed===1?'1 waiting request removed.':result.removed+' waiting requests removed.';
            const remaining=result.remaining?' Requests already sent or awaiting host review: '+result.remaining+'. Check the queue to reconcile them.':'';
            clearQueueStatus.textContent=removed+remaining+(result.warning?' '+result.warning:result.stopped?' Playback and automatic handoff stopped.':'');
        }catch(error){clearQueueStatus.textContent=error.message;}
        finally{
            delete clearQueueButton.dataset.busy;
            clearQueueButton.disabled=!state.device;
            await refreshAfterPlaybackAction();
        }
    };
    $('host-end-session').onclick=async event=>{
        const button=event.currentTarget, device=endTarget(state);
        if(!device)return;
        const option=Array.from($('devices').options).find(item=>item.value===device);
        const name=option?.dataset.name||state.player_names?.[device]||'the current player';
        const shutdown=endShutdownCapability(state,device,false)?.supported===true&&$('host-end-shutdown').checked;
        const otherDevice=state.observed_device&&state.observed_device!==device;
        const audio=otherDevice?' Spotify playback on the other device will continue.':' Playback on '+name+' will stop if active.';
        if(!confirm('End the session on '+name+'? This clears remaining requests and resets the gathering.'+audio+' '+name+
            (shutdown?' will shut down.':' will stay on.')))return;
        const status=$('host-end-status');
        delete status.dataset.error;
        button.dataset.busy='true';
        renderShutdownProgress(state);
        try{
            await api('/api/host/end-session',{device,gathering:state.gathering,confirm:true,shutdown});
            submitted.clear();
        }catch(error){status.dataset.error='true';status.textContent=error.message;}
        finally{delete button.dataset.busy;await refresh();}
    };
    controls.querySelectorAll('[data-background-pick]').forEach(button=>{
        button.onclick=()=>{
            if(button.closest('#host-panel-player'))
                openBackgroundPlaylistPicker(button.dataset.backgroundPick,null,null,selectedDevice());
            else openBackgroundPlaylistPicker(button.dataset.backgroundPick);
        };
    });
    $('host-restore-background').onclick=()=>backgroundEditors.gathering.autosave.submit({...backgroundEditors.gathering.read(),uri:''});
    const wifiForm=$('host-guest-wifi');
    const wifiPassword=$('host-wifi-password');
    const wifiSecurity=$('host-wifi-security');
    let wifiKey;
    function renderGuestWifi(settings){
        const key=JSON.stringify(settings||{});
        if(wifiKey===key)return;
        wifiKey=key;
        $('host-wifi-ssid').value=settings?.ssid||'';
        wifiSecurity.value=settings?.security||'WPA';
        $('host-wifi-popup-title').value=settings?.popup_title||'';
        $('host-wifi-popup-title').placeholder='Join the Wi-Fi network';
        $('host-wifi-popup-instructions').value=settings?.popup_instructions||'';
        $('host-wifi-popup-instructions').placeholder='Scan this code with your phone’s camera to join the network used by UnicornTunes.';
        wifiPassword.value='';
        wifiPassword.disabled=wifiSecurity.value==='nopass';
    }
    wifiSecurity.onchange=()=>{wifiPassword.disabled=wifiSecurity.value==='nopass';};
    wifiForm.onsubmit=async event=>{
        event.preventDefault();
        const save=wifiForm.querySelector('button');
        const status=$('host-wifi-status');
        save.disabled=true;
        try{
            await api('/api/host/guest-wifi',{ssid:$('host-wifi-ssid').value,security:wifiSecurity.value,password:wifiPassword.value,
                popup_title:$('host-wifi-popup-title').value,popup_instructions:$('host-wifi-popup-instructions').value});
            wifiPassword.value='';
            await refresh();
            status.textContent='Wi-Fi settings saved.';
        }catch(error){status.textContent=error.message;}
        finally{save.disabled=false;}
    };
    const soloistStatus=$('host-soloist-update-status');
    const soloistButtons=Array.from(controls.querySelectorAll('[data-soloist-action]'));
    const soloistBusy=new Set(), soloistMessages=new Map();
    const soloistOptIn=$('host-soloist-scheduled');
    const soloistOptInAutosave=bindSettingsAutosave($('host-soloist-opt-in'),{
        status:$('host-soloist-opt-in-status'),scope:selectedDevice,
        read:()=>({action:'opt-in',device:selectedDevice(),enabled:soloistOptIn.checked}),
        apply:value=>api('/api/host/soloist-update',value)
    });
    function renderSoloist(current, device){
        const linked=!!localSettingsFor(device,current)?.enabled;
        $('host-soloist-card').hidden=!linked;
        controls.querySelector('[data-player-section="host-soloist-card"]').hidden=!linked;
        $('host-soloist-player').textContent=settingsOption()?.dataset.name||'';
        soloistStatus.textContent=soloistMessages.get(device)||current.soloist_schedule_messages?.[device]||'';
        soloistButtons.forEach(button=>{button.disabled=!linked||soloistBusy.has(device);});
        soloistOptIn.checked=soloistOptInAutosave.draft()?.enabled??!!current.soloist_update_schedule?.players?.[device];
        soloistOptInAutosave.sync();
    }
    for(const button of soloistButtons)button.onclick=async()=>{
        const device=selectedDevice(), action=button.dataset.soloistAction;
        if(!device||soloistBusy.has(device))return;
        const name=settingsOption()?.dataset.name||'this player';
        if(action==='apply'&&!confirm('Apply the staged build and restart Soloist on '+name+'?'))return;
        soloistBusy.add(device);
        soloistMessages.set(device,'Working on '+name+'…');
        renderSoloist(state,device);
        try{
            let result=await api('/api/host/soloist-update',{action,device});
            while(result.pending){
                await new Promise(resolve=>setTimeout(resolve,1500));
                result=await api('/api/host/soloist-update',{action:'job',device});
            }
            if(result.error)throw Error(result.error);
            const date=value=>new Date(value*1000).toLocaleDateString();
            soloistMessages.set(device,[
                result.installed?'Installed '+result.installed.version+' · built '+date(result.installed.built_at)+' · expires '+date(result.installed.expires_at):'',
                result.expiry_warning?'Expiry is approaching.':'',
                result.staged?'Staged '+result.staged.version:'',
                result.checked_at?'Last checked '+date(result.checked_at):'',
                result.message,result.schedule_message,
                result.discovery_confirmed===true?'Player rediscovered.':result.discovery_confirmed===false?'Player discovery unconfirmed; refresh players.':''
            ].filter(Boolean).join(' · '));
        }catch(error){soloistMessages.set(device,error.message);}
        finally{
            soloistBusy.delete(device);
            renderSoloist(state,selectedDevice());
        }
    };
    const scheduleAutosave=bindSettingsAutosave($('host-soloist-schedule'),{
        status:$('host-soloist-schedule-status'),
        read:()=>({action:'schedule',hour:$('host-soloist-hour').valueAsNumber,warn_days:$('host-soloist-warn-days').valueAsNumber}),
        apply:value=>api('/api/host/soloist-update',value)
    });
    const spotifyLevel=$('host-spotify-volume');
    const pulseLevel=$('host-output-volume');
    const spotifyStatus=$('host-spotify-volume-status');
    const pulseStatus=$('host-output-volume-status');
    const spotifySave=$('host-spotify-volume-form').querySelector('button');
    const pulseSave=$('host-output-volume-form').querySelector('button');
    let volumeDevice, outputSink, outputGeneration=0, volumeSelectionGeneration=0;
    let spotifyOption, outputAvailable, spotifyBusy=false, outputBusy=false;
    spotifyLevel.oninput=()=>{spotifyLevel.dataset.dirty='true';};
    pulseLevel.oninput=()=>{pulseLevel.dataset.dirty='true';};

    function renderVolumeControls(current){
        const option=current.host?settingsOption():null;
        const device=option?.value||'';
        $('host-spotify-volume-help').textContent=localSettingsFor(device,current)?.enabled?
            'Changes Spotify only. UnicornTunes restores the last level applied here after this player reboots.':
            'Changes Spotify on the selected Connect player.';
        const localLinked=!!device&&option?.dataset.unavailable!=='true'&&!!localSettingsFor(device,current)?.enabled;
        const changed=volumeDevice!==device||outputAvailable!==localLinked;
        $('host-volume-device').textContent=option?.dataset.name||'Choose a player in Player settings.';
        if(changed){
            delete spotifyLevel.dataset.dirty;
            delete pulseLevel.dataset.dirty;
            outputGeneration++;
            volumeSelectionGeneration++;
            volumeDevice=device;
            outputAvailable=localLinked;
            outputSink=null;
            pulseLevel.value='';
            pulseStatus.textContent=localLinked?'Refresh volume levels to check the player’s output.':'Link a local player to control its output.';
        }
        if(changed||spotifyOption!==option){
            spotifyOption=option;
            if(changed||(!spotifyLevel.dataset.dirty&&document.activeElement!==spotifyLevel))spotifyLevel.value=option?.dataset.volume||'';
            spotifyStatus.textContent=option?.dataset.volumeSupported==='true'?'':'Spotify has not reported volume control for this player.';
        }
        const savedLevel=current.player_spotify_levels?.[device];
        const liveLevel=option?.dataset.volume;
        $('host-spotify-volume-levels').textContent=(localSettingsFor(device,current)?.enabled?
            'Saved Spotify level: '+(savedLevel===undefined?'None':savedLevel+'%')+' · ':'')+
            'Current Spotify level: '+(liveLevel==null||liveLevel===''?'Unavailable':liveLevel+'%');
        spotifyLevel.disabled=option?.dataset.volumeSupported!=='true';
        spotifySave.disabled=spotifyLevel.disabled||spotifyBusy;
        pulseLevel.disabled=!outputSink;
        pulseSave.disabled=!outputSink||outputBusy;
        $('local-volume-apply').disabled=!localLinked;
        for(const id of ['local-scan','loudness-refresh','loudness-cancel','loudness-enabled','loudness-target','loudness-output']){
            if(changed)$(id).disabled=!localLinked;
        }
        $('host-local-volume-binding').textContent=localLinked?'':option?.dataset.unavailable==='true'?
            'The player is unavailable. Reconnect it to apply a local level.':'Link this player to MPD to apply a local level.';
    }

    function reportOutput(result){
        outputSink=result.sink;
        if(!pulseLevel.dataset.dirty&&document.activeElement!==pulseLevel)pulseLevel.value=result.volume<=100?result.volume:'';
        pulseStatus.textContent='Output: '+result.sink+' · '+result.volume+'%'+(result.muted?' · Muted at the device':'');
        pulseLevel.disabled=pulseSave.disabled=false;
    }
    async function loadOutput(){
        if(!outputAvailable)return;
        const generation=++outputGeneration;
        const device=volumeDevice;
        outputSink=null;
        pulseLevel.disabled=pulseSave.disabled=true;
        pulseStatus.textContent='Checking player output…';
        try{
            const result=await api('/api/host/output-volume-status',{device});
            if(generation===outputGeneration)reportOutput(result);
        }catch(error){
            if(generation===outputGeneration)pulseStatus.textContent=error.message;
        }
    }
    async function loadLocalVolume(device){
        if(!outputAvailable)return;
        const generation=volumeSelectionGeneration;
        const status=$('local-volume-status'), field=$('local-volume');
        status.textContent='Checking MPD level…';
        try{
            const result=await api('/api/host/local-volume-status',{device});
            if(generation!==volumeSelectionGeneration)return;
            const saved=result.reference??result.fixed;
            if(!field.dataset.dirty&&document.activeElement!==field)field.value=saved;
            status.textContent=(result.reference===undefined?'Saved fixed level: ':'Saved reference: ')+saved+
                (result.mpd_volume===null?' · MPD level unavailable':' · Current MPD level: '+result.mpd_volume);
        }catch(error){if(generation===volumeSelectionGeneration)status.textContent=error.message;}
    }
    $('host-refresh-volumes').onclick=async event=>{
        const button=event.currentTarget;
        button.disabled=true;
        const device=selectedDevice();
        try{
            await Promise.all([loadDevices(),refresh()]);
            if(device===selectedDevice())await Promise.all([loadOutput(),loadLocalVolume(device)]);
        }finally{button.disabled=false;}
    };
    $('host-spotify-volume-form').onsubmit=async event=>{
        event.preventDefault();
        const device=volumeDevice, generation=volumeSelectionGeneration;
        const requested=spotifyLevel.valueAsNumber;
        spotifyBusy=spotifySave.disabled=true;
        try{
            await api('/api/host/spotify-volume',{device,volume:requested});
            if(generation!==volumeSelectionGeneration)return;
            if(spotifyLevel.valueAsNumber===requested)delete spotifyLevel.dataset.dirty;
            await Promise.all([loadDevices(),refresh()]);
            if(generation!==volumeSelectionGeneration)return;
            const reported=settingsOption()?.dataset.volume;
            spotifyStatus.textContent=reported===undefined||reported===''?
                'Spotify accepted '+requested+'%, but has not reported the current level.':
                Number(reported)===requested?'Spotify confirms '+requested+'%.':
                'Spotify accepted '+requested+'% and currently reports '+reported+'%. Refresh to check again.';
        }catch(error){if(generation===volumeSelectionGeneration)spotifyStatus.textContent=error.message;}
        finally{spotifyBusy=false;spotifySave.disabled=spotifyLevel.disabled;}
    };
    $('host-output-volume-form').onsubmit=async event=>{
        event.preventDefault();
        const device=volumeDevice, generation=outputGeneration;
        outputBusy=pulseSave.disabled=true;
        try{
            const result=await api('/api/host/output-volume',{device,sink:outputSink,volume:pulseLevel.valueAsNumber});
            if(device===volumeDevice)delete pulseLevel.dataset.dirty;
            if(generation===outputGeneration)reportOutput(result);
        }catch(error){if(generation===outputGeneration)pulseStatus.textContent=error.message;}
        finally{outputBusy=false;pulseSave.disabled=!outputSink;}
    };
    $('host-settings-device').onchange=event=>{
        playerSettingsInitialized=true;
        playerSettingsSelection=event.target.value;
        renderHostDesk(state,settingsDirty);
    };
    $('devices').addEventListener('change',()=>window.renderHostDesk(window.hostDeskState||{},true));
}
