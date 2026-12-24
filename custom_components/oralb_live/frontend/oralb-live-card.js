/*
 * Oral-B Live card for Home Assistant dashboards.
 *
 * The integration serves this file (see card.py), so there is no dashboard
 * resource to add. Plain web component: no build step, no dependencies.
 *
 * Readings are found on the selected device by translation key, never by
 * entity ID. Colors, type, spacing and radii come from Home Assistant's theme
 * tokens. Literal values appear only as fallbacks inside var().
 */

const CARD_TYPE = "oralb-live-card";
const EDITOR_TYPE = "oralb-live-card-editor";
const DOMAIN = "oralb_live";
const DOCS_URL = "https://github.com/thomasgregg/oralb-ha#oral-b-live-card";

const DEFAULTS = { layout: "full", color: "primary", period: 7, show_history: true, show_smiley: true };
const PERIODS = [7, 30]; // The integration keeps 30 days
const LOW_BATTERY = 20;
const HEAD_WARNING_DAYS = 7;
// "Last session" follows the motor stop by about 20 seconds. Keep the finished
// timer on the dial until then, instead of jumping back to the older session.
const HOLD_MS = 45_000;

// ---------------------------------------------------------------------------
// Strings
// ---------------------------------------------------------------------------

const STRINGS = {
  en: {
    card_name: "Oral-B Live",
    card_description: "Live brushing timer, pacer and pressure, then your last session and history.",
    state_running: "Brushing",
    state_selection_menu: "Choosing a mode",
    state_session_summary: "Finished",
    state_post_brushing_summary: "Finished",
    state_charging: "Charging",
    state_idle: "Idle",
    state_initializing: "Starting",
    state_setup: "Setup",
    state_asleep: "Asleep",
    state_offline: "Unavailable",
    today_none: "No sessions today",
    today_one: "{n} session today",
    today_other: "{n} sessions today",
    sessions_one: "{n} session",
    sessions_other: "{n} sessions",
    of_target: "of {time}",
    step: "Step {n} of {total}",
    press_gently: "Press more gently",
    last_session: "Last session",
    face_sad: "Sad face",
    face_neutral: "Neutral face",
    face_content: "Slight smile",
    face_smile: "Smile",
    face_stars: "Star eyes",
    face_medal: "Medal",
    time_unavailable: "Time unavailable",
    state_missing_title: "Toothbrush state unavailable",
    state_missing_text: "Check that the Toothbrush state sensor is enabled.",
    no_sessions: "No sessions yet",
    no_sessions_hint: "Your next session appears here",
    pressure: "Pressure",
    pressure_low: "Light",
    pressure_normal: "Good",
    pressure_high: "Too hard",
    mode: "Mode",
    too_light: "Too light",
    too_hard: "Too hard",
    history: "History",
    average: "average {time}",
    history_empty: "No sessions in this period",
    history_error: "History could not be loaded",
    day_empty: "No sessions on this day",
    complete: "Full routine",
    early: "Stopped early",
    battery: "Battery",
    battery_low: "Battery low",
    battery_low_text: "Put the toothbrush on its charger.",
    battery_left: "About {time} of brushing left.",
    head_soon: "Replace the brush head soon",
    head_now: "Replace the brush head",
    time_left: "{time} left",
    runtime: "Runtime",
    head: "Brush head",
    head_time: "{time} of brushing",
    setup_title: "Choose a toothbrush",
    setup_text: "Select your Oral-B Live toothbrush in the card settings.",
    missing_title: "Toothbrush not found",
    missing_text: "Select it again in the card settings.",
    offline_title: "Toothbrush unavailable",
    offline_text: "Check that the Oral-B Live integration is running.",
    editor_device_id: "Toothbrush",
    editor_name: "Name",
    editor_icon: "Icon",
    editor_color: "Color",
    editor_layout: "Layout",
    editor_layout_full: "Full",
    editor_layout_compact: "Compact",
    editor_period: "History period",
    editor_show_smiley: "Show last session smiley",
    editor_show_history: "Show history",
    fixed_height: "This card has a fixed height. Let it grow and shrink with the layout and history.",
    fit_height: "Fit height to content",
    helper_device_id: "The toothbrush, even if you use an iO Sense charger",
    mode_daily_clean: "Daily clean",
    mode_sensitive: "Sensitive",
    mode_gum_care: "Gum care",
    mode_whiten: "Whiten",
    mode_intense: "Intense",
    mode_super_sensitive: "Super sensitive",
    mode_tongue_clean: "Tongue clean",
    mode_smart_adapt: "Smart Adapt",
    mode_gentle_white: "Gentle white",
    mode_settings: "Settings",
  },
  de: {
    card_name: "Oral-B Live",
    card_description: "Timer, Intervalle und Anpressdruck beim Putzen, danach letzte Sitzung und Verlauf.",
    state_running: "Putzt",
    state_selection_menu: "Modusauswahl",
    state_session_summary: "Fertig",
    state_post_brushing_summary: "Fertig",
    state_charging: "Lädt",
    state_idle: "Bereit",
    state_initializing: "Startet",
    state_setup: "Einrichtung",
    state_asleep: "Im Ruhezustand",
    state_offline: "Nicht verfügbar",
    today_none: "Heute noch nicht geputzt",
    today_one: "Heute {n} Sitzung",
    today_other: "Heute {n} Sitzungen",
    sessions_one: "{n} Sitzung",
    sessions_other: "{n} Sitzungen",
    of_target: "von {time}",
    step: "Intervall {n} von {total}",
    press_gently: "Weniger Druck",
    last_session: "Letzte Sitzung",
    face_sad: "Trauriges Gesicht",
    face_neutral: "Neutrales Gesicht",
    face_content: "Leichtes Lächeln",
    face_smile: "Lächeln",
    face_stars: "Sternenaugen",
    face_medal: "Medaille",
    time_unavailable: "Zeit nicht verfügbar",
    state_missing_title: "Zahnbürstenstatus nicht verfügbar",
    state_missing_text: "Prüfe, ob der Sensor für den Zahnbürstenstatus aktiviert ist.",
    no_sessions: "Noch keine Sitzungen",
    no_sessions_hint: "Die nächste Sitzung erscheint hier",
    pressure: "Anpressdruck",
    pressure_low: "Leicht",
    pressure_normal: "Gut",
    pressure_high: "Zu stark",
    mode: "Modus",
    too_light: "Zu leicht",
    too_hard: "Zu stark",
    history: "Verlauf",
    average: "im Schnitt {time}",
    history_empty: "Keine Sitzungen in diesem Zeitraum",
    history_error: "Verlauf konnte nicht geladen werden",
    day_empty: "Keine Sitzungen an diesem Tag",
    complete: "Vollständig",
    early: "Vorzeitig beendet",
    battery: "Akku",
    battery_low: "Akku schwach",
    battery_low_text: "Stelle die Zahnbürste auf die Ladestation.",
    battery_left: "Reicht noch für etwa {time} Putzen.",
    head_soon: "Bürstenkopf bald wechseln",
    head_now: "Bürstenkopf wechseln",
    time_left: "Noch {time}",
    runtime: "Restlaufzeit",
    head: "Bürstenkopf",
    head_time: "{time} Putzzeit",
    setup_title: "Zahnbürste auswählen",
    setup_text: "Wähle deine Oral-B Live Zahnbürste in den Karteneinstellungen.",
    missing_title: "Zahnbürste nicht gefunden",
    missing_text: "Wähle sie in den Karteneinstellungen erneut aus.",
    offline_title: "Zahnbürste nicht verfügbar",
    offline_text: "Prüfe, ob die Integration Oral-B Live läuft.",
    editor_device_id: "Zahnbürste",
    editor_name: "Name",
    editor_icon: "Symbol",
    editor_color: "Farbe",
    editor_layout: "Layout",
    editor_layout_full: "Vollständig",
    editor_layout_compact: "Kompakt",
    editor_period: "Zeitraum des Verlaufs",
    editor_show_smiley: "Smiley der letzten Sitzung anzeigen",
    editor_show_history: "Verlauf anzeigen",
    fixed_height: "Die Kartenhöhe ist festgelegt. Sie kann sich automatisch an Layout und Verlauf anpassen.",
    fit_height: "Höhe an Inhalt anpassen",
    helper_device_id: "Die Zahnbürste, auch wenn du eine iO Sense Ladestation nutzt",
    mode_daily_clean: "Tägliche Reinigung",
    mode_sensitive: "Sensitiv",
    mode_gum_care: "Zahnfleischschutz",
    mode_whiten: "Aufhellen",
    mode_intense: "Intensiv",
    mode_super_sensitive: "Super Sensitiv",
    mode_tongue_clean: "Zungenreinigung",
    mode_smart_adapt: "Smart Adapt",
    mode_gentle_white: "Sanftes Aufhellen",
    mode_settings: "Einstellungen",
  },
  it: {
    card_name: "Oral-B Live",
    card_description: "Timer, intervalli e pressione dal vivo, poi l'ultima sessione e lo storico.",
    state_running: "In uso",
    state_selection_menu: "Scelta della modalità",
    state_session_summary: "Finito",
    state_post_brushing_summary: "Finito",
    state_charging: "In carica",
    state_idle: "Pronto",
    state_initializing: "Avvio",
    state_setup: "Configurazione",
    state_asleep: "A riposo",
    state_offline: "Non disponibile",
    today_none: "Nessuna sessione oggi",
    today_one: "{n} sessione oggi",
    today_other: "{n} sessioni oggi",
    sessions_one: "{n} sessione",
    sessions_other: "{n} sessioni",
    of_target: "di {time}",
    step: "Intervallo {n} di {total}",
    press_gently: "Premi di meno",
    last_session: "Ultima sessione",
    face_sad: "Faccina triste",
    face_neutral: "Faccina neutra",
    face_content: "Sorriso accennato",
    face_smile: "Sorriso",
    face_stars: "Occhi a stella",
    face_medal: "Medaglia",
    time_unavailable: "Tempo non disponibile",
    state_missing_title: "Stato dello spazzolino non disponibile",
    state_missing_text: "Verifica che il sensore di stato dello spazzolino sia attivo.",
    no_sessions: "Ancora nessuna sessione",
    no_sessions_hint: "La prossima sessione appare qui",
    pressure: "Pressione",
    pressure_low: "Leggera",
    pressure_normal: "Giusta",
    pressure_high: "Troppa",
    mode: "Modalità",
    too_light: "Troppo leggera",
    too_hard: "Troppo forte",
    history: "Storico",
    average: "media {time}",
    history_empty: "Nessuna sessione in questo periodo",
    history_error: "Impossibile caricare lo storico",
    day_empty: "Nessuna sessione in questo giorno",
    complete: "Completa",
    early: "Interrotta prima",
    battery: "Batteria",
    battery_low: "Batteria scarica",
    battery_low_text: "Metti lo spazzolino sulla base di ricarica.",
    battery_left: "Restano circa {time} di utilizzo.",
    head_soon: "Testina da sostituire a breve",
    head_now: "Sostituisci la testina",
    time_left: "Ancora {time}",
    runtime: "Autonomia",
    head: "Testina",
    head_time: "{time} di utilizzo",
    setup_title: "Scegli uno spazzolino",
    setup_text: "Seleziona il tuo spazzolino Oral-B Live nelle impostazioni della card.",
    missing_title: "Spazzolino non trovato",
    missing_text: "Selezionalo di nuovo nelle impostazioni della card.",
    offline_title: "Spazzolino non disponibile",
    offline_text: "Controlla che l'integrazione Oral-B Live sia attiva.",
    editor_device_id: "Spazzolino",
    editor_name: "Nome",
    editor_icon: "Icona",
    editor_color: "Colore",
    editor_layout: "Layout",
    editor_layout_full: "Completo",
    editor_layout_compact: "Compatto",
    editor_period: "Periodo dello storico",
    editor_show_smiley: "Mostra la faccina dell’ultima sessione",
    editor_show_history: "Mostra lo storico",
    fixed_height: "Questa scheda ha un’altezza fissa. Puoi adattarla automaticamente al layout e allo storico.",
    fit_height: "Adatta altezza al contenuto",
    helper_device_id: "Lo spazzolino, anche se usi una base iO Sense",
    mode_daily_clean: "Pulizia quotidiana",
    mode_sensitive: "Delicata",
    mode_gum_care: "Protezione gengive",
    mode_whiten: "Sbiancante",
    mode_intense: "Intensa",
    mode_super_sensitive: "Super delicata",
    mode_tongue_clean: "Pulizia lingua",
    mode_smart_adapt: "Smart Adapt",
    mode_gentle_white: "Sbiancante delicata",
    mode_settings: "Impostazioni",
  },
  fr: {
    card_name: "Oral-B Live",
    card_description: "Minuteur, intervalles et pression en direct, puis dernière session et historique.",
    state_running: "Brossage",
    state_selection_menu: "Choix du mode",
    state_session_summary: "Terminé",
    state_post_brushing_summary: "Terminé",
    state_charging: "En charge",
    state_idle: "Prête",
    state_initializing: "Démarrage",
    state_setup: "Configuration",
    state_asleep: "En veille",
    state_offline: "Indisponible",
    today_none: "Aucune session aujourd'hui",
    today_one: "{n} session aujourd'hui",
    today_other: "{n} sessions aujourd'hui",
    sessions_one: "{n} session",
    sessions_other: "{n} sessions",
    of_target: "sur {time}",
    step: "Intervalle {n} sur {total}",
    press_gently: "Appuyez moins fort",
    last_session: "Dernière session",
    face_sad: "Visage triste",
    face_neutral: "Visage neutre",
    face_content: "Léger sourire",
    face_smile: "Sourire",
    face_stars: "Yeux étoilés",
    face_medal: "Médaille",
    time_unavailable: "Durée indisponible",
    state_missing_title: "État de la brosse à dents indisponible",
    state_missing_text: "Vérifiez que le capteur d’état de la brosse à dents est activé.",
    no_sessions: "Aucune session",
    no_sessions_hint: "La prochaine session apparaîtra ici",
    pressure: "Pression",
    pressure_low: "Légère",
    pressure_normal: "Bonne",
    pressure_high: "Trop forte",
    mode: "Mode",
    too_light: "Trop légère",
    too_hard: "Trop forte",
    history: "Historique",
    average: "moyenne {time}",
    history_empty: "Aucune session sur cette période",
    history_error: "Impossible de charger l'historique",
    day_empty: "Aucune session ce jour-là",
    complete: "Complète",
    early: "Arrêtée trop tôt",
    battery: "Batterie",
    battery_low: "Batterie faible",
    battery_low_text: "Posez la brosse à dents sur son chargeur.",
    battery_left: "Il reste environ {time} de brossage.",
    head_soon: "Brossette bientôt à remplacer",
    head_now: "Remplacez la brossette",
    time_left: "Encore {time}",
    runtime: "Autonomie",
    head: "Brossette",
    head_time: "{time} de brossage",
    setup_title: "Choisissez une brosse à dents",
    setup_text: "Sélectionnez votre brosse Oral-B Live dans les paramètres de la carte.",
    missing_title: "Brosse à dents introuvable",
    missing_text: "Sélectionnez-la à nouveau dans les paramètres de la carte.",
    offline_title: "Brosse à dents indisponible",
    offline_text: "Vérifiez que l'intégration Oral-B Live fonctionne.",
    editor_device_id: "Brosse à dents",
    editor_name: "Nom",
    editor_icon: "Icône",
    editor_color: "Couleur",
    editor_layout: "Disposition",
    editor_layout_full: "Complète",
    editor_layout_compact: "Compacte",
    editor_period: "Période de l'historique",
    editor_show_smiley: "Afficher le smiley de la dernière session",
    editor_show_history: "Afficher l'historique",
    fixed_height: "La hauteur de cette carte est fixe. Elle peut s’adapter à la disposition et à l’historique.",
    fit_height: "Adapter la hauteur au contenu",
    helper_device_id: "La brosse à dents, même avec un chargeur iO Sense",
    mode_daily_clean: "Nettoyage quotidien",
    mode_sensitive: "Sensible",
    mode_gum_care: "Soin des gencives",
    mode_whiten: "Blancheur",
    mode_intense: "Intense",
    mode_super_sensitive: "Super sensible",
    mode_tongue_clean: "Nettoyage de la langue",
    mode_smart_adapt: "Smart Adapt",
    mode_gentle_white: "Blancheur douce",
    mode_settings: "Réglages",
  },
  es: {
    card_name: "Oral-B Live",
    card_description: "Temporizador, intervalos y presión en directo, y después la última sesión y el historial.",
    state_running: "Cepillando",
    state_selection_menu: "Eligiendo modo",
    state_session_summary: "Terminado",
    state_post_brushing_summary: "Terminado",
    state_charging: "Cargando",
    state_idle: "Listo",
    state_initializing: "Iniciando",
    state_setup: "Configuración",
    state_asleep: "En reposo",
    state_offline: "No disponible",
    today_none: "Ninguna sesión hoy",
    today_one: "{n} sesión hoy",
    today_other: "{n} sesiones hoy",
    sessions_one: "{n} sesión",
    sessions_other: "{n} sesiones",
    of_target: "de {time}",
    step: "Intervalo {n} de {total}",
    press_gently: "Presiona menos",
    last_session: "Última sesión",
    face_sad: "Cara triste",
    face_neutral: "Cara neutra",
    face_content: "Sonrisa leve",
    face_smile: "Sonrisa",
    face_stars: "Ojos de estrella",
    face_medal: "Medalla",
    time_unavailable: "Tiempo no disponible",
    state_missing_title: "Estado del cepillo no disponible",
    state_missing_text: "Comprueba que el sensor de estado del cepillo esté habilitado.",
    no_sessions: "Aún no hay sesiones",
    no_sessions_hint: "La próxima sesión aparecerá aquí",
    pressure: "Presión",
    pressure_low: "Suave",
    pressure_normal: "Correcta",
    pressure_high: "Excesiva",
    mode: "Modo",
    too_light: "Muy suave",
    too_hard: "Excesiva",
    history: "Historial",
    average: "media {time}",
    history_empty: "No hay sesiones en este periodo",
    history_error: "No se pudo cargar el historial",
    day_empty: "No hay sesiones en este día",
    complete: "Completa",
    early: "Terminó antes",
    battery: "Batería",
    battery_low: "Batería baja",
    battery_low_text: "Coloca el cepillo en su cargador.",
    battery_left: "Quedan unos {time} de cepillado.",
    head_soon: "Cambia pronto el cabezal",
    head_now: "Cambia el cabezal",
    time_left: "Quedan {time}",
    runtime: "Autonomía",
    head: "Cabezal",
    head_time: "{time} de cepillado",
    setup_title: "Elige un cepillo",
    setup_text: "Selecciona tu cepillo Oral-B Live en los ajustes de la tarjeta.",
    missing_title: "Cepillo no encontrado",
    missing_text: "Selecciónalo de nuevo en los ajustes de la tarjeta.",
    offline_title: "Cepillo no disponible",
    offline_text: "Comprueba que la integración Oral-B Live está en marcha.",
    editor_device_id: "Cepillo",
    editor_name: "Nombre",
    editor_icon: "Icono",
    editor_color: "Color",
    editor_layout: "Diseño",
    editor_layout_full: "Completo",
    editor_layout_compact: "Compacto",
    editor_period: "Periodo del historial",
    editor_show_smiley: "Mostrar la carita de la última sesión",
    editor_show_history: "Mostrar historial",
    fixed_height: "Esta tarjeta tiene una altura fija. Puedes ajustarla al diseño y al historial automáticamente.",
    fit_height: "Ajustar altura al contenido",
    helper_device_id: "El cepillo, aunque uses un cargador iO Sense",
    mode_daily_clean: "Limpieza diaria",
    mode_sensitive: "Sensible",
    mode_gum_care: "Cuidado de encías",
    mode_whiten: "Blanqueador",
    mode_intense: "Intenso",
    mode_super_sensitive: "Supersensible",
    mode_tongue_clean: "Limpieza de lengua",
    mode_smart_adapt: "Smart Adapt",
    mode_gentle_white: "Blanqueador suave",
    mode_settings: "Ajustes",
  },
};

const language = (hass) => hass?.locale?.language || hass?.language || "en";

function translate(hass, key, values = {}) {
  const lang = language(hass);
  const table = STRINGS[lang] ?? STRINGS[lang.split("-")[0]] ?? STRINGS.en;
  const text = table[key] ?? STRINGS.en[key];
  return text?.replace(/\{(\w+)\}/g, (_, name) => values[name] ?? "");
}

function translateCount(hass, key, n) {
  const one = new Intl.PluralRules(language(hass)).select(n) === "one";
  return translate(hass, `${key}_${one ? "one" : "other"}`, { n });
}

// ---------------------------------------------------------------------------
// Readings
// ---------------------------------------------------------------------------

const UNIT_SECONDS = { ms: 0.001, s: 1, min: 60, h: 3600, d: 86400 };

const hasValue = (stateObj) =>
  Boolean(stateObj) && !["unavailable", "unknown", ""].includes(stateObj.state);

const isNumber = (value) => typeof value === "number" && Number.isFinite(value);

const fresh = (reading) => hasValue(reading) && !reading.attributes.assumed_state ? reading : undefined;

const numericState = (stateObj) => {
  const value = hasValue(stateObj) ? Number(stateObj.state) : NaN;
  return Number.isFinite(value) ? value : undefined;
};

/** A duration sensor in seconds, whatever unit the user chose for it. */
function toSeconds(stateObj) {
  const value = numericState(stateObj);
  const unit = UNIT_SECONDS[stateObj?.attributes?.unit_of_measurement ?? "s"];
  return value === undefined || unit === undefined ? undefined : Math.round(value * unit);
}

/** Seconds as m:ss, the way the handle shows them. */
function clock(seconds) {
  const total = Math.max(0, Math.round(seconds));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

/** Lengths of the pacer intervals, in order. A single interval if unknown. */
function pacerSchedule(countState, target, routine) {
  const times = countState?.attributes?.sector_times_seconds ?? routine?.attributes?.sector_times_seconds;
  if (Array.isArray(times) && times.length && times.every((t) => isNumber(t) && t > 0)) {
    return times;
  }
  const count = numericState(countState);
  const intervals = Number.isInteger(count) && count >= 1 && count <= 16 ? count : 1;
  return Array(intervals).fill((target || 120) / intervals);
}

/**
 * How full each interval is, from 0 to 1. The brush's own pacer position wins.
 * Without one, the elapsed time fills the intervals in order.
 */
function pacerFills(times, elapsed = 0, sector, sectorTimer) {
  let before = 0;
  return times.map((length, index) => {
    const start = before;
    before += length;
    let inside = elapsed - start;
    if (sector >= 1 && sector <= times.length) {
      if (index < sector - 1) return 1;
      if (index > sector - 1) return 0;
      inside = sectorTimer ?? inside;
    }
    return Math.min(1, Math.max(0, inside / length));
  });
}

const sectorNumber = (stateObj) => {
  const match = /^sector_(\d+)$/.exec(stateObj?.state ?? "");
  return match ? Number(match[1]) : undefined;
};

/** The entities of the handle, by translation key. */
function resolveEntities(hass, deviceId) {
  const ids = {};
  for (const entry of Object.values(hass.entities ?? {})) {
    if (entry.platform === DOMAIN && entry.device_id === deviceId && entry.translation_key) {
      ids[entry.translation_key] = entry.entity_id;
    }
  }
  return ids;
}

/** Suggest only the handle that owns the selected sensor, even while it sleeps. */
function getEntitySuggestion(hass, entityId) {
  const entry = hass.entities?.[entityId];
  if (entry?.platform !== DOMAIN || !entityId.startsWith("sensor.") || !hass.states[entityId]) return null;
  const deviceId = entry.device_id;
  if (!deviceId || !hass.devices?.[deviceId]) return null;
  // A charger's via_device_id can point to a handle. Only match the device itself.
  const brushState = resolveEntities(hass, deviceId).toothbrush_state;
  if (!brushState || !hass.states[brushState]) return null;
  return { config: { type: `custom:${CARD_TYPE}`, device_id: deviceId } };
}

/** The selected handle. An iO Sense charger leads to the handle it belongs to. */
function resolveDevice(hass, deviceId) {
  const device = hass.devices?.[deviceId];
  if (!device) return undefined;
  if (resolveEntities(hass, deviceId).toothbrush_state) return device;
  return hass.devices[device.via_device_id] ?? device;
}

// ---------------------------------------------------------------------------
// Dates, in the user's language, clock format and time zone
// ---------------------------------------------------------------------------

const timeZone = (hass) =>
  hass?.locale?.time_zone === "server" ? hass.config?.time_zone : undefined;

/** The local calendar day of an instant, as YYYY-MM-DD. */
function dayKey(hass, date) {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: timeZone(hass), year: "numeric", month: "2-digit", day: "2-digit",
  }).formatToParts(date);
  const part = (type) => parts.find((p) => p.type === type).value;
  return `${part("year")}-${part("month")}-${part("day")}`;
}

/** Noon UTC of a calendar day, so counting days never crosses a clock change. */
function dayDate(key, offset = 0) {
  const [year, month, day] = key.split("-").map(Number);
  return new Date(Date.UTC(year, month - 1, day + offset, 12));
}

const daysBetween = (from, to) => Math.round((dayDate(to) - dayDate(from)) / 86_400_000);

const formatDay = (hass, key, options) =>
  new Intl.DateTimeFormat(language(hass), { ...options, timeZone: "UTC" }).format(dayDate(key));

function formatTime(hass, date) {
  const format = hass?.locale?.time_format;
  return new Intl.DateTimeFormat(format === "system" ? undefined : language(hass), {
    timeZone: timeZone(hass),
    hour: "numeric",
    minute: "2-digit",
    ...(format === "12" ? { hour12: true } : format === "24" ? { hourCycle: "h23" } : {}),
  }).format(date);
}

const capitalize = (hass, text) => text.charAt(0).toLocaleUpperCase(language(hass)) + text.slice(1);

/** "Today", "Yesterday", the weekday for the past week, then the date. */
function formatDayName(hass, key, today) {
  const ago = daysBetween(key, today);
  if (ago === 0 || ago === 1) {
    const relative = new Intl.RelativeTimeFormat(language(hass), { numeric: "auto" });
    return capitalize(hass, relative.format(-ago, "day"));
  }
  return capitalize(hass, formatDay(hass, key, ago > 1 && ago < 7
    ? { weekday: "long" }
    : { day: "numeric", month: "short" }));
}

const formatUnit = (hass, value, unit, unitDisplay = "long") =>
  new Intl.NumberFormat(language(hass), {
    style: "unit", unit, unitDisplay, maximumFractionDigits: 0,
  }).format(value);

/** Sessions of the last `days` calendar days, oldest day first, today last. */
function groupByDay(hass, sessions, days, now) {
  const today = dayKey(hass, now);
  const byDay = new Map();
  for (let offset = days - 1; offset >= 0; offset -= 1) {
    byDay.set(dayDate(today, -offset).toISOString().slice(0, 10), []);
  }
  for (const session of sessions) {
    byDay.get(dayKey(hass, new Date(session.started_at)))?.push(session);
  }
  return [...byDay].map(([key, list]) => ({
    key,
    sessions: list,
    total: list.reduce((sum, session) => sum + session.duration, 0),
  }));
}

// ---------------------------------------------------------------------------
// Markup helpers
// ---------------------------------------------------------------------------

const ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

/** Every value from states, attributes or the config goes through this. */
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ESCAPES[char]);

const icon = (name) => `<ha-icon icon="${esc(name)}"></ha-icon>`;

// What the handle showed for each display code, as matched on real handles. See
// docs/smiley-hardware-validation.md and mtheli/toothbrush-card issues 20 and 29.
// A code nobody has matched yet shows nothing, because a wrong face is a wrong verdict.
const FACES = {
  standard: "sad", special_2: "neutral", special_3: "neutral", special_4: "content",
  special_5: "smile", special_10: "stars", special_11: "medal",
};
// These codes change with the mode, so they show nothing when the mode is unknown.
const BRUSHING_FACES = { ...FACES, special_6: "stars" };
const TONGUE_CLEAN_FACES = { ...FACES, special_6: "smile", special_9: "stars" };
const BRUSHING_MODES = new Set([
  "daily_clean", "sensitive", "gum_care", "whiten", "intense", "super_sensitive", "smart_adapt", "gentle_white",
]);
const FACE_ICONS = {
  sad: "mdi:emoticon-sad-outline", neutral: "mdi:emoticon-neutral-outline",
  content: "mdi:emoticon-happy-outline", smile: "mdi:emoticon-outline", medal: "mdi:medal-outline",
};
// mdi:emoticon-outline with stars for eyes, which Material Design Icons doesn't have
const STAR_EYES = "M12,17.5C14.33,17.5 16.3,16.04 17.11,14H6.89C7.69,16.04 9.67,17.5 12,17.5M12,20A8,8 0 0,1 4,12A8,8 0 0,1 12,4A8,8 0 0,1 20,12A8,8 0 0,1 12,20M12,2C6.47,2 2,6.5 2,12A10,10 0 0,0 12,22A10,10 0 0,0 22,12A10,10 0 0,0 12,2Z"
  + "M8.30,6.40L9.09,8.21L11.06,8.40L9.58,9.72L10.00,11.65L8.30,10.65L6.60,11.65L7.02,9.72L5.54,8.40L7.51,8.21ZM15.70,6.40L16.49,8.21L18.46,8.40L16.98,9.72L17.40,11.65L15.70,10.65L14.00,11.65L14.42,9.72L12.94,8.40L14.91,8.21Z";

/** The result the handle showed after a session, or undefined if it had none. */
const sessionFace = (attributes) => {
  const mode = attributes?.mode;
  const faces = mode === "tongue_clean" ? TONGUE_CLEAN_FACES : BRUSHING_MODES.has(mode) ? BRUSHING_FACES : FACES;
  const code = attributes?.display_face;
  return typeof code === "string" && Object.hasOwn(faces, code) ? faces[code] : undefined;
};

const faceIcon = (face) => FACE_ICONS[face]
  ? icon(FACE_ICONS[face])
  : `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${STAR_EYES}"/></svg>`;

const prettify = (value) => {
  const text = String(value).replace(/_/g, " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
};

const HA_COLORS = new Set([
  "primary", "accent", "red", "pink", "purple", "deep-purple", "indigo", "blue", "light-blue",
  "cyan", "teal", "green", "light-green", "lime", "yellow", "amber", "orange", "deep-orange",
  "brown", "light-grey", "grey", "dark-grey", "blue-grey", "black", "white", "disabled",
]);
const cssColor = (color) => (HA_COLORS.has(color) ? `var(--${color}-color)` : color);

function batteryIcon(level, charging) {
  const step = Math.round(level / 10) * 10;
  if (charging) return step < 10 ? "mdi:battery-charging-outline" : `mdi:battery-charging-${step}`;
  if (step >= 100) return "mdi:battery";
  return step < 10 ? "mdi:battery-outline" : `mdi:battery-${step}`;
}

// The dial opens at the bottom, like the thermostat card
const DIAL = { size: 320, height: 282, radius: 142, stroke: 20, start: 135, sweep: 270, gap: 2.5 };

function dialArc(from, to) {
  const point = (angle) => {
    const rad = (angle * Math.PI) / 180;
    const at = (trig) => (DIAL.size / 2 + DIAL.radius * trig(rad)).toFixed(2);
    return `${at(Math.cos)} ${at(Math.sin)}`;
  };
  return `M ${point(from)} A ${DIAL.radius} ${DIAL.radius} 0 ${to - from > 180 ? 1 : 0} 1 ${point(to)}`;
}

/** One track and one fill per pacer interval, as long as the interval lasts. */
function dialMarkup(times) {
  const total = times.reduce((sum, time) => sum + time, 0);
  const cap = (DIAL.stroke / 2 / DIAL.radius) * (180 / Math.PI);
  let angle = DIAL.start;
  const arcs = times.map((time, index) => {
    const from = angle;
    angle += (time / total) * DIAL.sweep;
    const d = dialArc(
      from + (index === 0 ? 0 : cap + DIAL.gap / 2),
      angle - (index === times.length - 1 ? 0 : cap + DIAL.gap / 2),
    );
    return `<path class="track" d="${d}"/><path class="fill" d="${d}" pathLength="100"/>`;
  });
  return `<svg viewBox="0 0 ${DIAL.size} ${DIAL.height}" aria-hidden="true">${arcs.join("")}</svg>`;
}

const STYLES = `
  :host {
    display: block; min-width: 0; min-height: 0;
    --accent: var(--primary-color);
    --radius: var(--ha-card-features-border-radius, var(--ha-border-radius-lg, 12px));
    --neutral: var(--disabled-color, #bdbdbd);
    --error: var(--error-color, #db4437);
    --warning: var(--warning-color, #ffa600);
    --success: var(--success-color, #43a047);
  }
  ha-card { display: block; box-sizing: border-box; container-type: inline-size; }
  /* Only an explicit row count constrains the contents. */
  :host([fixed-height]), :host([fixed-height]) ha-card { height: 100%; }
  :host([fixed-height]) ha-card { overflow: auto; }
  .card {
    --tile-color: var(--state-inactive-color, #9e9e9e);
    --dial-color: var(--accent);
    display: flex; flex-direction: column;
    font-family: var(--ha-font-family-body, Roboto, Noto, sans-serif);
    font-size: var(--ha-font-size-m, 14px);
    color: var(--primary-text-color);
    overflow-wrap: anywhere;
    -webkit-font-smoothing: antialiased;
  }
  .card.live { --tile-color: var(--accent); }
  .card.hard { --tile-color: var(--error); --dial-color: var(--error); }
  button {
    font: inherit; color: inherit; text-align: start; background: none; border: none;
    margin: 0; padding: 0; cursor: pointer; outline: none; -webkit-tap-highlight-color: transparent;
  }
  [data-part]:empty { display: none; }

  /* Tile header */
  .header { display: flex; align-items: center; gap: var(--ha-space-2, 8px); min-height: 64px; padding-inline-end: var(--ha-space-3, 12px); box-sizing: border-box; }
  .tile { flex: 1; min-width: 0; align-self: stretch; display: flex; align-items: center; gap: 10px; padding: 0 0 0 var(--ha-space-3, 12px); border-radius: var(--ha-card-border-radius, var(--ha-border-radius-lg, 12px)); }
  .tile:focus-visible { box-shadow: inset 0 0 0 2px var(--accent); }
  .tile-icon {
    position: relative; flex: none; width: 36px; height: 36px; overflow: hidden;
    display: flex; align-items: center; justify-content: center;
    border-radius: var(--ha-tile-icon-border-radius, var(--ha-border-radius-pill, 9999px));
    color: var(--tile-color); --mdc-icon-size: 24px; transition: color 180ms ease-in-out;
  }
  .tile-icon::before { content: ""; position: absolute; inset: 0; background: var(--tile-color); opacity: 0.2; transition: opacity 180ms ease-in-out, background-color 180ms ease-in-out; }
  .tile:hover .tile-icon::before { opacity: 0.35; }
  .tile-icon > * { position: relative; }
  .tile-info { flex: 1; min-width: 0; }
  .primary, .secondary { display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .primary { font-weight: var(--ha-font-weight-medium, 500); line-height: 20px; letter-spacing: 0.1px; }
  .secondary { font-size: var(--ha-font-size-s, 12px); line-height: 16px; letter-spacing: 0.4px; color: var(--secondary-text-color); }
  .header-value { flex: none; font-size: var(--ha-font-size-xl, 20px); font-variant-numeric: tabular-nums; padding-inline-end: var(--ha-space-1, 4px); }

  /* Chips, a lighter ha-badge */
  .chip {
    display: inline-flex; align-items: center; gap: 6px; min-height: 32px; max-width: 100%; padding: 0 10px 0 8px; box-sizing: border-box; flex: none;
    border: var(--ha-card-border-width, 1px) solid var(--ha-card-border-color, var(--divider-color, #e0e0e0));
    border-radius: var(--ha-badge-border-radius, 18px);
    font-size: var(--ha-font-size-s, 12px); font-weight: var(--ha-font-weight-medium, 500); letter-spacing: 0.1px;
    --mdc-icon-size: 18px;
  }
  .chip ha-icon { flex: none; color: var(--chip-color, var(--secondary-text-color)); }
  .chip .label { color: var(--secondary-text-color); font-weight: var(--ha-font-weight-normal, 400); }
  .chip:hover { background: color-mix(in srgb, var(--neutral) 20%, transparent); }
  .chip:focus-visible { box-shadow: 0 0 0 2px var(--accent); }
  .chips { display: flex; flex-wrap: wrap; gap: var(--ha-space-2, 8px); padding: 0 var(--ha-space-4, 16px) var(--ha-space-4, 16px); }

  /* Alerts, like ha-alert */
  .alerts { display: flex; flex-direction: column; gap: var(--ha-space-2, 8px); padding: 0 var(--ha-space-4, 16px) var(--ha-space-2, 8px); }
  .alert { position: relative; display: flex; align-items: center; gap: var(--ha-space-3, 12px); width: 100%; box-sizing: border-box; padding: 10px 12px; border-radius: var(--ha-border-radius-lg, 12px); overflow: hidden; --mdc-icon-size: 24px; }
  .alert::before { content: ""; position: absolute; inset: 0; background: var(--alert-color); opacity: 0.12; }
  .alert > * { position: relative; }
  .alert ha-icon { flex: none; color: var(--alert-color); }
  .alert .title { display: block; font-weight: var(--ha-font-weight-medium, 500); line-height: 20px; }
  .alert .text { display: block; font-size: var(--ha-font-size-s, 12px); line-height: 16px; color: var(--secondary-text-color); }
  button.alert:focus-visible { box-shadow: inset 0 0 0 2px var(--alert-color); }
  .alert.warning { --alert-color: var(--warning); }
  .alert.error { --alert-color: var(--error); }

  /* Dial */
  .session { display: flex; flex-direction: column; gap: var(--ha-space-3, 12px); padding: 0 var(--ha-space-4, 16px) var(--ha-space-4, 16px); }
  .dial { position: relative; display: block; width: 100%; max-width: 232px; margin: 0 auto; border-radius: var(--ha-border-radius-3xl, 24px); }
  .dial:focus-visible { box-shadow: 0 0 0 2px var(--accent); }
  .dial svg { display: block; width: 100%; height: auto; }
  .dial path { fill: none; stroke-width: ${DIAL.stroke}; stroke-linecap: round; }
  .dial .track { stroke: var(--neutral); opacity: 0.3; }
  .dial .fill { stroke: var(--dial-color); stroke-dasharray: 0 200; opacity: 0; transition: stroke-dasharray 1s linear, stroke 180ms ease-in-out; }
  .dial-text { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center; padding: 6% 18% 0; box-sizing: border-box; }
  .dial-label { font-size: var(--ha-font-size-s, 12px); line-height: 16px; letter-spacing: 0.4px; color: var(--secondary-text-color); }
  .dial-center { display: flex; flex-direction: column; align-items: center; }
  .dial-value { font-size: var(--ha-font-size-5xl, 40px); line-height: var(--ha-line-height-condensed, 1.2); font-variant-numeric: tabular-nums; }
  .dial-target { font-weight: var(--ha-font-weight-medium, 500); line-height: 20px; }
  .dial-note { font-size: var(--ha-font-size-s, 12px); line-height: 16px; letter-spacing: 0.4px; color: var(--secondary-text-color); }
  .hard .dial-note { color: var(--error); font-weight: var(--ha-font-weight-medium, 500); }
  .dial-empty { font-size: var(--ha-font-size-l, 16px); line-height: 24px; }

  /* Smiley of the last session, in the opening of the dial or before the battery */
  .face { display: flex; align-items: center; justify-content: center; color: var(--accent); --mdc-icon-size: var(--face-size); }
  .face svg { width: var(--face-size); height: var(--face-size); }
  .face path { fill: currentColor; stroke: none; }
  .dial .face { --face-size: 32px; position: absolute; inset-block-end: 0; inset-inline: 0; }
  .header .face { --face-size: 24px; position: relative; flex: none; width: 32px; height: 32px; border-radius: var(--ha-badge-border-radius, 18px); }
  .header .face::after { content: ""; position: absolute; inset: -4px; }
  .header .face:hover { background: color-mix(in srgb, var(--neutral) 20%, transparent); }
  .header .face:focus-visible { box-shadow: 0 0 0 2px var(--accent); }

  /* Metrics of the last session, and live pressure in the same place */
  .metrics { display: flex; gap: var(--ha-space-2, 8px); }
  .metric { position: relative; flex: 1 1 0; min-width: 0; min-height: 52px; box-sizing: border-box; padding: 8px 12px; border-radius: var(--radius); overflow: hidden; display: flex; flex-direction: column; justify-content: center; }
  .metric::before { content: ""; position: absolute; inset: 0; background: var(--neutral); opacity: 0.2; transition: opacity 180ms ease-in-out; }
  .metric:hover::before { opacity: 0.3; }
  .metric:focus-visible { box-shadow: inset 0 0 0 2px var(--accent); }
  .metric > * { position: relative; }
  .metric .value { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; font-weight: var(--ha-font-weight-medium, 500); line-height: 20px; font-variant-numeric: tabular-nums; }
  .metric.wide { flex-grow: 2; min-width: 0; }
  .pressure { min-height: 52px; display: flex; flex-direction: column; justify-content: center; gap: var(--ha-space-2, 8px); width: 100%; border-radius: var(--ha-border-radius-md, 8px); }
  .pressure:focus-visible { box-shadow: 0 0 0 2px var(--accent); }
  .pressure .levels { display: flex; gap: var(--ha-space-1, 4px); }
  .pressure .level { flex: 1; text-align: center; font-size: var(--ha-font-size-s, 12px); line-height: 16px; letter-spacing: 0.4px; color: var(--secondary-text-color); }
  .pressure .level::before { content: ""; display: block; height: 8px; margin-bottom: 6px; border-radius: var(--ha-border-radius-pill, 9999px); background: var(--neutral); opacity: 0.3; transition: background-color 180ms ease-in-out, opacity 180ms ease-in-out; }
  .pressure .level.on { color: var(--primary-text-color); font-weight: var(--ha-font-weight-medium, 500); }
  .pressure .level.on::before { background: var(--level-color); opacity: 1; }
  .pressure .low { --level-color: var(--warning); }
  .pressure .normal { --level-color: var(--success); }
  .pressure .high { --level-color: var(--error); }

  /* History */
  .history { display: flex; flex-direction: column; gap: var(--ha-space-3, 12px); padding: 0 var(--ha-space-4, 16px) var(--ha-space-4, 16px); }
  .history-head { display: flex; flex-wrap: wrap; align-items: center; gap: var(--ha-space-3, 12px); }
  .history-head > :first-child { flex: 1 1 9rem; min-width: 0; }
  .history-head .primary, .history-head .secondary, .metric .secondary { white-space: normal; }
  .segmented { position: relative; flex: none; display: flex; gap: 2px; padding: 3px; min-height: 36px; max-width: 100%; box-sizing: border-box; border-radius: var(--radius); }
  .segmented::before { content: ""; position: absolute; inset: 0; border-radius: inherit; background: var(--neutral); opacity: 0.2; }
  .option { position: relative; text-align: center; min-width: 0; padding: 0 10px; border-radius: calc(var(--radius) - 3px); font-size: var(--ha-font-size-s, 12px); font-weight: var(--ha-font-weight-medium, 500); }
  .option::before { content: ""; position: absolute; inset: 0; border-radius: inherit; background: var(--accent); opacity: 0; transition: opacity 80ms ease-in-out; }
  .option:hover::before { opacity: 0.2; }
  .option[aria-pressed="true"] { color: var(--text-primary-color, #fff); }
  .option[aria-pressed="true"]::before { opacity: 1; }
  .option:focus-visible { box-shadow: 0 0 0 2px var(--accent); }
  .option span { position: relative; }
  .chart { position: relative; display: flex; padding-inline-end: 32px; }
  .grid { position: absolute; inset: 0 0 20px; pointer-events: none; }
  .grid span { position: absolute; left: 0; right: 0; border-top: 1px solid var(--divider-color); }
  .grid span b { position: absolute; right: 0; top: -8px; padding-inline-start: 6px; font-weight: inherit; font-size: var(--ha-font-size-xs, 10px); line-height: 16px; color: var(--secondary-text-color); background: var(--ha-card-background, var(--card-background-color, #fff)); font-variant-numeric: tabular-nums; }
  .day { position: relative; flex: 1 1 0; min-width: 0; display: flex; flex-direction: column; border-radius: var(--ha-border-radius-md, 8px); }
  .day:hover, .day[aria-pressed="true"] { background: color-mix(in srgb, var(--accent) 12%, transparent); }
  .day:focus-visible { box-shadow: 0 0 0 2px var(--accent); }
  .bars { height: 96px; display: flex; flex-direction: column-reverse; align-items: center; gap: 2px; }
  .bar { flex: 0 1 auto; box-sizing: border-box; width: 60%; max-width: 22px; min-height: 3px; border-radius: var(--ha-border-radius-sm, 4px); border: 1.5px solid var(--accent); background: color-mix(in srgb, var(--accent) 50%, transparent); }
  .bar.early { background: transparent; }
  .month .bar { width: 70%; border-width: 1px; border-radius: 2px; }
  .day-label { height: 20px; line-height: 20px; text-align: center; white-space: nowrap; font-size: var(--ha-font-size-s, 12px); color: var(--secondary-text-color); overflow: visible; }
  .month .day-label { font-size: var(--ha-font-size-xs, 10px); display: flex; justify-content: center; }
  .day.today .day-label { color: var(--primary-text-color); font-weight: var(--ha-font-weight-medium, 500); }
  .rows { display: flex; flex-direction: column; }
  .day-nav { display: flex; align-items: center; justify-content: space-between; }
  .day-nav .title { text-align: center; font-weight: var(--ha-font-weight-medium, 500); line-height: 20px; }
  .day-nav button { display: grid; place-items: center; flex: 0 0 44px; height: 44px; border-radius: var(--radius); }
  .day-nav button:focus-visible { box-shadow: inset 0 0 0 2px var(--accent); }
  .day-nav button:disabled { visibility: hidden; }
  @container (max-width: 220px) {
    .day-nav { flex-wrap: wrap; }
    .day-nav .title { order: -1; flex-basis: 100%; }
  }
  .row { display: flex; align-items: center; gap: var(--ha-space-3, 12px); min-height: 40px; --mdc-icon-size: 20px; }
  .row ha-icon { color: var(--secondary-text-color); }
  .row.complete ha-icon { color: var(--success); }
  .row .secondary { white-space: normal; }
  .row .info { flex: 1; min-width: 0; }
  .row .value { font-variant-numeric: tabular-nums; }
  .message { padding: var(--ha-space-3, 12px) 0; text-align: center; color: var(--secondary-text-color); font-size: var(--ha-font-size-s, 12px); }

  /* Compact layout: a tile with the pacer below it */
  .line { display: flex; gap: var(--ha-space-1, 4px); padding: 0 var(--ha-space-3, 12px) var(--ha-space-3, 12px); }
  .line span { position: relative; height: 8px; border-radius: var(--ha-border-radius-pill, 9999px); overflow: hidden; }
  .line span::before { content: ""; position: absolute; inset: 0; background: var(--neutral); opacity: 0.3; }
  .line i { position: absolute; inset-block: 0; inset-inline-start: 0; border-radius: inherit; background: var(--dial-color); transition: width 1s linear; }

  /* Fit the compact tile, including the pacer, in one Sections row: 7 + 32 + 4 + 4 + 7. */
  .compact .header { min-height: 0; height: 32px; margin-top: 7px; }
  .compact .tile-icon { width: 32px; height: 32px; --mdc-icon-size: 20px; }
  .compact .primary { line-height: 18px; }
  .compact .secondary { line-height: 14px; }
  .compact .line { padding-top: 4px; padding-bottom: 7px; }
  .compact .line span { height: 4px; }

  @container (max-width: 300px) {
    .day-label { font-size: 0; }
    .day-label::before { content: attr(data-short); font-size: var(--ha-font-size-xs, 10px); }
    .month .day-label { font-size: 0; }
    .header .tile-icon { display: none; }
    .segmented { width: 100%; }
    .option { flex: 1; padding-inline: var(--ha-space-1, 4px); }
  }
  @container (max-width: 260px) {
    /* Only the timer and goal share the SVG's grid cell. Let captions wrap outside. */
    .dial { display: grid; grid-template-columns: minmax(0, 1fr); text-align: center; }
    .dial-text { display: contents; }
    .dial [data-part="dial"], .dial-center { grid-area: 2 / 1; align-self: center; }
    .dial-label, .dial-empty { grid-area: 1 / 1; margin-bottom: var(--ha-space-1, 4px); }
    .dial-note { grid-area: 3 / 1; margin-top: var(--ha-space-1, 4px); }
    .dial .face { --face-size: min(32px, 13cqi); position: static; grid-area: 2 / 1; align-self: end; }
    .dial-value { font-size: min(var(--ha-font-size-5xl, 40px), 15cqi); }
    .dial-target { font-size: min(var(--ha-font-size-m, 14px), 8cqi); }
    .card:not(.compact) .header { padding-block: var(--ha-space-2, 8px); }
    .card:not(.compact) .tile-info > span { white-space: normal; }
    .header .chip { padding-inline: var(--ha-space-1, 4px); }
    .header .chip ha-icon { display: none; }
    .session, .history, .chips, .alerts { padding-inline: var(--ha-space-3, 12px); }
    .session, .history, .history-head { gap: var(--ha-space-2, 8px); }
    .metric { padding: var(--ha-space-1, 4px); min-height: 44px; text-align: center; }
    .metric.wide { flex-flow: row wrap; align-items: center; column-gap: var(--ha-space-2, 8px); }
    .metric.wide .value { white-space: normal; }
    .row { gap: var(--ha-space-1, 4px); align-items: baseline; }
    .row ha-icon { display: none; }
    .row .primary { white-space: normal; }
    .chips .chip { flex-wrap: wrap; justify-content: center; padding-block: var(--ha-space-1, 4px); }
  }
  @container (max-width: 210px) {
    /* Leave the room to the name of the toothbrush */
    .header .face { display: none; }
  }
  @container (max-width: 409px) {
    .metrics { flex-wrap: wrap; }
    .metric.wide { flex-basis: 100%; }
  }
  @container (min-width: 520px) {
    .session { flex-direction: row; align-items: center; gap: var(--ha-space-6, 24px); }
    .session > .dial { flex: none; width: 232px; margin: 0; }
    .session > [data-part] { flex: 1; min-width: 0; }
    .metrics { flex-direction: column; }
    .metric.wide { flex-grow: 1; }
  }
  @media (prefers-reduced-motion: reduce) {
    * , *::before { animation-duration: 1ms !important; transition-duration: 1ms !important; }
  }
`;

// ---------------------------------------------------------------------------
// Card
// ---------------------------------------------------------------------------

// Match Home Assistant's precedence for current and legacy Sections options.
function fixedRows(config) {
  return typeof (config.grid_options ? config.grid_options.rows : config.layout_options?.grid_rows) === "number";
}

class OralBLiveCard extends HTMLElement {
  static getConfigElement() {
    return document.createElement(EDITOR_TYPE);
  }

  static getStubConfig(hass) {
    const entry = Object.values(hass?.entities ?? {}).find(
      (e) => e.platform === DOMAIN && e.translation_key === "toothbrush_state",
    );
    return entry ? { device_id: entry.device_id } : {};
  }

  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._ids = {};
    this._parts = {};
    this._sessions = undefined;
    this.shadowRoot.addEventListener("click", (ev) => this._onClick(ev));
    this.shadowRoot.addEventListener("keydown", (ev) => this._onKeyDown(ev));
  }

  setConfig(config) {
    if (!config || typeof config !== "object") throw new Error("Invalid configuration");
    this._config = { ...DEFAULTS, ...config };
    this.toggleAttribute("fixed-height", fixedRows(config));
    this._days = PERIODS.includes(Number(this._config.period)) ? Number(this._config.period) : DEFAULTS.period;
    this._day = undefined;
    this.style.setProperty("--accent", cssColor(String(this._config.color || DEFAULTS.color)));
    if (this._hass) this._update(true);
  }

  get hass() {
    return this._hass;
  }

  set hass(hass) {
    const old = this._hass;
    this._hass = hass;
    if (!this._config) return;
    const registry = !old || old.entities !== hass.entities || old.devices !== hass.devices;
    if (registry || this._changed(old, hass)) this._update(registry);
  }

  connectedCallback() {
    // Day boundaries move even while the brush sleeps
    this._tick = setInterval(() => {
      // Retry a transient failure once per revision, never on every timer update.
      if (this._historyError && this._historyRequest && !this._historyRequest.retried) {
        this._loadHistory(true);
      }
      this._render();
    }, 60_000);
    if (this._historyError) this._historyRequest = undefined;
    if (this._hass && this._config) this._update(true);
  }

  disconnectedCallback() {
    clearInterval(this._tick);
    clearTimeout(this._holdTimer);
    // Keep a successful, versioned response across dashboard navigation.
    // In-flight requests must not render into a detached or repurposed card.
    if (!this._historyRequest?.reusable) this._historyRequest = undefined;
  }

  getCardSize() {
    if (this._config?.layout === "compact") return 1;
    return this._config?.show_history === false ? 6 : 9;
  }

  getGridOptions() {
    return { columns: this._config?.layout === "compact" ? 6 : 12, min_columns: 6, rows: "auto" };
  }

  _changed(old, hass) {
    if (old.locale !== hass.locale || old.language !== hass.language ||
        old.config?.time_zone !== hass.config?.time_zone || old.connection !== hass.connection ||
        old.connected !== hass.connected) return true;
    return Object.values(this._ids).some((id) => old.states[id] !== hass.states[id]);
  }

  _update(registry) {
    if (registry) {
      const device = resolveDevice(this._hass, this._config.device_id);
      if (device?.id !== this._device?.id) {
        clearTimeout(this._holdTimer);
        this._running = this._held = this._day = undefined;
        this._previousRecap = undefined;
        this._sessions = this._historyRequest = this._chartCache = undefined;
        this._historyError = false;
      }
      this._device = device;
      this._ids = this._device ? resolveEntities(this._hass, this._device.id) : {};
    }
    this._trackSession();
    this._loadHistory();
    this._render();
  }

  _state(key) {
    return this._hass.states[this._ids[key]];
  }

  _t(key, values) {
    return translate(this._hass, key, values);
  }

  /** Brushing now. A retained "running" from before the signal was lost isn't. */
  get _live() {
    const state = fresh(this._state("toothbrush_state"));
    return state?.attributes.brushing_active ?? (state?.state === "running");
  }

  get _livePressure() {
    return fresh(this._state("pressure"))?.state;
  }

  _trackSession() {
    const summary = this._state("last_session");
    const last = hasValue(summary) ? summary.state : undefined;
    const start = Date.parse(last);
    const current = summary?.attributes.display_face_current;
    clearTimeout(this._holdTimer);
    // The timer and recap sensors can arrive separately. Suppress the old
    // result immediately, even if its cached current flag is still true.
    if (this._live && !this._running && isNumber(start)) {
      this._previousRecap = { start, retired: false };
    }
    const previous = this._previousRecap;
    if (previous && start === previous.start && current === false) previous.retired = true;
    if (this._live) {
      this._held = undefined;
      this._running = {
        elapsed: toSeconds(fresh(this._state("brushing_time"))),
        last: last ?? this._running?.last,
      };
      return;
    }
    if (this._running) {
      this._held = this._running.elapsed === undefined
        ? undefined : { ...this._running, until: Date.now() + HOLD_MS };
      this._running = undefined;
    }
    // A resumed session can finish with the very same start and face.
    // The transition from retired to current confirms the new result.
    if (previous?.retired && start === previous.start && current === true) {
      this._previousRecap = this._held = undefined;
    }
    if (!this._held) return;
    // A stop and the completed result can arrive in the same HA update.
    // Reattaching the card must not extend or lose the original deadline.
    const remaining = this._held.until - Date.now();
    if (remaining <= 0 || (last && last !== this._held.last)) {
      this._held = undefined;
    } else if (this.isConnected) {
      this._holdTimer = setTimeout(() => {
        this._held = undefined;
        // With no summary signals at all, check once after the docking grace period.
        if (!this._state("session_history") && !this._state("last_session") &&
            !this._state("sessions_today") && !this._state("last_session_duration")) {
          this._historyRequest = undefined;
          this._loadHistory();
        }
        this._render();
      }, remaining);
    }
  }

  async _loadHistory(retry = false) {
    const { show_history: show, layout } = this._config;
    // Home Assistant reuses its connection object when the socket reconnects.
    if (this._hass.connected === false) {
      this._historyRequest = undefined;
      return;
    }
    const last = this._state("last_session");
    const history = this._state("session_history");
    const entity = last ? this._ids.last_session : this._ids.toothbrush_state;
    if (!show || layout === "compact" || !entity || this._problem()) {
      this._historyRequest = this._sessions = undefined;
      this._historyError = false;
      return;
    }
    if (!this.isConnected) return;
    // Prefer the history revision, including corrections that keep the same count.
    // If both summary sensors are disabled, watch completed readings, never live ticks.
    const today = this._state("sessions_today");
    const duration = this._state("last_session_duration");
    const revision = hasValue(history) ? ["history", history.state, history.attributes.updated_at]
      : hasValue(last) ? ["last", last.last_updated ?? last.state]
      : ["fallback", today?.state, today?.attributes.count_date, duration?.last_updated, duration?.state];
    const key = [entity, ...revision].join("|");
    const connection = this._hass.connection;
    if (!retry && key === this._historyRequest?.key &&
        connection === this._historyRequest.connection) return;
    // Identity also protects A → B → A switches with identical history keys.
    const request = { key, connection, retried: retry };
    this._historyRequest = request;
    let sessions;
    try {
      const result = await this._hass.callWS({
        type: "call_service",
        domain: DOMAIN,
        service: "get_sessions",
        service_data: { entity_id: entity },
        return_response: true,
      });
      sessions = result.response.sessions;
      if (!Array.isArray(sessions)) throw new Error("Invalid session list");
    } catch (err) {
      if (request !== this._historyRequest) return;
      console.warn("Oral-B Live card: get_sessions failed", err);
      sessions = undefined;
    }
    if (request !== this._historyRequest) return;
    request.reusable = !!sessions && (hasValue(history) || hasValue(last));
    this._historyError = !sessions;
    this._sessions = sessions;
    this._render();
  }

  // --- Rendering -----------------------------------------------------------

  /** Replace a part only if its markup changed, and keep the keyboard focus. */
  _patch(name, markup) {
    if (this._parts[name] === markup) return;
    this._parts[name] = markup;
    const part = this.shadowRoot.querySelector(`[data-part="${name}"]`);
    const focused = part.contains(this.shadowRoot.activeElement)
      ? this.shadowRoot.activeElement.dataset.focus
      : undefined;
    part.innerHTML = markup;
    if (focused) part.querySelector(`[data-focus="${focused}"]`)?.focus();
  }

  _skeleton(layout) {
    if (this._layout === layout) return;
    this._layout = layout;
    this._parts = {};
    const part = (name, className = "") => `<div data-part="${name}" class="${className}"></div>`;
    const body = {
      message: part("alerts", "alerts"),
      compact: part("line", "line"),
      full: `
        ${part("alerts", "alerts")}
        <div class="session">
          <button class="dial" data-focus="dial">${part("dial")}<div class="dial-text" data-part="dial-text"></div></button>
          ${part("details")}
        </div>
        ${part("history", "history")}
        ${part("chips", "chips")}`,
    }[layout];
    this.shadowRoot.innerHTML =
      `<style>${STYLES}</style><ha-card><div class="card ${layout}">${part("header", "header")}${body}</div></ha-card>`;
  }

  _render() {
    const hass = this._hass;
    if (!hass || !this._config) return;
    const problem = this._problem();
    const compact = this._config.layout === "compact";
    this._skeleton(problem ? "message" : compact ? "compact" : "full");

    const live = !problem && this._live;
    const hard = live && this._livePressure === "high";
    const card = this.shadowRoot.querySelector(".card");
    card.classList.toggle("live", live);
    card.classList.toggle("hard", hard);

    if (problem) {
      this._patch("header", this._header(problem === "offline" ? this._t("state_offline") : "", ""));
      this._patch("alerts", this._alert("warning", "mdi:alert-outline", this._t(`${problem}_title`), this._t(`${problem}_text`)));
      return;
    }

    const session = this._session(live);
    this._patch("header", this._header(this._status(live), compact && live
      ? session.elapsed === undefined
        ? `<span class="header-value" aria-label="${esc(this._t("time_unavailable"))}">—</span>`
        : `<span class="header-value">${clock(session.elapsed)}</span>`
      : (compact ? this._faceButton(session) : "") + this._batteryChip()));
    if (compact) {
      this._renderLine(session);
      return;
    }
    this._patch("alerts", live ? "" : this._alerts());
    this._renderDial(session, hard);
    this._patch("details", live ? this._pressure() : this._metrics(session));
    this._patch("history", this._config.show_history ? this._history() : "");
    this._patch("chips", this._chips());
  }

  /** Why there is nothing to show: no device, a removed one, or no integration. */
  _problem() {
    if (!this._config.device_id) return "setup";
    if (!this._device) return "missing";
    if (!this._ids.toothbrush_state) return "state_missing";
    // Battery and last session stay available while the brush sleeps
    const kept = ["last_session", "battery"].map((key) => this._state(key)).filter(Boolean);
    const down = (state) => !state || state.state === "unavailable";
    return down(this._state("toothbrush_state")) && kept.every(down) ? "offline" : undefined;
  }

  _status(live) {
    const state = this._state("toothbrush_state");
    const mode = this._modeName(this._state("mode"));
    if (live) return [this._t("state_running"), mode].filter(Boolean).join(" · ");
    const asleep = !hasValue(state) || state.attributes.assumed_state || state.state === "sleeping";
    const text = asleep
      ? this._t("state_asleep")
      : this._t(`state_${state.state}`) ?? prettify(state.state);
    if (!asleep && state.state === "selection_menu") return [text, mode].filter(Boolean).join(" · ");
    const today = this._state("sessions_today");
    const date = dayKey(this._hass, new Date());
    // Sessions today uses the server calendar. Travelling users can choose local time.
    const local = this._hass.locale?.time_zone === "local" &&
      Intl.DateTimeFormat().resolvedOptions().timeZone !== this._hass.config?.time_zone;
    const count = local
      ? this._sessions?.filter((s) => dayKey(this._hass, new Date(s.started_at)) === date).length
      : today?.attributes.count_date && today.attributes.count_date !== date ? 0 : numericState(today);
    if (count === undefined) return text;
    return `${text} · ${count ? translateCount(this._hass, "today", count) : this._t("today_none")}`;
  }

  _modeName(value) {
    const mode = typeof value === "string" ? value : hasValue(value) ? value.state : undefined;
    if (!mode || mode === "off") return undefined;
    return this._t(`mode_${mode}`) ?? prettify(mode);
  }

  _header(status, trailing) {
    const name = this._config.name || this._device?.name_by_user || this._device?.name || this._t("card_name");
    return `
      <button class="tile" data-focus="tile" data-more-info="toothbrush_state">
        <span class="tile-icon">${icon(this._config.icon || "mdi:toothbrush-electric")}</span>
        <span class="tile-info"><span class="primary">${esc(name)}</span><span class="secondary">${esc(status)}</span></span>
      </button>${trailing}`;
  }

  _batteryChip() {
    const battery = this._state("battery");
    const level = numericState(battery);
    if (level === undefined) return "";
    const charging = this._state("toothbrush_state")?.state === "charging";
    const color = level <= LOW_BATTERY && !charging ? "--chip-color: var(--error)" : charging ? "--chip-color: var(--success)" : "";
    const value = this._hass.formatEntityState?.(battery) ?? `${level}%`;
    return `<button class="chip" style="${color}" data-focus="battery" data-more-info="battery" aria-label="${esc(`${this._t("battery")}: ${value}`)}">${icon(batteryIcon(level, charging))}${esc(value)}</button>`;
  }

  /** Compact has no recap, so the smiley says which session it belongs to. */
  _faceButton({ face }) {
    if (!face) return "";
    const label = esc(`${this._t("last_session")}: ${this._t(`face_${face}`)}`);
    return `<button class="face" data-focus="face" data-more-info="last_session" title="${label}" aria-label="${label}">${faceIcon(face)}</button>`;
  }

  _alert(type, name, title, text, moreInfo) {
    const tag = moreInfo ? "button" : "div";
    const action = moreInfo ? ` data-focus="alert-${moreInfo}" data-more-info="${moreInfo}"` : "";
    return `<${tag} class="alert ${type}"${action}>${icon(name)}<span><span class="title">${esc(title)}</span><span class="text">${esc(text)}</span></span></${tag}>`;
  }

  _alerts() {
    const alerts = [];
    const level = numericState(this._state("battery"));
    if (level !== undefined && level <= LOW_BATTERY && this._state("toothbrush_state")?.state !== "charging") {
      const left = this._runtime();
      alerts.push(this._alert("error", "mdi:battery-alert-variant-outline", this._t("battery_low"),
        left ? this._t("battery_left", { time: left }) : this._t("battery_low_text"), "battery"));
    }
    const head = this._headDays();
    // Postponing the reminder on the handle also silences it here
    const postponed = this._state("refill_days")?.attributes.refill_state === "snooze";
    if (head !== undefined && head <= HEAD_WARNING_DAYS && !postponed) {
      alerts.push(this._alert("warning", "mdi:toothbrush", this._t(head > 0 ? "head_soon" : "head_now"),
        this._t("time_left", { time: formatUnit(this._hass, Math.max(0, head), "day") }), "refill_days"));
    }
    return alerts.join("");
  }

  /** Brushing time left on this charge, or undefined if the handle has no estimate. */
  _runtime() {
    const runtime = this._state("battery_time_remaining");
    if (runtime?.attributes.assumed_state) return undefined;
    const seconds = toSeconds(runtime);
    return seconds ? formatUnit(this._hass, Math.max(1, Math.round(seconds / 60)), "minute", "short") : undefined;
  }

  _headDays() {
    const head = this._state("refill_days");
    const seconds = toSeconds(head);
    if (seconds === undefined || head.attributes.refill_state === "off") return undefined;
    return Math.round(seconds / UNIT_SECONDS.d);
  }

  /** Active brushing time left on the brush head, or undefined if there is none. */
  _headTime() {
    const seconds = toSeconds(this._state("refill_brushing_time"))
      ?? this._state("refill_days")?.attributes.brushing_time_remaining_seconds;
    if (!(seconds > 0)) return undefined;
    const time = seconds < UNIT_SECONDS.h
      ? formatUnit(this._hass, Math.max(1, Math.round(seconds / 60)), "minute")
      : formatUnit(this._hass, Math.round(seconds / UNIT_SECONDS.h), "hour");
    return this._t("head_time", { time });
  }

  _chips() {
    const chip = (key, name, label, value) =>
      `<button class="chip" data-focus="${key}" data-more-info="${key}">${icon(name)}<span class="label">${esc(label)}</span>${esc(value)}</button>`;
    const chips = [];
    const runtime = this._runtime();
    if (runtime) chips.push(chip("battery_time_remaining", "mdi:battery-clock-outline", this._t("runtime"), runtime));
    const head = this._headDays();
    if (head !== undefined) {
      // Once the calendar days are used up, only the brushing time still counts down
      const time = head > 0 ? undefined : this._headTime();
      const key = time && hasValue(this._state("refill_brushing_time")) ? "refill_brushing_time" : "refill_days";
      chips.push(chip(key, "mdi:toothbrush", this._t("head"), time ?? formatUnit(this._hass, Math.max(0, head), "day")));
    }
    return chips.join("");
  }

  /** What the dial shows: the running session, the one just finished, or the last one. */
  _session(live) {
    const count = this._state("number_of_sectors");
    const routine = this._state("routine_length");
    const target = toSeconds(routine) ?? count?.attributes.target_duration_seconds;
    const schedule = pacerSchedule(count, target, routine);
    if (live || this._held) {
      const times = schedule;
      const elapsed = (live ? this._running : this._held).elapsed;
      const reported = live ? sectorNumber(fresh(this._state("sector"))) : undefined;
      const sector = reported >= 1 && reported <= times.length ? reported : undefined;
      const fills = pacerFills(times, elapsed, sector, sector && toSeconds(fresh(this._state("sector_timer"))));
      const step = sector ?? Math.min(times.length, 1 + fills.filter((fill) => fill === 1).length);
      return { live: true, elapsed, target, times, fills, step };
    }
    const last = this._state("last_session");
    const elapsed = last?.attributes.duration_seconds ?? toSeconds(this._state("last_session_duration"));
    const start = hasValue(last) ? new Date(last.state) : undefined;
    if (!isNumber(start?.getTime()) || !isNumber(elapsed)) {
      const empty = last?.state === "unknown" && !this._sessions?.length && !isNumber(elapsed) &&
        !(numericState(this._state("sessions_today")) > 0);
      return { times: [120], fills: [0], empty };
    }
    // The session keeps its own target. The current schedule may belong to another mode.
    const own = last.attributes.target_duration_seconds ?? undefined;
    const current = last.attributes.display_face_current !== false &&
      (!this._previousRecap || start.getTime() > this._previousRecap.start);
    const total = schedule.reduce((sum, time) => sum + time, 0);
    const times = !own || own === total ? schedule : [own];
    return {
      elapsed,
      target: own,
      times,
      fills: own ? pacerFills(times, elapsed) : times.map(() => 0),
      start,
      attributes: last.attributes,
      face: this._config.show_smiley && current ? sessionFace(last.attributes) : undefined,
    };
  }

  _renderDial(session, hard) {
    const { elapsed, target, times, fills, step, live, start, face } = session;
    this._patch("dial", dialMarkup(times));
    this.shadowRoot.querySelectorAll(".dial .fill").forEach((path, index) => {
      path.style.strokeDasharray = `${(fills[index] * 100).toFixed(2)} 200`;
      path.style.opacity = fills[index] > 0 ? 1 : 0;
    });
    const button = this.shadowRoot.querySelector(".dial");
    const reading = live ? "brushing_time" : "last_session";
    button.dataset.moreInfo = this._state(reading) ? reading : "toothbrush_state";
    const line = (name, text) => (text ? `<span class="${name}">${esc(text)}</span>` : "");
    if (elapsed === undefined) {
      const title = live ? "time_unavailable" : session.empty ? "no_sessions" : "last_session";
      const note = live ? (hard ? "press_gently" : undefined) : session.empty ? "no_sessions_hint" : "state_offline";
      this._patch("dial-text", line("dial-empty", this._t(title)) + (note ? line("dial-note", this._t(note)) : ""));
      return;
    }
    const of = target ? this._t("of_target", { time: clock(target) }) : "";
    const center = `<span class="dial-center">${line("dial-value", clock(elapsed))}${line("dial-target", of)}</span>`;
    if (live) {
      const note = hard
        ? this._t("press_gently")
        : times.length > 1 ? this._t("step", { n: step, total: times.length }) : "";
      this._patch("dial-text", center + line("dial-note", note));
      return;
    }
    const day = formatDayName(this._hass, dayKey(this._hass, start), dayKey(this._hass, new Date()));
    const smiley = face
      ? `<span class="face" role="img" aria-label="${esc(this._t(`face_${face}`))}">${faceIcon(face)}</span>`
      : "";
    this._patch("dial-text",
      line("dial-label", this._t("last_session")) + center + line("dial-note", `${day}, ${formatTime(this._hass, start)}`) + smiley);
  }

  /** The dial as a line. It stays between sessions, so the card keeps its height. */
  _renderLine({ times, fills }) {
    this._patch("line", times.map((time) => `<span style="flex: ${time} 1 0"><i></i></span>`).join(""));
    this.shadowRoot.querySelectorAll(".line i").forEach((bar, index) => {
      bar.style.width = `${(fills[index] * 100).toFixed(2)}%`;
    });
  }

  _pressure() {
    const current = this._livePressure;
    if (!this._state("pressure")) return "";
    const levels = ["low", "normal", "high"].map((level) =>
      `<span class="level ${level}${level === current ? " on" : ""}">${esc(this._t(`pressure_${level}`))}</span>`);
    const label = [this._t("pressure"), this._t(`pressure_${current}`)].filter(Boolean).join(": ");
    return `<button class="pressure" data-focus="pressure" data-more-info="pressure" aria-label="${esc(label)}"><span class="levels">${levels.join("")}</span></button>`;
  }

  /** Details of the last session. An unknown reading has no tile, a measured zero has. */
  _metrics({ attributes }) {
    if (!attributes) return "";
    const tiles = [
      [this._t("mode"), this._modeName(attributes.mode), "wide"],
      [this._t("too_light"), isNumber(attributes.low_pressure_seconds) ? clock(attributes.low_pressure_seconds) : undefined, ""],
      [this._t("too_hard"), isNumber(attributes.high_pressure_seconds) ? clock(attributes.high_pressure_seconds) : undefined, ""],
    ].filter(([, value]) => value !== undefined);
    if (!tiles.length) return "";
    return `<div class="metrics">${tiles.map(([label, value, className], index) =>
      `<button class="metric ${className}" data-focus="metric-${index}" data-more-info="last_session"><span class="secondary">${esc(label)}</span><span class="value">${esc(value)}</span></button>`,
    ).join("")}</div>`;
  }

  _history() {
    const hass = this._hass;
    const now = new Date();
    const today = dayKey(hass, now);
    // Brushing time and pressure change every second. The chart usually doesn't.
    const inputs = [this._sessions, this._historyError, today, this._days, this._day,
      hass.locale, language(hass), timeZone(hass), this._state("routine_length")];
    if (this._chartCache && inputs.every((v, i) => v === this._chartCache.inputs[i])) {
      return this._chartCache.markup;
    }
    const markup = this._historyMarkup(now, today);
    this._chartCache = { inputs, markup };
    return markup;
  }

  _historyMarkup(now, today) {
    const hass = this._hass;
    const days = groupByDay(hass, this._sessions ?? [], this._days, now);
    const sessions = days.flatMap((day) => day.sessions);
    const average = sessions.length
      ? sessions.reduce((sum, session) => sum + session.duration, 0) / sessions.length
      : 0;
    const summary = sessions.length
      ? `${translateCount(hass, "sessions", sessions.length)} · ${this._t("average", { time: clock(average) })}`
      : this._historyError ? this._t("history_error") : this._sessions ? this._t("history_empty") : "";
    const title = `<div><span class="primary">${esc(this._t("history"))}</span><span class="secondary">${esc(summary)}</span></div>`;
    if (!this._sessions?.length) return `<div class="history-head">${title}</div>`;
    const options = PERIODS.map((period) =>
      `<button class="option" data-focus="period-${period}" data-period="${period}" aria-pressed="${period === this._days}"><span>${esc(formatUnit(hass, period, "day"))}</span></button>`);
    return `
      <div class="history-head">
        ${title}
        <div class="segmented" role="group" aria-label="${esc(this._t("history"))}">${options.join("")}</div>
      </div>
      ${this._chart(days, today)}
      ${this._rows(days, today)}`;
  }

  /** One column per day, one bar per session. Grid lines count full routines. */
  _chart(days, today) {
    const hass = this._hass;
    const routine = toSeconds(this._state("routine_length")) || 120;
    const longest = Math.max(routine * 2, ...days.map((day) => day.total));
    const step = routine * Math.ceil(longest / (routine * 3));
    const max = longest * 1.08;
    const lines = [];
    for (let time = step; time <= longest; time += step) {
      lines.push(`<span style="bottom: ${((time / max) * 100).toFixed(2)}%"><b>${clock(time)}</b></span>`);
    }
    const month = days.length > 7;
    const active = days.some((day) => day.key === this._day) ? this._day : today;
    const columns = days.map((day, index) => {
      const bars = day.sessions.map((session) => {
        const early = session.routine_length && session.duration < session.routine_length;
        return `<span class="bar${early ? " early" : ""}" style="height: ${((session.duration / max) * 100).toFixed(2)}%"></span>`;
      });
      // A month has room for one label a week, counted back from today
      const label = month
        ? (days.length - 1 - index) % 7 === 0 ? formatDay(hass, day.key, { day: "numeric", month: "numeric" }) : ""
        : formatDay(hass, day.key, { weekday: "short" });
      const short = month
        ? label && formatDay(hass, day.key, { day: "numeric" })
        : formatDay(hass, day.key, { weekday: "narrow" });
      const spoken = `${formatDay(hass, day.key, { weekday: "long", day: "numeric", month: "long" })}: ${
        day.sessions.length ? `${translateCount(hass, "sessions", day.sessions.length)}, ${clock(day.total)}` : this._t("day_empty")}`;
      return `<button class="day${day.key === today ? " today" : ""}" data-focus="day-${day.key}" data-day="${day.key}"
        tabindex="${day.key === active ? 0 : -1}" aria-pressed="${day.key === this._day}" aria-label="${esc(spoken)}">
        <span class="bars">${bars.join("")}</span><span class="day-label" data-short="${esc(short)}">${esc(label)}</span></button>`;
    });
    return `<div class="chart${month ? " month" : ""}"><div class="grid">${lines.join("")}</div>${columns.join("")}</div>`;
  }

  _rows(days, today) {
    const index = days.findIndex(({ key }) => key === this._day);
    if (index < 0) return "";
    const day = days[index];
    const rows = day.sessions.map((session) => {
      const complete = session.routine_length ? session.duration >= session.routine_length : undefined;
      const notes = [
        complete === undefined ? "" : this._t(complete ? "complete" : "early"),
        session.pressure_seconds > 0 ? `${this._t("too_hard")} ${clock(session.pressure_seconds)}` : "",
      ].filter(Boolean).join(" · ");
      return `<div class="row${complete ? " complete" : ""}">${icon(complete ? "mdi:check-circle-outline" : "mdi:timer-outline")}
        <span class="info"><span class="primary">${esc(formatTime(this._hass, new Date(session.started_at)))}</span><span class="secondary">${esc(notes)}</span></span>
        <span class="value">${clock(session.duration)}</span></div>`;
    });
    const body = rows.join("") || `<div class="message">${esc(this._t("day_empty"))}</div>`;
    // A narrow month chart can have less than five pixels per day. Once a day
    // is open, provide full-size touch targets to fine-tune the selection.
    const adjacent = (offset, direction) => {
      const key = days[index + offset]?.key;
      if (!key) return '<button disabled aria-hidden="true"></button>';
      const label = formatDay(this._hass, key, { weekday: "long", day: "numeric", month: "long" });
      return `<button data-day="${key}" data-focus="move-${direction}" aria-label="${esc(label)}">${icon(`mdi:chevron-${direction}`)}</button>`;
    };
    return `<div class="rows"><div class="day-nav">${adjacent(-1, "left")}
      <span class="title" aria-live="polite">${esc(formatDayName(this._hass, day.key, today))}</span>
      ${adjacent(1, "right")}</div>${body}</div>`;
  }

  // --- Interaction ---------------------------------------------------------

  _onClick(ev) {
    const target = ev.target.closest?.("[data-more-info], [data-period], [data-day]");
    if (!target) return;
    const { moreInfo, period, day } = target.dataset;
    if (moreInfo) {
      const entityId = this._ids[moreInfo];
      if (entityId) {
        this.dispatchEvent(new CustomEvent("hass-more-info", { detail: { entityId }, bubbles: true, composed: true }));
      }
      return;
    }
    if (period) {
      this._days = Number(period);
      this._day = undefined;
    } else {
      this._day = this._day === day ? undefined : day;
    }
    this._render();
  }

  /** The chart is one tab stop. Arrow keys move between days. */
  _onKeyDown(ev) {
    const day = ev.target.closest?.(".day[data-day]");
    const step = { ArrowLeft: "previousElementSibling", ArrowRight: "nextElementSibling" }[ev.key];
    const next = day && step ? day[step] : undefined;
    if (!next?.dataset.day) return;
    ev.preventDefault();
    day.tabIndex = -1;
    next.tabIndex = 0;
    next.focus();
  }
}

// ---------------------------------------------------------------------------
// Editor
// ---------------------------------------------------------------------------

/** ha-form is only defined after a core card editor was loaded. */
async function loadHaForm() {
  if (window.customElements.get("ha-form")) return;
  const helpers = await window.loadCardHelpers?.();
  const card = await helpers?.createCardElement({ type: "entities", entities: [] });
  await card?.constructor?.getConfigElement?.();
}

class OralBLiveCardEditor extends HTMLElement {
  setConfig(config) {
    this._config = config;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  connectedCallback() {
    loadHaForm()
      .then(() => window.customElements.whenDefined("ha-form"))
      .then(() => this._render());
  }

  _schema() {
    const hass = this._hass;
    const compact = this._config.layout === "compact";
    return [
      // Both Battery and Last session belong to the handle. Either can be disabled.
      { name: "device_id", required: true, selector: { device: {
        filter: { integration: DOMAIN },
        entity: { integration: DOMAIN, device_class: ["battery", "timestamp"] },
      } } },
      { type: "grid", name: "", schema: [
        { name: "name", selector: { text: {} } },
        { name: "icon", selector: { icon: { placeholder: "mdi:toothbrush-electric" } } },
      ] },
      { name: "color", selector: { ui_color: {} } },
      { name: "layout", selector: { select: { mode: "dropdown", options: ["full", "compact"].map((value) => ({ value, label: translate(hass, `editor_layout_${value}`) })) } } },
      { name: "show_smiley", selector: { boolean: {} } },
      ...(compact ? [] : [{ name: "show_history", selector: { boolean: {} } }]),
      ...(compact || this._config.show_history === false ? [] : [
        { name: "period", selector: { select: { mode: "dropdown", options: PERIODS.map((days) => ({ value: String(days), label: formatUnit(hass, days, "day") })) } } },
      ]),
    ];
  }

  _changed(config) {
    this.dispatchEvent(new CustomEvent("config-changed", { detail: { config }, bubbles: true, composed: true }));
  }

  _fitHeight() {
    const config = this._config;
    if (!fixedRows(config)) return;
    this._changed(config.grid_options
      ? { ...config, grid_options: { ...config.grid_options, rows: "auto" } }
      : { ...config, layout_options: { ...config.layout_options, grid_rows: "auto" } });
  }

  _render() {
    if (!this._hass || !this._config || !window.customElements.get("ha-form")) return;
    if (!this._form) {
      this._form = document.createElement("ha-form");
      this._form.computeLabel = (schema) => translate(this._hass, `editor_${schema.name}`) ?? schema.name;
      this._form.computeHelper = (schema) => translate(this._hass, `helper_${schema.name}`);
      this._form.addEventListener("value-changed", (ev) => {
        ev.stopPropagation();
        // A form update may omit hidden controls. Retain the period, history
        // preference and dashboard options across layout changes.
        const config = { ...this._config, ...ev.detail.value };
        if (config.period) config.period = Number(config.period);
        // Keep the YAML short: leave out defaults and empty values
        for (const [key, value] of Object.entries(config)) {
          if (value === "" || value === undefined || value === null || value === DEFAULTS[key]) delete config[key];
        }
        this._changed(config);
      });
      this.appendChild(this._form);
      this._heightNotice = document.createElement("ha-alert");
      this._heightNotice.narrow = true;
      this._heightText = document.createElement("span");
      this._fitButton = document.createElement("ha-button");
      this._fitButton.slot = "action";
      this._fitButton.setAttribute("appearance", "plain");
      this._fitButton.addEventListener("click", () => this._fitHeight());
      this._heightNotice.append(this._heightText, this._fitButton);
    }
    if (fixedRows(this._config)) {
      this._heightText.textContent = translate(this._hass, "fixed_height");
      this._fitButton.textContent = this._hass.localize?.("ui.panel.lovelace.editor.edit_card.layout.fit_content")
        || translate(this._hass, "fit_height");
      if (!this._heightNotice.parentNode) this.appendChild(this._heightNotice);
    } else {
      this._heightNotice.remove();
    }
    this._form.hass = this._hass;
    this._form.schema = this._schema();
    const data = { ...DEFAULTS, ...this._config };
    this._form.data = { ...data, period: String(data.period) };
  }
}

// ---------------------------------------------------------------------------
// Registration
// ---------------------------------------------------------------------------

/**
 * Home Assistant can replace window.customElements while it starts. An element
 * defined before that stays unknown to the dashboard, so wait for the app.
 */
function register() {
  const define = () => {
    const registry = window.customElements;
    if (!registry.get(CARD_TYPE)) registry.define(CARD_TYPE, OralBLiveCard);
    if (!registry.get(EDITOR_TYPE)) registry.define(EDITOR_TYPE, OralBLiveCardEditor);
  };
  const registry = window.customElements;
  if (registry.get("home-assistant") || registry.get("hc-main")) {
    define();
  } else {
    Promise.race([
      registry.whenDefined("home-assistant"),
      registry.whenDefined("hc-main"), // Casting
      new Promise((resolve) => setTimeout(resolve, 30_000)),
    ]).then(define);
  }

  const browser = { language: navigator.language };
  window.customCards = window.customCards || [];
  if (!window.customCards.some((card) => card.type === CARD_TYPE)) {
    window.customCards.push({
      type: CARD_TYPE,
      name: translate(browser, "card_name"),
      description: translate(browser, "card_description"),
      preview: true,
      documentationURL: DOCS_URL,
      getEntitySuggestion,
    });
  }
}

if (typeof window !== "undefined") register();

// For tests/card.test.mjs
export {
  STRINGS, OralBLiveCard, clock, dayKey, esc, groupByDay, pacerFills, pacerSchedule, resolveDevice,
  resolveEntities, sessionFace, toSeconds, translate, translateCount,
};
