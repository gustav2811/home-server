# "Our home" dashboard

A phone dashboard with three tabs. **House** is a drawing of the home: tap a room for its light, tap the coffee machine to switch it, and drag to dim. Press and hold a lamp for its own sheet: colour wheel, whites, brightness, power, undo and your saved colours. Rooms light up in the lamp's own colour. The sky around it follows the real weather and sun; tap it for the forecast. **More** has the forecast, the automations, internet use and the coffee machine's energy. **Tiles** has the same controls on Home Assistant's own cards, as the fallback if an update ever breaks the drawing.

| File | Goes to |
|---|---|
| `our-home-card.js` | `config/www/`, added as a dashboard resource `/local/our-home-card.js?v=N` (JavaScript module) |
| `our-home-theme.yaml` | `config/themes/`, then run the `frontend.reload_themes` action |
| `our-home-dashboard.yaml` | the raw configuration editor of a new dashboard, with the real `KITCHEN_LEDS` switch and automations filled in |

- Files under `/local/` are served without a login, and this repo is public. Keep names, places and routines out of the card; it reads people from Home Assistant.
- Raise `N` with every card change, or phones keep the old copy.
- Saved colours are kept per person in Home Assistant's per-user storage (`our_home`), because its shared favourite colours can only be changed by admins.
- The card uses `hass.states`, `hass.user`, `hass.themes`, `hass.callService` and `hass.callWS` (only for saved colours). It has no build step and no dependencies.
- "On for" counts from the switch's last change, so a Home Assistant restart can reset it.
- `alerts` takes `{entity, text, state}` items, shown under the greeting while the entity has that state (default `on`).
- Router totals restart from zero with the router, so the More tab uses their daily change.
- The daily update check does not look at dashboards. Open the House tab after a monthly release.

Tests: `node --test ops/homeassistant/dashboard/our-home-card.test.mjs`

To undo: set each person's default dashboard back in their profile, then delete the dashboard, its resource, the theme file and the card file.
