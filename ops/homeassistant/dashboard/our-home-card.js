// "Our home": a tappable drawing of the house, as one Home Assistant card.
// Plain JavaScript, no build step and no other add-ons. This file is served
// from /local without a login, so it holds no names or places: those come from
// Home Assistant at run time.

const DEAD = ["unavailable", "unknown"];
const REPLY_MS = 8000;
const HOLD_MS = 450;
const WHITE_REACH = 0.58; // how far from the middle the warmest and coolest whites sit
const SPREAD = 1.35; // how much of the wheel the pale colours get
const STARTERS = [{ kelvin: 2500 }, { kelvin: 4000 }, { hs: [18, 78] }, { hs: [335, 55] }, { hs: [225, 62] }];
const STORE = "our_home"; // where saved colours are kept, per person
const ROOMS = ["study", "living", "kitchen"];
const ROOM_NAMES = { study: "Study", living: "Living", kitchen: "Kitchen" };
// What each kind of weather is called, and what it puts in the sky.
const WEATHER = {
  "clear-night": ["clear"], sunny: ["sunny"], exceptional: ["unusual weather", { clouds: 2 }],
  partlycloudy: ["partly cloudy", { clouds: 1 }], cloudy: ["cloudy", { clouds: 3 }],
  fog: ["foggy", { clouds: 1, fog: true }], windy: ["windy", { wind: true }],
  "windy-variant": ["windy", { clouds: 2, wind: true }],
  rainy: ["raining", { clouds: 3, rain: 1 }], pouring: ["pouring", { clouds: 3, rain: 2 }],
  lightning: ["thunder", { clouds: 3, bolt: true }],
  "lightning-rainy": ["thunderstorms", { clouds: 3, rain: 2, bolt: true }],
  hail: ["hail", { clouds: 3, snow: true }], snowy: ["snowing", { clouds: 3, snow: true }],
  "snowy-rainy": ["sleet", { clouds: 3, rain: 1, snow: true }],
};

export function checkConfig(config) {
  for (const room of ROOMS) {
    if (!/^(light|switch)\./.test(config?.[room]?.entity ?? "")) {
      throw new Error(`our-home-card: "${room}" needs an entity that is a light or a switch`);
    }
  }
  if (!config.coffee?.entity) throw new Error('our-home-card: "coffee" needs an entity');
  return config;
}

export function greeting(date) {
  const hour = date.getHours();
  if (hour >= 5 && hour < 12) return "Good morning";
  if (hour >= 12 && hour < 17) return "Good afternoon";
  return "Good evening";
}

export function duration(ms) {
  const minutes = Math.max(0, Math.floor(ms / 60000));
  if (minutes < 60) return `${minutes} min`;
  const rest = minutes % 60;
  return `${Math.floor(minutes / 60)} h${rest ? ` ${rest} min` : ""}`;
}

const firstName = (name) => (name ?? "").trim().split(/\s+/)[0];
const list = (names) => names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;

/** The air around the house. Follows the real sun, not the phone's dark mode. */
export function sky(weather, sun, darkMode) {
  const elevation = sun?.attributes?.elevation ?? (sun ? (sun.state === "below_horizon" ? -30 : 30) : darkMode ? -30 : 30);
  const time = elevation < -4 ? "night" : elevation < 6 ? "golden" : "day";
  const parts = { clouds: 0, rain: 0, snow: false, bolt: false, wind: false, fog: false, ...WEATHER[weather?.state]?.[1] };
  return { time, rising: sun?.attributes?.rising ?? true, grey: parts.clouds === 3, stars: time === "night" && parts.clouds < 2, ...parts };
}

/** Everything the card shows, worked out from Home Assistant's states. */
export function describe(hass, config, now = new Date()) {
  const states = hass.states;
  const rooms = {};
  const quiet = [];
  for (const key of ROOMS) {
    const { entity, name } = config[key];
    const state = states[entity];
    const dead = !state || DEAD.includes(state.state);
    const on = !dead && state.state === "on";
    const brightness = state?.attributes.brightness;
    const level = on ? (brightness == null ? 100 : Math.max(1, Math.round(brightness / 2.55))) : 0;
    if (dead) quiet.push(name);
    rooms[key] = { entity, name, dead, on, level, colour: on ? lampColour(state.attributes) : null };
  }

  const plug = states[config.coffee.entity];
  const coffee = { entity: config.coffee.entity, name: config.coffee.name ?? "Coffee machine" };
  coffee.dead = !plug || DEAD.includes(plug.state);
  coffee.on = !coffee.dead && plug.state === "on";
  const onFor = coffee.on ? now - new Date(plug.last_changed) : 0;
  const watts = parseFloat(states[config.coffee.power]?.state);
  coffee.heating = coffee.on && watts >= (config.coffee.heating_watts ?? 800);
  coffee.line = coffee.dead ? "Not responding"
    : !coffee.on ? "Off"
    : (onFor < 60000 ? "Just switched on" : `On for ${duration(onFor)}`) + (coffee.heating ? ", heating" : "");
  if (coffee.dead) quiet.push(coffee.name);

  const people = Object.values(states).filter((s) => s.entity_id.startsWith("person."));
  const others = people.filter((p) => p.attributes.user_id !== hass.user?.id && !DEAD.includes(p.state));
  const named = (wanted) => others.filter((p) => (p.state === "home") === wanted)
    .map((p) => firstName(p.attributes.friendly_name));
  const parts = [];
  for (const [names, place] of [[named(true), "home"], [named(false), "out"]]) {
    if (names.length) parts.push(`${list(names)} ${names.length > 1 ? "are" : "is"} ${place}.`);
  }
  const weather = states[config.weather];
  let outside = "";
  if (weather && !DEAD.includes(weather.state)) {
    const degrees = weather.attributes.temperature;
    const word = WEATHER[weather.state]?.[0] ?? weather.state;
    const text = degrees == null ? word : `${Math.round(degrees)}° and ${word}`;
    outside = text;
    parts.push(`${text[0].toUpperCase()}${text.slice(1)}.`);
  }

  const notices = (config.alerts ?? []).filter((a) => states[a.entity]?.state === (a.state ?? "on")).map((a) => a.text);
  const limit = config.coffee.remind_after_hours;
  if (limit && onFor > limit * 3600000) notices.push(`${coffee.name} has been on for ${duration(onFor)}.`);
  if (quiet.length) notices.push(`${list(quiet)} ${quiet.length > 1 ? "are" : "is"} not responding.`);

  const name = firstName(hass.user?.name);
  return {
    title: name ? `${greeting(now)}, ${name}` : greeting(now),
    line: parts.join(" "),
    weather: outside,
    notice: notices.join(" "),
    rooms, coffee,
    sky: sky(weather, states["sun.sun"], Boolean(hass.themes?.darkMode)),
  };
}

/** [r, g, b] for a hue (0-360) and saturation (0-100) at full brightness. */
export function hueColour([hue, saturation]) {
  return [5, 3, 1].map((n) => {
    const k = (n + hue / 60) % 6;
    return Math.round(255 * (1 - (saturation / 100) * Math.max(0, Math.min(k, 4 - k, 1)))) + 0;
  });
}

/** Roughly how white light of this temperature looks on a screen. */
export function whiteColour(kelvin) {
  const t = Math.max(0, Math.min(1, (kelvin - 2000) / 4500));
  const [from, to, part] = t < 0.6 ? [[255, 176, 92], [255, 232, 206], t / 0.6] : [[255, 232, 206], [226, 236, 255], (t - 0.6) / 0.4];
  return from.map((v, n) => Math.round(v + (to[n] - v) * part));
}

/** The colour a lamp is set to: { hs } or { kelvin }, or null when off or plain. */
export function lampColour(attributes = {}) {
  if (attributes.color_mode === "color_temp") return attributes.color_temp_kelvin ? { kelvin: attributes.color_temp_kelvin } : null;
  return attributes.hs_color ? { hs: attributes.hs_color.map(Math.round) } : null;
}

/** Whether two colours are the same to the eye: lamps report back slightly rounded values. */
export function sameColour(a, b) {
  if (!a || !b || !a.hs !== !b.hs) return false;
  if (a.kelvin) return Math.abs(a.kelvin - b.kelvin) <= 50;
  const turn = Math.abs(a.hs[0] - b.hs[0]);
  return Math.min(turn, 360 - turn) <= 2 && Math.abs(a.hs[1] - b.hs[1]) <= 2;
}

const WARM = [255, 205, 112];
const shown = (colour) => !colour ? WARM : colour.hs ? hueColour(colour.hs) : whiteColour(colour.kelvin);
const css = (rgb) => `rgb(${rgb.join(", ")})`;
const mix = (a, b, t) => a.map((v, i) => Math.round(v + (b[i] - v) * t) + 0);

/** Wall colour for a brightness from 0 (dark room) to 100, lit in the lamp's own colour. */
export function wall(level, colour) {
  const lit = colour?.kelvin ? mix(WARM, shown(colour), 0.5) : shown(colour);
  return mix([93, 60, 75], lit, level ? 0.68 + level / 312 : 0);
}

/** Whether dark writing reads better than light writing on this colour. */
export const isPale = ([r, g, b]) => r * 0.299 + g * 0.587 + b * 0.114 > 135;

// Drops and flakes fall one row (60) and start again, so the loop has no seam.
const falling = (mark, shift = 0) => {
  let path = "";
  for (let y = -320; y < 340; y += 60) {
    for (let i = 0; i < 13; i++) path += `M${i * 32 + 6 + shift} ${y + ((i * 37 + shift) % 60)}${mark}`;
  }
  return path;
};
const cloud = (id, x, y, size) => `<g id="${id}" class="fade cloud"><g transform="translate(${x} ${y}) scale(${size})">
<rect y="18" width="86" height="20" rx="10"/><circle cx="29" cy="19" r="15"/><circle cx="54" cy="15" r="19"/></g></g>`;

const TEMPLATE = `
<style>
:host { display: block; font-family: ui-rounded, "SF Pro Rounded", system-ui, -apple-system, sans-serif;
  line-height: 1.25; -webkit-user-select: none; user-select: none; }
* { box-sizing: border-box; }
.card { --ink: #3a1f2b; --sky: #f3c3b1; --orb: #fff3e4; --hill: #7f9c62;
  max-width: 520px; margin: 0 auto; overflow: hidden; display: flex; flex-direction: column;
  min-height: calc(100vh - var(--header-height, 56px) - env(safe-area-inset-top, 0px));
  min-height: calc(100dvh - var(--header-height, 56px) - env(safe-area-inset-top, 0px));
  background: var(--sky); color: var(--ink); }
.card { --cloud: #fff3e4; --drop: #6f8295; transition: background 1s; }
.card.golden { --sky: #f7b58d; --orb: #ffdf9b; --cloud: #ffe3cf; }
.card.day { --orb: #ffd98a; }
.card.grey { --sky: #d8c4c3; --cloud: #f0e4e0; }
.card.golden.grey { --sky: #dbb3a6; --cloud: #ecd2c7; }
.card.wet { --sky: #c4b5bc; --cloud: #a99aa5; --hill: #6f8a58; }
.card.night { --ink: #ffeee2; --sky: #3b2233; --hill: #4c6340; --cloud: #5f4c60; --drop: #a9b4cc; }
.card.night.grey { --sky: #423242; }
button { font: inherit; color: inherit; border: 0; padding: 0; background: none; cursor: pointer;
  -webkit-tap-highlight-color: transparent; touch-action: manipulation; }
button:disabled { cursor: default; }
button:focus-visible, input:focus-visible { outline: 3px solid #fff; outline-offset: 2px; }
header { position: relative; z-index: 1; padding: 16px 22px 0; pointer-events: none;
  text-shadow: 0 0 3px var(--sky), 0 0 3px var(--sky), 0 0 6px var(--sky), 0 0 6px var(--sky); }
h1 { margin: 0; font-size: 29px; line-height: 1.1; font-weight: 700; }
p { margin: 6px 0 0; font-size: 16px; line-height: 1.35; }
#notice { font-weight: 700; }
p:empty { display: none; }
.house { position: relative; }
svg { display: block; width: 100%; height: auto; overflow: visible; }
.cloud { fill: var(--cloud); animation: drift 24s ease-in-out infinite alternate; }
#cloud2 { animation-duration: 31s; animation-direction: alternate-reverse; }
#rain, #rain2 { opacity: .6; stroke: var(--drop); stroke-width: 2.5; stroke-linecap: round; animation: fall .9s linear infinite; }
#rain2 { animation-duration: .7s; }
#snow { stroke: #fff; stroke-width: 6; stroke-linecap: round; animation: fall 5s linear infinite; }
#wind { stroke: var(--ink); stroke-width: 3; stroke-linecap: round; fill: none; animation: drift 5s ease-in-out infinite alternate; }
#fog { stroke: #fff3e4; stroke-width: 13; stroke-linecap: round; animation: drift 14s ease-in-out infinite alternate; }
#bolt { animation: flash 6s linear infinite; }
#sky { position: absolute; inset: 0 0 auto; width: 100%; height: 23%; }
@keyframes drift { to { transform: translateX(14px); } }
@keyframes fall { to { transform: translateY(60px); } }
@keyframes flash { 0%, 88%, 94% { opacity: 1; } 91%, 97% { opacity: .25; } }
svg .fade { transition: fill .35s, opacity .35s; }
.room { position: absolute; border-radius: 4px; text-align: left; display: flex; align-items: flex-start;
  padding: 1.2% 2.4%; font-size: 14px; font-weight: 600; white-space: nowrap; color: #fff3e4; }
.room.lit { color: #3a1f2b; }
.room.wait { animation: wait 1s ease-in-out infinite alternate; }
.room:active { background: #ffffff2e; }
#coffee { justify-content: flex-end; }
@keyframes wait { to { background: #ffffff3d; } }
.panel { position: relative; margin-top: -2px; flex: 1; display: flex; flex-direction: column; justify-content: space-evenly; gap: 14px;
  padding: 16px 18px calc(16px + env(safe-area-inset-bottom, 0px)); background: #42683e; color: #fff8ef; }
.dimmers { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.top { display: flex; justify-content: space-between; gap: 6px; width: 100%; min-height: 28px; align-items: center;
  font-size: 16px; font-weight: 600; }
.top span:last-child { font-variant-numeric: tabular-nums; }
input { -webkit-appearance: none; appearance: none; display: block; width: 100%; height: 44px; margin: 0; padding: 0 4px;
  border-radius: 22px; cursor: pointer; touch-action: pan-y; background: #2f4d2d; }
input:disabled { opacity: .45; }
input::-webkit-slider-thumb { -webkit-appearance: none; width: 36px; height: 36px; border-radius: 50%;
  background: #fff; box-shadow: 0 1px 4px #3a1f2b66; }
input::-moz-range-thumb { width: 36px; height: 36px; border: 0; border-radius: 50%; background: #fff; }
.row { display: flex; justify-content: space-between; align-items: center; gap: 12px; }
.row b { display: block; font-size: 17px; font-weight: 600; }
.row span { font-size: 16px; }
#switch { min-width: 112px; height: 48px; border-radius: 24px; background: #f3c3b1; color: #3a1f2b;
  font-size: 16px; font-weight: 700; }
#switch:disabled { opacity: .5; }
#switch:active { filter: brightness(1.15); }
.room, .top { -webkit-touch-callout: none; transition: transform .2s; }
.room.press, .top.press { transform: scale(.96); }
dialog { --glow: #ffcd70; width: 100%; max-width: 520px; margin: auto auto 0; border: 0; padding: 0; color: #ffeee2; background: #2f1a29;
  border-radius: 30px 30px 0 0; max-height: 96dvh; overflow: hidden auto; overscroll-behavior: contain; animation: rise .42s cubic-bezier(.2,1,.3,1); }
dialog::backdrop { background: #1a0d1599; transition: opacity .22s; animation: dim .3s; }
dialog.closing::backdrop { opacity: 0; }
@keyframes rise { from { transform: translateY(100%); } }
@keyframes dim { from { opacity: 0; } }
#scene { position: relative; overflow: hidden; height: 158px; padding: 30px 20px 18px; display: flex; flex-direction: column; justify-content: flex-end;
  touch-action: none; cursor: grab; transition: color .3s; }
#scene::before { content: ""; position: absolute; z-index: 1; top: 8px; left: 50%; width: 40px; height: 5px; margin-left: -20px; border-radius: 3px; background: currentColor; opacity: .4; }
#scene svg { position: absolute; right: 26px; bottom: 0; width: 260px; height: 158px; overflow: visible; pointer-events: none; }
h2 { position: relative; margin: 0; font-size: 28px; line-height: 1.1; }
#sheet-state { position: relative; margin: 4px 0 0; font-size: 17px; font-weight: 600; font-variant-numeric: tabular-nums; }
.round { position: absolute; right: 16px; width: 44px; height: 44px; border-radius: 50%; display: grid; place-items: center;
  background: #2c162033; transition: transform .15s, background .3s, opacity .2s; }
.round::before { content: ""; position: absolute; inset: -4px; }
.round svg { position: static !important; overflow: visible; width: 22px !important; height: 22px !important; fill: none; stroke: currentColor; stroke-width: 2.4; stroke-linecap: round; stroke-linejoin: round; }
.round:active { transform: scale(.88); }
#done { top: 16px; }
#power { bottom: 16px; }
#power.on { background: #fff; color: #3a1f2b; }
#undo { bottom: 16px; right: 72px; }
.sheet { display: grid; grid-template-columns: minmax(0, 1fr); gap: 18px; padding: 18px 20px calc(18px + env(safe-area-inset-bottom, 0px)); }
#sheet-note { margin: 0; font-weight: 600; }
#modes { position: relative; display: grid; grid-template-columns: 1fr 1fr; padding: 3px; border-radius: 14px; background: #ffffff1a; }
#modes::before { content: ""; position: absolute; inset: 3px 50% 3px 3px; border-radius: 11px; background: #ffffff33; transition: transform .28s cubic-bezier(.3,1.2,.4,1); }
#modes.white::before { transform: translateX(100%); }
#modes button { position: relative; min-height: 40px; font-size: 16px; font-weight: 600; }
.pick { display: grid; grid-template-columns: minmax(0, 1fr) 72px; gap: 20px; height: min(258px, 100vw - 132px, 38dvh); }
#wheel { position: relative; height: 100%; aspect-ratio: 1; justify-self: center; border-radius: 50%; touch-action: none; cursor: pointer; }
#wheel canvas, #whites { position: absolute; inset: 0; width: 100%; height: 100%; border-radius: 50%; transition: opacity .25s; }
#whites { background: linear-gradient(#dfeaff, #fff3e4 45%, #ffb566); display: flex; flex-direction: column; justify-content: space-between; align-items: center;
  padding: 16px 0; color: #3a1f2bb3; font-size: 15px; font-weight: 600; opacity: 0; }
#wheel.white #whites { opacity: 1; }
#wheel.white canvas { opacity: 0; }
#wheel:focus-visible, #bright:focus-visible { outline: 3px solid #fff; outline-offset: 4px; }
#dot { position: absolute; width: 38px; height: 38px; margin: -19px; border-radius: 50%; border: 4px solid #fff; box-shadow: 0 2px 10px #0007; pointer-events: none;
  transition: transform .2s cubic-bezier(.3,1.5,.5,1); }
#wheel:not(.held) #dot { transition: transform .2s cubic-bezier(.3,1.5,.5,1), left .3s, top .3s; }
#wheel.held #dot { transform: translateY(-46px) scale(1.6); }
#bright { position: relative; border-radius: 26px; overflow: hidden; background: #ffffff1f; touch-action: none; cursor: ns-resize; transition: transform .2s cubic-bezier(.3,1.5,.5,1); }
#bright.held { transform: scale(1.05); }
#fill { position: absolute; inset: 0; background: var(--glow); transform-origin: bottom; transition: transform .25s, background .25s; }
#bright.held #fill { transition: none; }
#sun { position: absolute; left: 0; right: 0; bottom: 16px; margin: auto; width: 28px; height: 28px; fill: currentColor; stroke: currentColor; stroke-width: 2.2; stroke-linecap: round; }
.line { display: flex; justify-content: space-between; align-items: center; min-height: 32px; font-size: 16px; font-weight: 600; }
#edit { min-width: 44px; min-height: 44px; margin: -6px 0; text-align: right; font-size: 16px; font-weight: 600; color: #ffcd70; }
#colours { display: flex; gap: 14px; margin: 0 -20px; padding: 8px 22px 6px; overflow-x: auto; overscroll-behavior-x: contain; scrollbar-width: none; }
#colours::-webkit-scrollbar { display: none; }
#colours button { position: relative; flex: none; width: 46px; height: 46px; border-radius: 50%; -webkit-touch-callout: none; transition: transform .2s cubic-bezier(.3,1.5,.5,1), box-shadow .2s; }
#colours button.press { transform: scale(.86); }
#colours button.now { box-shadow: 0 0 0 3px #2f1a29, 0 0 0 6px #fff; }
#colours button.new { animation: pop .4s cubic-bezier(.3,1.6,.5,1); }
@keyframes pop { from { transform: scale(0); } }
#colours .add { border: 2.5px dashed var(--glow); font-size: 26px; line-height: 1; }
#colours .add:disabled { opacity: .3; }
#colours .gone { animation: jiggle .28s ease-in-out infinite alternate; }
#colours .gone:nth-child(even) { animation-delay: -.14s; }
@keyframes jiggle { from { rotate: -3deg; } to { rotate: 3deg; } }
#colours .gone::after { content: "\\00d7"; position: absolute; top: -6px; right: -6px; width: 22px; height: 22px; border-radius: 50%;
  background: #fff; color: #3a1f2b; font-size: 18px; line-height: 21px; font-weight: 700; }
[hidden] { display: none !important; }
@media (max-width: 359px) { #scene svg { right: 0; } h2 { font-size: 24px; } }
@media (prefers-reduced-motion: reduce) { .card, .room, .top, svg .fade { transition: none; } dialog, dialog::backdrop, #colours button { animation: none !important; } #dot, #fill, #bright, .round, #modes::before { transition: none !important; } svg * { animation: none !important; } .room.wait { animation: none; background: #ffffff3d; } }
</style>
<div class="card">
<header><h1 id="title"></h1><p id="line"></p><p id="notice" role="status"></p></header>
<div class="house">
<svg viewBox="0 6 390 394" aria-hidden="true">
<path id="stars" d="M20 14 h.01 M96 -2 h.01 M118 28 h.01 M258 14 h.01 M344 8 h.01 M372 52 h.01 M16 72 h.01 M340 -62 h.01 M376 -30 h.01 M270 -74 h.01" stroke="#fff3e4" stroke-width="3.5" stroke-linecap="round"/>
<circle id="orb" class="fade" r="22" fill="var(--orb)"/>
${cloud("cloud3", 316, -66, 0.8)}${cloud("cloud1", 2, 38, 0.9)}${cloud("cloud2", 312, 26, 0.86)}
<path id="fog" d="M10 -8 H120 M250 4 H380 M-6 62 H70 M330 74 H400 M-10 250 H30 M360 290 H400" opacity=".6"/>
<path id="wind" d="M8 40 H60 a9 9 0 1 0 -9 -9 M2 56 H44 M330 30 H372 a8 8 0 1 0 -8 -8 M336 46 H386" opacity=".55"/>
<path id="bolt" d="M368 46 L352 74 H364 L358 98 L384 66 H370 L379 46Z" fill="#ffcd70"/>
<path id="rain" d="${falling("l-3 13")}"/><path id="rain2" d="${falling("l-4 16", 15)}"/><path id="snow" d="${falling("h.01", 8)}"/>
<path d="M0 352 C60 318 90 340 130 336 L390 330 L390 400 L0 400Z" fill="var(--hill)"/>
<rect x="292" y="20" width="28" height="60" fill="#8f3f3c"/>
<path d="M8 100 L195 12 L382 100Z" fill="#4f7a4a"/><path d="M195 12 L382 100 L195 100Z" fill="#42683e"/>
<rect x="24" y="100" width="342" height="286" fill="#fff3e4"/>
<rect id="study-wall" class="fade" x="34" y="110" width="172" height="124" rx="4"/>
<rect x="216" y="110" width="140" height="124" rx="4" fill="#5d3c4b"/>
<rect id="living-wall" class="fade" x="34" y="244" width="198" height="132" rx="4"/>
<rect id="kitchen-wall" class="fade" x="242" y="244" width="114" height="132" rx="4"/>
<rect x="52" y="192" width="104" height="7" rx="2" fill="#8f3f3c"/>
<path d="M60 199 V234 M148 199 V234" stroke="#8f3f3c" stroke-width="5"/>
<rect x="66" y="166" width="38" height="24" rx="3" fill="#2c1620"/><path d="M85 190 V193" stroke="#2c1620" stroke-width="6"/>
<path d="M134 192 V170 L122 156" stroke="#2c1620" stroke-width="4" fill="none" stroke-linecap="round"/>
<path id="study-shade" class="fade" d="M108 164 L122 144 L134 156Z"/>
<rect x="170" y="176" width="26" height="58" rx="3" fill="#4f7a4a"/>
<path d="M172 192 H194 M172 210 H194" stroke="#f3c3b1" stroke-width="3"/>
<rect x="236" y="198" width="104" height="26" rx="5" fill="#e98b7c"/><rect x="230" y="172" width="9" height="62" rx="3" fill="#8f3f3c"/>
<rect x="242" y="188" width="30" height="13" rx="6" fill="#fff3e4"/><path d="M338 224 V234" stroke="#8f3f3c" stroke-width="6"/>
<rect x="296" y="128" width="40" height="34" rx="3" fill="#8b6a86"/><path d="M316 128 V162 M296 145 H336" stroke="#5d3c4b" stroke-width="3"/>
<path d="M58 372 V298" stroke="#2c1620" stroke-width="4"/><path d="M44 374 H72" stroke="#2c1620" stroke-width="5" stroke-linecap="round"/>
<path id="living-shade" class="fade" d="M40 304 L48 276 H68 L76 304Z"/>
<rect x="82" y="330" width="62" height="34" rx="9" fill="#4f7a4a"/><rect x="80" y="346" width="66" height="22" rx="7" fill="#5f8c58"/>
<rect x="156" y="340" width="70" height="36" rx="3" fill="#8f3f3c"/><path d="M191 344 V372" stroke="#6f2d2c" stroke-width="2"/>
<rect x="166" y="300" width="46" height="13" rx="3" fill="#dfe3e4"/><rect x="170" y="312" width="38" height="22" fill="#b9c0c3"/>
<rect x="164" y="333" width="52" height="7" rx="2" fill="#dfe3e4"/>
<circle id="pilot" class="fade" cx="180" cy="306" r="4"/><circle cx="200" cy="306" r="4" fill="#5b4a3a"/>
<path d="M189 314 V320 M182 321 H203" stroke="#2c1620" stroke-width="4"/><rect x="185" y="326" width="10" height="7" rx="1" fill="#fff3e4"/>
<path id="steam" class="fade" d="M176 295 C170 288 182 284 176 276 M192 295 C186 288 198 284 192 276 M207 295 C201 288 213 284 207 276" stroke="#fff3e4" stroke-width="3" fill="none" stroke-linecap="round"/>
<rect x="250" y="272" width="98" height="28" rx="2" fill="#8f3f3c"/><path d="M283 272 V300 M316 272 V300" stroke="#6f2d2c" stroke-width="2"/>
<rect id="kitchen-shade" class="fade" x="250" y="301" width="98" height="5" rx="2"/>
<path id="glow" class="fade" d="M250 306 H348 L354 338 H244Z" fill="#ffe9ac"/>
<rect x="244" y="338" width="110" height="7" fill="#fff3e4"/><rect x="248" y="345" width="102" height="31" fill="#5f8c58"/>
<path d="M282 345 V376 M316 345 V376" stroke="#42683e" stroke-width="2"/><path d="M262 338 V328 H280 V338Z" fill="#e98b7c"/>
<rect x="0" y="386" width="390" height="14" fill="#42683e"/>
</svg>
<div class="room" style="left:55.4%;top:26.4%;width:35.9%">Bedroom</div>
<button id="sky"></button>
<button id="study" class="room" style="left:8.7%;top:26.4%;width:44.1%;height:31.5%"></button>
<button id="living" class="room" style="left:8.7%;top:60.4%;width:30.3%;height:33.5%"></button>
<button id="coffee" class="room" style="left:39%;top:60.4%;width:20.5%;height:33.5%"></button>
<button id="kitchen" class="room" style="left:62%;top:60.4%;width:29.3%;height:33.5%"></button>
</div>
<div class="panel">
<div class="dimmers"></div>
<div class="row"><div><b id="coffee-name"></b><span id="coffee-line"></span></div><button id="switch"></button></div>
</div>
</div>
<dialog id="sheet" aria-labelledby="sheet-name">
<div id="scene">
<svg viewBox="0 0 260 158" aria-hidden="true">
<g id="scene-living"><rect x="-400" y="146" width="720" height="12" fill="#2c162040"/><path d="M104 146 V66" stroke="#2c1620" stroke-width="5"/><path d="M84 146 H124" stroke="#2c1620" stroke-width="7" stroke-linecap="round"/><path class="shade" d="M74 72 L88 24 H120 L134 72Z"/></g>
<g id="scene-study"><rect x="20" y="136" width="300" height="9" rx="3" fill="#8f3f3c"/><path d="M36 145 V158" stroke="#8f3f3c" stroke-width="7"/><path d="M112 134 H146 M130 132 V84 L104 56" stroke="#2c1620" stroke-width="6" fill="none" stroke-linecap="round" stroke-linejoin="round"/><path class="shade" d="M64 78 L96 34 L124 62Z"/></g>
</svg>
<h2 id="sheet-name"></h2><p id="sheet-state"></p>
<button id="done" class="round" aria-label="Close"><svg viewBox="0 0 24 24"><path d="M6 6 L18 18 M18 6 L6 18"/></svg></button>
<button id="undo" class="round" aria-label="Put it back as it was"><svg viewBox="0 0 24 24"><path d="M8 5 L4 9 L8 13 M4 9 H14 a5 5 0 0 1 0 10 H9"/></svg></button>
<button id="power" class="round"><svg viewBox="0 0 24 24"><path d="M12 3 V11 M7 6.5 a8 8 0 1 0 10 0"/></svg></button>
</div>
<div class="sheet">
<p id="sheet-note" role="status"></p>
<div id="modes"><button id="mode-colour">Colour</button><button id="mode-white">White</button></div>
<div class="pick">
<div id="wheel" tabindex="0" role="slider"><canvas width="520" height="520"></canvas><div id="whites"><span>Cool</span><span>Warm</span></div><div id="dot"></div></div>
<div id="bright" tabindex="0" role="slider" aria-label="Brightness" aria-orientation="vertical" aria-valuemin="0" aria-valuemax="100"><div id="fill"></div>
<svg id="sun" viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/><path d="M12 2.5 V4 M12 20 V21.5 M2.5 12 H4 M20 12 H21.5 M5.3 5.3 L6.3 6.3 M17.7 17.7 L18.7 18.7 M18.7 5.3 L17.7 6.3 M6.3 17.7 L5.3 18.7"/></svg></div>
</div>
<div><div class="line"><span>My colours</span><button id="edit"></button></div><div id="colours"></div></div>
</div>
</dialog>`;

class OurHomeCard extends (globalThis.HTMLElement ?? class {}) {
  setConfig(config) {
    this._config = checkConfig(config);
    this._pending = new Map(); // entity -> what we are waiting for
    this._drag = {}; // room -> level under the finger
    this._problem = "";
    this._build();
    if (this._hass) this._update();
  }

  set hass(hass) {
    const before = this._hass;
    this._hass = hass;
    if (!this._config) return;
    // Home Assistant sends a new object for every change in the house.
    if (before && before.states === hass.states && before.themes === hass.themes && before.user === hass.user) return;
    for (const [entity, wait] of this._pending) {
      if (hass.states[entity] !== wait.from) this._settle(entity);
    }
    this._update();
  }

  connectedCallback() {
    this._clock = setInterval(() => this._hass && this._update(), 20000);
    if (this._hass && this._config) this._update();
  }

  disconnectedCallback() {
    clearInterval(this._clock);
    for (const entity of [...(this._pending?.keys() ?? [])]) this._settle(entity);
    clearTimeout(this._problemTimer);
  }

  getCardSize() { return 14; }
  getGridOptions() { return { columns: "full" }; }

  _build() {
    const root = this.shadowRoot ?? this.attachShadow({ mode: "open" });
    root.innerHTML = TEMPLATE;
    this._el = Object.fromEntries([...root.querySelectorAll("[id]")].map((n) => [n.id, n]));
    this._card = root.querySelector(".card");
    this._dimmers = {};
    this._colours = null; // the viewer's saved colours, once read
    for (const room of ROOMS) this._press(this._el[room], () => this._toggle(this._config[room]), () => this._more(room));
    this._el.sky.addEventListener("click", () => this._details(this._config.weather));
    this._buildSheet();
    for (const id of ["coffee", "switch"]) {
      this._press(this._el[id], () => this._toggle(this._config.coffee), () => this._details(this._config.coffee.entity));
    }
    for (const room of ["living", "study"]) {
      if (this._config[room].entity.startsWith("light.")) this._addDimmer(room, root.querySelector(".dimmers"));
    }
  }

  _addDimmer(room, parent) {
    const box = document.createElement("div");
    const top = document.createElement("button");
    top.className = "top";
    const name = document.createElement("span"), value = document.createElement("span");
    name.textContent = this._config[room].name;
    top.append(name, value);
    top.setAttribute("aria-label", `${this._config[room].name}: colour and brightness`);
    this._press(top, () => this._more(room), () => this._more(room));
    const input = document.createElement("input");
    Object.assign(input, { type: "range", min: 0, max: 100 });
    input.setAttribute("aria-label", `${this._config[room].name} brightness`);
    input.addEventListener("input", () => { if (held) return; this._drag[room] = Number(input.value); this._update(); });
    let held = false; // a long press must not also change the brightness
    this._press(input, () => {}, () => { held = true; delete this._drag[room]; this._more(room); });
    input.addEventListener("pointerdown", () => { held = false; });
    input.addEventListener("change", () => {
      if (held) { delete this._drag[room]; this._update(); return; }
      const level = Number(input.value);
      const entity = this._config[room].entity;
      const call = level ? ["light", "turn_on", { brightness_pct: level }] : ["light", "turn_off", {}];
      this._call(entity, this._config[room].name, ...call).then(() => {
        if (this._drag[room] === level) delete this._drag[room]; // unless the finger has moved on
        this._update();
      });
    });
    box.append(top, input);
    parent.append(box);
    this._dimmers[room] = { input, value };
  }

  _fire(target, type, detail) {
    const event = new Event(type, { bubbles: true, composed: true });
    event.detail = detail;
    target.dispatchEvent(event);
  }

  _details(entity) { this._fire(this, "hass-more-info", { entityId: entity }); }

  /** Tap for one thing, press and hold for another. Moving the finger cancels the hold. */
  _press(node, tap, hold) {
    let timer, start, held = false;
    const stop = () => { clearTimeout(timer); node.classList.remove("press"); };
    node.addEventListener("pointerdown", (e) => {
      held = false;
      if (e.button || node.disabled) return;
      start = [e.clientX, e.clientY];
      node.classList.add("press");
      timer = setTimeout(() => { held = true; stop(); this._fire(window, "haptic", "medium"); hold(); }, HOLD_MS);
    });
    node.addEventListener("pointermove", (e) => {
      if (start && Math.hypot(e.clientX - start[0], e.clientY - start[1]) > 10) stop();
    });
    for (const type of ["pointerup", "pointercancel", "pointerleave"]) node.addEventListener(type, stop);
    node.addEventListener("contextmenu", (e) => e.preventDefault());
    node.addEventListener("click", () => { if (!held) tap(); held = false; });
  }

  /** The colour sheet for a colour lamp, Home Assistant's own dialog for anything else. */
  _more(room) {
    const { entity, name } = this._config[room];
    const modes = this._hass.states[entity]?.attributes.supported_color_modes ?? [];
    const wheel = modes.some((m) => ["hs", "xy", "rgb", "rgbw", "rgbww"].includes(m));
    if (!wheel) return this._details(entity);
    const { min_color_temp_kelvin: min = 2500, max_color_temp_kelvin: max = 6500 } = this._hass.states[entity].attributes;
    // "mine" is what the finger has chosen, shown until the lamp reports back.
    this._lamp = { room, entity, name, min, max, mine: {}, next: null, busy: false };
    this._lamp.before = this._chosen();
    const el = this._el;
    el["sheet-name"].textContent = name;
    for (const key of ["living", "study"]) el[`scene-${key}`].style.display = key === room ? "" : "none";
    el.modes.hidden = !modes.includes("color_temp");
    this._white = false; // always opens on the wheel
    this._note("");
    this._editing = false;
    this._paintWheel();
    this._drawColours();
    this._update();
    if (!el.sheet.open) el.sheet.showModal();
    this._loadColours();
  }

  /** Softer than the usual wheel: no bright spokes, and more room for pale colours. */
  _paintWheel() {
    const canvas = this._el.wheel.querySelector("canvas");
    if (canvas.dataset.done) return;
    canvas.dataset.done = 1;
    const size = canvas.width, half = size / 2, context = canvas.getContext("2d");
    const image = context.createImageData(size, size);
    for (let y = 0, i = 0; y < size; y++) {
      for (let x = 0; x < size; x++, i += 4) {
        const dx = x - half, dy = y - half, far = Math.hypot(dx, dy) / half;
        if (far > 1.01) continue;
        const hue = Math.atan2(dx, -dy) * 180 / Math.PI + 360, strength = Math.min(1, far) ** SPREAD;
        for (let n = 0; n < 3; n++) {
          const k = ([5, 3, 1][n] + hue / 60) % 6, t = Math.max(0, Math.min(k, 4 - k, 1));
          image.data[i + n] = 255 * (1 - strength * 0.94 * t * t * (3 - 2 * t));
        }
        image.data[i + 3] = 255;
      }
    }
    context.putImageData(image, 0, 0);
  }

  _note(text) { this._el["sheet-note"].textContent = text; this._el["sheet-note"].hidden = !text; }

  _tick() { this._fire(window, "haptic", "selection"); }

  _buildSheet() {
    const el = this._el, sheet = el.sheet;
    const still = globalThis.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    const close = async (from = 0) => {
      if (sheet.classList.contains("closing")) return;
      sheet.classList.add("closing");
      if (!still) {
        const slide = sheet.animate([{ transform: `translateY(${from}px)` }, { transform: "translateY(100%)" }], { duration: 220, easing: "ease-in", fill: "forwards" });
        await Promise.race([slide.finished, new Promise((done) => setTimeout(done, 300))]);
        slide.cancel();
      }
      sheet.close();
    };
    el.done.addEventListener("click", () => close());
    sheet.addEventListener("cancel", (e) => { e.preventDefault(); close(); });
    // Only a tap that starts on the backdrop closes: letting go after the long press must not.
    let outside = false;
    sheet.addEventListener("pointerdown", (e) => { outside = e.target === sheet; });
    sheet.addEventListener("click", (e) => { if (outside && e.target === sheet) close(); });
    sheet.addEventListener("close", () => {
      sheet.classList.remove("closing");
      sheet.style.transform = "";
      this._lamp = null;
      this._update();
    });

    // Pull the picture of the lamp down to close: far enough, or with a flick.
    let pull = null;
    el.scene.addEventListener("pointerdown", (e) => {
      if (e.target.closest("button")) return;
      pull = { from: e.clientY, y: 0, at: e.timeStamp, speed: 0 };
      el.scene.setPointerCapture(e.pointerId);
    });
    el.scene.addEventListener("pointermove", (e) => {
      if (!pull) return;
      const y = e.clientY - pull.from, time = e.timeStamp - pull.at;
      if (time > 0) pull.speed = (y - pull.y) / time;
      Object.assign(pull, { y, at: e.timeStamp });
      sheet.style.transform = `translateY(${y > 0 ? y : y / 8}px)`;
    });
    const letGo = (e) => {
      if (!pull) return;
      const { y, speed } = pull;
      pull = null;
      sheet.style.transform = "";
      if (e.type === "pointerup" && (y > 120 || (y > 24 && speed > 0.5))) close(y);
      else if (y > 0 && !still) sheet.animate([{ transform: `translateY(${y}px)` }, { transform: "none" }], { duration: 320, easing: "cubic-bezier(.2,1.3,.4,1)" });
    };
    for (const type of ["pointerup", "pointercancel"]) el.scene.addEventListener(type, letGo);

    el.power.addEventListener("click", () => {
      this._fire(window, "haptic", "light");
      this._paint(this._chosen().level ? { level: 0 } : { on: true });
    });
    el.undo.addEventListener("click", () => {
      const { colour, level } = this._lamp.before;
      this._fire(window, "haptic", "light");
      this._paint(level ? { ...colour, level } : { level: 0 });
      if (colour) this._white = !colour.hs;
      this._update();
    });
    for (const white of [false, true]) {
      el[white ? "mode-white" : "mode-colour"].addEventListener("click", () => { this._tick(); this._white = white; this._update(); });
    }

    this._follow(el.wheel, (e) => {
      const box = el.wheel.getBoundingClientRect(), half = box.width / 2, { min, max } = this._lamp;
      const x = e.clientX - box.left - half, y = e.clientY - box.top - half;
      if (this._white) {
        const kelvin = Math.round((max - (Math.max(-1, Math.min(1, y / half / WHITE_REACH)) + 1) / 2 * (max - min)) / 50) * 50;
        this._notch(kelvin / 500);
        return this._paint({ kelvin: Math.max(min, Math.min(max, kelvin)) });
      }
      const hue = (Math.round(Math.atan2(x, -y) * 180 / Math.PI) + 360) % 360;
      this._notch(hue / 30);
      this._paint({ hs: [hue, Math.round(Math.min(1, Math.hypot(x, y) / half) ** SPREAD * 100)] });
    });
    el.wheel.addEventListener("keydown", (e) => {
      const step = { ArrowLeft: [-5, 0], ArrowRight: [5, 0], ArrowUp: [0, 5], ArrowDown: [0, -5] }[e.key];
      if (!step) return;
      e.preventDefault();
      const { colour } = this._chosen(), { min, max } = this._lamp;
      if (this._white) return this._paint({ kelvin: Math.max(min, Math.min(max, (colour?.kelvin ?? min) + (step[0] + step[1]) * 20)) });
      const [hue, saturation] = colour?.hs ?? [30, 50];
      this._paint({ hs: [(hue + step[0] + 360) % 360, Math.max(0, Math.min(100, saturation + step[1]))] });
    });

    // Like the iPhone's own: drag from anywhere to go up or down, tap to jump there.
    let start = null;
    const setLevel = (level) => {
      level = Math.max(0, Math.min(100, Math.round(level)));
      if (level === this._chosen().level) return;
      this._notch(level === 100 ? 11 : level / 10); // both ends get their own tick
      this._paint({ level });
    };
    this._follow(el.bright, (e) => {
      const box = el.bright.getBoundingClientRect();
      start ??= { y: e.clientY, level: this._chosen().level, moved: false };
      if (Math.abs(e.clientY - start.y) > 4) start.moved = true;
      if (start.moved) setLevel(start.level + (start.y - e.clientY) / box.height * 100);
    }, (e) => {
      const box = el.bright.getBoundingClientRect();
      if (start && !start.moved && e.type === "pointerup") setLevel(Math.max(1, (box.bottom - e.clientY) / box.height * 100));
      start = null;
    });
    el.bright.addEventListener("keydown", (e) => {
      const step = { ArrowUp: 5, ArrowRight: 5, ArrowDown: -5, ArrowLeft: -5 }[e.key];
      if (step) { e.preventDefault(); setLevel(this._chosen().level + step); }
    });
    el.edit.addEventListener("click", () => { this._editing = !this._editing; this._drawColours(); });
  }

  /** Follow one finger on a control, from touching it to letting go. */
  _follow(node, move, end = () => {}) {
    let finger = null;
    node.addEventListener("pointerdown", (e) => {
      if (finger !== null || e.button) return;
      finger = e.pointerId;
      node.setPointerCapture(finger);
      node.classList.add("held");
      this._mark = null;
      move(e);
    });
    node.addEventListener("pointermove", (e) => { if (e.pointerId === finger) move(e); });
    for (const type of ["pointerup", "pointercancel"]) {
      node.addEventListener(type, (e) => {
        if (e.pointerId !== finger) return;
        finger = null;
        node.classList.remove("held");
        end(e);
      });
    }
  }

  /** A small tick under the finger each time a drag passes a step. */
  _notch(value) {
    const mark = Math.ceil(value);
    if (this._mark !== null && this._mark !== mark) this._tick();
    this._mark = mark;
  }

  /** The lamp in the sheet: what was just chosen, else what the lamp says. */
  _chosen() {
    const { entity, mine, last } = this._lamp, state = this._hass.states[entity];
    const real = state?.state === "on" ? Math.max(1, Math.round((state.attributes.brightness ?? 255) / 2.55)) : 0;
    const level = mine.level ?? (real || (mine.on ? last || 100 : 0));
    const chosen = mine.hs ? { hs: mine.hs } : mine.kelvin ? { kelvin: mine.kelvin } : null;
    return { level, colour: level ? chosen ?? (real ? lampColour(state.attributes) : null) : null };
  }

  /** Change the lamp: { hs } or { kelvin }, { level } from 0, or { on }. Only the newest change waits its turn. */
  _paint(change) {
    const lamp = this._lamp, { mine } = lamp, next = { ...lamp.next };
    lamp.last = this._chosen().level || lamp.last;
    if (change.hs || change.kelvin) {
      for (const key of ["hs", "kelvin"]) delete mine[key];
      for (const key of ["hs_color", "color_temp_kelvin"]) delete next[key];
      if (change.hs) next.hs_color = change.hs;
      else next.color_temp_kelvin = change.kelvin;
    }
    if (change.level === undefined) { // a colour, or the power button, also turns it on
      if (mine.level === 0) delete mine.level;
      if (next.brightness_pct === 0) delete next.brightness_pct;
      mine.on = true;
    } else {
      next.brightness_pct = change.level;
      if (!change.level) delete mine.on;
    }
    Object.assign(mine, change);
    lamp.next = next;
    clearTimeout(lamp.timer);
    this._update();
    if (!lamp.busy) this._send(lamp);
  }

  async _send(lamp) {
    lamp.busy = true;
    while (lamp.next) {
      const data = lamp.next;
      lamp.next = null;
      try {
        const off = data.brightness_pct === 0;
        await this._hass.callService("light", off ? "turn_off" : "turn_on", off ? {} : data, { entity_id: lamp.entity });
        if (this._lamp === lamp) this._note("");
      } catch {
        this._fire(window, "haptic", "failure");
        if (this._lamp === lamp) this._note(`${lamp.name} did not respond. Try again.`);
        else this._say(`${lamp.name} did not respond. Try again.`);
      }
      await new Promise((done) => setTimeout(done, 250)); // a lamp cannot follow every movement
    }
    lamp.busy = false;
    lamp.timer = setTimeout(() => { lamp.mine = {}; this._update(); }, 1500);
  }

  // Saved colours belong to the person, in Home Assistant's own per-user storage,
  // so they follow them to every device and work without admin rights.
  async _loadColours() {
    try {
      const { value } = await this._hass.callWS({ type: "frontend/get_user_data", key: STORE });
      this._colours = value?.colours ?? STARTERS;
    } catch { this._note("Your saved colours could not be read."); }
    this._drawColours();
  }

  async _saveColours(colours, added = false) {
    const before = this._colours;
    this._colours = colours;
    this._drawColours(added);
    this._fire(window, "haptic", added ? "success" : "light");
    try {
      await this._hass.callWS({ type: "frontend/set_user_data", key: STORE, value: { colours } });
      this._note("");
    } catch {
      this._colours = before;
      this._note("That could not be saved. Try again.");
      this._drawColours();
    }
  }

  _drawColours(added = false) {
    if (!this._lamp) return;
    const colours = this._colours ?? [];
    if (!colours.length) this._editing = false;
    this._el.edit.textContent = this._editing ? "Done" : "Edit";
    this._el.edit.style.visibility = colours.length ? "" : "hidden"; // keeps its room, so the sheet does not jump
    const buttons = colours.map((colour, index) => {
      const button = document.createElement("button");
      button.style.background = css(shown(colour));
      const label = colour.hs ? `hue ${colour.hs[0]}, strength ${colour.hs[1]}%` : `white ${colour.kelvin} K`;
      button.setAttribute("aria-label", this._editing ? `Remove ${label}` : `Use ${label}`);
      button.classList.toggle("gone", this._editing);
      button.classList.toggle("new", added && index === 0);
      this._press(button, () => {
        if (this._editing) return this._saveColours(colours.filter((_, i) => i !== index));
        this._fire(window, "haptic", "light");
        this._white = !colour.hs;
        this._paint(colour);
      }, () => { this._editing = true; this._drawColours(); });
      return button;
    });
    this._add = null;
    if (this._colours) {
      const add = this._add = document.createElement("button");
      add.className = "add";
      add.textContent = "+";
      add.setAttribute("aria-label", "Save this colour");
      add.addEventListener("click", () => this._saveColours([this._chosen().colour, ...this._colours].slice(0, 18), true));
      buttons.unshift(add); // first, so it stays put and new colours land beside it
    }
    this._el.colours.replaceChildren(...buttons);
    if (added) this._el.colours.scrollLeft = 0;
    this._markColours();
  }

  /** Ring the saved colour that is in use. */
  _markColours() {
    const { colour } = this._chosen(), colours = this._colours ?? [];
    colours.forEach((saved, i) => this._el.colours.children[i + 1]?.classList.toggle("now", !this._editing && sameColour(saved, colour)));
    if (this._add) this._add.disabled = this._editing || !colour || colours.some((saved) => sameColour(saved, colour));
  }

  _drawSheet() {
    const el = this._el, { colour, level } = this._chosen(), { before, min, max } = this._lamp;
    const paint = wall(level, colour), glow = shown(colour);
    el.sheet.style.setProperty("--glow", css(level ? glow : [183, 154, 143]));
    el.sheet.style.background = css(mix([47, 26, 41], glow, level ? 0.1 : 0));
    // Light spreads from the lamp shade, further when it is brighter.
    const light = css(mix(paint, [255, 255, 255], level ? 0.25 + level / 250 : 0));
    el.scene.style.background = `radial-gradient(circle at calc(100% - 180px) 34%, ${light}, ${css(paint)} ${60 + level * 1.6}px)`;
    el.scene.style.color = isPale(paint) ? "#3a1f2b" : "#fff3e4";
    for (const shade of el.scene.querySelectorAll(".shade")) shade.style.fill = level ? css(mix(glow, [255, 255, 255], 0.8)) : "#b79a8f";
    el["sheet-state"].textContent = level ? `${level}%` : "Off";
    el.power.classList.toggle("on", level > 0);
    el.power.setAttribute("aria-label", level ? "Turn off" : "Turn on");
    el.undo.hidden = level === before.level && (sameColour(colour, before.colour) || !colour === !before.colour && !colour);

    const white = this._white;
    el.modes.classList.toggle("white", white);
    el.wheel.classList.toggle("white", white);
    el["mode-colour"].setAttribute("aria-pressed", String(!white));
    el["mode-white"].setAttribute("aria-pressed", String(white));
    el.wheel.setAttribute("aria-label", white ? "White, warm to cool" : "Colour");
    el.wheel.setAttribute("aria-valuetext", colour?.hs ? `hue ${colour.hs[0]}, strength ${colour.hs[1]}%` : colour ? `${colour.kelvin} K` : "none");
    el.dot.hidden = !colour || !colour.hs !== white;
    if (!el.dot.hidden) {
      let x = 0, y;
      if (white) y = ((max - colour.kelvin) / (max - min) * 2 - 1) * WHITE_REACH;
      else {
        const angle = colour.hs[0] * Math.PI / 180, far = (colour.hs[1] / 100) ** (1 / SPREAD);
        x = Math.sin(angle) * far;
        y = -Math.cos(angle) * far;
      }
      el.dot.style.left = `${50 + x * 50}%`;
      el.dot.style.top = `${50 + y * 50}%`;
      el.dot.style.background = css(glow);
    }
    el.fill.style.transform = `scaleY(${level / 100})`;
    el.sun.style.color = level > 14 && isPale(glow) ? "#3a1f2b" : "#fff3e4";
    el.bright.setAttribute("aria-valuenow", level);
    this._markColours();
  }

  _toggle({ entity, name }) {
    if (this._pending.has(entity)) return;
    const on = this._hass.states[entity]?.state === "on";
    // Say which way, so two quick taps on two phones cannot cancel out.
    this._call(entity, name, "homeassistant", on ? "turn_off" : "turn_on", {});
  }

  /** Resolves when the device has answered, failed or stayed silent too long. */
  _call(entity, name, domain, service, data) {
    this._fire(window, "haptic", "light");
    this._settle(entity);
    const from = this._hass.states[entity];
    return new Promise((done) => {
      const fail = () => {
        if (this._pending.get(entity)?.done !== done) return;
        this._settle(entity);
        this._fire(window, "haptic", "failure");
        this._say(`${name} did not respond. Try again.`);
      };
      this._pending.set(entity, { from, done, timer: setTimeout(fail, REPLY_MS) });
      this._update();
      this._hass.callService(domain, service, data, { entity_id: entity }).then(() => {
        // Asking for what is already so changes nothing, so do not wait for news.
        const same = service === "turn_off" ? from?.state === "off" : from?.state === "on" &&
          Math.abs(from.attributes.brightness / 2.55 - data.brightness_pct) < 1;
        if (same && this._pending.get(entity)?.done === done) this._settle(entity);
      }, fail);
    });
  }

  _settle(entity) {
    const wait = this._pending.get(entity);
    if (!wait) return;
    clearTimeout(wait.timer);
    this._pending.delete(entity);
    wait.done();
  }

  _say(text) {
    this._problem = text;
    clearTimeout(this._problemTimer);
    this._problemTimer = setTimeout(() => { this._problem = ""; this._update(); }, 6000);
    this._update();
  }

  _update() {
    const el = this._el, view = describe(this._hass, this._config);
    const text = (node, value) => { if (node.textContent !== value) node.textContent = value; };
    this._sky(view);
    text(el.title, view.title);
    text(el.line, view.line);
    text(el.notice, this._problem || view.notice);

    let livingPale = false;
    for (const [key, room] of Object.entries(view.rooms)) {
      const chosen = this._lamp?.room === key ? this._chosen() : room;
      const level = this._drag[key] ?? chosen.level, colour = chosen.colour;
      const lit = level > 0, paint = wall(level, colour);
      if (key === "living") livingPale = isPale(paint);
      el[`${key}-wall`].style.fill = css(paint);
      el[`${key}-shade`].style.fill = lit ? css(mix(shown(colour), [255, 255, 255], 0.75)) : key === "kitchen" ? "#5d3c4b" : "#b79a8f";
      if (key === "kitchen") el.glow.style.opacity = lit ? 0.8 : 0;
      text(el[key], `${ROOM_NAMES[key]} ${room.dead ? "?" : lit ? "on" : "off"}`);
      this._button(el[key], room, isPale(paint));
      const dimmer = this._dimmers[key];
      if (dimmer) {
        dimmer.input.disabled = room.dead;
        if (Number(dimmer.input.value) !== level) dimmer.input.value = level;
        const edge = level === 100 ? "100%" : `calc(22px + (100% - 44px) * ${level / 100})`;
        dimmer.input.style.background = lit ? `linear-gradient(90deg, ${css(shown(colour))} ${edge}, #2f4d2d ${edge})` : "";
        text(dimmer.value, room.dead ? "" : lit ? `${level}%` : "Off");
      }
    }

    const { coffee } = view;
    el.pilot.style.fill = coffee.on ? "#ff7a3d" : "#5b4a3a";
    el.steam.style.opacity = coffee.on ? 1 : 0;
    text(el.coffee, this._config.coffee.label ?? "Coffee");
    this._button(el.coffee, coffee, livingPale);
    text(el["coffee-name"], coffee.name);
    text(el["coffee-line"], coffee.line);
    text(el.switch, coffee.on ? "Turn off" : "Turn on");
    el.switch.disabled = coffee.dead || this._pending.has(coffee.entity);
    if (this._lamp) this._drawSheet();
  }

  _sky({ sky, weather }) {
    const el = this._el, show = (id, on) => { el[id].style.display = on ? "" : "none"; };
    this._card.className = ["card", sky.time, sky.grey && "grey", (sky.rain || sky.bolt) && "wet"].filter(Boolean).join(" ");
    // Low sun sets behind the roof: left in the morning, right in the evening.
    const low = sky.time === "golden";
    el.orb.setAttribute("cx", low && !sky.rising ? 350 : 58);
    el.orb.setAttribute("cy", low ? 66 : 38);
    show("orb", !sky.grey);
    for (const n of [1, 2, 3]) show(`cloud${n}`, sky.clouds >= n);
    show("stars", sky.stars);
    show("rain", sky.rain > 0);
    show("rain2", sky.rain > 1);
    for (const id of ["snow", "bolt", "wind", "fog"]) show(id, sky[id]);
    el.sky.hidden = !weather;
    el.sky.setAttribute("aria-label", `Weather: ${weather}. Show the forecast`);
  }

  _button(node, item, pale) {
    node.disabled = item.dead;
    node.classList.toggle("lit", pale);
    node.classList.toggle("wait", this._pending.has(item.entity));
    node.setAttribute("aria-pressed", String(item.on));
    node.setAttribute("aria-label", item.dead ? `${item.name}, not responding` : item.name);
  }
}

if (globalThis.customElements && !customElements.get("our-home-card")) {
  customElements.define("our-home-card", OurHomeCard);
  (window.customCards ??= []).push({ type: "our-home-card", name: "Our home", description: "A tappable drawing of the house" });
}
