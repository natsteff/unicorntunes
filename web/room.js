'use strict';
const displayMode=location.pathname==='/display';
if(displayMode)document.body.classList.add('display-mode');
let nameResolve=null,configBuilt=false,configGathering=null,statsData=null;
const announcedRequests=new Set();
if(displayMode){
    mountKioskLayout();
    let blocked=false;
    const block=()=>{
        if(!blocked){
            for(const control of document.querySelectorAll('main button,main input,main select')){
                control.dataset.kioskDisabled=String(control.disabled);control.disabled=true;
            }
            blocked=true;
        }
    };
    window.unlockKiosk=()=>{
        if(!blocked)return;
        for(const control of document.querySelectorAll('[data-kiosk-disabled]')){
            control.disabled=control.dataset.kioskDisabled==='true';delete control.dataset.kioskDisabled;
        }
        blocked=false;updateRequestButtons();
    };
    window.kioskSession=createKioskSession({
        isBusy:()=>window.kioskPending>0,
        reset:done=>api('/api/guest/switch',{kiosk:true}).then(()=>done()).catch(error=>done(error.message)),
        onReset:()=>{
            block();submitted.clear();announcedRequests.clear();offset=0;searchParams=null;
            resetSearchResults();
            $('kiosk-filters').open=false;
            for(const id of ['query','search-title','search-artist','search-album','search-year','guest-input'])$(id).value='';
            $('search-source').value='all';$('search-exact').checked=false;
            for(const id of ['results','queue','now','stats-content','playlist-content','favorite-tracks'])$(id).replaceChildren();
            $('pages').hidden=true;$('favorites-panel').hidden=true;
            for(const dialog of document.querySelectorAll('dialog[open]'))dialog.close();
            if(nameResolve){nameResolve(false);nameResolve=null;}
            document.activeElement?.blur();$('kiosk-current').textContent='Preparing Kiosk User…';
            message('Preparing the kiosk for the next guest…');
        },
        onReady:()=>{message('');refresh();},
        onError:error=>{message(error+' Reconnecting before accepting another request.');refresh();}
    });
    $('kiosk-next').hidden=false;$('kiosk-current').hidden=false;
    $('kiosk-next').onclick=()=>window.kioskSession.next();
    $('name-dialog').querySelector('.muted').textContent='Skip to continue as Kiosk User.';
    block();
}

function mountKioskLayout(){
    const searchSection=$('guest-search-section'), layout=searchSection.closest('.layout');
    const requestPane=el('section',undefined,'kiosk-request-pane');
    const scrollPane=el('div',undefined,'kiosk-request-scroll');
    requestPane.setAttribute('aria-label','Request music');
    searchSection.before(requestPane);
    requestPane.append($('message'),scrollPane);
    const heading=searchSection.querySelector('h2');
    heading.textContent='What would you like to hear?';
    searchSection.querySelector('.sectionhead > span').hidden=true;
    const searchForm=$('search');
    const guidance=searchForm.querySelector('p');
    guidance.textContent='Search for a song or artist, then tap Request. No name needed.';
    searchForm.before(guidance);
    $('query').placeholder='Enter a song or artist';

    const filters=el('details');
    filters.id='kiosk-filters';
    filters.append(el('summary','Filters','secondary'));
    filters.append(searchForm.querySelector('.quick-search-filters'),
        searchForm.querySelector('.search-source'), searchForm.querySelector('.search-options'),
        searchSection.querySelector('label[for="search-limit"]'));
    searchForm.append(filters);
    const clearSearch=el('button','Clear search','secondary kiosk-clear-search');
    clearSearch.type='button';
    clearSearch.onclick=()=>{
        searchParams=null;
        offset=0;
        searchForm.reset();
        $('search-limit').value='20';
        resetSearchResults();
        $('query').focus();
    };
    $('searchinfo').before(clearSearch);

    const browse=el('section',undefined,'kiosk-browse');
    const cards=el('div',undefined,'kiosk-browse-cards');
    browse.append(el('h3','Browse music'),cards);
    for(const [id,title,description] of [
        ['open-favorites','House Favorites','Explore the host’s favorites'],
        ['open-playlists','Playlists','Browse the host’s playlists'],
        ['browse-local','Local Music','Browse the local music library']
    ]){
        const action=$(id);
        action.replaceChildren(action.querySelector('img'),el('strong',title),el('span',description));
        cards.append(action);
    }
    cards.append($('open-top-forty'));
    scrollPane.append(searchSection,browse);
    const toolbar=$('room-toolbar');
    const guestStatus=el('div',undefined,'kiosk-guest-status');
    guestStatus.append($('kiosk-current'),el('small','Name optional · Resets after two minutes of inactivity'));
    toolbar.prepend(guestStatus);
    $('open-stats').hidden=true;
    requestPane.append(toolbar);

    const context=el('div',undefined,'kiosk-context');
    const name=el('strong','UnicornTunes'), status=el('span');
    name.id='kiosk-context-name';
    status.id='kiosk-intake-status';
    context.append(name,status);
    document.querySelector('header .brand').after(context);
    layout.querySelector('aside').prepend($('playback-health'));
}

function renderKioskLayout(){
    const visibility=state.guest_controls||{};
    const context=$('kiosk-context-name');
    const theme=$('theme-name').textContent.trim();
    const idle=state.session_active===false;
    context.hidden=idle&&!state.room.copy.idle_headline?.trim();
    if(idle){
        context.textContent=state.room.copy.idle_headline||'';
    }else if(!$('theme-banner').hidden&&theme){
        context.textContent=theme;
    }else{
        renderHeadline(context,state.welcome_headline||'UnicornTunes',state.headline_accent);
    }
    const intake=$('kiosk-intake-status');
    intake.textContent=state.accepting?'Requests open':'Requests paused';
    intake.classList.toggle('requests-open',state.accepting);
    $('kiosk-current').textContent='Requesting as: '+state.profile.name;
    $('search').hidden=visibility.search===false&&visibility.local_files===false;
}

let hostInstallOffered=false;
function offerHomeScreenInstall(host=false, manual=false) {
    const dialog = $('install-dialog');
    if (location.pathname !== (host?'/host':'/') || typeof dialog.showModal !== 'function') return;
    const ios = /iPhone|iPad|iPod/i.test(navigator.userAgent) ||
        (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
    const android = /Android/i.test(navigator.userAgent);
    if ((!ios&&!android) || navigator.standalone ||
        matchMedia('(display-mode: standalone), (display-mode: fullscreen), (display-mode: minimal-ui)').matches) return;

    if(host)$('host-install').hidden=false;
    if(!manual&&((!ios&&!android)||(host&&hostInstallOffered)))return;
    if(dialog.open||document.querySelector('dialog[open]'))return;
    if(host)hostInstallOffered=true;
    const storageKey = host?'unicorntunes-host-install-tip-seen':'unicorntunes-install-tip-seen';
    try {
        if (!manual&&sessionStorage.getItem(storageKey)) return;
        sessionStorage.setItem(storageKey, '1');
    } catch {
        // The instructions still work when browser storage is unavailable.
    }
    if(host){
        $('install-title').textContent='Add Host Desk to your Home Screen';
        $('install-description').textContent='Open the Host Desk directly from your phone. Host sign-in still applies.';
    }
    $('install-ios').hidden=!(ios||(!ios&&!android));
    $('install-android').hidden=!(android||(!ios&&!android));
    dialog.showModal();
}

offerHomeScreenInstall();
if($('host-install'))$('host-install').onclick=()=>offerHomeScreenInstall(true,true);
$('install-dialog').addEventListener('close', () => {
    if(location.pathname==='/'&&state.profile&&!state.profile.named)askName();
});

let editingGuestName=false;
function realGuestName(){
    const profile=state.profile;
    return profile&&(profile.has_name??(profile.named&&profile.name!=='<Shy guy - name not provided>'&&profile.name!=='Kiosk User'))?profile.name:'';
}
function askName(){
    if(!$('name-dialog').open){
        const input=$('guest-input'), name=realGuestName();
        editingGuestName=!!name;
        input.value=name;
        $('skip-name').textContent=editingGuestName?'Cancel':'Skip';
        $('name-dialog').querySelector('.muted').hidden=editingGuestName;
        $('name-dialog').showModal();
        input.focus();input.select();
    }
    return new Promise(resolve=>{nameResolve=resolve;});
}
function cancelName(){
    $('name-dialog').close();
    if(nameResolve){nameResolve(false);nameResolve=null;}
}
async function saveName(value){
    try{
        await api('/api/profile',{name:value});
        $('name-dialog').close();
        if(nameResolve){nameResolve(true);nameResolve=null;}
        await refresh();
    }catch(e){notify(e.message);}
}
$('name-form').onsubmit=e=>{e.preventDefault();saveName($('guest-input').value);};
$('skip-name').onclick=()=>editingGuestName?cancelName():saveName('');
$('name-dialog').addEventListener('cancel',e=>{e.preventDefault();editingGuestName?cancelName():saveName('');});
$('name-dialog').addEventListener('close',()=>{if(nameResolve){nameResolve(false);nameResolve=null;}});
$('guest-name').onclick=()=>askName();
$('edit-guest-name').onclick=()=>askName();
function renderGuestGreeting(){
    const guest=location.pathname==='/';
    const name=realGuestName();
    $('guest-greeting').hidden=!guest;
    $('guest-name').hidden=guest;
    const mobile=document.body.classList.contains('mobile-guest');
    const intake=$('mobile-request-status');
    intake.hidden=!mobile;
    intake.textContent=state.accepting?'Requests open':'Requests paused';
    intake.classList.toggle('requests-open',state.accepting);
    $('guest-search-jump').hidden=!guest||mobile||state.guest_controls?.search===false;
    $('guest-greeting-name').textContent=name?'Hi, '+name+(mobile?'':' ·'):'';
    $('edit-guest-name').textContent=name?'Edit name':'Add your name';
    guestIntro.hidden=!guest&&$('copy-headline').hidden;
    if(guest){
        document.body.classList.add('guest-page');
    }
}
async function prepareRequest(){if(displayMode)return window.kioskSession.isReady();if(!state.profile?.named)return askName();return true;}
async function loadFavorites(){
    const {items}=await api('/api/favorites');
    const list=$('favorite-tracks');
    list.replaceChildren();
    for(const song of items){
        const row=el('div',undefined,'song'), details=info(song,true);
        const plays=el('span',song.plays+' plays','stats-count');
        const request=requestButton(song);
        row.append(cover(song),details);
        if(state.host){
            const actions=el('div',undefined,'track-actions');
            const remove=el('button','Remove favorite','secondary favorite-action');
            remove.onclick=protectedAction(async()=>{
                await api('/api/host/favorite',{uri:song.uri,remove:true});
                if(state.now?.uri===song.uri)state.now.house_favorite=false;
                setFavoriteButtons(song.uri,false);
                await loadFavorites();
            });
            details.append(plays);
            actions.append(request,remove);
            row.append(actions);
        }else row.append(plays,request);
        list.append(row);
    }
    if(!items.length)list.append(el('p','No House Favorites yet. The host can add them from search.','muted'));
    updateRequestButtons();
}
const favoritesDialog=$('guest-favorites-dialog');
$('open-favorites').onclick=protectedAction(async()=>{
    $('favorites-panel').hidden=false;
    $('favorite-tracks').replaceChildren(el('p','Loading House Favorites…','muted'));
    favoritesDialog.showModal();
    try{
        await loadFavorites();
    }catch(error){
        if(favoritesDialog.open)$('favorite-tracks').replaceChildren(el('p',error.message,'muted'));
    }
});
$('close-favorites').onclick=()=>favoritesDialog.close();
function renderHeadline(node, text, accent, stock=false){
    node.replaceChildren();
    if(stock){
        node.append('What should ',document.createElement('br'),'we play ',el('em','next?'));
        return;
    }
    const start=accent?text.indexOf(accent):-1;
    if(start<0){node.textContent=text;return;}
    node.append(text.slice(0,start),el('em',accent),text.slice(start+accent.length));
}
function addHeadlineAccent(grid,input,id,value){
    const accent=field(grid,'Highlight in red for main headline',id,'text',value||'');
    accent.maxLength=300;
    const preview=el('p',undefined,'headline-preview');
    preview.setAttribute('aria-label','Headline preview');
    const update=()=>renderHeadline(preview,input.value,accent.value);
    input.addEventListener('input',update);accent.addEventListener('input',update);
    const previewGroup=el('div',undefined,'headline-preview-group');
    previewGroup.append(el('strong','Headline Preview:'),preview);
    grid.append(previewGroup);update();
    return accent;
}
function renderCopy(){
    const c=state.room.copy;
    const idle=location.pathname!=='/host'&&state.session_active===false;
    const text={tagline:c.tagline,headline:idle?c.idle_headline:state.welcome_headline??c.headline,footer:c.footer};
    for(const [key,value] of Object.entries(text)){
        const node=$('copy-'+key);
        const shown=(value||'').trim();
        node.hidden=!shown;
        if(key==='headline')renderHeadline(node,shown,idle?'':state.headline_accent,
            !idle&&state.welcome_headline==null&&shown==='What should we play next?'&&!state.headline_accent);
        else node.textContent=shown;
    }
}
function renderUpcomingTracks(items){
    const list=$('spotify-tracks');
    list.replaceChildren();
    let last=null;
    for(const song of items){
        if(last&&song.uri&&last.uri===song.uri){
            last.count++;
            if(last.count===2)last.details.append(last.label);
            last.label.textContent='Listed '+last.count+' times by Spotify';
            continue;
        }
        const row=el('div',undefined,'song');
        const details=info(song);
        const label=el('small','');
        row.append(cover(song),details);
        list.append(row);
        last={uri:song.uri,count:1,label,details};
    }
}
function renderGatheringDetails(room){
    const theme=location.pathname!=='/host'&&state.session_active===false?'':room.theme;
    const searches=room.theme_searches||[], summary=[];
    if(searches.length)summary.push('Tap a shortcut to search for songs.');
    if(room.fair_queue)summary.push('Fair queue is on.');
    if(room.block_explicit)summary.push('Explicit and unrated requests are blocked.');
    if(room.max_minutes)summary.push('Request limit: '+room.max_minutes+' min per track.');
    if(room.repeat_minutes)summary.push('Recently played requests can repeat after '+room.repeat_minutes+' min.');
    const visible=Boolean(theme||searches.length||room.block_explicit||room.max_minutes||room.repeat_minutes);
    $('theme-banner').hidden=!visible;
    $('theme-name').hidden=!theme;
    $('theme-name').textContent=theme;
    $('theme-summary').textContent=summary.join(' ')||'The host chose this theme for the current gathering.';
    const shortcuts=$('theme-searches');
    const revision=JSON.stringify(searches);
    shortcuts.hidden=!searches.length;
    if(shortcuts.dataset.revision===revision)return;
    shortcuts.dataset.revision=revision;
    shortcuts.replaceChildren();
    for(const text of searches){
        const button=el('button',text,'secondary');
        button.onclick=()=>{
            if(location.pathname==='/')jumpToSearch();
            $('query').value=text;
            for(const id of ['search-title','search-artist','search-album','search-year'])$(id).value='';
            for(const id of ['search-artist-only','search-title-only','search-exact'])$(id).checked=false;
            $('search').requestSubmit();
        };
        shortcuts.append(button);
    }
}
function renderQueueHelp(){
    const limit=state.waiting_request_limit;
    $('queue-effective-limit').textContent=limit?limit.limit+' waiting requests per guest · '+limit.source:'';
    const fair=!!state.room.fair_queue;
    $('queue-fair-rules').hidden=!fair;
    $('queue-flow-fair').hidden=!fair;
    $('queue-example').textContent=fair
        ?'If Alex has ten requests and Sam adds a first request, the locked next track stays in place. Sam’s first request gets priority over ordinary waiting requests, except on turns reserved for the oldest request.'
        :'If Alex has ten requests and Sam adds one, Sam’s votes can move it above Alex’s other waiting tracks. The locked next track stays in place.';
}
$('queue-flow-open').onclick=()=>$('queue-flow').showModal();

function renderGatheringGuestControls(){
    if(location.pathname==='/host')return;
    const visibility=state.guest_controls||{};
    for(const [key, button, dialog] of [
        ['stats','open-stats','stats-dialog'],['favorites','open-favorites','guest-favorites-dialog'],
        ['playlists','open-playlists','playlist-dialog'],['local_files','browse-local',null]
    ]){
        $(button).hidden=visibility[key]===false;
        if(visibility[key]===false&&dialog&&$(dialog).open)$(dialog).close();
    }
    const mobile=document.body.classList.contains('mobile-guest');
    $('open-top-forty').hidden=!(displayMode||mobile)||visibility.stats===false;
    if(displayMode||mobile)$('open-stats').hidden=true;
    if(!displayMode){
        $('guest-search-section').hidden=mobile&&visibility.search===false&&visibility.local_files===false;
        $('guest-search-section').classList.toggle('mobile-local-only',mobile&&visibility.search===false);
    }
    if(visibility.favorites===false)$('favorites-panel').hidden=true;
    if(visibility.search===false&&visibility.local_files===false&&$('guest-search-dialog').open)$('guest-search-dialog').close();
    if(displayMode)$('guest-search-section').hidden=visibility.search===false&&visibility.local_files===false;
    $('theme-searches').hidden=visibility.search===false;
}
function renderRoom(){if(!state.room)return;renderQueueHelp();const favoriteHelp=$('favorite-host-help');if(favoriteHelp)favoriteHelp.hidden=!state.host;if(displayMode)$('kiosk-current').textContent='Current guest: '+state.profile.name;$('queue-policy').textContent=state.room.fair_queue?'Your first request each gathering gets a protected turn. Every third pick goes to the oldest waiting request. The next request is locked.':'Votes order waiting requests. The next selected request and songs handed to Spotify stay locked.';$('queue-policy').textContent+=' Extra requests beyond five can yield to other guests.';for(const song of state.queue){if(song.mine&&song.protected&&!announcedRequests.has(song.id)&&!displayMode){announcedRequests.add(song.id);notify(song.name+' is the next protected request. Spotify tracks may still play ahead of it.');}}renderCopy();renderGuestGreeting();$('guest-name').textContent=displayMode?(state.profile.named?'Change your name':'Add your name (optional)'):(state.profile.named?state.profile.name:'Set your name');if(!displayMode&&!document.body.classList.contains('mobile-guest')&&location.pathname!='/host'&&!state.profile.named&&!$('install-dialog').open&&!$('name-dialog').open)askName();renderGatheringDetails(state.room);renderGatheringGuestControls();if(displayMode)renderKioskLayout();const health=state.handoff;const parts=[health.status];if(!document.body.classList.contains('mobile-guest'))parts.push(state.accepting?'Requests open':'Requests paused');if(health.idle)parts.push('Player idle · ready for the next request');else if(!health.player_active)parts.push('No active Spotify player');if(state.host&&health.recovery)parts.push(health.recovery);if(health.stale)parts.push('Playback status is stale');if(health.status==='Needs attention')parts.push(state.host&&location.pathname==='/host'?health.reason:'Requests are waiting for the host to resume playback.');if(state.now&&!state.now.playing&&!health.idle)parts.push('Playback paused');$('playback-health').textContent=parts.join(' · ');$('playback-health').classList.toggle('health-alert',health.stale||health.status==='Needs attention');const upcoming=state.spotify_upcoming;if(!state.background){$('spotify-age').textContent='Background track order will appear when background music resumes.';renderUpcomingTracks([]);}else{$('spotify-age').textContent=upcoming.error?('Spotify queue unavailable: '+upcoming.error):(upcoming.updated?'Updated '+new Date(upcoming.updated*1000).toLocaleTimeString()+' · refreshes about every 30 seconds':'Waiting for Spotify queue snapshot.');if(upcoming.warning)$('spotify-age').textContent+=' · '+upcoming.warning;renderUpcomingTracks(upcoming.items);if(upcoming.updated&&!upcoming.items.length&&!upcoming.error&&!upcoming.warning)$('spotify-tracks').append(el('p','Spotify reports no upcoming tracks.','muted'));}if(state.now?.requested_by)$('now').append(el('p','Requested by '+state.now.requested_by));if(state.now?.playing&&state.background)$('now').append(el('p',location.pathname!=='/host'&&state.guest_controls&&Object.values(state.guest_controls).every(value=>value===false)?'Background music.':'Background music · make a request to join the mix.'));else if(health.idle&&state.now)$('now').append(el('p','Playback finished. The next request will start the music.'));if(state.play_id&&state.now?.playing){const reactions=el('div',undefined,'reactions');const count=state.reactions.reduce((sum,x)=>sum+x.count,0);const playId=state.play_id;const b=el('button',(state.liked?'♥ Liked':'♥ Like this song')+' · '+count,state.liked?'voted':'secondary');b.setAttribute('aria-pressed',String(!!state.liked));b.disabled=!!state.liked;b.onclick=protectedAction(async()=>{await api('/api/react',{reaction:'like',play:playId});await refresh();});reactions.append(b,el('small','Likes appreciate this song; queue upvotes choose what plays next.','muted'));$('now').append(reactions);}if(state.host&&location.pathname==='/host'&&(!configBuilt||configGathering!==state.gathering)){buildHostConfig();configBuilt=true;configGathering=state.gathering;}if(!state.host){configBuilt=false;$('room-host-tools').replaceChildren();}}
function field(grid,label,id,type='text',value=''){const wrap=el('label',label);const input=el(type==='textarea'?'textarea':'input');input.id=id;input.name=id;input.autocomplete='off';if(type!=='textarea')input.type=type;if(type==='number'){input.min='0';input.max='1440';input.step='1';}if(type==='checkbox')input.checked=Boolean(value);else input.value=value;wrap.append(input);grid.append(wrap);return input;}
function gatheringRuleFields(grid,prefix,rules){
    const controls={};
    const fields=[
        ['fair_queue','Fair queue','checkbox','Gives each guest’s first request a protected turn. Every third pick goes to the oldest waiting request.'],
        ['block_explicit','Block explicit or unrated requests','checkbox','Blocks explicit tracks and tracks without a verified rating, including some local files.'],
        ['max_minutes','Maximum request length (minutes)','number','Sets the longest track guests can request. Enter 0 for no limit.'],
        ['repeat_minutes','Repeat cooldown (minutes)','number','Blocks the same track after a recorded request play for this many minutes. Enter 0 to turn it off.'],
        ['waiting_limit','Waiting requests per guest','number','Leave blank to use the player limit or the default of 20.'],
        ['theme','Theme name','text','Shows a theme banner on the Guest Page.'],
        ['theme_searches','Suggested searches (one per line)','textarea','Adds search shortcuts for guests. Guests can still choose other music.'],
    ];
    for(const [key,label,type,help] of fields){
        const value=type==='textarea'?rules[key].join('\n'):rules[key];
        const input=field(grid,label,prefix+key,type,value);
        const hint=el('small',help,'muted');
        hint.id=input.id+'-help';
        input.setAttribute('aria-describedby',hint.id);
        input.parentElement.append(hint);
        if(key==='waiting_limit'){
            input.min=1;
            input.max=1000;
            if(value==null)input.value='';
        }else if(type==='number')input.required=true;
        if(key==='theme')input.maxLength=100;
        controls[key]=input;
    }
    return ()=>Object.fromEntries(fields.map(([key,,type])=>{
        const input=controls[key];
        return [key,type==='checkbox'?input.checked:type==='number'?(key==='waiting_limit'&&!input.value?null:input.valueAsNumber):
            type==='textarea'?input.value.split('\n').map(line=>line.trim()).filter(Boolean):input.value];
    }));
}

function buildHostConfig(){if(typeof clearHostSections==='function')clearHostSections();const root=$('room-host-tools');root.replaceChildren();const details=el('details');details.id='host-room-config-panel';details.append(el('summary','Current gathering rules and theme'));const form=el('form'),grid=el('div',undefined,'config-grid');form.id='host-room-config';form.name='host-room-config';form.autocomplete='off';const r=state.room;
const gathering=state.gathering, readRules=gatheringRuleFields(grid,'current-',r);
const appForm=el('form',undefined,'host-card');appForm.id='host-app-config';const appGrid=el('div',undefined,'config-grid');
field(appGrid,'Stats timezone','cfg-timezone','text',r.timezone);
appForm.append(el('p','Leave a field blank to hide it on the guest page.','muted'));
field(appGrid,'Header tagline','cfg-copy-tagline','text',r.copy.tagline).maxLength=300;
const headlineFields=el('div',undefined,'headline-fields');
appGrid.append(headlineFields);
const mainHeadline=field(headlineFields,'Main headline','cfg-copy-headline','text',r.copy.headline);
mainHeadline.maxLength=300;
addHeadlineAccent(headlineFields,mainHeadline,'cfg-headline-accent',r.headline_accent);
field(appGrid,'Idle welcome headline','cfg-copy-idle_headline','text',r.copy.idle_headline).maxLength=300;
field(appGrid,'Footer tagline','cfg-copy-footer','text',r.copy.footer).maxLength=300;
const roomStatus=el('p',undefined,'muted');
roomStatus.setAttribute('role','status');
form.append(grid,el('p','Rules apply when requesting and when selecting a waiting track. Already handed-off tracks stay protected.','muted'),roomStatus);
bindSettingsAutosave(form,{status:roomStatus,read:()=>({...readRules(),gathering}),
    apply:value=>api('/api/host/gathering-rules',value)});
details.append(form);root.append(details);
const appActions=el('div',undefined,'buttons'), appStatus=el('p',undefined,'muted');
appStatus.setAttribute('role','status');
const reset=el('button','Restore default wording','secondary');
reset.type='button';appActions.append(reset);appForm.append(appGrid,appActions,appStatus);
const appAutosave=bindSettingsAutosave(appForm,{status:appStatus,read:()=>{
    const copy={};
    for(const key of ['tagline','headline','idle_headline','footer'])copy[key]=$('cfg-copy-'+key).value;
    return {copy,headline_accent:$('cfg-headline-accent').value,timezone:$('cfg-timezone').value};
},apply:value=>api('/api/host/config',value),saved:(_result,value)=>{
    if(value.defaults){configBuilt=false;refresh();}
}});
reset.onclick=()=>appAutosave.submit({defaults:true});
root.append(appForm);
const locations=el('details');locations.id='host-locations-panel';locations.append(el('summary','Saved playback locations'));const locGrid=el('div',undefined,'config-grid');field(locGrid,'Location name','location-name');const saveLoc=el('button','Save selected player here','secondary');saveLoc.onclick=protectedAction(async()=>{await api('/api/host/location',{name:$('location-name').value,device:$('devices').value});configBuilt=false;await refresh();});locGrid.append(saveLoc);for(const [name,device]of Object.entries(r.locations)){const b=el('button','Start / move to '+name,'secondary');b.onclick=protectedAction(async()=>{await api('/api/host/start',{device,accepting:$('accepting').checked});settingsDirty=false;await refresh();});const remove=el('button','Remove '+name,'secondary');remove.onclick=protectedAction(async()=>{await api('/api/host/location',{name,remove:true});configBuilt=false;await refresh();});locGrid.append(b,remove);}locations.append(locGrid);root.append(locations);if(typeof mountHostSections==='function')mountHostSections();}
function openStats(topForty=false){
    return protectedAction(async()=>{
        if(topForty)$('stats-view').value='top';
        $('stats-dialog').showModal();
        await loadStats();
    });
}
$('open-stats').onclick=openStats();
$('open-top-forty').onclick=openStats(true);$('close-stats').onclick=()=>$('stats-dialog').close();$('stats-period').onchange=protectedAction(loadStats);$('stats-view').onchange=protectedAction(loadStats);
async function loadStats(){let period=$('stats-period').value;const view=$('stats-view').value;if(view==='trending')period='week';if(view==='anthem')period='month';statsData=await api('/api/stats?period='+period);const root=$('stats-content');root.replaceChildren();if(view==='recap'){root.append(el('h2',statsData.recap.plays+' counted plays'),el('p',statsData.recap.guests+' requesting guests · '+statsData.recap.reactions+' likes'));if(statsData.top[0])root.append(el('p','Most played: '+statsData.top[0].name));if(statsData.votes[0])root.append(el('p','Crowd favorite: '+statsData.votes[0].name));}else if(view==='users'){const sort=el('select');sort.setAttribute('aria-label','Rank top users by');for(const [value,label]of [['plays','Songs played'],['votes','Additional votes received']]){const o=el('option',label);o.value=value;sort.append(o);}root.append(sort);const list=el('div');root.append(list);const show=()=>{list.replaceChildren();for(const user of [...statsData.users].sort((a,b)=>b[sort.value]-a[sort.value]||a.name.localeCompare(b.name)).slice(0,40))list.append(el('p',user.name+' · '+user.plays+' plays · '+user.votes+' additional votes'));};sort.onchange=show;show();root.append(el('p','Same provided names are combined. Unnamed guests are excluded.','muted'));}else{let items=statsData[view]||[];if(view==='trending')items=statsData.votes;if(view==='anthem')items=statsData.top.slice(0,1);if(view==='discovery')root.append(el('p','Most additional support for a played request with no earlier counted play in recorded history.','muted'));if(view==='trending')root.append(el('p','Most supported tracks in the last 7 days, ranked by additional votes.','muted'));for(const song of items){const row=el('div',undefined,'song');const text=info(song,true);if(song.requested_by)text.append(el('small','Requested by '+song.requested_by));if(song.started)text.append(el('small',new Date(song.started*1000).toLocaleString()+' · '+song.outcome+(song.qualified?' · counted play':' · not yet counted')));if(song.requested)text.append(el('small',new Date(song.requested*1000).toLocaleString()+' · '+song.state));row.append(cover(song),text);const canFavorite=state.host&&song.favorite_eligible;const counts=canFavorite?text:row;if(song.supporters!==undefined)counts.append(el('span',song.supporters+' different supporters','stats-count'));if(song.plays!==undefined)counts.append(el('span',song.plays+' plays','stats-count'));if(song.votes!==undefined)counts.append(el('span',song.votes+(view==='mine'?' total votes':' additional votes'),'stats-count'));const actions=trackActions(song,song.requestable,canFavorite);if(actions)row.append(actions);root.append(row);}updateRequestButtons();if(!items.length)root.append(el('p','No recorded activity for this view yet.','muted'));}if(statsData.truncated)root.append(el('p','This view is limited to the latest 5,000 playback observations.','muted'));}
$('export-history').onclick=()=>{if(!statsData)return;const text=statsData.recent.map(s=>new Date(s.started*1000).toISOString()+' | '+s.name+' | '+s.artists+' | '+s.requested_by+' | '+s.outcome).join('\n');const url=URL.createObjectURL(new Blob([text],{type:'text/plain'}));const a=el('a');a.href=url;a.download='unicorntunes-play-history.txt';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};

$('copy-recap').onclick=protectedAction(async()=>{if(!statsData)return;const d=statsData;await navigator.clipboard.writeText('UnicornTunes · '+$('stats-period').selectedOptions[0].textContent+'\n'+d.recap.plays+' counted plays · '+d.recap.guests+' requesting guests\n'+(d.top[0]?'Most played: '+d.top[0].name+' — '+d.top[0].artists+'\n':'')+(d.votes[0]?'Crowd favorite: '+d.votes[0].name+'\n':''));notify('Recap copied.');});
