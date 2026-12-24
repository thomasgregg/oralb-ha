// Run with: node --test tests/card.test.mjs
import assert from "node:assert/strict";
import { test } from "node:test";
import "./card-layout.mjs";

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

// Drive the actual card lifecycle with HA-style immutable state updates.
// Only DOM painting is stubbed. All timers and service responses are controlled.
function dashboard(t, config = {}, callWS = async () => ({ response: { sessions: [] } })) {
  t.mock.timers.enable({ apis: ["Date", "setTimeout", "setInterval"], now: Date.parse("2026-12-23T12:00:00Z") });
  const c = Object.create(card.OralBLiveCard.prototype);
  Object.assign(c, { isConnected: true, toggleAttribute() {}, style: { setProperty() {} }, _ids: {}, _render() {} });
  const hass = { ...hassIn("Europe/Berlin"), states: {}, entities: {}, devices: {}, callWS };
  for (const id of ["a", "b"]) {
    hass.devices[id] = { id, name: id };
    for (const [key, value] of Object.entries({
      toothbrush_state: "idle", brushing_time: 0, last_session: "unknown", session_history: 0,
      pressure: "unknown", last_session_duration: "unknown", sector_timer: "unknown",
      sector: "unknown", routine_length: 120, battery_time_remaining: "unknown", sessions_today: 0,
      refill_days: "unknown", refill_brushing_time: "unknown",
    })) {
      const entity_id = "sensor." + id + "_" + key;
      hass.entities[entity_id] = { entity_id, device_id: id, platform: "oralb_live", translation_key: key };
      hass.states[entity_id] = state(value);
    }
  }
  const select = (device_id) => c.setConfig({ device_id, show_history: false, ...config });
  const update = (changes) => {
    const states = { ...c.hass.states };
    for (const [key, value] of Object.entries(changes)) states[c._ids[key]] = value;
    c.hass = { ...c.hass, states };
  };
  select("a");
  c.hass = hass;
  c.connectedCallback();
  t.after(() => c.disconnectedCallback());
  return { c, update, select };
}

const start = "2026-12-23T10:00:00Z";
const result = (duration) => ({ response: { sessions: [{ started_at: start, duration }] } });
const flush = () => new Promise((resolve) => setImmediate(resolve));

test("switching brushes clears history and timers even if the new request fails", async (t) => {
  t.mock.method(console, "warn", () => {});
  const { c, update, select } = dashboard(t, { show_history: true }, async (msg) => {
    if (msg.service_data.entity_id === "sensor.b_last_session") throw Error("offline");
    return result(81);
  });
  await flush();
  assert.equal(c._sessions[0].duration, 81);
  update({ toothbrush_state: state("running"), brushing_time: state(25) });
  select("b");
  assert.equal(c._session(false).elapsed, undefined);
  assert.equal(c._sessions, undefined);
  await flush();
  assert.match(c._history(), /History could not be loaded/);
  assert.doesNotMatch(c._history(), /1 session/);
});

test("old responses cannot overwrite a newer A → B → A request", async (t) => {
  const pending = [];
  const { c, select } = dashboard(t, { show_history: true },
    () => new Promise((resolve) => pending.push(resolve)));
  select("b");
  select("a");
  pending[2](result(25));
  pending[1](result(13));
  pending[0](result(19));
  await flush();
  assert.equal(c._sessions[0].duration, 25);
});

test("failed history retries once on the minute tick and same-count corrections refresh", async (t) => {
  t.mock.method(console, "warn", () => {});
  let calls = 0;
  const { c, update } = dashboard(t, { show_history: true }, async () => {
    if (++calls === 1) throw Error("timeout");
    return result(calls === 2 ? 19 : 20);
  });
  await flush();
  update({ brushing_time: state(17) });
  assert.equal(calls, 1);
  t.mock.timers.tick(60000);
  await flush();
  assert.equal(c._sessions[0].duration, 19);
  update({ session_history: state(0, { updated_at: start }) });
  await flush();
  assert.equal(c._sessions[0].duration, 20);
  t.mock.timers.tick(60000);
  assert.equal(calls, 3);
});

test("hold respects the original deadline across dashboard navigation", (t) => {
  const { c, update } = dashboard(t);
  update({ toothbrush_state: state("running"), brushing_time: state(25) });
  update({ toothbrush_state: state("charging"), brushing_time: state(0) });
  t.mock.timers.tick(12000);
  c.disconnectedCallback();
  t.mock.timers.tick(20000);
  c.connectedCallback();
  assert.equal(c._session(false).elapsed, 25);
  t.mock.timers.tick(13000);
  assert.equal(c._session(false).elapsed, undefined);
});

test("resume, simultaneous stop and summary, then a late correction", (t) => {
  const { c, update } = dashboard(t);
  update({ toothbrush_state: state("running"), brushing_time: state(12) });
  update({ toothbrush_state: state("idle") });
  t.mock.timers.tick(19000);
  update({ toothbrush_state: state("running"), brushing_time: state(19) });
  assert.equal(c._session(true).elapsed, 19);
  update({ toothbrush_state: state("charging"), last_session: state(start, { duration_seconds: 20 }) });
  assert.equal(c._session(false).elapsed, 20);
  update({ last_session: state(start, { duration_seconds: 25 }) });
  assert.equal(c._session(false).elapsed, 25);
});

test("passive menu requires confirmation and assumed readings never start brushing", (t) => {
  const { c, update } = dashboard(t);
  update({ toothbrush_state: state("selection_menu") });
  assert.equal(c._live, false);
  update({ toothbrush_state: state("selection_menu", { brushing_active: true }) });
  assert.equal(c._live, true);
  update({ toothbrush_state: state("running", { brushing_active: true, assumed_state: true }) });
  assert.equal(c._live, false);
});

test("routine schedule survives disabled count and ignores impossible steps", (t) => {
  const { c, update } = dashboard(t);
  update({ toothbrush_state: state("running"), brushing_time: state(20), sector: state("sector_5"),
    routine_length: state(120, { sector_times_seconds: [20, 40, 30, 30] }) });
  assert.deepEqual(c._session(true).fills, [1, 0, 0, 0]);
  assert.equal(c._session(true).step, 2);
});

test("unknown routine targets and assumed battery runtime do not imply a result", (t) => {
  const { c, update } = dashboard(t);
  update({ last_session: state(start, { duration_seconds: 20, target_duration_seconds: null }),
    battery_time_remaining: state(300, { assumed_state: true }) });
  assert.deepEqual(c._session(false).fills, [0]);
  assert.equal(c._runtime(), undefined);
  c._day = "2026-12-23";
  assert.doesNotMatch(c._rows([{ key: c._day, sessions: result(20).response.sessions }], c._day), /check-circle/);
});

test("display codes show the face matched on real handles, or nothing", () => {
  const face = (display_face, mode = "daily_clean") => card.sessionFace({ display_face, mode });
  assert.deepEqual(["standard", "special_2", "special_3", "special_4", "special_5", "special_6", "special_10", "special_11"]
    .map((code) => face(code)), ["sad", "neutral", "neutral", "content", "smile", "stars", "stars", "medal"]);
  assert.equal(face("special_6", "tongue_clean"), "smile");
  assert.equal(face("special_9", "tongue_clean"), "stars");
  assert.equal(face("special_5", "tongue_clean"), "smile");
  for (const code of ["off", null, undefined, "special_7", "special_8", "special_9", "special_12", "constructor", "__proto__", ["special_5"]]) {
    assert.equal(face(code), undefined, String(code));
  }
  // Without a known brushing mode, special_6 could be either face
  for (const mode of [null, undefined, "unknown", "off", "settings", "mode_13"]) {
    assert.equal(card.sessionFace({ display_face: "special_6", mode }), undefined, String(mode));
    assert.equal(card.sessionFace({ display_face: "special_5", mode }), "smile", String(mode));
  }
  assert.equal(card.sessionFace(undefined), undefined);
});

test("the smiley belongs to the last session and leaves while brushing or paused", (t) => {
  const { c, update } = dashboard(t);
  const last = (display_face) => state(start, { duration_seconds: 120, mode: "daily_clean", display_face });
  update({ last_session: last("special_5") });
  const button = c._faceButton(c._session(false));
  assert.match(button, /mdi:emoticon-outline/);
  assert.match(button, /data-more-info="last_session"/);
  assert.match(button, /aria-label="Last session: Smile"/);
  update({ toothbrush_state: state("running"), brushing_time: state(25) });
  assert.equal(c._faceButton(c._session(true)), "");
  update({ toothbrush_state: state("idle") });
  assert.equal(c._faceButton(c._session(false)), "");
  update({ last_session: state("2026-12-23T10:05:00Z", { duration_seconds: 25, mode: "daily_clean", display_face: null }) });
  assert.equal(c._session(false).elapsed, 25);
  assert.equal(c._faceButton(c._session(false)), "");
  // A late face update belongs to the new timestamp, never to the earlier run.
  update({ last_session: state("2026-12-23T10:05:00Z", { duration_seconds: 25, mode: "daily_clean", display_face: "special_6" }) });
  assert.match(c._faceButton(c._session(false)), /Last session: Star eyes/);
});

const recap = (when, display_face, extra = {}) => state(when, {
  duration_seconds: 120, mode: "daily_clean", display_face, ...extra,
});

test("no old face after a missing timer, pause, timeout or stale replay", (t) => {
  const { c, update } = dashboard(t);
  const current = () => c._session(c._live).face;
  update({ last_session: recap(start, "special_5") });
  assert.equal(current(), "smile");
  update({ toothbrush_state: state("running"), brushing_time: state("unavailable") });
  update({ toothbrush_state: state("idle") });
  assert.equal(current(), undefined);
  assert.equal(c._session(false).elapsed, 120); // Other recap data stays intact.
  update({ toothbrush_state: state("running"), brushing_time: state(18) });
  update({ toothbrush_state: state("idle") });
  t.mock.timers.tick(45001);
  assert.equal(current(), undefined);
  update({ last_session: state("unavailable") });
  update({ last_session: recap("2026-12-23T11:00:00+01:00", "special_6") });
  assert.equal(current(), undefined);
  update({ last_session: recap("2026-12-23T11:59:30Z", "special_9", { mode: "tongue_clean" }) });
  assert.equal(current(), "stars");
});

test("a resumed result releases the timer immediately even with the same timestamp and face", (t) => {
  const { c, update } = dashboard(t);
  const original = recap(start, "special_5", { display_face_current: true });
  update({ last_session: original });
  update({ toothbrush_state: state("running"), brushing_time: state(125) });
  update({ last_session: recap(start, "special_5", { display_face_current: false }) });
  update({ toothbrush_state: state("idle") });
  assert.equal(c._session(false).face, undefined);
  t.mock.timers.tick(1000);
  update({ last_session: recap(start, "special_5", { duration_seconds: 130, display_face_current: true }) });
  assert.equal(c._session(false).face, "smile");
  assert.equal(c._session(false).elapsed, 130);
  t.mock.timers.tick(45000);
  assert.equal(c._session(false).face, "smile");
});

test("a cached current flag cannot bring the previous smiley back before the summary updates", (t) => {
  const { c, update } = dashboard(t);
  const cached = recap(start, "special_5", { display_face_current: true });
  update({ last_session: cached });
  update({ toothbrush_state: state("running"), brushing_time: state("unknown") });
  update({ toothbrush_state: state("idle"), last_session: { ...cached } });
  assert.equal(c._session(false).face, undefined);
  update({ last_session: recap(start, "special_5", { display_face_current: false }) });
  assert.equal(c._session(false).face, undefined);
  update({ last_session: recap("2026-12-23T11:00:00Z", "special_6", { display_face_current: true }) });
  assert.equal(c._session(false).face, "stars");
});

test("a reopened dashboard respects the handle’s result even when a session resumes with the same start", (t) => {
  const { c, update, select } = dashboard(t);
  const current = () => c._session(c._live).face;
  const previous = recap(start, "special_5", { display_face_current: false });
  update({ last_session: previous, toothbrush_state: state("charging") });
  assert.equal(current(), undefined);
  update({ toothbrush_state: state("selection_menu", { brushing_active: true }), brushing_time: state(125) });
  update({ toothbrush_state: state("idle") });
  t.mock.timers.tick(60000);
  assert.equal(current(), undefined);
  update({ last_session: recap(start, "special_6", { duration_seconds: 130, display_face_current: true }) });
  assert.equal(current(), "stars");
  update({ toothbrush_state: state("unavailable") });
  assert.equal(current(), "stars");
  select("b");
  update({ last_session: recap(start, "standard") });
  assert.equal(current(), "sad");
  select("a");
  assert.equal(current(), "stars");
});

test("both layouts share the switch, preserve session data and accept late results", (t) => {
  const { c, update } = dashboard(t);
  const summary = recap(start, "special_10", { display_face_current: true });
  update({ last_session: summary });
  for (const layout of ["compact", "full"]) {
    for (const show_smiley of [false, true]) {
      c.setConfig({ device_id: "a", layout, show_history: false, show_smiley });
      const session = c._session(false);
      assert.equal(session.face, show_smiley ? "stars" : undefined);
      assert.equal(session.attributes, summary.attributes);
      const button = c._faceButton(session);
      if (show_smiley) {
        const path = button.match(/<path d="([^"]+)"/)[1];
        assert.match(path, /M8\.30,6\.40.*M15\.70,6\.40/);
      } else assert.equal(button, "");
    }
  }
  update({ toothbrush_state: state("running"), brushing_time: state(29) });
  const next = "2026-12-23T11:59:30Z";
  update({ toothbrush_state: state("charging"), last_session: recap(next, null, { display_face_current: false }) });
  assert.equal(c._session(false).face, undefined);
  update({ last_session: recap(next, "special_6", { mode: "tongue_clean", display_face_current: true }) });
  assert.equal(c._session(false).face, "smile");
  update({ last_session: recap(next, null) });
  assert.equal(c._session(false).face, undefined);
});

test("the header and chart agree when the user chooses a different time zone", async (t) => {
  const { c } = dashboard(t, { show_history: true },
    async () => ({ response: { sessions: [{ started_at: new Date().toISOString(), duration: 60 }] } }));
  await flush();
  const server = Intl.DateTimeFormat().resolvedOptions().timeZone === "Pacific/Kiritimati"
    ? "America/New_York" : "Pacific/Kiritimati";
  c.hass = { ...c.hass, config: { time_zone: server }, locale: { language: "en", time_zone: "local" } };
  assert.match(c._status(false), /1 session today/);
  assert.match(c._history(), /1 session · average 1:00/);
});

test("history markup is reused on timer ticks but refreshed on a period or day change", async (t) => {
  const { c, update } = dashboard(t, { show_history: true }, async () => result(45));
  await flush();
  const markup = t.mock.method(c, "_historyMarkup");
  c._history();
  update({ brushing_time: state(22) });
  c._history();
  assert.equal(markup.mock.callCount(), 1);
  c._days = 30;
  assert.match(c._history(), /chart month/);
  c._day = "2026-12-23";
  assert.match(c._history(), /class="rows"/);
  assert.equal(markup.mock.callCount(), 3);
});

test("By entity suggests the selected handle, including renamed and sleeping sensors", async (t) => {
  // Exercise the entry Home Assistant receives, not a separately exported helper.
  const registry = new Map([["home-assistant", class {}]]);
  globalThis.window = { customElements: {
    get: (name) => registry.get(name),
    define: (name, value) => registry.set(name, value),
  } };
  t.after(() => { delete globalThis.window; });
  await import("../custom_components/oralb_live/frontend/oralb-live-card.js?picker");
  const { getEntitySuggestion } = window.customCards.find((entry) => entry.type === "oralb-live-card");
  const hass = {
    devices: { first: { id: "first" }, second: { id: "second" },
      charger: { id: "charger", via_device_id: "second" } },
    entities: {}, states: {},
  };
  const add = (entity_id, device_id, translation_key, platform = "oralb_live") => {
    hass.entities[entity_id] = { entity_id, device_id, translation_key, platform };
    hass.states[entity_id] = state("unavailable");
  };
  add("sensor.first", "first", "toothbrush_state");
  add("sensor.renamed", "second", "toothbrush_state");
  const expected = (device_id) => ({ config: { type: "custom:oralb-live-card", device_id } });
  assert.deepEqual(getEntitySuggestion(hass, "sensor.first"), expected("first"));
  assert.deepEqual(getEntitySuggestion(hass, "sensor.renamed"), expected("second"));
  for (const key of ["battery", "brushing_time", "pressure", "mode", "last_session", "session_history"]) {
    add("sensor.custom_name", "second", key);
    assert.deepEqual(getEntitySuggestion(hass, "sensor.custom_name"), expected("second"));
  }

  add("update.oralb_live", "second", "update");
  add("sensor.unrelated", "second", "battery", "other");
  add("sensor.dock", "charger", "charger_state");
  add("sensor.no_device", null, "battery");
  add("sensor.deleted", "gone", "toothbrush_state");
  for (const id of ["update.oralb_live", "sensor.unrelated", "sensor.dock", "sensor.no_device",
    "sensor.deleted", "sensor.missing"]) {
    assert.equal(getEntitySuggestion(hass, id), null, id);
  }
  delete hass.states["sensor.renamed"];
  assert.equal(getEntitySuggestion(hass, "sensor.custom_name"), null);
  delete hass.entities["sensor.renamed"];
  assert.equal(getEntitySuggestion(hass, "sensor.custom_name"), null);
});

test("Sections uses natural height with or without history and in compact mode", () => {
  const size = (config) => card.OralBLiveCard.prototype.getGridOptions.call({ _config: config });
  assert.deepEqual(size({}), { columns: 12, min_columns: 6, rows: "auto" });
  assert.deepEqual(size({ show_history: false }), size({}));
  assert.deepEqual(size({ layout: "compact" }), { columns: 6, min_columns: 6, rows: "auto" });
});

function disable(c, ...keys) {
  const states = { ...c.hass.states }, entities = { ...c.hass.entities };
  for (const key of keys) {
    delete states[c._ids[key]];
    delete entities[c._ids[key]];
  }
  c.hass = { ...c.hass, states, entities };
}

test("reconnect retries exhausted history on the same connection without polling offline", async (t) => {
  t.mock.method(console, "warn", () => {});
  let calls = 0;
  const { c } = dashboard(t, { show_history: true }, async () => {
    if (++calls <= 2) throw Error("offline");
    return result(65);
  });
  await flush();
  t.mock.timers.tick(60_000);
  await flush();
  assert.equal(calls, 2);
  c.hass = { ...c.hass, connected: false };
  t.mock.timers.tick(180_000);
  assert.equal(calls, 2);
  c.hass = { ...c.hass, connected: true };
  await flush();
  assert.equal(calls, 3);
  assert.equal(c._sessions[0].duration, 65);
});

test("a reply from an interrupted connection cannot replace the reconnected history", async (t) => {
  const pending = [];
  const { c } = dashboard(t, { show_history: true }, () => new Promise(resolve => pending.push(resolve)));
  c.hass = { ...c.hass, connected: false };
  c.hass = { ...c.hass, connected: true };
  assert.equal(pending.length, 2);
  pending[1](result(85));
  pending[0](result(12));
  await flush();
  assert.equal(c._sessions[0].duration, 85);
});

test("reattachment reuses only completed history for the same revision", async (t) => {
  let calls = 0;
  const { c, update } = dashboard(t, { show_history: true }, async () => result(++calls));
  await flush();
  for (let i = 0; i < 50; i++) {
    c.disconnectedCallback();
    c.connectedCallback();
    await flush();
  }
  for (let i = 1; i <= 180; i++) update({ brushing_time: state(i) });
  assert.equal(calls, 1);
  c.disconnectedCallback();
  c.isConnected = false;
  update({ session_history: state(0, { updated_at: start }) });
  assert.equal(calls, 1);
  c.isConnected = true;
  c.connectedCallback();
  await flush();
  assert.equal(c._sessions[0].duration, 2);
});

test("disabled summary sensors fall back to daily count and duration changes", async (t) => {
  const calls = [];
  const { c, update } = dashboard(t, { show_history: true }, async (msg) => {
    calls.push(msg.service_data.entity_id);
    return result(calls.length);
  });
  disable(c, "last_session", "session_history");
  await flush();
  assert.equal(calls.at(-1), "sensor.a_toothbrush_state");
  const count = calls.length;
  update({ toothbrush_state: state("running"), brushing_time: state(42) });
  update({ toothbrush_state: state("charging"), sessions_today: state(1) });
  await flush();
  assert.equal(calls.length, count + 1);
  update({ last_session_duration: state(43) });
  await flush();
  assert.equal(calls.length, count + 2);
  assert.equal(c._sessions[0].duration, count + 2);
});

test("missing and retained timers are distinct from a measured zero", (t) => {
  const { c, update } = dashboard(t);
  update({ toothbrush_state: state("running"), brushing_time: state(0) });
  assert.equal(c._session(true).elapsed, 0);
  for (const value of [state("unknown"), state("unavailable"), state(55, { assumed_state: true })]) {
    update({ brushing_time: value });
    assert.equal(c._session(true).elapsed, undefined);
  }
  update({ brushing_time: state(26) });
  assert.equal(c._session(true).elapsed, 26);
  disable(c, "brushing_time");
  assert.equal(c._session(true).elapsed, undefined);
});

test("pressure needs its own fresh sample when brushing resumes", (t) => {
  const { c, update } = dashboard(t);
  update({ toothbrush_state: state("running"), pressure: state("high") });
  assert.equal(c._livePressure, "high");
  update({ toothbrush_state: state("running", { assumed_state: true }), pressure: state("high", { assumed_state: true }) });
  update({ toothbrush_state: state("running") });
  assert.equal(c._livePressure, undefined);
  update({ pressure: state("normal") });
  assert.equal(c._livePressure, "normal");
});

test("German picker and pressure label use Anpressdruck", () => {
  assert.match(card.STRINGS.de.card_description, /Anpressdruck/);
  assert.equal(card.STRINGS.de.pressure, "Anpressdruck");
});

test("without any summary sensors the card checks once after a stop", async (t) => {
  let calls = 0;
  const { c, update } = dashboard(t, { show_history: true }, async () => result(++calls));
  disable(c, "last_session", "session_history", "sessions_today", "last_session_duration");
  await flush();
  const baseline = calls;
  for (let i = 1; i <= 30; i++) update({ toothbrush_state: state("running"), brushing_time: state(i) });
  update({ toothbrush_state: state("charging") });
  assert.equal(calls, baseline);
  t.mock.timers.tick(180_000);
  await flush();
  assert.equal(calls, baseline + 1);
});

test("no recap, unavailable recap and existing history have different meanings", async (t) => {
  const { c, update } = dashboard(t, { show_history: true }, async () => result(82));
  assert.equal(c._session(false).empty, true);
  await flush();
  assert.equal(c._session(false).empty, false);
  update({ last_session: state("unavailable") });
  assert.equal(c._session(false).empty, false);
  update({ last_session: state("invalid", { duration_seconds: 45 }) });
  assert.equal(c._session(false).start, undefined);
  disable(c, "last_session");
  assert.equal(c._session(false).empty, false);
  disable(c, "toothbrush_state");
  assert.equal(c._problem(), "state_missing");
});

test("a pending request is discarded on detach, even when the revision stays the same", async (t) => {
  const pending = [];
  const { c } = dashboard(t, { show_history: true }, () => new Promise(resolve => pending.push(resolve)));
  c.disconnectedCallback();
  c.connectedCallback();
  assert.equal(pending.length, 2);
  pending[1](result(62));
  pending[0](result(13));
  await flush();
  assert.equal(c._sessions[0].duration, 62);
});

const days = (value, refill_state, seconds) => state(value, { unit_of_measurement: "d", refill_state,
  ...(seconds === undefined ? {} : { brushing_time_remaining_seconds: seconds }) });
const hours = (value) => state(value, { unit_of_measurement: "h" });

test("a brush-head reminder postponed on the handle is not repeated on the card", (t) => {
  const { c, update } = dashboard(t);
  update({ refill_days: days(0, "on") });
  assert.match(c._alerts(), /Replace the brush head/);
  update({ refill_days: days(3, "on") });
  assert.match(c._alerts(), /Replace the brush head soon/);
  for (const left of [0, 3]) {
    update({ refill_days: days(left, "snooze") });
    assert.equal(c._alerts(), "");
  }
  // Home Assistant restores the reminder state together with the days
  update({ refill_days: state(0, { ...days(0, "snooze").attributes, assumed_state: true }) });
  assert.equal(c._alerts(), "");
});

test("the brush-head chip counts brushing time once the days are used up", (t) => {
  const { c, update } = dashboard(t);
  update({ refill_days: days(30, "on", 18493), refill_brushing_time: hours(5.13694444444444) });
  assert.match(c._chips(), /30 days/);
  assert.match(c._chips(), /data-more-info="refill_days"/);
  update({ refill_days: days(0, "snooze", 18493) });
  assert.match(c._chips(), /5 hours of brushing/);
  assert.match(c._chips(), /data-more-info="refill_brushing_time"/);
  update({ refill_brushing_time: state(45, { unit_of_measurement: "min" }) });
  assert.match(c._chips(), /45 minutes of brushing/);
  update({ refill_brushing_time: hours(0), refill_days: days(0, "on", 0) });
  assert.match(c._chips(), /0 days/);
  assert.match(c._chips(), /data-more-info="refill_days"/);
});

test("the brush-head chip reads the days sensor when the brushing time sensor is disabled", (t) => {
  const { c, update } = dashboard(t);
  disable(c, "refill_brushing_time");
  update({ refill_days: days(0, "snooze", 18493) });
  assert.match(c._chips(), /5 hours of brushing/);
  assert.match(c._chips(), /data-more-info="refill_days"/);
  update({ refill_days: days(0, "snooze") });
  assert.match(c._chips(), /0 days/);
  update({ refill_days: days(0, "off", 18493) });
  assert.equal(c._chips(), "");
});

test("an unavailable brush-head timer leaves the chip linked to the fallback sensor", (t) => {
  const { c, update } = dashboard(t);
  update({ refill_days: days(0, "snooze", 1800), refill_brushing_time: state("unavailable") });
  assert.match(c._chips(), /30 minutes of brushing/);
  assert.match(c._chips(), /data-more-info="refill_days"/);
});
