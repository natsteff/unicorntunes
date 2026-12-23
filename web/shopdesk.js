'use strict';

const byId = id => document.getElementById(id);
const panel = byId('panel');
const notice = byId('notice');
const results = byId('results');
const more = byId('more');
let state, connected = false, playbackBusy = false, stateGeneration = 0;
let searchGeneration = 0, searchParams, trackActionBusy = false, pageStart = 0;

async function api(path, body) {
    const options = {signal: AbortSignal.timeout(15000)};
    if (body !== undefined) {
        options.method = 'POST';
        options.headers = {'Content-Type': 'application/json', 'X-FoxTunes-CSRF': state?.csrf || ''};
        options.body = JSON.stringify(body);
    }
    const response = await fetch(path, options);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'UnicornTunes could not complete the request.');
    return data;
}

function render() {
    const track = state?.now;
    const host = connected && state?.host;
    const playback = byId('playback');
    const stale = state?.handoff?.stale;
    byId('track').textContent = connected ? track?.name || 'Nothing playing' : 'UnicornTunes disconnected';
    const status = !connected ? 'Reconnecting…' :
        [track?.artists, stale ? 'Status delayed' : track ? (track.playing ? 'Playing' : 'Paused') : '',
            host && !state.enabled ? 'Handoff stopped' : '', !host ? 'View only' : ''].filter(Boolean).join(' · ');
    byId('artist').textContent = status;
    byId('track-info').title = [byId('track').textContent, status].filter(Boolean).join(' · ');
    playback.textContent = track?.playing ? 'Pause' : 'Play';
    playback.disabled = !host || !track || !state.device || stale || playbackBusy;
    byId('expand').textContent = host ? 'Search' : 'Sign in';
    byId('expand').disabled = !connected;
    byId('panel-title').textContent = host ? 'Music search' : 'Host sign-in';
    byId('sign-in').hidden = !connected || host;
    byId('search').hidden = !host;
    const wifiAvailable = connected && state?.guest_wifi_available;
    byId('wifi-toggle').hidden = !wifiAvailable;
    if (!wifiAvailable && !byId('wifi-code').hidden) setWifiCode(false);
    byId('wifi-title').textContent = state?.guest_wifi_popup?.title || 'Join the Wi-Fi network';
    byId('wifi-instructions').textContent = state?.guest_wifi_popup?.instructions ||
        'Scan this code with your phone’s camera to join the network used by UnicornTunes.';
    results.hidden = !host;
    if (!host) more.hidden = true;
    results.querySelectorAll('[data-track-action]').forEach(button => {
        button.disabled = !host || !state.device || trackActionBusy || (button.dataset.trackAction === 'play-now' && stale);
    });
}

async function refresh() {
    const generation = ++stateGeneration;
    try {
        const next = await api('/api/state');
        if (generation !== stateGeneration) return;
        if (state?.device !== next.device || (state?.host && !next.host)) {
            searchGeneration++;
            results.replaceChildren();
            more.hidden = true;
        }
        state = next;
        connected = true;
    } catch {
        if (generation !== stateGeneration) return;
        connected = false;
    }
    render();
}

function setWifiCode(open) {
    const image = byId('wifi-image');
    byId('wifi-code').hidden = !open;
    byId('wifi-toggle').setAttribute('aria-expanded', String(open));
    if (open) {
        image.hidden = false;
        byId('wifi-status').hidden = true;
        image.src = '/api/share/wifi.png';
    } else {
        image.removeAttribute('src');
    }
}

byId('wifi-toggle').onclick = () => setWifiCode(byId('wifi-code').hidden);
byId('wifi-image').onerror = () => {
    if (byId('wifi-code').hidden) return;
    byId('wifi-image').hidden = true;
    byId('wifi-status').hidden = false;
};

function setPanel(open) {
    panel.hidden = !open;
    byId('expand').setAttribute('aria-expanded', String(open));
    window.chrome?.webview?.postMessage({type:'unicorntunes.shopdesk.search', open});
    if (!open) {
        setWifiCode(false);
        byId('expand').focus();
    }
    else byId(state?.host ? 'query' : 'host-password').focus();
}

byId('expand').onclick = () => setPanel(panel.hidden);
byId('close').onclick = () => setPanel(false);
document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !panel.hidden) setPanel(false);
});

byId('sign-in').onsubmit = async event => {
    event.preventDefault();
    const password = byId('host-password');
    const button = event.currentTarget.querySelector('button');
    button.disabled = true;
    try {
        await api('/api/host/login', {password:password.value});
        notice.textContent = '';
        await refresh();
        if (state?.host) byId('query').focus();
    } catch (error) {
        notice.textContent = error.message;
        await refresh();
    } finally {
        password.value = '';
        button.disabled = false;
    }
};

byId('playback').onclick = async () => {
    if (!state?.host || !state.now || playbackBusy) return;
    playbackBusy = true;
    const action = state.now.playing ? 'pause' : 'resume';
    render();
    let errorMessage;
    try {
        await api('/api/host/' + action, {device:state.device});
    } catch (error) {
        errorMessage = error.message;
    } finally {
        await refresh();
        playbackBusy = false;
        render();
        if (errorMessage) {
            notice.textContent = errorMessage;
            byId('artist').textContent = errorMessage;
            byId('track-info').title = errorMessage;
        }
    }
};

async function actOnTrack(action, song) {
    if (!state?.host || !state.device || trackActionBusy) return;
    const device = state.device;
    trackActionBusy = true;
    render();
    try {
        const route = '/api/host/shopdesk-' + action;
        const body = {uri:song.uri, device};
        let response = await api(route, body);
        if (response.confirmation) {
            const {count, limit} = response.confirmation;
            if (!window.confirm(`You have ${count} waiting requests. The limit is ${limit}. Continue?`)) return;
            response = await api(route, {...body, approved_limit:response.confirmation});
            if (response.confirmation) throw new Error('The waiting request count changed. Try again.');
        }
        notice.textContent = action === 'play-now' ? 'Playback requested.' : 'Added to queue.';
    } catch (error) {
        notice.textContent = error.message;
    } finally {
        trackActionBusy = false;
        await refresh();
    }
}

function actionButton(label, callback) {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = label;
    button.onclick = callback;
    return button;
}

async function search(append = false, continuePage = false) {
    if (!state?.host || !searchParams) return;
    const generation = ++searchGeneration;
    const params = new URLSearchParams(searchParams);
    if (!append) results.replaceChildren();
    more.hidden = true;
    notice.textContent = 'Searching…';
    try {
        const data = await api('/api/search?' + params);
        if (generation !== searchGeneration) return;
        if (continuePage) {
            for (const row of Array.from(results.children).slice(pageStart)) row.remove();
        } else {
            pageStart = results.children.length;
        }
        for (const artist of data.artists || []) {
            const row = document.createElement('li');
            row.append(actionButton(artist.name, () => {
                searchParams.set('artist_id', artist.id);
                searchParams.set('artist_name', artist.name);
                searchParams.set('limit', '20');
                searchParams.set('offset', '0');
                search();
            }));
            results.append(row);
        }
        function appendSong(song) {
            const row = document.createElement('li');
            const description = document.createElement('span');
            description.textContent = [song.name, song.artists].filter(Boolean).join(' · ');
            const actions = document.createElement('div');
            actions.className = 'actions';
            const play = actionButton('Play now', () => actOnTrack('play-now', song));
            play.className = 'primary';
            play.dataset.trackAction = 'play-now';
            const queue = actionButton('Add to queue', () => actOnTrack('queue', song));
            queue.dataset.trackAction = 'queue';
            actions.append(play, queue);
            row.append(description, actions);
            results.append(row);
        }
        function appendHeading(title) {
            const row = document.createElement('li');
            const heading = document.createElement('h2');
            heading.textContent = title;
            row.append(heading);
            results.append(row);
        }
        if (data.top_matches?.length) {
            appendHeading('Top matches');
            data.top_matches.forEach(appendSong);
            appendHeading('All tracks');
        }
        (data.items || []).forEach(appendSong);
        notice.textContent = data.warning || (results.children.length ? '' : 'No matches found.');
        if (data.more) {
            const next = Number(params.get('offset')) + (data.artist_page_size || Number(params.get('limit')));
            more.hidden = false;
            more.textContent = data.continue_page ? 'Load more tracks' : 'More results';
            more.onclick = () => {
                if (!data.continue_page) searchParams.set('offset', String(next));
                search(true, Boolean(data.continue_page));
            };
        }
        render();
    } catch (error) {
        if (generation === searchGeneration) notice.textContent = error.message;
    }
}

byId('search').onsubmit = event => {
    event.preventDefault();
    searchParams = new URLSearchParams({q:byId('query').value.trim(), mode:byId('search-type').value, limit:'10', offset:'0'});
    search();
};

async function poll() {
    await refresh();
    window.setTimeout(poll, 3000);
}

poll();
