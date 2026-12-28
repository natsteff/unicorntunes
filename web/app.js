'use strict';
let csrf='',state={},offset=0,searchParams=null,searchGeneration=0,libraryPlayer='',devicesLoaded=false,settingsDirty=false;
const $=id=>document.getElementById(id);
const submitted=new Set();let toastTimer;
function notify(text){const toast=$('toast'), dialog=[...document.querySelectorAll('dialog:modal')].at(-1);(dialog||$('toast-home')).append(toast);toast.textContent=text;$('toast').hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>{$('toast').hidden=true;},6000);}
function updateRequestButtons(){for(const b of document.querySelectorAll('[data-request-uri]')){const added=submitted.has(b.dataset.requestUri)||(state.queue||[]).some(s=>s.uri===b.dataset.requestUri)||state.now?.uri===b.dataset.requestUri;if(b.dataset.sending!=='true'){b.disabled=added;b.textContent=added?'✓ Requested':'+ Request';}}}
function chooseRequestTiming(){
    const uri=state.request_timing_track;
    if(!uri)return Promise.resolve({});
    const dialog=$('request-timing-dialog');
    if(dialog.open)return Promise.resolve(null);
    dialog.returnValue='cancel';
    $('request-timing-track').textContent=state.now?.name||'Background music is playing.';
    return new Promise(resolve=>{
        dialog.addEventListener('close',()=>{
            const choice=dialog.returnValue;
            resolve(choice==='now'||choice==='finish'?{background_uri:uri,finish_background:choice==='finish'}:null);
        },{once:true});
        dialog.showModal();
    });
}
function requestButton(song){const b=el('button','+ Request','secondary');b.dataset.requestUri=song.uri;b.onclick=async()=>{if(typeof prepareRequest==='function'&&!await prepareRequest())return;b.dataset.sending='true';b.disabled=true;b.textContent='Adding…';try{const timing=await chooseRequestTiming();if(!timing)return;const request={uri:song.uri,...timing};let result=await api('/api/request',request);
while(result.confirmation){
    const approval=result.confirmation;
    if(!confirm('Are you being a greedy host? You have '+approval.count+' waiting requests and the limit is '+approval.limit+'. Add this track anyway?')){b.textContent='+ Request';return;}
    result=await api('/api/request',{...request,approved_limit:approval});
}
submitted.add(song.uri);b.textContent='✓ Requested';notify(song.name+' added to the UnicornTunes queue.');await refresh();}catch(e){message(e.message);notify(e.message);await refresh();}finally{delete b.dataset.sending;updateRequestButtons();}};return b;}
const protectedAction=fn=>async()=>{try{await fn();}catch(e){message(e.message);notify(e.message);}};
function setFavoriteButtons(uri,saved){for(const b of document.querySelectorAll('[data-favorite-uri]')){if(b.dataset.favoriteUri===uri){b.disabled=saved;b.textContent=saved?'✓ In House Favorites':'Add to House Favorites';}}}
function favoriteButton(song){const b=el('button',song.house_favorite?'✓ In House Favorites':'Add to House Favorites','secondary favorite-action');b.dataset.favoriteUri=song.uri;b.disabled=Boolean(song.house_favorite);b.onclick=protectedAction(async()=>{b.disabled=true;try{await api('/api/host/favorite',{uri:song.uri});if(state.now?.uri===song.uri)state.now.house_favorite=true;setFavoriteButtons(song.uri,true);notify('Added to House Favorites.');}catch(e){setFavoriteButtons(song.uri,false);throw e;}});return b;}
function trackActions(song, canRequest, canFavorite){
    if(!canFavorite)return canRequest?requestButton(song):null;
    const actions=el('div',undefined,'track-actions');
    if(canRequest)actions.append(requestButton(song));
    actions.append(favoriteButton(song));
    return actions;
}
function message(text){$('message').textContent=text||'';}
window.kioskPending=0;
let pendingWrites=0;
async function api(path,body){
const kiosk=window.kioskSession;
if(body&&kiosk&&path!=='/api/guest/switch'&&!kiosk.isReady())throw Error('Preparing the kiosk for the next guest. Please wait.');
window.kioskPending++;
if(body)pendingWrites++;
try{const response=await fetch(path,{method:body?'POST':'GET',headers:body?{'Content-Type':'application/json','X-FoxTunes-CSRF':csrf}:{},body:body?JSON.stringify(body):undefined});const data=await response.json();if(!response.ok)throw Error(data.error||'Request failed');if(body&&kiosk)kiosk.activity();return data;}
finally{window.kioskPending--;if(body)pendingWrites--;}}

function el(tag,text,cls){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;}
function safeURL(value,art=false){if(art&&/^\/api\/local-art\/[a-f0-9]{64}(\?v=2)?$/.test(value))return value;try{const url=new URL(value);return url.protocol==='https:'&&(art?['i.scdn.co','mosaic.scdn.co','image-cdn-ak.spotifycdn.com','image-cdn-fa.spotifycdn.com'].includes(url.hostname):url.hostname==='open.spotify.com')?url.href:'';}catch{return '';}}
function cover(song){const placeholder=()=>{const n=el('div','♫','cover cover-placeholder');n.setAttribute('aria-hidden','true');return n;};const src=safeURL(song.source==='local'?'/api/local-art/'+song.uri.slice(6)+'?v=2':song.art,true);if(!src)return placeholder();const img=el('img',undefined,'cover');img.alt='';img.src=src;img.onerror=async()=>{img.onerror=null;const fallback=placeholder();fallback.title='Cover unavailable';img.replaceWith(fallback);if(state.host&&song.source==='local'){try{const response=await fetch(src);if(!response.ok){const error=await response.json();fallback.title=error.error||'Cover unavailable';}}catch{}}};return img;}
function info(song,metadata=false){const wrap=el('div',undefined,'songinfo'),link=el(song.source==='local'?'span':'a',song.name);link.href=safeURL(song.url)||'#';link.target='_blank';link.rel='noopener noreferrer';wrap.append(link,el('p',song.artists));if(song.source==='local')wrap.append(el('span','Local file','source-badge'));if(metadata){const duration=song.duration_ms?Math.floor(song.duration_ms/60000)+':'+String(Math.floor(song.duration_ms/1000)%60).padStart(2,'0'):'';const details=[song.album,song.year,duration].filter(Boolean).join(' · ');if(details)wrap.append(el('p',details,'songmeta'));}return wrap;}
function button(text,fn,cls){const b=el('button',text,cls);b.onclick=async()=>{b.disabled=true;try{await fn();message('');await refresh();}catch(e){message(e.message);}finally{b.disabled=false;}};return b;}
let refreshInFlight;
async function refresh(){if(refreshInFlight)return refreshInFlight;refreshInFlight=refreshState();try{return await refreshInFlight;}finally{refreshInFlight=null;}}
async function refreshState(){
    try{
        const wasRunning=state.handoff?.status==='Running';
        const previousRecovery=state.soloist_recovery||{};
        state=await api('/api/state');
        csrf=state.csrf;
        if(window.kioskSession&&!window.kioskSession.ensure(csrf))return;
        const recovered=Object.entries(state.soloist_recovery||{}).some(([device,status])=>
            status==='available'&&previousRecovery[device]!=='available');
        const reloadDevices=state.host&&location.pathname==='/host'&&devicesLoaded&&
            ((!wasRunning&&state.enabled)||recovered);
        render();
        if(reloadDevices)loadDevices();
        if(window.unlockKiosk)window.unlockKiosk();
    }catch(error){message(error.message);}
}
let actionRefreshTimer, actionRefreshGeneration=0;
async function refreshAfterPlaybackAction(){
    const generation=++actionRefreshGeneration;
    clearTimeout(actionRefreshTimer);
    await refresh();
    let elapsed=0;
    const tick=async()=>{
        if(generation!==actionRefreshGeneration||!state.host||document.hidden)return;
        await refresh();
        elapsed++;
        if(elapsed<6||(elapsed<20&&state.handoff?.status==='Starting')){
            if(generation===actionRefreshGeneration)actionRefreshTimer=setTimeout(tick,1000);
        }
    };
    if(generation===actionRefreshGeneration)actionRefreshTimer=setTimeout(tick,1000);
}
function render(){
const kioskPage=location.pathname==='/display';
$('show-wifi-qr').hidden=!kioskPage||!state.guest_wifi_available;
$('show-qr').textContent=kioskPage?'Request from your phone':'QR Codes';
const pageSwitch=$('host-page-switch'),brand=$('brand-home');
const announcement=$('latest-announcement'), latest=state.latest_announcement;
announcement.hidden=!latest||location.pathname!=='/';
if(!announcement.hidden){
    const playedAt=new Date(latest.played_at*1000).toLocaleTimeString([], {
        hour:'numeric',minute:'2-digit',timeZone:state.room?.timezone
    });
    announcement.textContent='Latest announcement · '+latest.name+' · '+playedAt;
}
const showSwitch=state.host&&['/','/host'].includes(location.pathname);
const destination=location.pathname==='/host'?'Guest Page':'Host Desk';
const destinationPath=location.pathname==='/host'?'/':'/host';
pageSwitch.hidden=!showSwitch;
pageSwitch.href=destinationPath;
pageSwitch.textContent='Logo opens '+destination;
brand.href=showSwitch?destinationPath:'/';
if(showSwitch)brand.setAttribute('aria-label','UnicornTunes · Open '+destination);
else brand.removeAttribute('aria-label');
for(const uri of submitted)if(!state.queue.some(s=>s.uri===uri)&&state.now?.uri!==uri)submitted.delete(uri);updateRequestButtons();const now=$('now');now.closest('.now').classList.toggle('guest-now',location.pathname==='/');now.replaceChildren();if(state.now){const song=state.now;const title=el('h2'),link=el(song.source==='local'?'span':'a',song.name);link.href=safeURL(song.url)||'#';link.target='_blank';link.rel='noopener noreferrer';title.append(link);if(song.source==='local')now.append(el('span','Local file','source-badge'));const trackRow=el('div',undefined,'now-track'),trackInfo=el('div',undefined,'now-track-info');trackInfo.append(title,el('p',song.artists));trackRow.append(cover(song),trackInfo);if(!kioskPage&&state.host&&song.favorite_eligible){trackRow.classList.add('now-track-with-favorite');trackRow.append(favoriteButton(song));}now.append(trackRow);if(!song.playing)now.append(el('p',state.handoff?.idle?'Waiting for the next request':'Playback paused'));const bar=el('div',undefined,'nowprogress'),fill=el('div');fill.style.width=Math.min(100,Math.max(0,100*(song.progress_ms||0)/(song.duration_ms||1)))+'%';bar.append(fill);if(!kioskPage||(!state.handoff?.stale&&song.duration_ms>0&&Number.isFinite(song.progress_ms)))now.append(bar);}else now.append(el('h2','Waiting for the music'),el('p','The host will get things started.'));
const queue=$('queue');queue.replaceChildren();$('count').textContent=state.queue.length+' REQUEST'+(state.queue.length===1?'':'S');for(const [index,song]of state.queue.entries()){const row=el('div',undefined,'song'+(song.mine?' my-request':''));row.append(el('span',String(index+1).padStart(2,'0'),'rank'),cover(song));const details=info(song);details.append(el('small','Requested by '+song.requested_by));if(song.mine)details.append(el('small','Your request','ownership'));if(song.upvoted_by?.length)details.append(el('small','Upvoted by '+song.upvoted_by.join(', ')));if(song.protected)details.append(el('small','Next request · locked','protected-label'));else if(song.state==='waiting')details.append(el('small',song.guaranteed&&state.room?.fair_queue?'Protected first turn':song.overflow?'Extra request · can yield to other guests':'Can be bumped'));if(song.state!=='waiting')details.append(el('small',{'accepted':song.source==='local'?'Starting local playback · locked':'Handed to Spotify · locked','queued':'In Spotify queue · locked','playing':'Playing','uncertain':'Awaiting host review','sending':'Sending · locked'}[song.state]||song.state));row.append(details);const vote=button((song.voted?'✓ ':'↑ ')+song.votes,()=>api('/api/vote',{id:song.id}),song.voted?'voted':'secondary');vote.setAttribute('aria-label',(song.voted?'Voted for ':'Vote for ')+song.name);vote.disabled=song.voted||song.state!=='waiting';row.append(vote);if(!kioskPage&&state.host&&song.state==='waiting')row.append(button('Remove',()=>api('/api/host/remove',{id:song.id}),'secondary'));if(!kioskPage&&state.host&&['uncertain','accepted','queued'].includes(song.state))row.append(button('Reconcile',async()=>{const note=prompt('Check the actual player and queue first. Describe what you found. A local track will be stopped before releasing its request; Spotify entries must be checked separately.');if(note)await api('/api/host/reconcile',{id:song.id,note});},'secondary'));queue.append(row);}if(!state.queue.length)queue.append(el('p',kioskPage&&state.accepting?'Be the first to request a song!':state.now?.playing?(state.background&&!state.now.requested_by?'Background music is playing. Request something you love.':'No more requests queued.'):(state.handoff?.idle?'Player ready. Request a song to start the music.':'An open queue. A world of possibilities.'),'empty'));
if(state.handoff)$('handoffstatus').textContent=state.handoff.status+(state.handoff.reason?' — '+state.handoff.reason:'');if(state.host){$('save').textContent=state.enabled?'Move / restart session here':'Start session';$('stop').disabled=!state.enabled;$('pause').textContent=state.now&&!state.now.playing?'Resume playback':'Pause playback';$('pause').disabled=!state.now||state.handoff?.stale;$('connection').textContent=state.spotify_connected?'Spotify authorization saved.':'Connect Spotify before selecting a playback device.';if(!$('accepting').disabled)$('accepting').checked=state.accepting;if(!settingsDirty&&state.device&&Array.from($('devices').options).some(option=>option.value===state.device))$('devices').value=state.device;}if(location.pathname==='/host'){$('browse-local').hidden=!state.host;invalidateLocalBrowse();$('host').hidden=false;$('login').hidden=state.host;$('controls').hidden=!state.host;if(state.host&&!devicesLoaded)loadDevices();if(state.host&&typeof renderLocalPlayer==='function')renderLocalPlayer();}if(location.pathname==='/'){$('browse-local').hidden=false;invalidateLocalBrowse();}if(state.host&&location.pathname==='/host'){
    if(state.error)message(state.error);
    else if(state.enabled&&state.handoff?.status==='Running'&&$('message').textContent.startsWith('Session start needs attention:'))message('');
}if(typeof renderRoom==='function')renderRoom();window.hostDeskState=state;if(location.pathname==='/host'&&typeof renderHostDesk==='function')renderHostDesk(state,settingsDirty);}
async function loadDevices(){devicesLoaded=true;try{const data=await api('/api/host/devices');const previous=$('devices').value;$('devices').replaceChildren();for(const d of data.devices){if(d.is_restricted)continue;const o=el('option',d.name+(d.is_active?' · active':''));o.value=d.id;o.dataset.reportedName=d.name;o.dataset.name=d.name;o.dataset.active=String(Boolean(d.is_active));o.dataset.availability=d.availability||'online';o.dataset.unavailable=String(o.dataset.availability!=='online');o.dataset.volume=d.volume_percent??'';o.dataset.volumeSupported=String(d.supports_volume===true);$('devices').append(o);if(d.id===state.device||(!state.device&&d.is_active))o.selected=true;}if(settingsDirty&&Array.from($('devices').options).some(option=>option.value===previous))$('devices').value=previous;invalidateLocalBrowse();if(!$('accepting').disabled)$('accepting').checked=state.accepting;if(location.pathname==='/host'&&typeof renderHostDesk==='function')renderHostDesk(state,settingsDirty);if(data.discovery_error)message(data.discovery_error);}catch(e){devicesLoaded=false;message(e.message);}}
function resetSearchResults(){
    document.body.classList.remove('kiosk-searching');
    searchGeneration++;
    $('results').replaceChildren();
    $('pages').hidden=true;
    $('searchinfo').textContent='';
}
let resultStride=20, continueCatalogPage=false;
async function search(){
    if(location.pathname==='/display')document.body.classList.add('kiosk-searching');
    const generation=++searchGeneration;
    const limit=Number($('search-limit').value);
    const params=new URLSearchParams(searchParams);
    params.set('offset',offset);
    params.set('limit',limit);
    const player=libraryPlayer;
    const label=player?'Local files — '+((location.pathname==='/host'?$('devices').selectedOptions[0]?.dataset.name:state.guest_library?.name)||'Selected player')+' · ':'';
    if(player)params.set('player',player);
    $('searchinfo').textContent=label+'Searching…';
    $('previous').disabled=$('next').disabled=true;
    try{
        const data=await api('/api/search?'+params);
        if(generation!==searchGeneration)return;
        $('results').replaceChildren();
        resultStride=data.artist_page_size||limit;
        continueCatalogPage=!!data.continue_page;
        if(data.artists){
            $('searchinfo').textContent=data.artists.length?'Select an artist to browse available tracks.':'No matching Spotify artists.';
            for(const artist of data.artists){
                const row=el('div',undefined,'song'), choose=el('button','Browse tracks','secondary');
                row.append(cover({art:artist.art}),el('strong',artist.name),choose);
                choose.setAttribute('aria-label','Browse tracks by '+artist.name);
                choose.onclick=()=>{
                    searchParams.set('artist_id',artist.id);
                    searchParams.set('artist_name',artist.name);
                    offset=0;
                    search();
                };
                $('results').append(row);
            }
            if(params.get('source')==='all'){
                const local=el('button','Search local artist tracks','secondary');
                local.onclick=()=>{
                    $('search-source').value='local';
                    $('search').requestSubmit();
                };
                $('results').append(local);
            }
            $('pages').hidden=false;
            $('previous').disabled=offset===0;
            $('next').textContent='More artists';
            $('next').disabled=!data.more;
            return;
        }
        if(data.artist_catalog){
            const back=el('button','Back to artist results','secondary');
            back.onclick=()=>{
                searchParams.delete('artist_id');searchParams.delete('artist_name');offset=0;search();
            };
            $('results').append(back);
            if(params.get('source')==='all'){
                const local=el('button','Search local artist tracks','secondary');
                local.onclick=()=>{
                    $('query').value=params.get('artist_name')||$('query').value;
                    $('search-source').value='local';
                    $('search').requestSubmit();
                };
                $('results').append(local);
            }
        }
        const songRow=song=>{
            const row=el('div',undefined,'song');
            row.append(cover(song),info(song,true),trackActions(song, true, location.pathname!=='/display'&&state.host));
            return row;
        };
        if(data.top_matches?.length){
            $('results').append(el('h3','Top matches'),...data.top_matches.map(songRow),el('h3','All tracks'));
        }
        $('results').append(...data.items.map(songRow));
        updateRequestButtons();
        const count=data.total==null?(data.artist_catalog?'Loading catalog in batches':'Total unavailable'):`${data.total} result${data.total===1?'':'s'}`;
        const empty=data.items.length?'':data.more?' · No matches on this page':' · No tracks found on this page';
        $('searchinfo').textContent=label+(data.artist_catalog?(params.get('artist_name')||'Artist')+' · ':'')+`${count} · Page ${Math.floor(offset/limit)+1} (${limit} per page)`+empty;
        $('pages').hidden=false;
        $('previous').disabled=offset===0;
        $('next').disabled=!data.more;
        $('next').textContent=continueCatalogPage?'Load more tracks':'More results →';
        message(data.warning||'');
    }catch(error){
        if(generation!==searchGeneration)return;
        $('results').replaceChildren();
        $('pages').hidden=true;
        $('searchinfo').textContent=label+error.message;
    }
}
function submitSearch(player=''){
    libraryPlayer=player;
    searchParams=new URLSearchParams({
        q:$('query').value.trim(),mode:$('search-artist-only').checked?'artist':$('search-title-only').checked?'track':'',source:$('search-source').value,track:$('search-title').value.trim(),
        artist:$('search-artist').value.trim(),album:$('search-album').value.trim(),
        year:$('search-year').value.trim(),exact:$('search-exact').checked?'1':'0'
    });
    offset=0;
    resetSearchResults();
    search();
}
$('search').onsubmit=event=>{
    event.preventDefault();
    const selectedLocal=location.pathname==='/host'&&state.host&&$('search-source').value==='local';
    if(selectedLocal&&!$('devices').value){message('Choose a playback device first.');return;}
    const guestLocal=location.pathname==='/'&&$('search-source').value==='local';
    if(guestLocal&&!state.guest_library?.device){message('This player has no local library available.');return;}
    submitSearch(selectedLocal?$('devices').value:guestLocal?state.guest_library.device:'');
};
$('search-limit').onchange=()=>{if(searchParams){offset=0;search();}};
$('previous').onclick=()=>{offset=Math.max(0,offset-resultStride);search();};
$('next').onclick=()=>{if(!continueCatalogPage)offset+=resultStride;search();};
function invalidateLocalBrowse(){
    if(libraryPlayer&&(location.pathname==='/host'?(!state.host||libraryPlayer!==$('devices').value):libraryPlayer!==state.guest_library?.device)){
        libraryPlayer='';
        searchParams=null;
        resetSearchResults();
    }
}
$('browse-local').onclick=()=>{
    const host=location.pathname==='/host';
    const device=host?(state.host&&$('devices').value):state.guest_library?.device;
    if(!device){message(host?'Choose a playback device first.':'This player has no local library available.');return;}
    $('search').reset();
    $('search-source').value='local';
    submitSearch(device);
    if(location.pathname!=='/display')jumpToSearch();
};
function jumpToSearch(){
    if(document.body.classList.contains('mobile-guest')){
        if(searchSection.hidden)return;
        searchSection.scrollIntoView({block:'start'});
        return;
    }
    const dialog=$('guest-search-dialog');
    if(!dialog.open)dialog.showModal();
    $('query').focus({preventScroll:true});
}
const searchSection=$('guest-search-section'), playbackLayout=searchSection.closest('.layout');
const layoutPosition=document.createComment('Guest playback layout');
playbackLayout.before(layoutPosition);
const favoritesPanel=$('favorites-panel');
const statsButton=$('open-stats'), statsPosition=document.createComment('Room stats button');
statsButton.before(statsPosition);

const mobileGuestQuery=matchMedia('(max-width: 700px)');
const guestIntro=$('copy-headline').parentElement;
const headlinePosition=document.createComment('Guest headline position');
$('copy-headline').before(headlinePosition);
const requestStatusPosition=document.createComment('Guest request status position');
$('mobile-request-status').before(requestStatusPosition);
const headerControls=document.querySelector('header .header-controls');
const messagePosition=document.createComment('Guest status position');
$('message').before(messagePosition);
const mobileFilters=searchSection.querySelector('.search-options');
const mobileFilterFields=[
    searchSection.querySelector('.quick-search-filters'),
    $('search-source').closest('label'),
    $('search-limit').closest('label')
].map(field=>{
    const position=document.createComment('Search filter position');
    field.before(position);
    return {field,position};
});

function mountGuestSearch(){
    const mobile=location.pathname==='/'&&mobileGuestQuery.matches;
    document.body.classList.toggle('mobile-guest',mobile);
    if(mobile){
        $('guest-search-dialog').close();
        headerControls.before($('copy-headline'));
        $('guest-greeting').append($('mobile-request-status'));
        $('room-toolbar').before($('message'),guestIntro,searchSection);
        mobileFilters.querySelector('summary').textContent='Advanced Search';
        mobileFilters.querySelector('summary').after(...mobileFilterFields.map(({field})=>field));
    }else if(location.pathname!=='/display'){
        $('guest-search-dialog').append(searchSection);
        messagePosition.after($('message'));
        headlinePosition.after($('copy-headline'));
        requestStatusPosition.after($('mobile-request-status'));
        for(const {field,position} of mobileFilterFields)position.after(field);
        mobileFilters.querySelector('summary').textContent='Advanced Search Options';
    }
    $('query').placeholder=mobile?'Song or artist':location.pathname==='/display'?$('query').placeholder:'';
    $('open-top-forty').hidden=!(mobile||location.pathname==='/display')||state.guest_controls?.stats===false;
}
mobileGuestQuery.addEventListener('change',()=>{
    if(location.pathname!=='/')return;
    mountGuestSearch();
    if(state.queue)render();
});

function mountPage(){
    const host=location.pathname==='/host', guest=location.pathname==='/';
    document.body.classList.toggle('host-mode',host);
    document.body.classList.toggle('guest-page',guest);
    $('host').hidden=!host;
    $('room-toolbar').hidden=host;
    $('host-install').hidden=true;
    document.title=host?'Host Desk':'UnicornTunes';
    if(host){
        initializeHostDesk();
        window.mountHostPlayback(playbackLayout);
    }else layoutPosition.after(playbackLayout);

    if(!guest&&!host)playbackLayout.prepend(searchSection);
    $('guest-favorites-dialog').append(favoritesPanel);
    mountGuestSearch();
    if(guest)document.querySelector('.header-actions').insertBefore(statsButton,$('show-qr'));
    else statsPosition.after(statsButton);
}

function switchPage(){
    for(const dialog of document.querySelectorAll('dialog[open]'))dialog.close();
    favoritesPanel.hidden=true;
    mountPage();
    message('');
    if(state.queue)render();
    window.scrollTo({top:0,behavior:'instant'});
    refresh();
}

for(const id of ['brand-home','host-page-switch']){
    $(id).addEventListener('click',event=>{
        if(!state.host||!['/','/host'].includes(location.pathname)||event.defaultPrevented||
           event.button!==0||event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;
        event.preventDefault();
        history.pushState(null,'',$(id).pathname);
        switchPage();
    });
}
window.addEventListener('popstate',switchPage);
for(const id of ['guest-search-dialog','guest-favorites-dialog','playlist-dialog','stats-dialog']){
    $(id).addEventListener('close',()=>{
        if(location.pathname==='/')window.scrollTo({top:0,behavior:'instant'});
    });
}
mountPage();

const loadedRevision=$('version').dataset.revision;
let versionCheckInFlight=false, updateAvailable=false, reloadTimer;
function reloadUpdatedPage(){
    clearTimeout(reloadTimer);
    if(document.hidden||!updateAvailable)return;
    if(pendingWrites||pendingSettingsSaves.size||$('name-dialog').open){
        reloadTimer=setTimeout(reloadUpdatedPage,250);
        return;
    }
    location.reload();
}
async function checkFrontendVersion(){
    if(document.hidden||!loadedRevision||versionCheckInFlight)return;
    versionCheckInFlight=true;
    try{
        const response=await fetch('/api/frontend-version',{cache:'no-store'});
        if(response.ok){
            const {revision}=await response.json();
            updateAvailable=typeof revision==='string'&&revision!==loadedRevision;
            reloadUpdatedPage();
        }
    }catch{
        // Keep the current page usable while the server is unreachable.
    }finally{
        versionCheckInFlight=false;
    }
}
if(navigator.standalone||matchMedia('(display-mode: standalone)').matches){
    window.addEventListener('pageshow',checkFrontendVersion);
    document.addEventListener('visibilitychange',checkFrontendVersion);
}
$('guest-search-jump').onclick=jumpToSearch;
for(const [id,other] of [['search-artist-only','search-title-only'],['search-title-only','search-artist-only']]){
    $(id).onchange=()=>{if($(id).checked)$(other).checked=false;};
}
$('devices').addEventListener('change',invalidateLocalBrowse);
$('login').onsubmit=async e=>{e.preventDefault();try{const fresh=await api('/api/state');csrf=fresh.csrf;await api('/api/host/login',{password:$('password').value});$('password').value='';devicesLoaded=false;message('');await refresh();}catch(e){message(e.message);}};
$('devices').onchange=()=>{settingsDirty=$('devices').value!==state.device;};
$('accepting').onchange=async event=>{
    const checkbox=event.currentTarget;
    checkbox.disabled=true;
    try{
        await api('/api/host/accepting',{accepting:checkbox.checked});
        await refresh();
        notify('Guest request setting saved.');
    }catch(error){notify(error.message);}
    finally{checkbox.checked=state.accepting;checkbox.disabled=false;}
};
$('save').onclick=async()=>{
    const choice=$('host-gathering-choice'), selected=choice?.value||'';
    const profile=selected==='continue-current'?'':selected;
    const body={device:$('devices').value,accepting:$('accepting').checked};
    const gathering=state.gathering;
    if(profile){
        if(!body.device){message('Choose a playback device first.');return;}
        const waiting=state.queue.filter(song=>song.state==='waiting').length;
        const name=state.gathering_profiles?.[profile]?.name;
        if(!name||!confirm('Start “'+name+'” and archive '+waiting+' waiting '+(waiting===1?'request':'requests')+
            '? Tonight stats and protected turns reset.'))return;
        Object.assign(body,{profile,gathering,waiting});
    }else if(choice&&!selected){
        body.profile='';
    }
    let error='';
    window.hostStartPending=true;
    $('save').disabled=true;
    if(choice)choice.disabled=true;
    message('Starting player…');
    try{await api('/api/host/start',body);}
    catch(e){error=e.message;}
    try{
        if(!error)settingsDirty=false;
        await refreshAfterPlaybackAction();
        if(profile&&state.gathering!==gathering){
            submitted.clear();
            choice.value='continue-current';
        }
    }finally{
        window.hostStartPending=false;
        if(typeof renderHostDesk==='function'&&location.pathname==='/host')renderHostDesk(state,settingsDirty);
        else $('save').disabled=state.handoff?.status==='Starting';
    }
    message(error||(state.enabled?'Session running. Requests will play through the selected player.':''));
};
$('stop').onclick=async()=>{try{await api('/api/host/stop',{});await refreshAfterPlaybackAction();message('Session stopped. No new requests will be sent; current music continues.');}catch(e){message(e.message);}};
$('refreshdevices').onclick=()=>loadDevices();
for(const action of ['pause','skip'])$(action).onclick=async()=>{const command=action==='pause'&&state.now&&!state.now.playing?'resume':action;const prompt=command==='resume'?'Resume audio on the selected player? Request handoff stays stopped.':command==='pause'?'Pause audio and stop request handoff?':'Play the next request or continue with background music?';if(!confirm(prompt))return;$(action).disabled=true;try{await api('/api/host/'+command,{});message(command==='resume'?'Resume requested. Checking playback; request handoff remains stopped.':command==='skip'?'Next track requested. Checking playback.':'Pause requested. Checking playback; request handoff stopped.');}catch(e){message(e.message);}finally{await refreshAfterPlaybackAction();}};
$('logout').onclick=async()=>{await api('/api/host/logout',{});devicesLoaded=false;await refresh();};
refresh();setInterval(refresh,5000);

let shareGeneration=0;
async function showShareCode(host=false){
    const generation=++shareGeneration;
    const status=$('share-status'), result=$('share-result');
    const page=host?'Host Desk':'Guest Page';
    const query=host?'?page=host':'';
    $('share-destinations').hidden=true;
    $('share-back').hidden=location.pathname==='/display';
    $('qrcode').onload=$('qrcode').onerror=null;
    $('share-title').textContent='Scan to open '+page;
    status.textContent='Loading QR code…';
    status.hidden=false;
    result.hidden=true;
    try{
        const share=await api('/api/share'+query);
        if(generation!==shareGeneration||!$('share-dialog').open)return;
        const url=new URL(share.url);
        if(!['http:','https:'].includes(url.protocol))throw Error('Invalid server URL.');
        $('share-description').textContent=host?'Host sign-in is required to manage playback.':'Search, request and vote from your phone.';
        $('share-url').hidden=false;
        $('share-network-hint').hidden=false;
        $('share-url').textContent=url.href;
        $('share-url').href=url.href;
        $('qrcode').alt='QR code for '+page;
        $('qrcode').src='/api/share/qr.png'+query;
        result.hidden=false;
        status.hidden=true;
    }catch(error){
        if(generation===shareGeneration&&$('share-dialog').open)status.textContent=error.message;
    }
}
function showQRChoices(){
    ++shareGeneration;
    $('share-title').textContent='QR Codes';
    $('share-result').hidden=true;
    $('share-status').hidden=true;
    $('share-back').hidden=true;
    $('qrcode').onload=$('qrcode').onerror=null;
    $('qrcode').removeAttribute('src');
    $('share-host').hidden=location.pathname!=='/host';
    $('share-wifi').hidden=!state.guest_wifi_available;
    $('share-destinations').hidden=false;
}

$('show-qr').onclick=()=>{
    showQRChoices();
    $('share-dialog').showModal();
    if(location.pathname==='/display')showShareCode();
};
function showWifiCode(){
    const generation=++shareGeneration;
    const status=$('share-status'), result=$('share-result'), code=$('qrcode');
    $('share-back').hidden=location.pathname==='/display';
    $('share-title').textContent=state.guest_wifi_popup?.title||'Join the Wi-Fi network';
    $('share-description').textContent=state.guest_wifi_popup?.instructions||'Scan this code with your phone’s camera to join the network used by UnicornTunes.';
    $('share-destinations').hidden=true;
    $('share-url').hidden=true;
    $('share-network-hint').hidden=true;
    result.hidden=true;
    status.textContent='Loading QR code…';
    status.hidden=false;
    code.alt='QR code to join the Wi-Fi network used by UnicornTunes';
    code.onload=()=>{
        if(generation!==shareGeneration||!$('share-dialog').open)return;
        result.hidden=false;
        status.hidden=true;
    };
    code.onerror=()=>{
        if(generation===shareGeneration&&$('share-dialog').open)status.textContent='Wi-Fi QR code is unavailable.';
    };
    if(!$('share-dialog').open)$('share-dialog').showModal();
    code.src='/api/share/wifi.png';
}
$('show-wifi-qr').onclick=showWifiCode;
$('share-wifi').onclick=showWifiCode;
$('share-back').onclick=()=>{
    showQRChoices();
    $('share-guest').focus();
};
$('share-guest').onclick=()=>showShareCode();
$('share-host').onclick=()=>showShareCode(true);
$('close-share').onclick=()=>$('share-dialog').close();

// Search filters are transient. Do not restore positional form values from the host configuration.
window.addEventListener('pageshow',()=>{$('search').reset();});

function localSettingsDevice(){return $('host-settings-device')?.value||'';}
let localLoaded=null, loudnessTimer;
function localSettingsFor(device,current=state){
    return current.local_players?.[device]||(current.local_player?.device===device?current.local_player:null);
}
function renderLocalPlayer(){
    const device=localSettingsDevice();
    const saved=localSettingsFor(device);
    const config=saved||{enabled:true,host:'',user:'foxtunes',port:22,volume:50,count:0};
    showLocalVolumeMode(config);
    loudnessEditor.sync();
    const key=device+'|'+Boolean(saved);
    if(localLoaded===key)return;
    clearTimeout(loudnessTimer);
    $('loudness-status').textContent='';
    $('local-volume-status').textContent='';
    delete $('local-volume').dataset.dirty;
    $('loudness-errors').replaceChildren();
    $('local-enabled').checked=config.enabled;
    for(const field of ['host','user','port'])$('local-'+field).value=config[field]??'';
    $('local-volume').value=config.normalization_enabled?config.normalized_volume??100:config.volume??50;
    const draft=loudnessEditor.draft();
    $('loudness-enabled').checked=draft?.enabled??!!config.normalization_enabled;
    $('loudness-target').value=String(draft?.target??config.loudness_target??-14);
    $('loudness-output').value=draft?.volume??config.normalized_volume??100;
    $('local-status').textContent=config.count+' tracks indexed';
    localLoaded=key;
}
function showLocalVolumeMode(config){
    const automatic=Boolean(config.normalization_enabled);
    $('local-volume-label').textContent=automatic?'Local reference level (0–100)':'Fixed local level (0–100)';
    $('local-volume-help').textContent=automatic?
        'Adjusts this player’s calibration for automatic matching. MPD calculates a separate level for each track.':
        'Sets the MPD level used for local tracks.';
}
const localFields=['enabled','host','user','port'].map(key=>$('local-'+key));
function localConnection(){
    const config=localSettingsFor(localSettingsDevice())||{volume:50};
    return {enabled:$('local-enabled').checked,host:$('local-host').value,user:$('local-user').value,
        port:$('local-port').valueAsNumber,volume:config.normalization_enabled?config.normalized_volume:config.volume,
        device:localSettingsDevice()};
}
const localConfigAutosave=bindSettingsAutosave($('local-config'),{
    status:$('local-config-save-status'),controls:localFields,scope:()=>localSettingsDevice(),
    read:()=>localSettingsDevice()?localConnection():null,
    apply:value=>api('/api/host/local-config',value)
});
for(const action of ['test','scan'])$('local-'+action).onclick=async()=>{const device=localSettingsDevice();const b=$('local-'+action);b.disabled=true;$('local-status').textContent=action==='scan'?'Scanning…':'Connecting…';try{const result=await api('/api/host/local-'+action,{device});if(device!==localSettingsDevice())return;$('local-status').textContent=action==='scan'?result.count+' tracks indexed'+(result.loudness_error?' · analysis: '+result.loudness_error:result.loudness?.queued?' · incremental analysis queued':' · incremental analysis started'):'Connected · MPD '+result.state+' · local volume '+result.volume+(result.agent_version>=6?'':' · update the Unicorn Player agent for cached-volume analysis');if(action==='scan')await refreshLoudness();else await refresh();}catch(error){$('local-status').textContent=error.message;}finally{b.disabled=false;}};

$('local-volume').oninput=()=>{$('local-volume').dataset.dirty='true';};
$('local-volume-apply').onclick=async()=>{
    const field=$('local-volume'), button=$('local-volume-apply'), device=localSettingsDevice();
    if(!device||!field.reportValidity())return;
    const status=$('local-volume-status');
    button.disabled=true;
    try{
        const volume=field.valueAsNumber;
        const result=await api('/api/host/local-volume',{volume,device});
        if(device!==localSettingsDevice())return;
        if(field.valueAsNumber===volume)delete field.dataset.dirty;
        const automatic=localSettingsFor(device)?.normalization_enabled;
        if(automatic&&!loudnessEditor.draft())$('loudness-output').value=result.volume;
        status.textContent=(automatic?'Saved reference: ':'Saved fixed level: ')+result.volume+
            (result.live?' · Current MPD level: '+(result.applied_volume??result.volume):' · Applies to the next local track.');
        await refresh();
    }catch(error){if(device===localSettingsDevice())status.textContent=error.message;}
    finally{
        if(device===localSettingsDevice())button.disabled=!localSettingsFor(device)?.enabled;
    }
};

async function refreshLoudness(){clearTimeout(loudnessTimer);const device=localSettingsDevice();if(!device)return;try{const s=await api('/api/host/loudness-status',{device});if(device!==localSettingsDevice())return;$('loudness-status').textContent=(s.ffmpeg?'':'Install ffmpeg on the playback device first. ')+(s.ready??0)+' / '+(s.total??0)+' files have valid analysis'+(s.running?' · Processing '+(s.current||'library'):(s.phase?' · '+s.phase:''))+(s.error?' · '+s.error:'')+' · '+(s.cache_bytes??0)+' bytes of cached measurements';$('loudness-errors').replaceChildren();$('loudness-status').textContent+=' · '+(s.analyzed??0)+' analyzed, '+(s.skipped??0)+' skipped, '+(s.reused??0)+' reused, '+(s.removed??0)+' removed';for(const item of (s.limited||[]).slice(0,8))$('loudness-errors').append(el('p',item.name+': '+item.reason+' · estimated '+item.estimated_lufs+' LUFS','muted'));for(const error of (s.errors||[]).slice(0,8))$('loudness-errors').append(el('p',error.name+': '+error.error));if(s.running)loudnessTimer=setTimeout(refreshLoudness,10000);}catch(error){if(device===localSettingsDevice())$('loudness-status').textContent=error.message;}}
$('loudness-refresh').onclick=refreshLoudness;
$('loudness-cancel').onclick=async()=>{
    const device=localSettingsDevice();
    if(!device)return;
    try{
        await api('/api/host/loudness-cancel',{device});
        if(device===localSettingsDevice())$('loudness-status').textContent='Stop requested. The current file-analysis pass will finish first.';
    }catch(error){if(device===localSettingsDevice())$('loudness-status').textContent=error.message;}
};
const loudnessEditor=bindSettingsAutosave($('loudness-config'),{
    status:$('loudness-save-status'),scope:localSettingsDevice,
    read:()=>localSettingsDevice()?({enabled:$('loudness-enabled').checked,target:Number($('loudness-target').value),
        volume:$('loudness-output').valueAsNumber,device:localSettingsDevice()}):null,
    apply:value=>api('/api/host/loudness-config',value),
    saved:result=>{
        if(result.enabled)$('local-volume').value=result.volume;
        else {localLoaded=false;renderLocalPlayer();}
        refreshLoudness();
    }
});

$('player-diagnostics').onclick=async()=>{const b=$('player-diagnostics');b.disabled=true;try{const d=await api('/api/host/player-diagnostics',{device:state.device});$('player-health-status').textContent='Soloist: '+(d.service?.ActiveState||'unknown')+' / '+(d.service?.SubState||'unknown')+' · Spotify device '+(d.spotify_device_available?'available':'missing')+' · service restarts: '+(d.service?.NRestarts??'unknown')+'. mDNS listeners: '+(d.discovery?.listeners??'unknown')+'; Soloist socket identified: '+(d.discovery?.soloist_socket_identified===null?'unknown':d.discovery?.soloist_socket_identified?'yes':'no')+'; Avahi: '+(d.discovery?.avahi||'unknown')+'. Recent log hints: '+Object.entries(d.recent_log_counts||{}).map(([k,v])=>k+' '+v).join(', ')+'. '+d.note;}catch(error){$('player-health-status').textContent=error.message;}finally{b.disabled=false;}};
$('player-restart').onclick=async()=>{if(!confirm('Restart Soloist on the linked playback device? Spotify audio may stop. The session will remain stopped until you refresh devices and start it again.'))return;const b=$('player-restart');b.disabled=true;try{await api('/api/host/player-restart',{device:state.device});await refresh();await loadDevices();$('player-health-status').textContent='Restart requested. Give Spotify a moment, then refresh devices and start the session once the player is available.';}catch(error){$('player-health-status').textContent=error.message;}finally{b.disabled=false;}};
