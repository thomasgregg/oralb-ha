// Render the shipped module with real container queries and a minimal HA shell.
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import assert from "node:assert/strict";
import { test } from "node:test";

async function checkLayout() {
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
    mode: "intense", low_pressure_seconds: 0, high_pressure_seconds: 5 });
  const slot = document.body.appendChild(document.createElement("div"));
  for (const language of ["en", "de", "fr", "it", "es"]) {
    const card = document.createElement("oralb-live-card");
    card.setConfig({ device_id: "brush" });
    set("toothbrush_state", "idle");
    card.hass = { ...data, states: { ...data.states }, locale: { language, time_zone: "server" }, language };
    slot.append(card);
    await Promise.resolve();
    const q = (selector) => card.shadowRoot.querySelector(selector);
    const rect = (selector) => q(selector).getBoundingClientRect();
    for (const width of [150, 174, 240, 280, 360, 540]) {
      slot.style.width = width + "px";
      const check = (condition, message) => {
        if (!condition) throw Error(language + " " + width + "px: " + message);
      };
      const fits = () => {
        check(q("ha-card").scrollWidth <= q("ha-card").clientWidth, "horizontal overflow");
        check(slot.scrollHeight <= slot.clientHeight, "outgrew dashboard slot");
      };
      for (const period of [7, 30]) {
        q('[data-period="' + period + '"]').click();
        fits();
        check(q("ha-card").scrollHeight <= q("ha-card").clientHeight, "scrolling with auto height");
        const title = q(".history-head .primary");
        check(title.scrollWidth <= title.clientWidth && title.clientWidth > 0, "clipped history");
        check(rect(".segmented").right <= rect(".history-head").right + 1, "period picker");
        if (width <= 240) {
          check(rect(".dial-label").bottom <= rect(".dial svg").top, "label touches arc");
          check(rect(".dial-note").top >= rect(".dial svg").bottom, "date touches arc");
          check(rect(".segmented").top >= rect(".history-head .secondary").bottom, "history overlap");
        }
      }
      slot.style.height = "504px";
      fits();
      check(rect("ha-card").height <= 504, "fixed height");
      slot.style.height = "auto";
    }
    slot.style.width = "174px";
    set("toothbrush_state", "selection_menu", { brushing_active: true });
    card.hass = { ...card.hass, states: { ...data.states } };
    if (!q(".pressure") || q("ha-card").scrollWidth > q("ha-card").clientWidth) throw Error("live pressure");
    card.setConfig({ device_id: "brush", layout: "compact" });
    slot.style.height = "56px";
    if (!q(".header-value") || q("ha-card").scrollHeight > q("ha-card").clientHeight) throw Error("compact tile");
    card.remove();
    slot.style.height = "auto";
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
