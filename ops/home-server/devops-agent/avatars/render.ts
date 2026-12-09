// Render an avatar definition to a 640px HTML page for a headless-browser screenshot (see README.md).
//   AVATAR_REPO=/path/to/open-bot-avatar node render.ts marvin.json '#f2b134' '#1e2b4a' marvin.html
import { readFileSync, writeFileSync } from 'node:fs';

const repo = process.env.AVATAR_REPO;
if (!repo) throw new Error('set AVATAR_REPO to an open-bot-avatar checkout');
const { renderAvatarSvg, validateAvatar } = await import(`${repo}/packages/core/src/index.ts`);

const [file, color, bg, out] = process.argv.slice(2);
const r = validateAvatar(JSON.parse(readFileSync(file, 'utf8')));
if (!r.ok) { console.error(r.errors); process.exit(1); }
const svg = renderAvatarSvg(r.value, { color, size: 500, mood: 'happy', gaze: { x: 0, y: 0.1, weight: 1 } });
writeFileSync(out, `<!doctype html><html><body style="margin:0;width:640px;height:640px;background:${bg};display:grid;place-items:center">${svg}</body></html>`);
