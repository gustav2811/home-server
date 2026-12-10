// Klingbiel TV: the sign-in page on the public address shows only what works there.
//
// The edge refuses password sign-in from the internet (403, see edge/Caddyfile), so on tv.klingbiel.org the
// username and password boxes, Sign In and Forgot Password only lead to a vague error. This hides them and
// puts "Sign in with Google" (with the login disclaimer's family note) first; Quick Connect stays. On the
// home network and the tailnet address the page is untouched (that is where gustav-admin uses a password).
//
// Injected by the JavaScript Injector for everyone, signed in or not (install-home.py). Hides UI only; the
// edge rule is what actually blocks password sign-in.
(function () {
    'use strict';
    if (window.__klingbielSignin || window.location.hostname !== 'tv.klingbiel.org') return;
    window.__klingbielSignin = true;

    const style = document.createElement('style');
    style.textContent = `
html.kt-public .manualLoginForm .inputContainer,
html.kt-public .manualLoginForm button[type="submit"],
html.kt-public .btnForgotPassword { display: none !important; }`;
    document.head.appendChild(style);
    document.documentElement.classList.add('kt-public');

    function arrange() {
        const form = document.querySelector('.manualLoginForm');
        const google = document.querySelector('.loginDisclaimerContainer');
        if (!form || !google || form.dataset.ktArranged) return;
        form.dataset.ktArranged = '1';
        form.parentNode.insertBefore(google, form);
    }
    new MutationObserver(arrange).observe(document.body, { childList: true, subtree: true });
    arrange();
})();
