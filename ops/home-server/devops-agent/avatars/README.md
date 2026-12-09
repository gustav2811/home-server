# Bot avatars

The Telegram profile photos of the two agents, made with [open-bot-avatar](https://github.com/DominikScholz/open-bot-avatar) (MIT): one SVG silhouette plus eye placement per avatar, rendered flat with the happy mood.

| Bot | Object | Body | Background | Files |
| --- | --- | --- | --- | --- |
| Marvin (@marvin_devops_bot) | A house with a chimney: the steward of the home server | `#f2b134` | `#1e2b4a` | `marvin.json`, `marvin.jpg` |
| Kino (@kino_curator_bot) | A film camera with two reels: the repertory-cinema programmer | `#e8434f` | `#f4ead6` | `kino.json`, `kino.jpg` |

Both definitions pass the engine's strict validator. A concierge bell was tried for Marvin first; in one flat colour it read as a beanie hat.

## Regenerate

```bash
git clone --depth 1 https://github.com/DominikScholz/open-bot-avatar.git /tmp/oba
node /tmp/oba/packages/core/scripts/avatar-validate.ts marvin.json --strict
AVATAR_REPO=/tmp/oba node render.ts marvin.json '#f2b134' '#1e2b4a' marvin.html
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless=new --hide-scrollbars \
  --window-size=640,640 --screenshot="$PWD/marvin.png" "file://$PWD/marvin.html"
sips -s format jpeg -s formatOptions 92 marvin.png --out marvin.jpg
```

Kino the same way with `kino.json` and its colours. Telegram crops the photo to a circle, so the drawing stays inside the middle of the square.

## Set as the bot's photo

Bot API `setMyProfilePhoto` (JPG only, uploaded as a new file each time). From the server, as root, with the token from `/etc/home-server-devops/telegram-<agent>-token`: a multipart POST with the field `photo` = `{"type":"static","photo":"attach://pic"}` and the image in the part `pic`. Or send `/setuserpic` to @BotFather and pick the image.
