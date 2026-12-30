# "Our home" dashboard

A phone dashboard with two tabs. **House** is a drawing of the home: tap a room for its light, tap the coffee machine to switch it, and drag to dim. **Tiles** has the same controls on Home Assistant's own cards, as the fallback if an update ever breaks the drawing.

| File | Goes to |
|---|---|
| `our-home-card.js` | `config/www/`, added as a dashboard resource `/local/our-home-card.js?v=N` (JavaScript module) |
| `our-home-theme.yaml` | `config/themes/`, then run the `frontend.reload_themes` action |
| `our-home-dashboard.yaml` | the raw configuration editor of a new dashboard, with the real `KITCHEN_LEDS` switch filled in |

- Files under `/local/` are served without a login, and this repo is public. Keep names, places and routines out of the card; it reads people from Home Assistant.
- Raise `N` with every card change, or phones keep the old copy.
- The card uses only `hass.states`, `hass.user`, `hass.themes` and `hass.callService`. It has no build step and no dependencies.
- "On for" counts from the switch's last change, so a Home Assistant restart can reset it.
- `scenes` takes `{name, entity}` items (scene or script). The row is hidden while it is empty.
- The daily update check does not look at dashboards. Open the House tab after a monthly release.

Tests: `node --test ops/homeassistant/dashboard/our-home-card.test.mjs`

To undo: set each person's default dashboard back in their profile, then delete the dashboard, its resource, the theme file and the card file.
