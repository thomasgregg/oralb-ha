// Render the shipped module with real container queries and a minimal HA shell.
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import assert from "node:assert/strict";
import { test } from "node:test";

async function checkLayout() {
  customElements.define("ha-form", class extends HTMLElement {});
  const started = new Date(Date.now() - 86400000).toISOString();
  const data = {
    devices: { brush: { id: "brush", name: "iO Series 9" } },
    config: { time_zone: "Europe/Berlin" }, entities: {}, states: {},
    callWS: async () => ({ response: { sessions: [{ started_at: started, duration: 145, routine_length: 120 }] } }),
  };
  const set = (key, state, attributes = {}) => {
    const entity_id = "sensor." + key;
    data.entities[entity_id] = { entity_id, device_id: "brush", platform: "oralb_live", translation_key: key };
    data.states[entity_id] = { state, attributes };
  };
  set("toothbrush_state", "idle");
  set("brushing_time", "25");
  set("pressure", "high");
  set("routine_length", "120");
  set("battery", "93");
  set("last_session", started, { duration_seconds: 145, target_duration_seconds: 120,
    mode: "intense", low_pressure_seconds: 0, high_pressure_seconds: 5, display_face: "special_6" });
  const slot = document.body.appendChild(document.createElement("div"));
  for (const language of ["en", "de", "fr", "it", "es"]) {
    const card = document.createElement("oralb-live-card");
    const config = { device_id: "brush", grid_options: { columns: 6 } };
    card.setConfig(config);
    set("toothbrush_state", "idle");
    card.hass = { ...data, states: { ...data.states }, locale: { language, time_zone: "server" }, language };
    slot.append(card);
    await Promise.resolve();
    const update = (key, state, attributes) => {
      set(key, state, attributes);
      card.hass = { ...card.hass, states: { ...data.states } };
    };
    const q = (selector) => card.shadowRoot.querySelector(selector);
    const rect = (selector) => q(selector).getBoundingClientRect();
    for (const width of [150, 174, 210, 211, 240, 260, 261, 280, 300, 301, 360, 540]) {
      slot.style.width = width + "px";
      const check = (condition, message) => {
        if (!condition) throw Error(language + " " + width + "px: " + message);
      };
      const fits = () => {
        check(q("ha-card").scrollWidth <= q("ha-card").clientWidth, "horizontal overflow");
        check(slot.scrollHeight <= slot.clientHeight, "outgrew dashboard slot");
      };
      const natural = () => {
        fits();
        check(q("ha-card").scrollHeight <= q("ha-card").clientHeight, "scrolling with auto height");
        return rect("ha-card").height;
      };
      const full = natural();
      check(rect(".dial .face").top >= rect(".dial-target").bottom, "smiley touches timer");
      if (width > 260) check(rect(".dial .face").top >= rect(".dial-note").bottom, "smiley touches date");
      else check(rect(".dial-note").top >= rect(".dial .face").bottom, "date touches smiley");
      check(q(".dial .face path").getTotalLength() > 0, "missing star eyes");
      const time = rect(".dial-center").top;
      card.setConfig({ ...config, show_smiley: false });
      check(!q(".face") && natural() === full && rect(".dial-center").top === time, "full smiley toggle");
      card.setConfig(config);
      check(q(".dial .face") && natural() === full, "missing full smiley");
      for (const period of [7, 30]) {
        q('[data-period="' + period + '"]').click();
        check(natural() === full, "period change resized the chart");
        const title = q(".history-head .primary");
        check(title.scrollWidth <= title.clientWidth && title.clientWidth > 0, "clipped history");
        check(rect(".segmented").right <= rect(".history-head").right + 1, "period picker");
        if (width <= 240) {
          check(rect(".dial-label").bottom <= rect(".dial svg").top, "label touches arc");
          check(rect(".dial-note").top >= rect(".dial svg").bottom, "date touches arc");
          check(rect(".segmented").top >= rect(".history-head .secondary").bottom, "history overlap");
        }
      }
      q(".day.today").click();
      check(natural() > full, "day did not expand");
      check(rect(".day-nav button").width >= 44 && rect(".day-nav button").height >= 44, "small day target");
      check(!q('[data-focus="move-right"]'), "navigation beyond today");
      q('[data-focus="move-left"]').click();
      check(q(".rows .row") && q('.day[aria-pressed="true"]') !== q(".day.today"), "previous day");
      natural();
      q('[data-focus="move-right"]').click();
      check(q(".day.today").getAttribute("aria-pressed") === "true", "return to today");
      q(".day").click();
      check(!q('[data-focus="move-left"]'), "navigation before chart");
      q(".day").click();
      check(natural() === full, "day did not collapse");
      update("battery", "10");
      check(q(".alert") && natural() > full, "alert did not fit");
      update("battery", "93");
      check(natural() === full, "alert left a gap");
      card.setConfig({ ...config, show_history: false });
      const recap = natural();
      check(!q(".chart") && recap < full, "history gap");
      card.setConfig({ ...config, layout: "compact" });
      check(natural() <= 56 && !q(".history"), "compact did not shrink");
      const above = rect(".header .chip").top - rect("ha-card").top;
      const below = rect("ha-card").bottom - rect(".line span").bottom;
      check(below >= 7 && Math.abs(above - below) <= 1, "uneven compact padding");
      check((rect(".header .face").width > 0) === (width > 210), "compact smiley");
      check(q(".tile-info").clientWidth >= 80, "no room for the name");
      if (width > 210) {
        const button = q(".header .face");
        check(button.title && button.title === button.getAttribute("aria-label"), "missing face label");
        check(rect(".tile").right <= rect(".face").left && rect(".face").right <= rect(".chip").left, "overlap");
        let target;
        card.addEventListener("hass-more-info", (e) => { target = e.detail.entityId; }, { once: true });
        button.querySelector("path").dispatchEvent(new MouseEvent("click", { bubbles: true }));
        check(target === "sensor.last_session", "smiley opens the wrong entity");
      }
      const height = natural();
      card.setConfig({ ...config, layout: "compact", show_smiley: false, icon: "mdi:tooth" });
      check(!q(".face") && natural() === height && q(".chip"), "compact smiley toggle");
      check(q(".tile-icon ha-icon").getAttribute("icon") === "mdi:tooth", "custom icon replaced");
      card.setConfig(config);
      await Promise.resolve();
      check(q(".chart") && natural() === full, "full layout did not return");
      card.setConfig({ ...config, grid_options: { columns: 6, rows: 8 } });
      slot.style.height = "504px";
      fits();
      check(rect("ha-card").height <= 504, "fixed height");
      slot.style.height = "auto";
      card.setConfig(config);
      check(natural() === full, "fixed height persisted");
    }
    slot.style.width = "174px";
    const stored = data.states["sensor.last_session"];
    update("last_session", stored.state, { ...stored.attributes, display_face_current: false });
    if (q(".face") || !q(".dial-value")) throw Error("stale face or missing recap");
    update("last_session", stored.state, { ...stored.attributes, display_face: "special_5", display_face_current: true });
    if (!q(".face ha-icon")) throw Error("late smile");
    card.setConfig({ ...config, layout: "compact" });
    update("battery", "unavailable");
    if (!q(".face") || q(".chip")) throw Error("smiley depends on battery");
    card.setConfig(config);
    update("last_session", stored.state, stored.attributes);
    update("toothbrush_state", "unavailable");
    update("battery", "unavailable");
    const last = data.states["sensor.last_session"];
    update("last_session", "unavailable");
    if (!q(".alert") || q("ha-card").scrollHeight > q("ha-card").clientHeight) throw Error("offline");
    update("last_session", "unknown");
    update("toothbrush_state", "sleeping");
    update("battery", "93");
    if (!q(".dial-empty") || q("ha-card").scrollWidth > q("ha-card").clientWidth) throw Error("empty recap");
    await Promise.resolve();
    if (!q(".chart") || !q(".dial-note") || q(".dial-note").textContent === "") throw Error("missing history");
    const unavailable = q(".dial-note").textContent;
    delete data.states["sensor.last_session"];
    delete data.entities["sensor.last_session"];
    card.hass = { ...card.hass, states: { ...data.states }, entities: { ...data.entities } };
    await Promise.resolve();
    if (!q(".chart") || q(".dial-note").textContent !== unavailable || q(".dial").dataset.moreInfo !== "toothbrush_state") {
      throw Error("missing recap mislabelled as empty");
    }
    set("last_session", last.state, last.attributes);
    card.hass = { ...card.hass, states: { ...data.states }, entities: { ...data.entities } };
    update("toothbrush_state", "selection_menu", { brushing_active: true });
    if (q(".face") || !q(".pressure") || q("ha-card").scrollWidth > q("ha-card").clientWidth) throw Error("live pressure");
    if (!q(".card.hard") || !q(".level.high.on")) throw Error("fresh high pressure");
    update("pressure", "high", { assumed_state: true });
    if (q(".card.hard") || q(".level.on")) throw Error("retained pressure");
    update("pressure", "normal");
    if (!q(".level.normal.on")) throw Error("fresh pressure after reconnect");
    update("pressure", "high");
    delete data.states["sensor.brushing_time"];
    delete data.entities["sensor.brushing_time"];
    card.hass = { ...card.hass, states: { ...data.states }, entities: { ...data.entities } };
    if (q(".dial-value") || !q(".dial-empty") || !q(".dial-note")) throw Error("time missing with pressure");
    card.setConfig({ device_id: "brush", layout: "compact" });
    if (q(".header-value")?.textContent !== "—") throw Error("missing time shows as zero");
    set("brushing_time", "0");
    card.hass = { ...card.hass, states: { ...data.states }, entities: { ...data.entities } };
    if (q(".header-value")?.textContent !== "0:00") throw Error("measured zero hidden");
    update("brushing_time", "25");
    slot.style.height = "56px";
    if (!q(".header-value") || q("ha-card").scrollHeight > q("ha-card").clientHeight) throw Error("compact tile");
    slot.style.height = "auto";
    card.setConfig(config);
    card.remove();

    // Exercise the real editor event path, including partial updates from ha-form.
    const editor = card.constructor.getConfigElement();
    editor.hass = card.hass;
    const saved = Object.freeze({ columns: 6, rows: 5 });
    let draft = { ...config, grid_options: saved, period: 30, visibility: [{ condition: "screen" }] };
    editor.setConfig(draft);
    document.body.append(editor);
    editor.addEventListener("config-changed", (event) => {
      draft = event.detail.config;
      editor.setConfig(draft);
    });
    const change = (value) => editor.querySelector("ha-form").dispatchEvent(
      new CustomEvent("value-changed", { detail: { value } }));
    const form = editor.querySelector("ha-form");
    const toggle = () => form.schema.find((field) => field.name === "show_smiley");
    if (!toggle()?.selector.boolean || !form.data.show_smiley || form.computeLabel(toggle()) === "show_smiley") {
      throw Error("missing default smiley control");
    }
    change({ show_smiley: false });
    change({ show_history: false });
    change({ layout: "compact" });
    if (!toggle() || form.data.show_smiley !== false) throw Error("lost compact smiley control");
    change({ name: "My toothbrush", color: "red" });
    change({ layout: "full" });
    if (draft.show_history !== false || draft.period !== 30 || draft.grid_options !== saved) throw Error("lost preferences");
    if (draft.show_smiley !== false) throw Error("lost smiley preference");
    change({ show_smiley: true });
    if ("show_smiley" in draft || !form.data.show_smiley) throw Error("smiley default in YAML");
    change({ show_history: true });
    if (editor.querySelector("ha-form").data.period !== "30") throw Error("period reset");
    editor.querySelector("ha-button").click();
    if (draft.grid_options.columns !== 6 || draft.grid_options.rows !== "auto" ||
        !draft.visibility || editor.querySelector("ha-alert")) throw Error("fit action");
    editor.setConfig({ device_id: "brush", layout_options: { grid_columns: 2, grid_rows: 3 } });
    editor.querySelector("ha-button").click();
    if (draft.layout_options.grid_rows !== "auto" || draft.layout_options.grid_columns !== 2) throw Error("legacy sizing");
    editor.remove();
  }
}

test("the card fits narrow, wide and fixed-height dashboard slots in Chrome", {
  skip: !process.env.CHROME_BIN && process.env.GITHUB_ACTIONS !== "true" && "set CHROME_BIN to run locally",
}, () => {
  const dir = mkdtempSync(join(tmpdir(), "oralb-layout-"));
  try {
    const page = join(dir, "layout.html");
    const source = readFileSync(new URL("../custom_components/oralb_live/frontend/oralb-live-card.js", import.meta.url), "utf8");
    writeFileSync(page, `<!doctype html><meta charset="utf-8"><body>
      <script>customElements.define("home-assistant", class extends HTMLElement {})</script>
      <script type="module">${source}
      try {
        await (${checkLayout})();
        document.body.textContent = "Layout passed";
      } catch (error) {
        document.body.textContent = error.stack;
      }
      </script>`);
    const output = execFileSync(process.env.CHROME_BIN || "google-chrome", [
      "--headless", "--user-data-dir=" + dir, "--dump-dom", pathToFileURL(page).href,
    ], { encoding: "utf8", timeout: 30000 });
    assert.match(output, /<body>Layout passed<\/body>/);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
