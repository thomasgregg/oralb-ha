// Run with: node --test tests/card.test.mjs
import assert from "node:assert/strict";
import { test } from "node:test";

globalThis.HTMLElement = class {};
const card = await import("../custom_components/oralb_live/frontend/oralb-live-card.js");

const state = (value, attributes = {}) => ({ state: String(value), attributes });
const hassIn = (zone, language = "en") => ({
  language, locale: { language, time_zone: "server" }, config: { time_zone: zone },
});

test("every language has the same strings and placeholders", () => {
  const placeholders = (text) => (text.match(/\{\w+\}/g) ?? []).sort();
  for (const [language, table] of Object.entries(card.STRINGS)) {
    assert.deepEqual(Object.keys(table), Object.keys(card.STRINGS.en), language);
    for (const [key, text] of Object.entries(table)) {
      assert.deepEqual(placeholders(text), placeholders(card.STRINGS.en[key]), `${language}.${key}`);
    }
  }
});

test("languages fall back to the base language, then to English", () => {
  assert.equal(card.translate({ language: "de-CH" }, "mode"), "Modus");
  assert.equal(card.translate({ language: "ja" }, "mode"), "Mode");
  assert.equal(card.translate({ language: "en" }, "mode_from_the_future"), undefined);
  assert.equal(card.translateCount({ language: "it" }, "sessions", 1), "1 sessione");
  assert.equal(card.translateCount({ language: "it" }, "sessions", 2), "2 sessioni");
});

test("durations are read in the unit the user chose", () => {
  assert.equal(card.toSeconds(state(128, { unit_of_measurement: "s" })), 128);
  assert.equal(card.toSeconds(state(2.1333333333, { unit_of_measurement: "min" })), 128);
  assert.equal(card.toSeconds(state(0, { unit_of_measurement: "h" })), 0);
  for (const missing of [undefined, state("unknown"), state("unavailable"), state("")]) {
    assert.equal(card.toSeconds(missing), undefined);
  }
  assert.equal(card.clock(59.6), "1:00");
  assert.equal(card.clock(605), "10:05");
});

test("the pacer uses the brush's schedule, then the count, then one interval", () => {
  assert.deepEqual(card.pacerSchedule(state(3, { sector_times_seconds: [30, 40, 20] }), 120), [30, 40, 20]);
  assert.deepEqual(card.pacerSchedule(state(4), 120), [30, 30, 30, 30]);
  assert.deepEqual(card.pacerSchedule(state(4, { sector_times_seconds: null }), undefined), [30, 30, 30, 30]);
  assert.deepEqual(card.pacerSchedule(state("unknown"), 120), [120]);
  assert.deepEqual(card.pacerSchedule(undefined, undefined), [120]);
});

test("the reported sector wins over the elapsed time", () => {
  const times = [30, 30, 30, 30];
  assert.deepEqual(card.pacerFills(times, 45), [1, 0.5, 0, 0]);
  assert.deepEqual(card.pacerFills(times, 45, 3, 6), [1, 1, 0.2, 0]);
  assert.deepEqual(card.pacerFills(times, 75, 3), [1, 1, 0.5, 0]);
  assert.deepEqual(card.pacerFills(times, 140), [1, 1, 1, 1]);
  assert.deepEqual(card.pacerFills(times, 45, 9, 5), [1, 0.5, 0, 0]);
});

test("sessions land on the local day, also across a clock change", () => {
  const session = (started_at, duration = 120) => ({ started_at, duration });
  const berlin = hassIn("Europe/Berlin");
  // Clocks go back on 25 October 2026
  const days = card.groupByDay(berlin, [
    session("2026-10-24T21:59:00Z", 100), // 23:59 on the 24th
    session("2026-10-24T22:01:00Z", 110), // 00:01 on the 25th
    session("2026-10-25T22:30:00Z", 90), // 23:30 on the 25th
    session("2026-10-01T06:00:00Z"), // Too old
  ], 3, new Date("2026-10-26T06:00:00Z"));
  assert.deepEqual(days.map((d) => [d.key, d.total]), [
    ["2026-10-24", 100], ["2026-10-25", 200], ["2026-10-26", 0],
  ]);
  assert.equal(card.dayKey(hassIn("America/New_York"), new Date("2026-10-26T03:00:00Z")), "2026-10-25");
});

test("a charger leads to the toothbrush it belongs to", () => {
  const hass = {
    devices: { brush: { id: "brush" }, charger: { id: "charger", via_device_id: "brush" } },
    entities: {
      a: { entity_id: "sensor.renamed", device_id: "brush", platform: "oralb_live", translation_key: "toothbrush_state" },
      b: { entity_id: "sensor.other", device_id: "brush", platform: "other", translation_key: "battery" },
    },
  };
  assert.equal(card.resolveDevice(hass, "charger").id, "brush");
  assert.equal(card.resolveDevice(hass, "gone"), undefined);
  assert.deepEqual(card.resolveEntities(hass, "brush"), { toothbrush_state: "sensor.renamed" });
});

test("markup in values is escaped for text and attributes", () => {
  assert.equal(card.esc(`"><img src=x onerror='a&b'>`), "&quot;&gt;&lt;img src=x onerror=&#39;a&amp;b&#39;&gt;");
  assert.equal(card.esc(undefined), "");
});
