// Run with: node --test ops/homeassistant/dashboard/our-home-card.test.mjs
import assert from "node:assert/strict";
import test from "node:test";
import { checkConfig, describe, duration, greeting, hueColour, isPale, lampColour, sameColour, sky, wall } from "./our-home-card.js";

const config = {
  living: { entity: "light.a", name: "Floor lamp" }, study: { entity: "light.b", name: "Study lamp" },
  kitchen: { entity: "switch.k", name: "Kitchen LEDs" },
  coffee: { entity: "switch.c", name: "The machine", power: "sensor.w", remind_after_hours: 3 },
  weather: "weather.home", alerts: [{ entity: "binary_sensor.hot", text: "The plug is too hot." }],
};
const now = new Date(2026, 0, 5, 19, 0);
const ago = (minutes) => new Date(now - minutes * 60000).toISOString();
function house(changes = {}) {
  const states = {
    "light.a": ["on", { brightness: 153 }], "light.b": ["off", { brightness: null }],
    "switch.k": ["on"], "switch.c": ["on", {}, ago(14)], "sensor.w": ["1200"],
    "weather.home": ["partlycloudy", { temperature: 18.6 }],
    "person.one": ["home", { friendly_name: "Ann Example", user_id: "u1" }],
    "person.two": ["home", { friendly_name: "Ben Example", user_id: "u2" }], ...changes,
  };
  return { user: { id: "u1", name: "Ann Example" }, states: Object.fromEntries(Object.entries(states).filter(([, v]) => v)
    .map(([id, [state, attributes = {}, changed = ago(1)]]) => [id, { entity_id: id, state, attributes, last_changed: changed }])) };
}
const see = (changes) => describe(house(changes), config, now);

test("an ordinary evening", () => {
  const v = see();
  assert.equal(v.title, "Good evening, Ann");
  assert.equal(v.line, "Ben is home. 19° and partly cloudy.");
  assert.equal(v.notice, "");
  assert.deepEqual([v.rooms.living.level, v.rooms.study.level, v.rooms.kitchen.level], [60, 0, 100]);
  assert.equal(v.coffee.line, "On for 14 min, heating");
});
test("someone out, and a person with no known place", () => {
  assert.match(see({ "person.two": ["Office", { friendly_name: "Ben E", user_id: "u2" }] }).line, /^Ben is out\./);
  assert.equal(see({ "person.two": ["unknown", { friendly_name: "Ben E", user_id: "u2" }] }).line, "19° and partly cloudy.");
});
test("unreachable and missing devices are reported, not shown as off", () => {
  const v = see({ "light.b": ["unavailable"], "switch.c": null });
  assert.equal(v.rooms.study.dead, true);
  assert.equal(v.coffee.line, "Not responding");
  assert.equal(v.notice, "Study lamp and The machine are not responding.");
});
test("alerts and the left-on reminder", () => {
  assert.equal(see({ "binary_sensor.hot": ["on"] }).notice, "The plug is too hot.");
  assert.equal(see({ "switch.c": ["on", {}, ago(245)] }).notice, "The machine has been on for 4 h 5 min.");
});
test("no weather or power reading", () => {
  const v = see({ "weather.home": ["unavailable"], "sensor.w": ["unavailable"] });
  assert.equal(v.line, "Ben is home.");
  assert.equal(v.coffee.line, "On for 14 min");
  assert.equal(see({ "switch.c": ["on", {}, ago(0)] }).coffee.line, "Just switched on, heating");
});
test("a very dim lamp still counts as on", () => {
  assert.equal(see({ "light.a": ["on", { brightness: 1 }] }).rooms.living.level, 1);
});
test("helpers", () => {
  assert.deepEqual([4, 5, 12, 17].map((h) => greeting(new Date(2026, 0, 1, h))), ["Good evening", "Good morning", "Good afternoon", "Good evening"]);
  assert.deepEqual([-5, 59, 60, 125].map((m) => duration(m * 60000)), ["0 min", "59 min", "1 h", "2 h 5 min"]);
  assert.deepEqual(wall(0), [93, 60, 75]);
  assert.deepEqual(wall(100, null), [255, 205, 112]);
  assert.throws(() => checkConfig({ ...config, study: {} }), /study/);
  assert.equal(checkConfig(config), config);
});
test("the sky follows the real weather and sun", () => {
  const sun = (elevation, rising = false) => ({ state: elevation < 0 ? "below_horizon" : "above_horizon", attributes: { elevation, rising } });
  const at = (weather, ...s) => sky({ state: weather }, sun(...s), false);
  assert.deepEqual([at("sunny", 40).time, at("sunny", 3).time, at("sunny", -2).time, at("sunny", -20).time], ["day", "golden", "golden", "night"]);
  assert.deepEqual([at("sunny", 3, true).rising, at("sunny", 3).rising], [true, false]);
  const storm = at("lightning-rainy", 40);
  assert.deepEqual([storm.clouds, storm.rain, storm.bolt, storm.grey, storm.stars], [3, 2, true, true, false]);
  assert.equal(at("clear-night", -20).stars, true);
  assert.equal(at("a new word", 40).clouds, 0);
  // Without a sun or weather the phone's own light or dark mode decides.
  assert.deepEqual([sky(undefined, undefined, true).time, sky(undefined, undefined, false).time], ["night", "day"]);
});
test("lamp colours", () => {
  assert.deepEqual([[0, 100], [120, 100], [240, 100], [60, 100], [300, 50], [0, 0]].map(hueColour),
    [[255, 0, 0], [0, 255, 0], [0, 0, 255], [255, 255, 0], [255, 128, 255], [255, 255, 255]]);
  assert.deepEqual(lampColour({ color_mode: "hs", hs_color: [299.6, 40.2] }), { hs: [300, 40] });
  // In white mode Home Assistant also reports a matching hue; the white is what was set.
  assert.deepEqual(lampColour({ color_mode: "color_temp", color_temp_kelvin: 2700, hs_color: [28, 65] }), { kelvin: 2700 });
  assert.equal(lampColour({}), null);
  assert.deepEqual(wall(100, { hs: [240, 100] }), [0, 0, 255]);
  assert.deepEqual([wall(0), wall(100), wall(100, { hs: [240, 100] })].map(isPale), [false, true, false]);
  assert.equal(sameColour({ hs: [359, 50] }, { hs: [0, 51] }), true);
  assert.equal(sameColour({ hs: [30, 50] }, { kelvin: 2700 }), false);
  assert.equal(sameColour({ kelvin: 2700 }, { kelvin: 2703 }), true);
  assert.equal(sameColour(null, null), false);
});
