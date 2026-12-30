// Drives the web client that the Jellyfin container serves, as a viewer would. Used by test_container_web.py.
// Reads a job from argv: {url, user, password, play: [id], thenNext: id, tidy: {ids, script}, settings: bool}. Prints one JSON line.
const { chromium } = require('playwright');

const job = JSON.parse(process.argv[2]);

async function signIn(page) {
    await page.goto(`${job.url}/web/#/login`);
    const name = page.locator('#txtManualName');
    await name.waitFor({ state: 'visible' });  // new users aren't on the sign-in page, so the form comes up by itself
    await name.fill(job.user);
    await page.locator('#txtManualPassword').fill(job.password);
    await page.locator('.manualLoginForm button[type=submit]').click();
    await page.waitForURL(/#\/home/);
}

// What the player itself says it is playing, from the audio and subtitle menus.
async function ticked(page, button) {
    await page.mouse.move(300, 200 + Math.random() * 100);
    await page.locator(button).first().click();
    const sheet = page.locator('.actionSheet').last();
    await sheet.waitFor({ state: 'visible' });
    const rows = await sheet.locator('.actionSheetMenuItem').evaluateAll(all => all.map(row => ({
        text: (row.querySelector('.actionSheetItemText') || row).textContent.trim(),
        ticked: !!row.querySelector('.actionsheetMenuItemIcon.check') &&
            getComputedStyle(row.querySelector('.actionsheetMenuItemIcon.check')).visibility !== 'hidden'
    })));
    await page.mouse.click(5, 360);  // the backdrop closes the menu without choosing
    await sheet.waitFor({ state: 'hidden' });
    return { chosen: rows.filter(r => r.ticked).map(r => r.text), menu: rows.map(r => r.text) };
}

async function play(page, id) {
    return describe(page, id, await start(page, id));
}

const playbackInfo = page => page.waitForResponse(r => /PlaybackInfo/.test(r.url()) && r.request().method() === 'POST');

async function start(page, id) {
    await page.goto('about:blank');  // a fresh start: otherwise the previous title's page is still there to click on
    await page.goto(`${job.url}/web/#/details?id=${id}`);
    const button = page.locator('.btnPlay:visible').first();
    await button.waitFor({ state: 'visible' });
    const info = playbackInfo(page);
    await button.click();
    return info;
}

// What was asked for, what the server chose, and what the player's own menus say is on.
async function describe(page, id, answer) {
    const sent = answer.request().postDataJSON();
    const source = (await answer.json()).MediaSources[0];
    await page.waitForFunction(() => { const v = document.querySelector('video'); return v && v.currentTime > 0.5; });
    const stream = new URLSearchParams((source.TranscodingUrl || '').split('?')[1]);
    return {
        id, asked: answer.url(), sentAudio: sent.AudioStreamIndex, chosenAudio: source.DefaultAudioStreamIndex,
        chosenSubtitle: source.DefaultSubtitleStreamIndex, streamAudio: stream.get('AudioStreamIndex'),
        why: stream.get('TranscodeReasons'), audio: await ticked(page, '.btnAudio'), subtitles: await ticked(page, '.btnSubtitles')
    };
}

// Let an episode run out, see what follows by itself, and then what follows that.
async function playThenNext(page, id) {
    const opened = [];
    page.on('request', r => { const m = /Items\/(\w+)\/PlaybackInfo/i.exec(r.url()); if (m) opened.push(m[1]); });
    const toTheEnd = () => page.evaluate(() => { const v = document.querySelector('video'); v.currentTime = v.duration - 2; });
    await describe(page, id, await start(page, id));
    const info = playbackInfo(page);
    await toTheEnd();
    const next = await describe(page, null, await info);
    await toTheEnd();
    await page.waitForFunction(() => { const v = document.querySelector('video'); return !v || v.ended; });
    await page.waitForTimeout(8000);  // long enough for another to start
    return { next, opened, stillPlaying: await page.evaluate(() => { const v = document.querySelector('video'); return !!v && !v.ended && !v.paused; }) };
}

// The tags and the subtitle names on the pages of these titles, before and after web_page.js is there.
async function tidied(page, { ids, script }) {
    const read = async id => {
        await page.evaluate(i => { location.hash = `#/details?id=${i}`; }, id);
        await page.waitForFunction(i => location.hash.includes(i) && document.querySelector('.itemDetailPage:not(.hide) .selectSubtitles option')
            && document.querySelector('.itemDetailPage:not(.hide) .btnPlay:not(.hide)'), id);
        await page.waitForTimeout(1500);
        return page.evaluate(() => {
            const at = document.querySelector('.itemDetailPage:not(.hide)');
            return { tags: at.querySelector('.itemTags').textContent.trim(),
                subtitles: [...at.querySelectorAll('.selectSubtitles option')].map(o => o.textContent.trim()) };
        });
    };
    const out = { before: [], after: [] };
    for (const id of ids) out.before.push(await read(id));
    await page.goto(`${job.url}/web/#/home`);
    await page.evaluate(script);
    for (const id of [...ids, ids[0]]) out.after.push(await read(id));
    return out;
}

// Open each settings page and press Save without touching anything.
async function saveSettings(page) {
    const seen = {};
    for (const [name, field] of [['mypreferencesplayback', '#selectAudioLanguage'], ['mypreferencessubtitles', '#selectSubtitleLanguage']]) {
        await page.goto(`${job.url}/web/#/${name}`);
        const select = page.locator(field).last();
        await select.waitFor({ state: 'visible' });
        await page.waitForFunction(f => [...document.querySelectorAll(f)].pop().options.length > 10, field);
        await page.waitForTimeout(500);  // the form is filled in just after its list of languages
        seen[name] = await select.inputValue();
        const saved = page.waitForResponse(r => /Configuration/.test(r.url()) && r.request().method() === 'POST');
        await page.locator('form:visible .btnSave').last().click();
        await saved;
    }
    return seen;
}

(async () => {
    const browser = await chromium.launch();
    try {
        const page = await browser.newPage({ viewport: { width: 1280, height: 720 } });
        page.setDefaultTimeout(30000);
        const out = { errors: [], played: [] };
        page.on('pageerror', e => out.errors.push(String(e)));
        await signIn(page);
        out.support = await page.evaluate(() => {
            const v = document.createElement('video');
            return { h264: v.canPlayType('video/mp4; codecs="avc1.42E01E"'), aac: v.canPlayType('audio/mp4; codecs="mp4a.40.2"') };
        });
        try {
            for (const id of job.play || []) out.played.push(await play(page, id));
            if (job.thenNext) out.next = await playThenNext(page, job.thenNext);
            if (job.tidy) out.tidied = await tidied(page, job.tidy);
            if (job.settings) out.settings = await saveSettings(page);
        } catch (e) {
            out.failed = String(e);
            if (job.screenshot) await page.screenshot({ path: job.screenshot });
        }
        console.log(JSON.stringify(out));
    } finally {
        await browser.close();
    }
})().catch(e => { console.error(e); process.exit(1); });
