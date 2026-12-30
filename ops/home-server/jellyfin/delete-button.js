// Klingbiel TV: a Delete button on film and series pages (one tap, then a confirm).
//
// Injected into Jellyfin's web client by the JavaScript Injector plugin, for signed-in users only
// (install-delete-button.py). It files the same Seerr issue that Jellyfin Enhanced's Report issue does:
// type Other, message "Delete", through Jellyfin Enhanced's server-side Seerr link, as the signed-in user.
// The curator does the rest (docs/home-server-curator.md, "Delete requests"): a card for the owner, then
// Seerr deletes the title a day later unless the owner taps Keep. Nothing here can delete anything itself.
(function () {
    'use strict';
    if (window.__klingbielDelete) return;
    window.__klingbielDelete = true;

    const BUTTON = 'klingbiel-delete-button';
    const MESSAGE = 'Delete (asked with the Delete button)';
    const DELETE_WORDS = /\b(delete|remove|verwyder)\b/i;
    // "Please remove the swearing" is not a delete request. Keep in step with PLAIN_DELETE_WORDS in curator.py.
    const PLAIN_WORDS = new Set(('delete remove verwyder please pls plz asseblief asb can could you this that it the ' +
        'film movie series show title hierdie die fliek reeks thanks thank dankie').split(' '));

    function je() {
        return (typeof JE !== 'undefined' && JE && JE.jellyseerrAPI) ? JE : null;
    }

    function say(text) {  // JE.toast renders HTML, so only fixed strings go in here
        const j = je();
        if (j && typeof j.toast === 'function') j.toast(text, 4000);
    }

    function itemId() {
        const hash = window.location.hash || '';
        if (!hash.includes('details')) return null;
        return new URLSearchParams(hash.split('?')[1] || '').get('id');
    }

    function isOpenDeleteRequest(issue) {
        const first = (issue.comments || []).slice().sort((a, b) => (a.id || 0) - (b.id || 0))[0];
        const message = ((first && first.message) || '').trim();
        if (issue.issueType !== 4 || issue.status !== 1 || !DELETE_WORDS.test(message)) return false;
        return message === MESSAGE || (message.toLowerCase().match(/[\p{L}\p{N}_]+/gu) || []).every((w) => PLAIN_WORDS.has(w));
    }

    function setState(button, state) {
        const label = button.querySelector('.klingbiel-delete-label');
        button.disabled = state !== 'ready';
        button.dataset.state = state;
        button.title = state === 'asked' ? 'Delete requested' : 'Delete';
        if (label) label.textContent = state === 'asked' ? 'Delete requested' : (state === 'busy' ? 'Asking…' : 'Delete');
    }

    function makeButton() {
        const button = document.createElement('button');
        button.type = 'button';
        button.setAttribute('is', 'emby-button');
        button.className = `button-flat detailButton emby-button ${BUTTON}`;
        button.innerHTML = '<div class="detailButton-content"><span class="material-icons detailButton-icon" aria-hidden="true">delete</span>' +
            '<span class="klingbiel-delete-label" style="font-size:0.7em;display:block"></span></div>';
        setState(button, 'ready');
        return button;
    }

    function container(page) {
        for (const sel of ['.mainDetailButtons', '.detailButtons', '.detailButtonsContainer']) {
            const found = page.querySelector(sel);
            if (found) return found;
        }
        return null;
    }

    let busy = false;

    async function addButton() {
        const id = itemId();
        const page = document.querySelector('#itemDetailPage:not(.hide)');
        const j = je();
        if (!id || !page || !j || busy) return;
        const existing = page.querySelector(`.${BUTTON}`);
        if (existing && existing.dataset.item === id) return;
        busy = true;
        try {
            existing?.remove();
            const item = await ApiClient.getItem(ApiClient.getCurrentUserId(), id);
            const kind = item && item.Type === 'Movie' ? 'movie' : (item && item.Type === 'Series' ? 'tv' : null);
            const tmdb = item && item.ProviderIds && (item.ProviderIds.Tmdb || item.ProviderIds.tmdb);
            if (!kind || !tmdb || itemId() !== id) return;
            const where = container(page);
            if (!where || where.querySelector(`.${BUTTON}`)) return;
            const button = makeButton();
            button.dataset.item = id;
            const more = where.querySelector('.btnMoreCommands');
            more ? where.insertBefore(button, more) : where.appendChild(button);

            const open = await j.jellyseerrAPI.fetchIssuesForMedia(tmdb, kind, { take: 50, filter: 'open' });
            if ((open.results || []).some(isOpenDeleteRequest)) setState(button, 'asked');

            button.addEventListener('click', async (e) => {
                e.preventDefault();
                e.stopPropagation();
                if (button.dataset.state !== 'ready') return;
                const what = kind === 'tv' ? `all of "${item.Name}" (every season)` : `"${item.Name}"`;
                if (!window.confirm(`Delete ${what} from the server?\n\nIt goes within a day. You can ask for it again any time.`)) return;
                setState(button, 'busy');
                try {
                    await j.jellyseerrAPI.reportIssue(tmdb, kind, 4, MESSAGE, 0, 0);
                    setState(button, 'asked');
                    say('Delete requested.');
                } catch (err) {
                    console.error('[klingbiel-delete] request failed', err);
                    setState(button, 'ready');
                    say('Could not ask for that right now. Try again in a minute.');
                }
            });
        } catch (err) {
            console.debug('[klingbiel-delete] skipped', err);
        } finally {
            busy = false;
        }
    }

    let timer = null;
    function soon() {  // throttled: a page that keeps animating must not starve it
        if (timer) return;
        timer = setTimeout(() => { timer = null; addButton(); }, 300);
    }
    document.addEventListener('viewshow', soon);
    window.addEventListener('hashchange', soon);
    new MutationObserver(soon).observe(document.body, { childList: true, subtree: true });
    soon();
})();
