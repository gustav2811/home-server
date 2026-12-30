// Drives the web client that the Jellyfin container serves, as a viewer would. Used by test_container_web.py.
// Reads a job from argv: {url, user, password, play: [{id, audio, subtitle}], settings: bool}. Prints one JSON line.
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
    await page.keyboard.press('Escape');
    await sheet.waitFor({ state: 'hidden' });
    return { chosen: rows.filter(r => r.ticked).map(r => r.text), menu: rows.map(r => r.text) };
}

async function play(page, id) {
    const requests = [];
    const note = r => { if (/\/(master|main|stream|live)\b.*(AudioStreamIndex|static)/i.test(r.url())) requests.push(r.url()); };
    page.on('request', note);
    const info = page.waitForResponse(r => /PlaybackInfo/.test(r.url()) && r.request().method() === 'POST');
    await page.goto(`${job.url}/web/#/details?id=${id}`);
    await page.locator('.btnPlay:visible').first().click();
    const answer = await info;
    const sent = answer.request().postDataJSON();
    const source = (await answer.json()).MediaSources[0];
    await page.waitForFunction(() => { const v = document.querySelector('video'); return v && v.currentTime > 0.5; });
    const started = await page.evaluate(() => { const v = document.querySelector('video'); return { at: v.currentTime, src: v.currentSrc }; });
    const audio = await ticked(page, '.btnAudio');
    const subtitles = await ticked(page, '.btnSubtitles');
    page.off('request', note);
    await page.goBack();
    await page.waitForFunction(() => !document.querySelector('video'));
    return { id, sent: { audio: sent.AudioStreamIndex, subtitle: sent.SubtitleStreamIndex }, server: {
        audio: source.DefaultAudioStreamIndex, subtitle: source.DefaultSubtitleStreamIndex,
        directPlay: source.SupportsDirectPlay, transcodes: !!source.TranscodingUrl }, started, audio, subtitles, requests };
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
