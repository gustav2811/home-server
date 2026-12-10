/*
 * Klingbiel TV launcher, version 1. Plain ES5: TV browser engines can be old.
 *
 * First launch on a device (or /tv/?probe): record what the device can play
 * and which key codes its remote sends, send that to /tv/probe (the edge
 * answers 204 and the request lands in its access log), then continue.
 * Every launch: make sure Jellyfin's web client uses its TV layout, then open it.
 *
 * The probe holds device facts only (user agent, codec support, screen, key
 * codes). Nothing about the viewer.
 */
(function () {
  'use strict';

  var VERSION = '1';
  var PROBED_KEY = 'kt-probed-v' + VERSION;
  var JELLYFIN = '/web/';
  var AUTO_CONTINUE_MS = 180000;

  function $(id) { return document.getElementById(id); }

  function store(get, k, v) {
    try {
      if (get) { return window.localStorage.getItem(k); }
      window.localStorage.setItem(k, v);
    } catch (e) { /* storage blocked: carry on without it */ }
    return null;
  }

  function b64url(s) {
    var b = window.btoa(unescape(encodeURIComponent(s)));
    return b.replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }

  function send(kind, data) {
    data.k = kind;
    data.v = VERSION;
    data.t = new Date().getTime();
    var q = b64url(JSON.stringify(data));
    if (q.length > 6000) { q = q.slice(0, 6000); }
    var img = new Image();
    img.src = '/tv/probe?d=' + q;
  }

  function canPlay(v, type) {
    try { return v.canPlayType(type) || 'no'; } catch (e) { return 'err'; }
  }

  function mse(type) {
    try {
      return !!(window.MediaSource && window.MediaSource.isTypeSupported(type));
    } catch (e) { return false; }
  }

  function capabilities() {
    var v = document.createElement('video');
    var a = document.createElement('audio');
    var video = {
      h264: 'video/mp4; codecs="avc1.640028"',
      h264hi10: 'video/mp4; codecs="avc1.6e0028"',
      hevc_hvc1: 'video/mp4; codecs="hvc1.1.6.L120.90"',
      hevc_hev1: 'video/mp4; codecs="hev1.1.6.L120.90"',
      hevc_main10: 'video/mp4; codecs="hvc1.2.4.L153.90"',
      av1: 'video/mp4; codecs="av01.0.08M.08"',
      vp9: 'video/webm; codecs="vp9"',
      dv_dvh1: 'video/mp4; codecs="dvh1.05.06"',
      mkv: 'video/x-matroska',
      ts: 'video/mp2t',
      hls: 'application/vnd.apple.mpegurl'
    };
    var audio = {
      aac: 'audio/mp4; codecs="mp4a.40.2"',
      ac3: 'audio/mp4; codecs="ac-3"',
      eac3: 'audio/mp4; codecs="ec-3"',
      dts: 'audio/mp4; codecs="dtsc"',
      truehd: 'audio/mp4; codecs="mlpa"',
      flac: 'audio/flac',
      opus: 'audio/webm; codecs="opus"',
      mp3: 'audio/mpeg'
    };
    var out = { ua: navigator.userAgent, cp: {}, mse: {} };
    var k;
    for (k in video) {
      if (video.hasOwnProperty(k)) {
        out.cp[k] = canPlay(v, video[k]);
        out.mse[k] = mse(video[k]);
      }
    }
    for (k in audio) {
      if (audio.hasOwnProperty(k)) {
        out.cp[k] = canPlay(a, audio[k]);
        out.mse[k] = mse(audio[k]);
      }
    }
    out.scr = [screen.width, screen.height, window.innerWidth, window.innerHeight,
      window.devicePixelRatio || 1];
    out.mem = navigator.deviceMemory || null;
    out.cpu = navigator.hardwareConcurrency || null;
    out.lang = navigator.language;
    out.ls = (function () {
      try { localStorage.setItem('kt-t', '1'); localStorage.removeItem('kt-t'); return true; }
      catch (e) { return false; }
    })();
    out.vidaa = typeof window.Hisense_installApp !== 'undefined' ||
      typeof window.HiUtils_createRequest !== 'undefined' ||
      /vidaa|hisense/i.test(navigator.userAgent);
    return out;
  }

  function openJellyfin() {
    // Jellyfin web reads its layout from localStorage "layout" (appSettings,
    // no user prefix). It detects VIDAA as a TV on its own; this makes sure.
    if (!store(true, 'layout')) { store(false, 'layout', 'tv'); }
    $('status').textContent = 'Opening Jellyfin…';
    window.location.replace(JELLYFIN);
  }

  function runProbe() {
    var caps = capabilities();
    send('caps', caps);
    $('boot').hidden = true;
    $('probe').hidden = false;
    $('caps').textContent = JSON.stringify(caps, null, 1);

    var keys = [];
    var okRun = 0;
    var done = false;

    function finish() {
      if (done) { return; }
      done = true;
      send('keys', { keys: keys });
      store(false, PROBED_KEY, '1');
      $('probe').hidden = true;
      $('boot').hidden = false;
      // Give the probe request a moment to leave before navigating.
      setTimeout(openJellyfin, 800);
    }

    document.addEventListener('keydown', function (e) {
      var entry = [e.keyCode, e.key || '', e.code || ''];
      keys.push(entry);
      if (keys.length > 80) { keys.shift(); }
      var li = document.createElement('li');
      li.textContent = entry.join(' · ');
      $('keys').appendChild(li);
      okRun = (e.keyCode === 13) ? okRun + 1 : 0;
      if (okRun >= 3) { finish(); }
      e.preventDefault();
    }, true);

    setTimeout(finish, AUTO_CONTINUE_MS);
  }

  var force = /[?&]probe\b/.test(window.location.search);
  if (force || !store(true, PROBED_KEY)) {
    runProbe();
  } else {
    openJellyfin();
  }
})();
