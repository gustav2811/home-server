// Klingbiel TV: editorial theme and home-page billboard for Jellyfin's web client.
//
// Injected by the JavaScript Injector plugin for signed-in users (install-home.py). Runs in the
// browser and in the official Android app (both use the web client), including Jellyfin's TV
// layout on the Hisense. Read-only: it only reads items the signed-in user can already see.
//
// - Theme: warm dark "cinema programme" look, serif section titles, larger cards.
// - Billboard: a rotating hero at the top of Home with backdrop, title logo and a short hook,
//   built from the viewer's own "Picked for You" playlist (written nightly by the curator),
//   falling back to the newest curator shelf, then to the newest films.
//
// ROLLOUT is filled in by install-home.py: "all", or a list of user ids (testing).
// See docs/family-tv-client-plan.md, Part 3.
(function () {
    'use strict';
    if (window.__klingbielHome) return;
    window.__klingbielHome = true;

    const ROLLOUT = '__ROLLOUT__';
    // Users who get the whole event now, before its dates (review). Filled in by install-home.py --event-early.
    const EARLY = '__EARLY__';
    const PICKS = 'Picked for You';
    const SLIDES = 7;
    const ROTATE_MS = 9000;

    // ---------------------------------------------------------------- the Harry Potter event
    // HBO's Harry Potter: episodes 1-2 on 25 Dec 2026 07:00 SAST (Sonarr), weekly to the finale on 7 Feb.
    // Countdown until launch; Hogwarts look in the viewer's house colours from 24 Dec; the series takes
    // over the billboard once it is on the server. Everything switches itself off after the finale.
    const EVENT = {
        key: 'hp2026',
        seriesTmdb: '224377',
        films: 'Harry Potter',                         // the films collection (and its home row title)
        countdownFrom: Date.UTC(2026, 11, 10),
        launch: Date.UTC(2026, 11, 25, 5, 0),          // 07:00 SAST
        themeFrom: Date.UTC(2026, 11, 23, 22, 0),      // 24 Dec 00:00 SAST
        snowFrom: Date.UTC(2026, 11, 23, 22, 0),
        snowUntil: Date.UTC(2026, 11, 26, 22, 0),      // through Boxing Day
        until: Date.UTC(2027, 1, 7, 22, 0),            // end of finale day, SAST
        // HBO key art for the countdown, served by the public edge (edge/fetch-event-art.sh; not in the repo).
        // Absolute, so it also loads when Jellyfin is opened on the tailnet address, which bypasses the edge.
        art: { backdrop: 'https://tv.klingbiel.org/tv/event/hp-backdrop.jpg', logo: 'https://tv.klingbiel.org/tv/event/hp-logo.png' },
    };
    const HOUSES = [
        { name: 'Gryffindor', accent: '#e3b341', ink: '#1d0b06', deep: '#6e1a1a', motto: 'Their daring, nerve and chivalry set Gryffindors apart.' },
        { name: 'Slytherin', accent: '#8ccf9c', ink: '#06140c', deep: '#16432c', motto: 'Those cunning folk use any means to achieve their ends.' },
        { name: 'Ravenclaw', accent: '#8fb0ee', ink: '#070d22', deep: '#1c2b5e', motto: 'Wit beyond measure is man’s greatest treasure.' },
        { name: 'Hufflepuff', accent: '#f0c93d', ink: '#1a1405', deep: '#4a3a10', motto: 'Just and loyal, patient, true and unafraid of toil.' },
    ];

    // `localStorage['kt-now'] = '2026-12-25T09:00:00+02:00'` previews another moment (testing only).
    function now() {
        try {
            const o = window.localStorage.getItem('kt-now');
            const t = o ? Date.parse(o) : NaN;
            if (!isNaN(t)) return t;
        } catch (e) { /* storage blocked */ }
        return Date.now();
    }
    function between(a, b) { const t = now(); return t >= a && t < b; }
    function houseFor(uid) {
        let h = 7;
        for (const ch of uid.replace(/-/g, '').toLowerCase()) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
        return HOUSES[h % HOUSES.length];
    }
    function store(k, v) {
        try { if (v === undefined) return window.localStorage.getItem(k); window.localStorage.setItem(k, v); }
        catch (e) { /* storage blocked */ }
        return null;
    }
    const reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    function api() { return window.ApiClient || null; }
    function userId() { const a = api(); return a && a.getCurrentUserId && a.getCurrentUserId(); }

    function enabledFor(uid) {
        if (!uid) return false;
        if (ROLLOUT === 'all') return true;
        try { return JSON.parse(ROLLOUT).map(x => x.replace(/-/g, '').toLowerCase()).includes(uid.replace(/-/g, '').toLowerCase()); }
        catch (e) { return false; }
    }

    // ---------------------------------------------------------------- theme
    const CSS = `
:root {
  --kt-bg: #12100e; --kt-bg-2: #1b1815; --kt-surface: #23201c; --kt-line: #34302a;
  --kt-text: #efe7da; --kt-muted: #a99f90; --kt-accent: #d6a656; --kt-accent-ink: #1a1408;
  --kt-serif: "Iowan Old Style", "Palatino Linotype", Palatino, "Book Antiqua", Georgia, serif;
  --kt-radius: 8px;
}
html.kt-theme body, html.kt-theme .backgroundContainer, html.kt-theme .mainAnimatedPage,
html.kt-theme .skinBody { background-color: var(--kt-bg) !important; color: var(--kt-text); }
html.kt-theme .backgroundContainer.withBackdrop { background-color: rgba(18,16,14,.86) !important; }
html.kt-theme .skinHeader:not(.semiTransparent) { background-color: rgba(18,16,14,.92) !important;
  -webkit-backdrop-filter: blur(10px); backdrop-filter: blur(10px); }
html.kt-theme .mainDrawer { background-color: var(--kt-bg-2) !important; }

/* Section titles: a small-caps kicker feel with a serif headline. */
html.kt-theme .sectionTitle, html.kt-theme .sectionTitle-cards {
  font-family: var(--kt-serif) !important; font-weight: 600 !important; letter-spacing: .2px;
  font-size: 1.55em !important; color: var(--kt-text) !important; }
html.kt-theme .sectionTitleContainer { margin-bottom: .35em !important; }
html.kt-theme .sectionTitleContainer .sectionTitle::after { content: ""; display: block; width: 2.2em;
  height: 2px; margin-top: .3em; background: var(--kt-accent); opacity: .85; border-radius: 2px; }

/* Cards: softer corners, depth, warm focus ring (keyboard, remote and hover). */
html.kt-theme .cardContent, html.kt-theme .cardImageContainer, html.kt-theme .cardBox .cardScalable {
  border-radius: var(--kt-radius) !important; }
html.kt-theme .cardScalable { box-shadow: 0 6px 18px rgba(0,0,0,.45); transition: transform .18s ease, box-shadow .18s ease; }
html.kt-theme .card:focus .cardScalable, html.kt-theme .card:hover .cardScalable {
  transform: translateY(-2px); box-shadow: 0 0 0 3px var(--kt-accent), 0 10px 24px rgba(0,0,0,.6) !important; }
html.kt-theme .card:focus .cardBox { transform: none !important; }
html.kt-theme .cardText-first { color: var(--kt-text) !important; }
html.kt-theme .cardText-secondary { color: var(--kt-muted) !important; }

/* Buttons and accents. */
html.kt-theme .button-submit, html.kt-theme .btnPlay.detailButton {
  background: var(--kt-accent) !important; color: var(--kt-accent-ink) !important; }
html.kt-theme .itemProgressBarForeground, html.kt-theme .playedIndicator, html.kt-theme .countIndicator {
  background-color: var(--kt-accent) !important; }
html.kt-theme .playedIndicator, html.kt-theme .countIndicator { color: var(--kt-accent-ink) !important; }
html.kt-theme .emby-tab-button-active, html.kt-theme .emby-tab-button.emby-button-focusactive { color: var(--kt-accent) !important; }
html.kt-theme .nameContainer .itemName { font-family: var(--kt-serif) !important; font-weight: 600 !important; }

/* Billboard. */
.kt-billboard { position: relative; margin: 0 0 1.6em; min-height: calc(clamp(300px, 56vh, 640px) + var(--kt-tuck, 0px));
  border-radius: 0 0 var(--kt-radius) var(--kt-radius); overflow: hidden; background: var(--kt-bg-2);
  color: var(--kt-text); isolation: isolate; }
/* The billboard runs up under the header, Netflix-style; the header fades to see-through over it. */
html.kt-theme.kt-over-billboard .skinHeader:not(.semiTransparent) {
  background: linear-gradient(180deg, rgba(18,16,14,.88) 0%, rgba(18,16,14,.35) 70%, rgba(18,16,14,0) 100%) !important;
  -webkit-backdrop-filter: none; backdrop-filter: none; box-shadow: none !important; transition: background .25s ease; }
.kt-slide { position: absolute; inset: 0; opacity: 0; transition: opacity .9s ease; }
.kt-slide.is-active { opacity: 1; z-index: 1; }
.kt-slide-bg { position: absolute; inset: 0; background-size: cover; background-position: center 22%; transform: scale(1.02); }
.kt-slide.is-active .kt-slide-bg { animation: kt-drift 14s ease-out both; }
@keyframes kt-drift { from { transform: scale(1.08); } to { transform: scale(1.02); } }
.kt-slide::after { content: ""; position: absolute; inset: 0;
  background: linear-gradient(90deg, rgba(18,16,14,.96) 0%, rgba(18,16,14,.75) 34%, rgba(18,16,14,.12) 70%),
              linear-gradient(0deg, var(--kt-bg) 0%, rgba(18,16,14,0) 38%); }
.kt-copy { position: absolute; z-index: 2; left: clamp(16px, 4.5vw, 72px); bottom: clamp(28px, 9vh, 96px);
  width: min(560px, 82vw); }
.kt-kicker { font: 600 .78em/1.2 system-ui, sans-serif; letter-spacing: .16em; text-transform: uppercase;
  color: var(--kt-accent); margin: 0 0 .9em; }
.kt-logo { display: block; max-width: min(440px, 70vw); max-height: 150px; margin: 0 0 .7em;
  filter: drop-shadow(0 2px 10px rgba(0,0,0,.6)); }
.kt-title { font-family: var(--kt-serif); font-weight: 600; font-size: clamp(1.9em, 4.2vw, 3.3em); line-height: 1.04; margin: 0 0 .35em; }
.kt-meta { color: var(--kt-muted); font-size: .95em; margin: 0 0 .7em; }
.kt-meta span + span::before { content: "·"; margin: 0 .5em; }
.kt-hook { font-size: 1.05em; line-height: 1.45; margin: 0 0 1.2em; color: #ddd3c4;
  display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
.kt-actions { display: flex; gap: .7em; flex-wrap: wrap; }
.kt-btn { display: inline-flex; align-items: center; gap: .45em; border: 0; cursor: pointer;
  font: 600 1em/1 system-ui, sans-serif; padding: .8em 1.4em; border-radius: 6px; }
.kt-btn-play { background: var(--kt-accent); color: var(--kt-accent-ink); }
.kt-btn-info { background: rgba(239,231,218,.14); color: var(--kt-text); }
.kt-btn:focus, .kt-btn:hover { outline: none; box-shadow: 0 0 0 3px var(--kt-text); }
.kt-dots { position: absolute; z-index: 3; right: clamp(16px, 4.5vw, 72px); bottom: clamp(28px, 9vh, 96px); display: flex; gap: 8px; }
.kt-dot { width: 26px; height: 4px; border-radius: 2px; border: 0; padding: 0; background: rgba(239,231,218,.3); cursor: pointer; }
.kt-dot.is-active { background: var(--kt-accent); }
@media (max-width: 600px) {
  .kt-billboard { min-height: calc(62vh + var(--kt-tuck, 0px)); }
  .kt-slide::after { background: linear-gradient(0deg, var(--kt-bg) 8%, rgba(18,16,14,.55) 55%, rgba(18,16,14,.1) 100%); }
  .kt-copy { bottom: 44px; } .kt-dots { left: 16px; right: auto; bottom: 18px; }
}
@media (prefers-reduced-motion: reduce) { .kt-slide { transition: none; } .kt-slide.is-active .kt-slide-bg { animation: none; } }

/* Top 10 rows: a big rank numeral beside each poster, the collection's own order. */
html.kt-theme .kt-top10 .itemsContainer { counter-reset: kt-rank; }
html.kt-theme .kt-top10 .card { counter-increment: kt-rank; }
html.kt-theme .kt-top10 .card:nth-child(n+11) { display: none; }
html.kt-theme .kt-top10 .cardBox { position: relative; padding-left: 34% !important; }
html.kt-theme .kt-top10 .cardBox::before { content: counter(kt-rank); position: absolute; left: -2%; bottom: 14%;
  font: 700 clamp(4.5em, 9vw, 8.5em)/.8 var(--kt-serif); letter-spacing: -.06em; color: var(--kt-bg);
  -webkit-text-stroke: 3px var(--kt-accent); text-shadow: 0 4px 18px rgba(0,0,0,.6); z-index: 0; pointer-events: none; }
html.kt-theme .kt-top10 .card:nth-child(10) .cardBox::before { letter-spacing: -.12em; left: -6%; }
html.kt-theme .kt-top10 .cardScalable { z-index: 1; }
html.kt-theme .kt-top10 .cardFooter { padding-left: 0; }

/* ----- Harry Potter event: house colours (set as variables by the script), Wizarding World row ----- */
html.kt-event body, html.kt-event .backgroundContainer, html.kt-event .skinBody {
  background-image: radial-gradient(120% 60% at 50% -10%, var(--kt-house-deep) 0%, rgba(0,0,0,0) 60%) !important;
  background-attachment: fixed !important; }
html.kt-event .sectionTitleContainer .sectionTitle::after { width: 3em;
  background: linear-gradient(90deg, var(--kt-accent), rgba(255,255,255,0)); }
.kt-wizard { order: -1 !important; }
.kt-wizard .sectionTitle { letter-spacing: .5px; }
.kt-wizard .sectionTitle::before { content: "\\2726  "; color: var(--kt-accent); }

/* Countdown slide. */
.kt-countdown { display: flex; gap: .55em; margin: .2em 0 1.1em; }
.kt-count { min-width: 3.4em; padding: .45em .5em .4em; text-align: center; border-radius: 6px;
  background: rgba(239,231,218,.08); border: 1px solid rgba(239,231,218,.14); }
.kt-count b { display: block; font: 600 1.9em/1 var(--kt-serif); color: var(--kt-text); font-variant-numeric: tabular-nums; }
.kt-count span { font: 600 .66em/1.6 system-ui, sans-serif; letter-spacing: .14em; text-transform: uppercase; color: var(--kt-muted); }
.kt-slide-event .kt-logo { max-height: clamp(70px, 13vh, 120px); }
.kt-sub { font-family: var(--kt-serif); font-style: italic; font-size: 1.15em; color: #e6dccb; margin: 0 0 .9em; }

/* Sorting Hat reveal. */
.kt-sorting { position: fixed; inset: 0; z-index: 99999; display: grid; place-items: center;
  background: radial-gradient(circle at 50% 40%, rgba(18,16,14,.75), rgba(5,4,3,.94)); animation: kt-fade .5s ease both; }
.kt-sorting-card { text-align: center; max-width: min(560px, 88vw); padding: 2.2em 2em; border-radius: 14px;
  background: linear-gradient(160deg, var(--kt-house-deep), #141110 70%); border: 1px solid rgba(239,231,218,.16);
  box-shadow: 0 30px 80px rgba(0,0,0,.6); color: var(--kt-text); }
.kt-sorting-card p { margin: 0 0 .6em; color: var(--kt-muted); font: 600 .78em/1.4 system-ui, sans-serif; letter-spacing: .18em; text-transform: uppercase; }
.kt-sorting-card h2 { margin: .1em 0 .3em; font: 600 clamp(2.4em, 7vw, 4em)/1 var(--kt-serif); color: var(--kt-accent);
  animation: kt-rise .9s .35s cubic-bezier(.2,.8,.2,1) both; }
.kt-sorting-card em { display: block; font-family: var(--kt-serif); font-size: 1.1em; color: #e6dccb; margin-bottom: 1.4em; }
@keyframes kt-fade { from { opacity: 0; } }
@keyframes kt-rise { from { opacity: 0; transform: translateY(14px) scale(.96); } }

/* Golden Snitch. */
.kt-snitch { position: absolute; z-index: 4; top: 30%; left: -60px; width: 46px; height: 24px; padding: 0; border: 0;
  background: none; cursor: pointer; animation: kt-snitch-fly 7.5s cubic-bezier(.45,.05,.55,.95) forwards; }
.kt-snitch::before { content: ""; position: absolute; left: 15px; top: 4px; width: 16px; height: 16px; border-radius: 50%;
  background: radial-gradient(circle at 35% 30%, #fff3b0, #e3b341 45%, #9a6d12); box-shadow: 0 0 14px rgba(255,214,102,.8); }
.kt-snitch i { position: absolute; top: 2px; width: 18px; height: 10px; border-radius: 60% 40% 60% 40%;
  background: rgba(255,255,255,.75); animation: kt-flap .09s ease-in-out infinite alternate; }
.kt-snitch i:first-child { left: 0; transform-origin: right center; }
.kt-snitch i:last-child { right: 0; transform-origin: left center; }
.kt-snitch:focus { outline: 2px solid var(--kt-accent); outline-offset: 6px; border-radius: 50%; }
@keyframes kt-flap { from { transform: scaleY(1) rotate(-14deg); } to { transform: scaleY(.35) rotate(10deg); } }
@keyframes kt-snitch-fly {
  0% { left: -60px; top: 34%; } 18% { top: 18%; } 33% { left: 38%; top: 46%; } 46% { left: 44%; top: 30%; }
  60% { left: 62%; top: 52%; } 78% { top: 20%; } 100% { left: 110%; top: 36%; } }
.kt-toast { position: fixed; z-index: 99998; left: 50%; bottom: 8vh; transform: translateX(-50%); padding: .8em 1.3em;
  border-radius: 8px; background: #1b1815; border: 1px solid var(--kt-accent); color: var(--kt-text);
  font: 600 1em/1.3 system-ui, sans-serif; box-shadow: 0 14px 40px rgba(0,0,0,.6); animation: kt-fade .3s ease both; }

/* Snow over the billboard (24-26 Dec). */
.kt-snow { position: absolute; inset: 0; z-index: 3; pointer-events: none; overflow: hidden; }
.kt-snow i { position: absolute; top: -10px; width: var(--s); height: var(--s); border-radius: 50%; background: rgba(255,255,255,.85);
  left: var(--x); opacity: .8; animation: kt-fall var(--d) linear var(--delay) infinite; }
@keyframes kt-fall { to { transform: translate3d(var(--drift), 110vh, 0); } }

/* Lumos: a wand-light spotlight (type "lumos"; "nox" to end). */
html.kt-lumos::after { content: ""; position: fixed; inset: 0; z-index: 99990; pointer-events: none;
  background: radial-gradient(circle 220px at var(--kt-lx, 50%) var(--kt-ly, 40%), rgba(255,244,214,.10) 0%, rgba(0,0,0,0) 55%, rgba(4,3,2,.86) 80%); }
@media (prefers-reduced-motion: reduce) { .kt-snow, .kt-snitch { display: none !important; } }
`;

    function applyTheme() {
        if (!document.getElementById('kt-theme')) {
            const style = document.createElement('style');
            style.id = 'kt-theme';
            style.textContent = CSS;
            document.head.appendChild(style);
        }
        document.documentElement.classList.add('kt-theme');
    }

    // ---------------------------------------------------------------- data
    const FIELDS = 'Overview,Genres,ProductionYear,OfficialRating,RunTimeTicks,Taglines';
    const IMAGES = '&ImageTypeLimit=1&EnableImageTypes=Backdrop,Logo,Primary';

    async function getJSON(path) {
        const a = api();
        return a.getJSON(a.getUrl(path));
    }

    function usable(items) {
        return (items || []).filter(i => i.BackdropImageTags && i.BackdropImageTags.length && !(i.UserData && i.UserData.Played));
    }

    async function picks(uid) {
        const lists = await getJSON(`Users/${uid}/Items?IncludeItemTypes=Playlist&Recursive=true&Fields=DateCreated`);
        const mine = (lists.Items || []).filter(p => p.Name === PICKS);
        if (!mine.length) return [];
        const res = await getJSON(`Playlists/${mine[0].Id}/Items?UserId=${uid}&Fields=${FIELDS}${IMAGES}&Limit=200`);
        // A series in a playlist comes back as its episodes: fold them back into the series, keeping pick order.
        const order = [], seen = new Set();
        for (const i of res.Items || []) {
            const id = i.Type === 'Episode' && i.SeriesId ? i.SeriesId : i.Id;
            if (!seen.has(id)) { seen.add(id); order.push(id); }
        }
        const fetched = order.length
            ? await getJSON(`Users/${uid}/Items?Ids=${order.slice(0, 24).join(',')}&Fields=${FIELDS}${IMAGES}`) : { Items: [] };
        const byId = new Map((fetched.Items || []).map(i => [i.Id, i]));
        const items = order.slice(0, 24).map(id => byId.get(id)).filter(Boolean);
        return usable(items).map(i => ({ item: i, kicker: 'Picked for you' }));
    }

    async function newestShelf(uid) {
        const sets = await getJSON(`Users/${uid}/Items?IncludeItemTypes=BoxSet&Recursive=true&SortBy=DateCreated&SortOrder=Descending&Limit=6`);
        for (const set of sets.Items || []) {
            const res = await getJSON(`Users/${uid}/Items?ParentId=${set.Id}&Fields=${FIELDS}${IMAGES}&Limit=24`);
            const items = usable(res.Items);
            if (items.length >= 2) return items.map(i => ({ item: i, kicker: `From the shelf · ${set.Name}` }));
        }
        return [];
    }

    async function newest(uid) {
        const res = await getJSON(`Users/${uid}/Items?IncludeItemTypes=Movie&Recursive=true&SortBy=DateCreated&SortOrder=Descending&Fields=${FIELDS}${IMAGES}&Limit=20`);
        return usable(res.Items).map(i => ({ item: i, kicker: 'New on Klingbiel TV' }));
    }

    // Series: the ones with new episodes first, then the house's Top 10 Series.
    async function newEpisodes(uid) {
        const res = await getJSON(`Users/${uid}/Items?IncludeItemTypes=Series&Recursive=true&SortBy=DateLastContentAdded&SortOrder=Descending&Fields=${FIELDS},DateLastContentAdded${IMAGES}&Limit=10`);
        const fresh = (res.Items || []).filter(i => now() - Date.parse(i.DateLastContentAdded || 0) < 21 * 86400000);
        return usable(fresh).map(i => ({ item: i, kicker: 'New episodes' }));
    }

    async function topSeries(uid) {
        const sets = await getJSON(`Users/${uid}/Items?IncludeItemTypes=BoxSet&Recursive=true&SearchTerm=${encodeURIComponent('Top 10 Series')}`);
        const set = (sets.Items || []).find(s => s.Name === 'Top 10 Series');
        if (!set) return [];
        const res = await getJSON(`Users/${uid}/Items?ParentId=${set.Id}&Fields=${FIELDS}${IMAGES}&Limit=10`);
        return (res.Items || []).map((i, n) => ({ item: i, kicker: `No. ${n + 1} in the house this month` }))
            .filter(s => usable([s.item]).length);
    }

    async function gather(sources, uid) {
        const out = [];
        for (const source of sources) {
            try { out.push(...await source(uid)); } catch (e) { /* one source failing is fine */ }
        }
        return out;
    }

    async function slidesFor(uid) {
        // Alternate a series with a film, so shows get as much of the billboard as films do.
        const [films, series] = await Promise.all([gather([picks, newestShelf, newest], uid), gather([newEpisodes, topSeries], uid)]);
        const seen = new Set(), out = [];
        const take = list => {
            while (list.length) {
                const s = list.shift();
                if (s.item.Type !== 'Movie' && s.item.Type !== 'Series') continue;
                if (seen.has(s.item.Id)) continue;
                seen.add(s.item.Id);
                out.push(s);
                return true;
            }
            return false;
        };
        const seriesFirst = series.length && series[0].kicker === 'New episodes';
        while (out.length < SLIDES && (films.length || series.length)) {
            if (seriesFirst) { take(series); if (out.length < SLIDES) take(films); }
            else { take(films); if (out.length < SLIDES) take(series); }
        }
        return out;
    }

    // ----- event slides: a countdown before launch, then the series itself -----
    async function eventSlides(uid) {
        if (!between(EVENT.countdownFrom, EVENT.until)) return [];
        const found = await getJSON(`Users/${uid}/Items?IncludeItemTypes=Series&Recursive=true&SearchTerm=${encodeURIComponent('Harry Potter')}&Fields=${FIELDS},ProviderIds${IMAGES}`);
        const series = (found.Items || []).find(i => String((i.ProviderIds || {}).Tmdb) === EVENT.seriesTmdb);
        if (series && (series.BackdropImageTags || []).length && now() >= EVENT.launch) {
            let kicker = 'The HBO series · now on Klingbiel TV';
            try {
                const eps = await getJSON(`Shows/${series.Id}/Episodes?UserId=${uid}&Fields=PremiereDate`);
                const aired = (eps.Items || []).filter(e => e.LocationType !== 'Virtual' && Date.parse(e.PremiereDate || 0) <= now())
                    .sort((a, b) => Date.parse(b.PremiereDate) - Date.parse(a.PremiereDate));
                const latest = aired[0];
                if (latest && now() - Date.parse(latest.PremiereDate) < 3.5 * 86400000) {
                    kicker = latest.IndexNumber <= 2 && latest.ParentIndexNumber === 1
                        ? 'New series · episodes 1 & 2 now on Klingbiel TV'
                        : `New episode · ${latest.IndexNumber}. ${latest.Name}`;
                }
            } catch (e) { /* keep the default line */ }
            return [{ item: series, kicker }];
        }
        if (now() >= EVENT.launch + 2 * 86400000) return [];   // launched but never arrived: stop teasing
        const sets = await getJSON(`Users/${uid}/Items?IncludeItemTypes=BoxSet&Recursive=true&SearchTerm=${encodeURIComponent(EVENT.films)}`);
        const set = (sets.Items || []).find(s => s.Name === EVENT.films);
        if (!set) return [];
        const films = await getJSON(`Users/${uid}/Items?ParentId=${set.Id}&SortBy=PremiereDate&Fields=${FIELDS}${IMAGES}`);
        const first = (films.Items || []).find(i => (i.BackdropImageTags || []).length);
        return first ? [{ countdown: true, item: first, set }] : [];
    }

    // ---------------------------------------------------------------- billboard
    function img(item, type, width) {
        const a = api();
        const tag = type === 'Backdrop' ? item.BackdropImageTags[0] : (item.ImageTags || {})[type];
        if (!tag) return null;
        return a.getScaledImageUrl(item.Id, { type, maxWidth: width, tag, quality: 85 });
    }

    function detailsHash(item) {
        return `#/details?id=${encodeURIComponent(item.Id)}&serverId=${encodeURIComponent(api().serverId())}`;
    }

    function el(tag, cls, text) {
        const n = document.createElement(tag);
        if (cls) n.className = cls;
        if (text != null) n.textContent = text;
        return n;
    }

    function runtime(ticks) {
        if (!ticks) return null;
        const m = Math.round(ticks / 600000000);
        return m >= 60 ? `${Math.floor(m / 60)}h ${m % 60}m` : `${m}m`;
    }

    function hook(item) {
        return (item.Taglines && item.Taglines[0]) || item.Overview || '';
    }

    function playFromDetails() {
        // The details page owns playback (resume prompts, versions, tracks). Press its Play button
        // once it appears, so "Play" here behaves exactly like Play there.
        const started = Date.now();
        const timer = setInterval(() => {
            const btn = document.querySelector('.itemDetailPage:not(.hide) .btnPlay:not(.hide)');
            if (btn) { clearInterval(timer); btn.click(); }
            else if (Date.now() - started > 6000) clearInterval(timer);
        }, 150);
    }

    function buildCountdownSlide(s) {
        const slide = el('div', 'kt-slide kt-slide-event');
        const bg = el('div', 'kt-slide-bg');
        // HBO's art on top; the first film's backdrop underneath shows if the art can't load.
        bg.style.backgroundImage = `url("${EVENT.art.backdrop}"), url("${img(s.item, 'Backdrop', 1920)}")`;
        bg.style.backgroundPosition = '62% 30%';
        slide.appendChild(bg);
        const copy = el('div', 'kt-copy');
        copy.appendChild(el('p', 'kt-kicker', 'Coming to Klingbiel TV · Christmas morning'));
        const logo = el('img', 'kt-logo');
        logo.alt = 'Harry Potter and the Philosopher’s Stone, an HBO Original';
        logo.src = EVENT.art.logo;
        logo.addEventListener('error', () => logo.replaceWith(el('h2', 'kt-title', 'Harry Potter')));
        copy.appendChild(logo);
        copy.appendChild(el('p', 'kt-sub', 'The HBO series. Episodes 1 & 2 on Christmas morning, then a new one every Sunday.'));
        const clock = el('div', 'kt-countdown');
        clock.setAttribute('aria-live', 'off');
        const parts = ['days', 'hours', 'min'].map(label => {
            const box = el('div', 'kt-count');
            const n = el('b', null, '0');
            box.appendChild(n);
            box.appendChild(el('span', null, label));
            clock.appendChild(box);
            return n;
        });
        const tick = () => {
            const left = Math.max(0, EVENT.launch - now());
            if (!left) {
                clock.replaceChildren(el('p', 'kt-sub', 'It’s here. Episode 1 is on its way to the server this morning.'));
                return false;
            }
            const m = Math.floor(left / 60000);
            parts[0].textContent = String(Math.floor(m / 1440));
            parts[1].textContent = String(Math.floor(m / 60) % 24).padStart(2, '0');
            parts[2].textContent = String(m % 60).padStart(2, '0');
            return true;
        };
        if (tick()) {
            const t = setInterval(() => { if (!slide.isConnected || !tick()) clearInterval(t); }, 15000);
        }
        copy.appendChild(clock);
        const actions = el('div', 'kt-actions');
        const play = el('button', 'kt-btn kt-btn-play focusable', '▶  Start with the first film');
        const all = el('button', 'kt-btn kt-btn-info focusable', 'All the films');
        play.type = all.type = 'button';
        play.addEventListener('click', () => { window.location.hash = detailsHash(s.item); playFromDetails(); });
        all.addEventListener('click', () => { window.location.hash = detailsHash(s.set); });
        actions.appendChild(play);
        actions.appendChild(all);
        copy.appendChild(actions);
        slide.appendChild(copy);
        return slide;
    }

    function buildSlide(s) {
        if (s.countdown) return buildCountdownSlide(s);
        const item = s.item;
        const slide = el('div', 'kt-slide');
        const bg = el('div', 'kt-slide-bg');
        bg.style.backgroundImage = `url("${img(item, 'Backdrop', 1920)}")`;
        slide.appendChild(bg);

        const copy = el('div', 'kt-copy');
        copy.appendChild(el('p', 'kt-kicker', s.kicker));
        const logo = img(item, 'Logo', 880);
        if (logo) {
            const l = el('img', 'kt-logo');
            l.alt = item.Name;
            l.src = logo;
            copy.appendChild(l);
        } else {
            copy.appendChild(el('h2', 'kt-title', item.Name));
        }
        const meta = el('p', 'kt-meta');
        [item.ProductionYear, item.OfficialRating, runtime(item.RunTimeTicks), (item.Genres || []).slice(0, 2).join(', ')]
            .filter(Boolean).forEach(v => meta.appendChild(el('span', null, String(v))));
        copy.appendChild(meta);
        const text = hook(item);
        if (text) copy.appendChild(el('p', 'kt-hook', text));

        const actions = el('div', 'kt-actions');
        const play = el('button', 'kt-btn kt-btn-play focusable', '▶  Play');
        const info = el('button', 'kt-btn kt-btn-info focusable', 'More info');
        play.type = info.type = 'button';
        play.addEventListener('click', () => { window.location.hash = detailsHash(item); playFromDetails(); });
        info.addEventListener('click', () => { window.location.hash = detailsHash(item); });
        actions.appendChild(play);
        actions.appendChild(info);
        copy.appendChild(actions);
        slide.appendChild(copy);
        return slide;
    }

    function buildBillboard(slides) {
        const root = el('section', 'kt-billboard');
        root.setAttribute('aria-roledescription', 'carousel');
        root.setAttribute('aria-label', 'Featured');
        const nodes = slides.map(buildSlide);
        nodes.forEach(n => root.appendChild(n));
        const dots = el('div', 'kt-dots');
        let index = 0;
        let paused = false;
        const show = i => {
            index = (i + nodes.length) % nodes.length;
            nodes.forEach((n, k) => {
                n.classList.toggle('is-active', k === index);
                n.setAttribute('aria-hidden', k === index ? 'false' : 'true');
                n.querySelectorAll('button').forEach(b => { b.tabIndex = k === index ? 0 : -1; });
            });
            Array.from(dots.children).forEach((d, k) => d.classList.toggle('is-active', k === index));
        };
        if (nodes.length > 1) {
            nodes.forEach((n, k) => {
                const d = el('button', 'kt-dot');
                d.type = 'button';
                d.tabIndex = -1;
                d.setAttribute('aria-label', `Slide ${k + 1}`);
                d.addEventListener('click', () => show(k));
                dots.appendChild(d);
            });
            root.appendChild(dots);
        }
        root.addEventListener('mouseenter', () => { paused = true; });
        root.addEventListener('mouseleave', () => { paused = false; });
        root.addEventListener('focusin', () => { paused = true; });
        root.addEventListener('focusout', () => { paused = false; });
        show(0);
        if (!reduceMotion && nodes.length > 1) {
            root._timer = setInterval(() => {
                if (!root.isConnected) { clearInterval(root._timer); return; }
                if (!paused && !document.hidden) show(index + 1);
            }, ROTATE_MS);
        }
        return root;
    }

    // Pull the billboard up so it starts at the very top of the window, behind the header, and make the
    // header see-through while the billboard is under it.
    function tuckUnderHeader(billboard) {
        const fit = () => {
            if (!billboard.isConnected) return;
            const current = parseFloat(billboard.style.marginTop) || 0;
            const top = billboard.getBoundingClientRect().top + window.scrollY;
            if (Math.abs(top) > 1) billboard.style.marginTop = `${current - top}px`;
            billboard.style.setProperty('--kt-tuck', `${-(parseFloat(billboard.style.marginTop) || 0)}px`);   // grow by what is now behind the header
        };
        fit();
        setTimeout(fit, 400);   // the header and tabs can settle after first paint
        if (!window.__ktHeaderWatch) {
            window.__ktHeaderWatch = true;
            const update = () => {
                const b = document.querySelector('.homePage:not(.hide) .kt-billboard');
                const over = !!b && b.getBoundingClientRect().bottom > 90;
                document.documentElement.classList.toggle('kt-over-billboard', over);
            };
            window.addEventListener('scroll', update, { passive: true });
            window.addEventListener('hashchange', () => setTimeout(update, 300));
            setInterval(update, 1500);
        }
    }

    // ---------------------------------------------------------------- event features
    function toast(text, ms) {
        document.querySelectorAll('.kt-toast').forEach(t => t.remove());
        const t = el('div', 'kt-toast', text);
        t.setAttribute('role', 'status');
        document.body.appendChild(t);
        setTimeout(() => t.remove(), ms || 3500);
    }

    let viewer = null;   // the signed-in user id, set on every mount
    function early() {
        if (!viewer) return false;
        try { return JSON.parse(EARLY).map(x => x.replace(/-/g, '').toLowerCase()).includes(viewer.replace(/-/g, '').toLowerCase()); }
        catch (e) { return false; }
    }
    function eventThemeOn() { return (early() && now() < EVENT.until) || between(EVENT.themeFrom, EVENT.until); }

    function applyEvent(uid) {
        const root = document.documentElement;
        if (!eventThemeOn()) { root.classList.remove('kt-event'); return; }
        const house = houseFor(uid);
        root.style.setProperty('--kt-accent', house.accent);
        root.style.setProperty('--kt-accent-ink', house.ink);
        root.style.setProperty('--kt-house-deep', house.deep);
        root.classList.add('kt-event');
        sortingHat(uid, house);
        lumosOnce();
    }

    // The Sorting Hat: once per viewer per event, the same house every time (from their user id).
    function sortingHat(uid, house) {
        const key = `kt-sorted-${EVENT.key}-${uid}`;
        if (store(key) || document.querySelector('.kt-sorting') || !document.querySelector('.homePage:not(.hide)')) return;
        store(key, house.name);
        const veil = el('div', 'kt-sorting');
        veil.setAttribute('role', 'dialog');
        veil.setAttribute('aria-label', 'The Sorting Hat');
        const card = el('div', 'kt-sorting-card');
        card.appendChild(el('p', null, 'The Sorting Hat has spoken'));
        card.appendChild(el('h2', null, house.name));
        card.appendChild(el('em', null, house.motto));
        const ok = el('button', 'kt-btn kt-btn-play focusable', 'Wonderful');
        ok.type = 'button';
        card.appendChild(ok);
        veil.appendChild(card);
        let closed = false;
        const close = () => {
            if (closed) return;
            closed = true;
            veil.remove();
            document.removeEventListener('keydown', onKey, true);
        };
        const onKey = e => { e.preventDefault(); e.stopPropagation(); close(); };  // OK, Back, anything: never trap a remote
        ok.addEventListener('click', close);
        veil.addEventListener('click', e => { if (e.target === veil) close(); });
        document.addEventListener('keydown', onKey, true);
        document.body.appendChild(veil);
        setTimeout(() => ok.focus(), 50);
        setTimeout(close, 12000);
    }

    // The Wizarding World row: the films row moves to the top, retitled; the series joins it once it exists.
    function wizardRow(eventItem) {
        if (!eventThemeOn()) return;
        document.querySelectorAll('.homePage:not(.hide) .verticalSection').forEach(section => {
            const title = section.querySelector('.sectionTitle');
            if (!title) return;
            const text = title.textContent.trim();
            if (text === EVENT.films) { title.textContent = 'The Wizarding World'; section.classList.add('kt-wizard'); }
            if (!section.classList.contains('kt-wizard') || !eventItem || eventItem.countdown) return;
            const items = section.querySelector('.itemsContainer');
            const first = items && items.querySelector('.card');
            if (!first || items.querySelector(`.card[data-id="${eventItem.item.Id}"]`)) return;
            // Clone a real card so Jellyfin's own click, focus and context-menu handling just works.
            const card = first.cloneNode(true);
            Object.assign(card.dataset, { id: eventItem.item.Id, type: 'Series', isfolder: 'true', mediatype: '' });
            card.querySelectorAll('.cardImageContainer').forEach(c => {
                c.classList.remove('lazy');
                c.style.backgroundImage = `url("${img(eventItem.item, 'Primary', 400) || img(eventItem.item, 'Backdrop', 600)}")`;
            });
            card.querySelectorAll('.cardIndicators, .playedIndicator, .itemProgressBar, .cardOverlayContainer').forEach(n => n.remove());
            const texts = card.querySelectorAll('.cardText');
            if (texts[0]) texts[0].textContent = eventItem.item.Name;
            if (texts[1]) texts[1].textContent = 'New · HBO series';
            items.insertBefore(card, first);
        });
    }

    function snow(billboard) {
        if (reduceMotion || !((early() && now() < EVENT.until) || between(EVENT.snowFrom, EVENT.snowUntil))) return;
        const layer = el('div', 'kt-snow');
        for (let i = 0; i < 42; i++) {
            const f = el('i');
            f.style.setProperty('--x', `${Math.random() * 100}%`);
            f.style.setProperty('--s', `${2 + Math.random() * 4}px`);
            f.style.setProperty('--d', `${7 + Math.random() * 9}s`);
            f.style.setProperty('--delay', `${-Math.random() * 14}s`);
            f.style.setProperty('--drift', `${(Math.random() - .5) * 80}px`);
            layer.appendChild(f);
        }
        billboard.appendChild(layer);
    }

    // The Golden Snitch: now and then (about one Home visit in six, at most every ten minutes) it crosses
    // the billboard. Catch it for 150 points to your house; your tally is kept on this device.
    function snitch(billboard, uid) {
        if (reduceMotion || !eventThemeOn()) return;
        const lastKey = `kt-snitch-last-${uid}`;
        const gap = early() ? 2 * 60000 : 10 * 60000, odds = early() ? 1 / 2 : 1 / 6;   // reviewers see it more often
        if (now() - Number(store(lastKey) || 0) < gap || Math.random() > odds) return;
        store(lastKey, String(now()));
        setTimeout(() => {
            if (!billboard.isConnected) return;
            const s = el('button', 'kt-snitch');
            s.type = 'button';
            s.setAttribute('aria-label', 'The Golden Snitch');
            s.appendChild(el('i'));
            s.appendChild(el('i'));
            s.addEventListener('click', () => {
                const key = `kt-snitch-${EVENT.key}-${uid}`;
                const n = Number(store(key) || 0) + 1;
                store(key, String(n));
                s.remove();
                toast(`You caught the Snitch! 150 points to ${houseFor(uid).name}. (${n} caught)`, 4500);
            });
            s.addEventListener('animationend', () => s.remove());
            billboard.appendChild(s);
        }, 2500 + Math.random() * 6000);
    }

    // Lumos / Nox: type the spell anywhere (keyboard). The light follows the pointer or the focused element.
    let lumosReady = false;
    function lumosOnce() {
        if (lumosReady) return;
        lumosReady = true;
        let typed = '';
        const root = document.documentElement;
        const aim = (x, y) => { root.style.setProperty('--kt-lx', `${x}px`); root.style.setProperty('--kt-ly', `${y}px`); };
        window.addEventListener('keydown', e => {   // capture: Jellyfin's keyboard navigation handles keys first otherwise
            if (!eventThemeOn() || !e.key || e.key.length !== 1) return;
            const t = e.target;
            if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;   // not while typing a search
            typed = (typed + e.key.toLowerCase()).slice(-5);
            if (typed.endsWith('lumos')) { root.classList.add('kt-lumos'); toast('Lumos', 1500); }
            if (typed.endsWith('nox') && root.classList.contains('kt-lumos')) { root.classList.remove('kt-lumos'); toast('Nox', 1500); }
        }, true);
        document.addEventListener('mousemove', e => { if (root.classList.contains('kt-lumos')) aim(e.clientX, e.clientY); }, { passive: true });
        document.addEventListener('focusin', e => {
            if (!root.classList.contains('kt-lumos') || !e.target.getBoundingClientRect) return;
            const r = e.target.getBoundingClientRect();
            aim(r.left + r.width / 2, r.top + r.height / 2);
        });
    }

    // ---------------------------------------------------------------- mounting
    let cache = null;       // { uid, at, slides }
    let building = false;

    function homeContainer() {
        const page = document.querySelector('.homePage:not(.hide)');
        return page && page.querySelector('.homeSectionsContainer, .sections');
    }

    function markTopTen() {
        document.querySelectorAll('.homePage:not(.hide) .verticalSection:not(.kt-top10)').forEach(section => {
            const title = section.querySelector('.sectionTitle');
            if (title && /^Top 10\b/.test(title.textContent.trim())) section.classList.add('kt-top10');
        });
    }

    async function mount() {
        const uid = userId();
        if (!uid || !enabledFor(uid)) return;
        viewer = uid;
        applyTheme();
        markTopTen();
        if (cache && cache.uid === uid) wizardRow(cache.event);
        const container = homeContainer();
        if (!container || building) return;
        const parent = container.parentNode;
        if (parent.querySelector(':scope > .kt-billboard')) return;
        building = true;
        let retry = false;
        try {
            if (!cache || cache.uid !== uid || Date.now() - cache.at > 30 * 60 * 1000) {
                let event = [];
                try { event = await eventSlides(uid); } catch (e) { event = []; }
                cache = { uid, at: Date.now(), event: event[0] || null, slides: event.concat(await slidesFor(uid)).slice(0, SLIDES) };
            }
            applyEvent(uid);
            wizardRow(cache.event);
            if (!cache.slides.length) return;
            // Home Screen Sections swaps its container while rendering; mount on the current one.
            const here = homeContainer();
            if (!here) { retry = true; return; }
            if (here.parentNode.querySelector(':scope > .kt-billboard')) return;
            const billboard = buildBillboard(cache.slides);
            here.parentNode.insertBefore(billboard, here);
            tuckUnderHeader(billboard);
            snow(billboard);
            snitch(billboard, uid);
        } finally {
            building = false;
            if (retry && retries++ < 20) setTimeout(schedule, 250);
        }
    }
    let retries = 0;

    let queued = false;
    function schedule() {
        if (queued) return;
        queued = true;
        // A timer, not requestAnimationFrame: rAF is paused in background tabs and some TV browsers.
        setTimeout(() => { queued = false; mount(); }, 60);
    }

    // Jellyfin is a single-page app: watch for the Home page appearing or re-rendering.
    new MutationObserver(schedule).observe(document.body, { childList: true, subtree: true });
    window.addEventListener('hashchange', schedule);
    document.addEventListener('viewshow', schedule);
    schedule();
})();
