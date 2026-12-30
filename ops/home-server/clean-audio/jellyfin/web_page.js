// Clean audio: keeps its own bookkeeping out of sight on Jellyfin's web pages.
//
// Injected by the JavaScript Injector plugin for signed-in users (python3 -m jellyfin web). Runs in the browser and
// in the apps that are built on the web client. It only changes what is drawn:
// - the two tags of clean audio go from the "Tags:" line of a film, series or episode;
// - the clean subtitles are called "Clean", without Jellyfin's name for the language code (mis: "Uncoded languages").
(function () {
    'use strict';
    if (window.__cleanAudioPage) return;
    window.__cleanAudioPage = true;

    const TAGS = new Set(['__TAGS__'].flat());   // filled in by web.py
    const LANGUAGE = / - Uncoded languages(?= - |$)/;

    function tidyTags(line) {
        const links = [...line.querySelectorAll('a')];
        const ours = links.filter((a) => TAGS.has(a.textContent.trim()));
        if (!ours.length) return;
        if (ours.length === links.length) {      // nothing else on the line; the web client fills it again for the next title
            line.textContent = '';
            return;
        }
        for (const a of ours) {
            const comma = links[0] === a ? a.nextSibling : a.previousSibling;
            if (comma && comma.nodeType === Node.TEXT_NODE && comma.data.trim() === ',') comma.remove();
            links.splice(links.indexOf(a), 1);
            a.remove();
        }
    }

    function tidyName(el) {
        if (el.textContent.trim().startsWith('Clean') && LANGUAGE.test(el.textContent)) {
            el.textContent = el.textContent.replace(LANGUAGE, '');
        }
    }

    function tidy() {
        document.querySelectorAll('.itemTags').forEach(tidyTags);
        document.querySelectorAll('.selectSubtitles option, .actionSheetItemText').forEach(tidyName);
    }

    new MutationObserver(tidy).observe(document.documentElement, { childList: true, subtree: true });   // before it is painted
    tidy();
})();
