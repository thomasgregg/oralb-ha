# <img src="custom_components/oralb_live/brand/icon.png" width="24" height="24" alt=""> Oral-B Live

[![Marketplace listed][marketplace-badge]][marketplace-docs] [![Release][release-badge]][release-url]

**Local live brushing data for Oral-B iO toothbrushes and iO Sense chargers in Home Assistant.**

Watch brushing time, pressure, mode and pacer progress as you brush.
Check the last session and today's count, or use up to 30 days of local
history in dashboards and automations. Depending on your brush, you can
also see the remaining battery runtime, brush-head life and iO Sense
charger status. No Oral-B account or cloud connection is required.

<p align="center">
  <img src="docs/images/hero.webp" alt="Home Assistant device pages for the iO Sense charger and toothbrush beside the Oral-B Live card showing a star-eyed smiley, a 2:08 session recap and 30 days of history" width="100%">
</p>

## Contents

- [How it works](#how-it-works)
- [Connection options](#connection-options)
- [Supported hardware](#supported-hardware)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [Cards](#cards)
  - [Oral-B Live card](#oral-b-live-card)
  - [Toothbrush Card](#toothbrush-card)
  - [Home Assistant tiles and history graph](#home-assistant-tiles-and-history-graph)
- [Integrations and automations](#integrations-and-automations)
  - [Family Sink](#family-sink)
  - [ADHD Toothbrush Tracker blueprint](#adhd-toothbrush-tracker-blueprint)
- [Entities](#entities)
- [Session history and actions](#session-history-and-actions)
- [Comparison with Home Assistant's built-in Oral-B integration](#comparison-with-home-assistants-built-in-oral-b-integration)
- [Known limitations](#known-limitations)
- [Troubleshooting](#troubleshooting)
- [Technical documentation](#technical-documentation)
- [Credits](#credits)
- [Disclaimer](#disclaimer)

## How it works

As you brush, Oral-B Live uses Bluetooth readings to show elapsed time,
pressure and pacer progress on your dashboard. When you finish, Home Assistant
saves the session so you can review it even while the toothbrush sleeps.

## Connection options

Your toothbrush can connect to one Bluetooth client at a time. If you use
the iO Sense display or Oral-B app, leave **Charger/app compatible** selected.
For the fastest live updates, choose **Home Assistant direct**.

<a name="chargerapp-compatible-recommended"></a>
<a name="home-assistant-direct"></a>

| Connection | While brushing | After brushing |
| --- | --- | --- |
| **Charger/app compatible** with a paired iO Sense | The charger forwards readings from the brush. | The charger can also forward the battery level and the brush’s saved session. |
| **Charger/app compatible** without a paired charger | Home Assistant listens to Bluetooth broadcasts from the brush. | A connection-capable adapter or proxy can briefly connect to the idle brush to read its battery and saved session. |
| **Home Assistant direct** | Home Assistant connects to the brush, occupying the connection the charger or app would use. | Home Assistant builds the session summary from the readings it received while you brushed. |

<a name="protocol-and-hardware-compatibility"></a>

## Supported hardware

Check the BLE protocol and firmware in the toothbrush's device information.
Two brushes in the same series can support different readings.

| BLE protocol | Tested features and limitations | Saved session on the handle (`FF29`) |
| --- | --- | --- |
| 6 | Live readings, local sessions and battery percentage. Battery and session fixes verified on firmware 107 | Local summary only. The saved record format is still under investigation. |
| 7 | iO Series 5, firmware 36. Tested battery updates off the charger, dates, counts, pauses and separate sessions | Supported |
| 8 | iO Series 10 with iO Sense. Live readings and saved records verified on hardware | Supported |
| 9 | iO Series 10, firmware 88. [Tongue Clean display faces](docs/smiley-hardware-validation.md#december-2026-tongue-clean-tests) verified on hardware | Uses the protocol 7/8 decoder. Feature coverage varies by firmware. |
| Other or unidentified | Live readings depend on the handle | Local summary only until a supported protocol is identified |

On protocol 6, a reported runtime of zero means the estimate is unavailable. The
battery percentage can still be valid. Display faces also vary by handle.
For example, the tested iO Series 5 could supply a session record but
lacked the direct face reading (`FF0A`). See [missing smileys](#smiley-or-last-session-display-face-is-missing)
and the [saved record formats](docs/protocol.md#retained-session-summary-ff29).

## Requirements

Oral-B Live requires **Home Assistant Core 2024.4 or newer**. We recommend
the **latest stable Core release**. Our [automated tests](tests/README.md)
run only on that release.

### Bluetooth requirements

- For advertisement-based updates, a Home Assistant Bluetooth scanner in range
  of the brush. An advertisement-only scanner is sufficient.
- For direct live data or brief battery and retained-session reads, a
  connection-capable Bluetooth adapter or proxy in range of the brush.
- For charger-bridge data, an iO Sense charger and a connection-capable
  Bluetooth adapter or proxy in range of the charger.

<a name="bluetooth-proxy-recommendations"></a>

<details>
<summary>ESP32 Bluetooth proxy setup and hardware recommendations</summary>

Merge the following components into an existing ESP32 device configuration.

```yaml
esp32_ble_tracker:

bluetooth_proxy:
  active: true
```

Use the ESP-IDF framework and keep the `board` value matched to the physical
device. For example, an M5Stack ATOM Lite uses `board: m5stack-atom`. In the
ESPHome Device Builder board picker, choose **M5Stack ATOM Lite Bluetooth
Proxy**, not a generic ESP32 profile.

The default ESPHome scan parameters are recommended. Oral-B Live needs an
active-capable proxy for direct GATT and charger-bridge connections, but does
not require custom `interval`, `window` or `continuous` values. Remove older
full-duty scan overrides such as `interval: 1100ms` plus `window: 1100ms` and
leave `esp32_ble_tracker:` empty. Current ESPHome releases automatically manage
the scan window while a GATT connection is active; an explicit `window` can
bypass that behaviour and make Wi-Fi/Bluetooth coexistence less reliable. Keep
the ESPHome integration's Bluetooth scanning mode in Home Assistant set to
**Auto**. If a configuration explicitly sets the BLE tracker's `active: false`,
remove that override or set it to `true` so scan-response data remains
available.

On an original ESP32 using ESP-IDF, ESPHome may report that its bootloader can
use SRAM1 as IRAM. If the boot log explicitly says the bootloader supports it,
enable the suggested option to reclaim 40 KB of instruction RAM.

```yaml
esp32:
  # Keep the existing board value that matches the hardware.
  framework:
    type: esp-idf
    advanced:
      sram1_as_iram: true
```

This setting is not portable to every ESP32 variant, so do not put it in a
shared package used by ESP32-C3, ESP32-S3 or other board families. A successful
charger transaction normally connects, discovers services and disconnects
again after a few seconds. `DISCONNECT_EVT reason=0x16` means the local host
ended the connection and is expected. A single ESP-IDF message saying that a
connection-parameter update is still pending is also harmless when service
discovery and the disconnect complete successfully. Repeated `status=133`,
disconnect reason `0x08`, crashes or boot loops indicate a real problem.

**Hardware choices**

- **M5Stack ATOM Lite** is the compact, project-tested Wi-Fi option for a proxy
  placed close to the brush or iO Sense charger. Use the `m5stack-atom` ESPHome
  board ID and the matching Bluetooth Proxy profile in Device Builder.
- **Olimex ESP32-PoE-ISO-EA** is the preferred higher-reliability option when
  Ethernet is available. Ethernet avoids Wi-Fi/Bluetooth radio contention and
  the `-EA` model supports an external antenna for better reception.
- A generic original ESP32 development board is sufficient when it has stable
  power and can be placed near the Oral-B device, but select the exact board
  profile whenever one exists.

A Shelly scanner can forward brush advertisements. Direct GATT reads and the
iO Sense bridge require a connection-capable adapter or proxy. ESPHome also
recommends leaving scan timing at its defaults and placing the proxy away
from routers, switches and other sources of interference. See the ESPHome
[Bluetooth Proxy](https://esphome.io/components/bluetooth_proxy/) and
[ESP32 platform](https://esphome.io/components/esp32/) documentation.

</details>

## Installation

### Home Assistant Marketplace

<!-- ha-marketplace:exclude-start -->
[![Open Oral-B Live in Home Assistant Marketplace][marketplace-install-button]][marketplace-install-url]
<!-- ha-marketplace:exclude-end -->

On Home Assistant 2026.11 or later, use the button above or open
**Settings → Marketplace** and search for **Oral-B Live**.
Open the repository, select **Install**, confirm the version, and restart
Home Assistant.

If the catalog lacks the entry, select **Add from link** in the Marketplace
and enter `https://github.com/thomasgregg/oralb-ha`. Connect GitHub if prompted.
Select **Integration** if asked for the repository type, then open and install
Oral-B Live.

To update an existing installation, open **Settings → Updates**, install the
Oral-B Live update, and restart Home Assistant. See the
[latest stable release](https://github.com/thomasgregg/oralb-ha/releases/latest)
for the current version and release notes.

On Home Assistant versions earlier than 2026.11, use HACS to install or update
**Oral-B Live**, then restart Home Assistant. Marketplace migration is automatic
when you upgrade Home Assistant. [Marketplace documentation](https://www.home-assistant.io/integrations/marketplace/)

### Manual

Download [oralb_live.zip](https://github.com/thomasgregg/oralb-ha/releases/latest/download/oralb_live.zip)
from the latest stable release. Extract its contents into
`config/custom_components/oralb_live/` so that `manifest.json` is directly
inside that folder. Restart Home Assistant.

## Configuration

1. Disable the official Oral-B config entry for the same brush to avoid
   duplicate entities and competing Bluetooth activity.
2. Wake the toothbrush by pressing its button.
3. Add or confirm **Oral-B Live** under *Settings → Devices & services*.
4. Open **Configure** and select your [connection option](#connection-options).

The default charger/app-compatible option discovers and matches an iO Sense
automatically. The charger must be within range of a connectable Home Assistant
Bluetooth adapter or proxy.

<a name="cards-and-automations"></a>

## Cards

### Oral-B Live card

The **Oral-B Live card** comes with the integration. Thanks to
[@fabioscarparo](https://github.com/thomasgregg/oralb-ha/pull/85) for contributing it.

Follow your brushing progress in real time, review your last session and explore up to 30 days
of [local history](#session-history-and-actions) without Home Assistant Recorder.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/card/gallery-dark.webp">
    <img src="docs/images/card/gallery-light.webp" alt="Oral-B Live showing brushing, a pressure warning and a star-eyed smiley in the Full recap with 30-day history. Below, the Compact views show brushing, an idle brush with a smile beside the battery, and charging." width="100%">
  </picture>
</p>

#### Add the card

Open **Edit dashboard → Add card**.

- **By card** — Search for **Oral-B Live** and select your toothbrush.
- **By entity** — Select a toothbrush sensor and choose **Oral-B Live** under community suggestions.

<a name="choose-a-layout"></a>

#### Layouts

| Feature | Full | Compact |
| --- | :---: | :---: |
| Live brushing timer | ✓ | ✓ |
| Pacer | Circular | Linear |
| Battery level | During and between sessions | Between sessions |
| Live pressure indicator | ✓ | — |
| Last session recap | ✓ | — |
| [Last session smiley](docs/protocol.md#oral-b-live-card) | ✓ | ✓ |
| Interactive history (7 or 30 days) | ✓ | — |
| [Battery and brush head reminders](docs/protocol.md#oral-b-live-card) | ✓ | — |

An outlined bar marks a session that ended before its target.

On supported handles, the card shows the same smiley as your toothbrush,
usually about 20 seconds after brushing ends. It stays visible until you
start brushing again. Tap it to open **Last session**.

You can turn off **Show last session smiley** in the visual editor.
Compact automatically hides it on very narrow cards.

The card and its visual editor support English, French, German, Italian and Spanish.

<a name="card-settings"></a>

<details>
<summary>YAML configuration and options</summary>

For YAML, replace the placeholder with your toothbrush’s device ID.

```yaml
type: custom:oralb-live-card
device_id: <your_toothbrush_device_id>
```

| Option | Default | Description |
| --- | --- | --- |
| `device_id` | required | Oral-B Live toothbrush device ID |
| `name` | device name | Card title |
| `icon` | `mdi:toothbrush-electric` | Header icon |
| `color` | `primary` | Home Assistant color name (for example `teal`) or any CSS color value |
| `layout` | `full` | `full`, or `compact` for a single-row tile with a linear pacer bar |
| `show_smiley` | `true` | Show the last session smiley in either layout when available |
| `show_history` | `true` | Show the session history chart in the `full` layout |
| `period` | `7` | Default history window in days (`7` or `30`) |

</details>

### Toothbrush Card

[Toothbrush Card](https://github.com/mtheli/toothbrush-card) is the better choice if you use multiple
toothbrush integrations or want more features and layout options. It works
with Oral-B Live, Home Assistant’s built-in Oral-B integration, Philips
Sonicare, Xiaomi, Laifen, quip and Oclean.

<p align="center">
  <img src="docs/images/toothbrush-card-gallery.webp" width="100%" alt="Toothbrush Card showing the live pacer, high pressure and a completed session above weekly history, daily rings and a compact timer on Oral-B iO and Philips Sonicare">
</p>

Follow the pacer on a mouth diagram, track morning and evening streaks
or see today’s sessions as rings. On supported Oral-B handles, the recap
can show the same face as the toothbrush.

Sharing a toothbrush handle? Oral-B Live stores individual session assignments,
allowing [Toothbrush Card](https://github.com/mtheli/toothbrush-card/blob/main/docs/SEVERAL_PEOPLE.md)
to track brushing history separately for each person.

Thank you, [@mtheli](https://github.com/mtheli), for continually improving
Toothbrush Card and for all your contributions to Oral-B Live!

#### Add Toothbrush Card

Install **Toothbrush Card** from **Settings → Marketplace**, refresh your
dashboard and select your toothbrush in the card editor.
See the [Toothbrush Card guide](https://github.com/mtheli/toothbrush-card#configuration)
for layout and display options.

<a name="why-session-totals-can-differ"></a>

The built-in card shows each saved session separately. [Toothbrush Card](https://github.com/mtheli/toothbrush-card#while-nobody-brushes)
can group nearby sessions and count late-night brushing toward the previous evening.

### Home Assistant tiles and history graph

Replace the example entity IDs with your brush's IDs. The history graph
uses Home Assistant Recorder, so its coverage depends on your Recorder
settings. [Get sessions](#get-completed-sessions) reads the separate list
stored by Oral-B Live.

<details>
<summary>Show YAML</summary>

```yaml
type: grid
cards:
  - type: tile
    entity: sensor.<your_brush>_last_session
    name: Last session
  - type: tile
    entity: sensor.<your_brush>_last_session_duration
    name: Duration
  - type: tile
    entity: sensor.<your_brush>_sessions_today
    name: Sessions today
  - type: history-graph
    title: Brushing history
    hours_to_show: 336
    entities:
      - sensor.<your_brush>_last_session_duration
```

</details>

## Integrations and automations

### Family Sink

[Family Sink](https://github.com/boretestprojects/family-sink) supports Oral-B Live.

### ADHD Toothbrush Tracker blueprint

The [ADHD Toothbrush Tracker blueprint](https://github.com/CoatsyJnr/home-assistant-blueprints)
provides persistent morning and evening brushing reminders and can use Oral-B
Live to detect when brushing starts.

## Entities

See the [entity attribute reference](docs/protocol.md#entity-attributes)
for exact names, units and when each reading is available.

<a name="data-sources-and-fallbacks"></a>

### Toothbrush device

<a name="brush-head-countdown"></a>

| Entity | Description |
| --- | --- |
| Toothbrush state | `idle`, `running`, `charging`, `selection_menu`, summaries and diagnostic states |
| Time | Elapsed brushing time. With iO Sense, the display advances between brush readings. |
| Pressure | `low`, `normal` or `high` while actively brushing and `unknown` otherwise; direct and charger-forwarded reads also expose raw force as an attribute when available |
| Drive diagnostics | Brush-head oscillation angle in degrees and a raw unitless drive-target word from direct or charger-forwarded pressure samples; useful for observing mode waveforms and pressure reduction and disabled by default |
| Mode | Daily clean, sensitive, gum care, whiten, intense, super sensitive, tongue clean, Smart Adapt, gentle white and other modes. Supported handles list their modes in `available_modes`. |
| Pacer sector | Current sequential pacer interval (`sector_1` … `sector_8`), advanced locally from the configured schedule and corrected by the brush |
| Pacer sector timer | Elapsed seconds in the current pacer interval while brushing; `unknown` outside an active session |
| Pacer sector count | Number of timed intervals. `sector_times_seconds` lists their lengths in order. |
| Target duration | Planned routine length in seconds. Both this sensor and **Pacer sector count** expose `target_duration_seconds` and `sector_times_seconds`. |
| Smiley | Current brush display face, decoded passively from advertisements or read from FF0A over GATT |
| SmartRing color | Configured handle SmartRing LED drive levels as raw `#RRGGBB`; restored across Home Assistant restarts and refreshed through direct or charger-mediated brush reads where supported |
| Battery | Brush battery percentage |
| Battery time remaining | Estimated brushing time left on the current charge |
| Battery diagnostics | Voltage, signed current and temperature where supported |
| Brush-head diagnostics | **Brush head remaining** estimates calendar days. **Brush head brushing time remaining** estimates hours of active use. |
| Last session | Start time of the latest completed session, its recorded details, and the most recent supported battery diagnostics |
| Last session duration | Duration of the latest session |
| Sessions today | Sessions started on the local date in `count_date`, retained across restarts |
| Session history | Count of sessions in the past 30 days, with the last change time in `updated_at`. Use [Get sessions](#get-completed-sessions) for the list. |

On **Toothbrush state**, check `connection_mode` for the configured mode,
`data_source` for the [source of the reading](docs/protocol.md#which-source-controls-the-brush)
and `live_connection` for an active link. If an automation needs fresh data,
check the sensor too. A reading marked `assumed_state: true` may be a saved value.

<details>
<summary>Pacer, pressure, display face, battery and SmartRing details</summary>

**Pacer sector** follows the brush's timed prompts. A short session can
stay on a single sector regardless of where you move the brush. Physical
[mouth-position tracking](docs/protocol.md#motion-data-and-mouth-position-inference)
is still experimental and has no Home Assistant entity.

The **Pacer sector timer** counts elapsed seconds within that pacer sector. In
charger/app-compatible mode both pacer entities advance locally at 1 Hz from
the brush's configured schedule, while regular brush reads correct them to the
toothbrush's authoritative state.

The **Pressure** entity is transient contact feedback rather than a retained
handle property. It is `unknown` while the brush is idle, charging or showing
a summary. Direct and charger-forwarded `FF0B` samples distinguish low, normal
and high pressure during brushing. Passive advertisements distinguish normal
from high pressure but do not carry a separate active low-pressure state.

The **Smiley** entity follows the face currently shown by the brush. Passive
advertisements carry faces `off` through `special_7`; direct FF0A notifications
and reads, plus iO Sense charger-forwarded FF0A reads, can additionally expose
newer face values supported by the firmware. Its `smiley_raw` and `source`
attributes distinguish the wire value and transport; the Last session entity
records `display_face_source` alongside a captured `display_face`.

Battery, brush-head and pacer diagnostics depend on the readings your
handle supports. A sensor can stay `unknown` until the first successful
read. In **Charger/app compatible** mode without a matched charger,
Oral-B Live can read the battery while the handle is idle, charging or
showing a summary. These connection attempts are at least 60 seconds
apart. A matched iO Sense supplies battery readings through the charger.

The battery entity's `last_read` attribute represents the current sample time,
or the estimated session-end time when a retained result supplies the value.
It remains unknown for a retained result without a usable brush clock. An older
retained result cannot replace a newer battery sample.

Battery voltage, current and temperature, oscillation angle and raw drive
target, plus both brush-head remainder entities, are disabled by default. The
first drive word is converted from hundredths of a degree to degrees; the
second word's physical meaning remains unresolved. The captured mappings are
documented in the
[pressure payload reference](docs/protocol.md#observed-drive-behaviour).
Enable them from the toothbrush device's entity list if those diagnostics are
needed.

The **SmartRing color** entity belongs to the toothbrush and is distinct from
the iO Sense charger's own Ring color entity. Oral-B Live reads the handle's
configured/default `FF2B` accent and never writes it. During brushing, the
physical SmartRing can temporarily show pressure feedback, such as red for
high pressure. Those transient indications are represented by the Pressure
entity and do not change the configured `FF2B` value.

The first three `FF2B` bytes set the drive levels for the ring's red, green
and blue LEDs. The sensor keeps these raw values. Toothbrush Card converts
them to a screen colour when it uses the ring as its accent. For calibration
details and model limitations, see the
[protocol reference](docs/protocol.md#smartring-led-drive-levels).

The **Battery** entity keeps its last valid percentage across Home Assistant
restarts and exposes `last_read` and `source` attributes. A fresh brush reading
is preferred; the ending percentage from a newly retained session result is
used as a local fallback when a current reading is unavailable. Percentages
are reported by the brush; Oral-B Live does not smooth drops or rebounds.

</details>

For automations, read `duration_seconds` and `mode` from **Last session**.
Use `high_pressure_seconds` for time spent brushing too hard and
`low_pressure_seconds` for time spent brushing too lightly. See the
[full session attributes](docs/protocol.md#last-session) for pressure
events, force, pacer intervals and battery level at the end of the session.

**Why are there two names for high-pressure time?** [Toothbrush Card](#toothbrush-card)
reads `pressure_seconds` for its recap. Oral-B Live exposes that name as
an alias of `high_pressure_seconds` on **Last session**. Both always show
the same value, so use only one in calculations. Existing templates using
either name continue to work.

<details>
<summary>How the brush can update a completed session</summary>

If an iO Sense loses contact during brushing, Oral-B Live tries to reconnect.
The live timer can keep moving while the brush is silent. **Last session**
keeps the last confirmed duration until the brush supplies enough evidence
to correct it. During a gap, pressure becomes unknown after about three
seconds so a single high reading cannot count for the rest of the session.

A later handle report can add a `session_id` and change `source` to
`retained_session` without creating another session.

Use **Last session** for a completed result, even if the live **Smiley**
has already switched to `off`. The `display_face` attribute stays `null`
when the handle supplies no result. Each face belongs to one session.

If Home Assistant first sees a brush partway through a session, Oral-B
Live estimates the start from the brush timer. A saved record from the
handle can refine the start, duration, mode, pressure and ending battery.
A delayed record for an older session can update [session history](#get-completed-sessions)
without replacing the latest result. See [delayed session details](#session-details-update-later)
and [battery attributes](#last-session-battery-attributes).

</details>

#### Last session battery attributes

<details>
<summary>Battery readings, units and timestamps</summary>

**Last session** keeps the last valid value for each battery diagnostic the brush
reports. These attributes work even with the individual diagnostic entities disabled.
The entity state is the start time of the latest completed session. Its
`duration_seconds` and `display_face` belong to that session. Battery diagnostics can
arrive at any time, including before the first session, when the entity state is
still `unknown`.

| Attribute | Unit | Time Home Assistant received that reading (UTC) |
| --- | --- | --- |
| `battery_voltage` | V | `battery_voltage_read_at` |
| `battery_current` | mA (signed) | `battery_current_read_at` |
| `battery_temperature` | °C | `battery_temperature_read_at` |

A percentage-only update leaves all three timestamps alone. A partial packet
updates only the valid fields it carries. The summary keeps an earlier valid
current if the brush later reports current unavailable. A missing attribute
means no valid sample was saved for that field. After an upgrade, each field
first appears when the brush sends it. On subsequent restarts, the saved
values and their original timestamps are available while the brush sleeps.

</details>

### iO Sense Charger device

A successfully matched charger appears as a separate device connected through
the toothbrush device. The following entities are read-only.

| Entity | Description |
| --- | --- |
| State | Charger availability and connection state, with firmware, hardware, MAC, pairing, charging and bridge details as attributes |
| Session status | Whether the charger reports an active brushing session |
| Brush status | Paired-brush connection and charging status reported by the charger |
| Wi-Fi status | Current charger Wi-Fi state |
| Wi-Fi signal | Received signal strength in dBm |
| Cloud connection | Charger connection to the Oral-B service; the integration itself does not use the cloud |
| Internet type | Network transport reported by the charger |
| Displayed time | Clock text currently shown on the charger |
| Timezone | Charger timezone setting |
| Clock format | 12- or 24-hour display mode |
| Date display format | Configured date layout |
| Clock brightness | Configured clock brightness percentage |
| Night-light mode | Current night-light configuration |
| Ring color | Configured charger ring color |
| Uptime | Time since the charger last restarted |
| Automatic updates | Whether automatic charger firmware updates are enabled |
| Touchpad status | Current rear-touchpad state |
| Brush connection policy | Charger policy for maintaining its paired-brush connection |

Uptime, automatic updates, touchpad status and brush connection policy are
disabled by default. The integration does not write display, light, network or
update settings.

### Reset brush head counters

After fitting a new head, an administrator can reset the counters on the
handle to **90 days and 6 hours of brushing**. This beta supports model 50
with firmware 107 and model 49 with firmware 50, both on protocol 6.
Installing the beta and normal sync leave the counters alone.

Close the Oral-B app and leave the handle awake and charging on its regular
base in **Charger/app compatible** mode without a matched iO Sense. Wait for
sync to finish and allow a minute after the last connection attempt. Use a
connectable Bluetooth adapter or proxy.

In **Developer tools → Actions**, choose **Oral-B Live → Reset brush head
counters** (`oralb_live.reset_brush_head`). Select an enabled sensor on the
correct handle, check **I replaced this brush head** and run the action once.
This changes both counters on the brush. Home Assistant cannot undo it.

**verified** means the handle returned the exact new values after two seconds.
**already_full** means both values were already at their maximum and no write
was needed. If the result is uncertain, check the handle before trying again.
**Sync status** only confirms a battery refresh. To see the counters, enable
**Brush head remaining** and **Brush head brushing time remaining** on the
brush device. Overnight persistence, countdown after brushing and interaction
with the Oral-B app still need hardware verification.

<a name="restored-readings-and-session-history"></a>

## Session history and actions

Oral-B Live stores up to 30 days of completed sessions locally for each
toothbrush. History builds as you brush, independently of Home Assistant
Recorder. **Sessions today** counts sessions by their start time in
Home Assistant’s local time zone and resets at midnight.

**Last session** usually updates 20 seconds after you stop. If you resume
brushing during that pause and the timer continues, both parts count as
one session. In charger/app-compatible mode, a supported brush can also
[correct a session or recover the latest missed one](docs/protocol.md#session-reconciliation).

### Get completed sessions

Open **Developer tools → Actions → Oral-B Live: Get sessions** and select
an enabled sensor on the **toothbrush** device.
The action returns sessions from oldest to newest, even when the brush is asleep.

<details>
<summary>Show YAML</summary>

Replace the example entity ID with yours.

```yaml
action: oralb_live.get_sessions
data:
  entity_id: sensor.oral_b_io_brushing_time
```

</details>

<details>
<summary>Filter by date, read the response and refresh a dashboard</summary>

Add either or both fields under `data` to filter by the session's start
time. Include a UTC offset or `Z`. The start is inclusive and the end
exclusive. For example, to read one week, use the following request.

```yaml
action: oralb_live.get_sessions
data:
  entity_id: sensor.oral_b_io_brushing_time
  start: "2026-12-14T00:00:00+01:00"
  end: "2026-12-21T00:00:00+01:00"
```

In this example, the brush reported a 128-second session with a two-minute
target. If nothing matches, `sessions` is an empty list.

```json
{
  "status": "ok",
  "sessions": [
    {
      "session_uid": "c15ca7b4316f493fb28beb0a33920273",
      "person": "person.alex",
      "started_at": "2026-12-20T06:12:00+00:00",
      "duration": 128,
      "routine_length": 120,
      "pressure_seconds": null
    }
  ]
}
```

All three durations are in seconds. The action returns high-pressure time
as `pressure_seconds`. This matches `high_pressure_seconds` on **Last session**
for the same session. A value of `null` means unknown. A measured zero stays zero.

For automatic refresh, watch both the **Session history** sensor's count
and its `updated_at` attribute. A correction or assignment changes the timestamp
even when the count stays the same. Removing the brush integration entry
deletes its local history. Recorder has separate retention settings.

</details>

### Assign a session to a person

If you share a brush, you can record who brushed or correct a single session.
Run **Get sessions** and copy the `session_uid` from the row you want. It
stays the same if the brush later corrects the start time.

In **Developer tools → Actions → Oral-B Live: Assign session**, select a
sensor on the same brush, paste the ID and choose a Home Assistant person.
Leave **Person** empty to clear the assignment.

<details>
<summary>Show YAML</summary>

Replace the example IDs with yours. To clear the assignment, omit the
`person` line.

```yaml
action: oralb_live.assign_session
data:
  entity_id: sensor.oral_b_io_brushing_time
  session_uid: "c15ca7b4316f493fb28beb0a33920273"
  person: person.alex
```

</details>

**Get sessions** returns the current `person` entity ID when you can read
that person. Renaming a person keeps the assignment. Deleting the person
leaves the session unassigned. Assignments stay in local history for the
life of the session and never change anything on the handle.

You need permission to control the brush and read the selected person.
For privacy, automations can read the assignment through **Get sessions**.
The shared **Last session** sensor has no person attribute.

## Comparison with Home Assistant's built-in Oral-B integration

Both integrations work locally. Home Assistant’s built-in **Oral-B** covers
basic live readings. **Oral-B Live** adds the dashboard card, saved sessions,
iO Sense support and more diagnostics.

| What matters to you | Home Assistant Oral-B | Oral-B Live |
| --- | --- | --- |
| Installation | Included with Home Assistant | Home Assistant Marketplace or manual installation |
| Live brushing | Time, pressure, timed pacer sector, mode and state when broadcast by the brush | The same card-compatible values through the charger or a direct brush connection |
| Dashboard cards | Home Assistant cards and [Toothbrush Card](#toothbrush-card) | Includes the [Oral-B Live card](#oral-b-live-card) and also works with Home Assistant cards and [Toothbrush Card](#toothbrush-card) |
| Completed sessions | Not provided | Last session, duration, sessions today and up to 30 days of [local history](#get-completed-sessions) |
| Shared toothbrush | No saved assignments | [Assign each session to a Home Assistant person](#assign-a-session-to-a-person) and see separate histories in [Toothbrush Card](#toothbrush-card) |
| Detailed session result | Not available | Actual duration, mode, target, pressure summary, ending battery and session ID where supported |
| Battery | Percentage | Percentage plus estimated brushing runtime remaining on the current charge, voltage, signed current and temperature where supported |
| Additional brush information | Basic toothbrush information | Smiley, brush-head remainder, pacer setup, target duration and additional iO modes |
| iO Sense charger | Not exposed | Separate charger device with connection, display, light, clock, Wi-Fi and transport diagnostics |
| Works while using the Oral-B app or charger display | Normally, because it mainly listens for broadcasts | Yes in **Charger/app compatible** mode only |
| Connection choice | Automatic | **Charger/app compatible** or **Home Assistant direct** |
| Oral-B cloud required | No | No |
| Changes brush or charger settings | No | [Manual brush head reset](#reset-brush-head-counters) on two tested handles in this beta. Charger settings remain read-only. |

## Known limitations

- The toothbrush still has one BLE client slot. Home Assistant direct mode
  intentionally occupies it.
- The charger bridge is request/response rather than a notification stream, so
  pressure is prioritised and slower-changing readings share the remaining
  request time.
- The charger can forward brush data only while it is connected to the brush.
  Static diagnostics and retained results are collected opportunistically.
- The charger may stop forwarding reads before the brush saves the session.
  The local summary can therefore remain visible until a later connection.
- The brush retains only its latest summary. The charger's richer durable
  upload queue is not exposed by any discovered local command.
- Connecting to the charger uses its BLE peripheral connection. If the phone
  app is changing charger settings at the same moment, one client may need to
  retry. The integration disconnects from an idle charger to minimise this.
- Feature coverage varies across protocols 6–9, even within a model series.
  Check the [compatibility table](#supported-hardware)
  if a reading stays unknown.

## Troubleshooting

### Missing card, timer or recap

Refresh the dashboard after installation. If the card is missing from
**By entity**, select a toothbrush sensor such as **Battery** or **Last session**.

For the live timer, enable **Toothbrush state** and **Time** on the
toothbrush device. For the recap, select **Full** and enable **Last session**.
A missing recap does not erase saved history.

### The card scrolls on a Sections dashboard

If the card has a fixed height, select **Fit height to content** in the
card editor. The width stays the same as the card adjusts to the layout
and history settings.

### Charger is not discovered

Check that **Charger/app compatible** is selected, the iO Sense is powered
and a Bluetooth adapter or proxy can make active connections nearby. For
ESPHome, check `bluetooth_proxy.active: true`. Close the Oral-B app and
wake the brush once.

A charger can appear in the Bluetooth monitor before Oral-B Live knows
which brush it belongs to. The `charger_address` attribute stays `null`
until the integration connects and verifies the pairing.

#### Test proxy coverage

<details>
<summary>Check the scanner, signal strength and charger pairing</summary>

1. In Home Assistant, open **Settings → Bluetooth → Adapters**. Choose a
   movable ESPHome scanner that supports active connections (`connectable:
   true`). Do not choose a Shelly scanner for this test because Shelly can
   forward advertisements but cannot establish the required GATT connection.
2. Move that proxy within one or two metres of the iO Sense, power it again and
   wait until Home Assistant shows it online with a working network connection.
   Do not change its scan timing for this test.
3. Open the
   [Bluetooth Advertisement Monitor](https://my.home-assistant.io/redirect/bluetooth_advertisement_monitor),
   tap the iO Sense control, wake the brush and wait 30–60 seconds. Search for
   `iO Sense`, the charger address, or service UUID
   `a0f03e00-5047-4d53-8208-4f72616c2d42`. Note the receiving scanner and RSSI.
4. If the charger appears, open **Settings → Devices & services →
   Integrations**, find **Oral-B Live**, select **Reload** from its three-dot
   menu and check again after about one minute. Oral-B Live automatically
   retries identification even when the advertisement stays the same.
   Wake the brush if the charger itself is absent from the scanner history.
5. Open **Developer tools → States**, select the main toothbrush state entity
   and inspect its `charger_address` attribute.

If the address populates only with the proxy nearby, improve permanent proxy
placement or antenna coverage. Repeated failures can
increase the retry delay to five minutes for that charger. If the address is
still `null` after that interval while a connectable proxy can see the charger,
collect the Advertisement Monitor scanner/RSSI details and an iO Sense
diagnostic report.

</details>

### iO Sense diagnostic probe

If the charger is still missing, follow the [diagnostic probe guide](tools/README.md#io-sense-diagnostic-probe).
The probe uses a computer's local Bluetooth adapter. It runs separately
from Home Assistant and is available from the repository, outside the
integration ZIP. Use scan-only mode to check advertisements without
connecting. For sector-count issues, follow the
[toothbrush pacer capture instructions](tools/README.md#toothbrush-pacer-capture).

### Live values freeze after setup with a passive scanner

Open the [Bluetooth Advertisement Monitor](https://my.home-assistant.io/redirect/bluetooth_advertisement_monitor),
look for changing advertisements from the brush while brushing. Then check
the toothbrush state entity for `data_source: advertisement` and verify that
time, sector and pressure follow the brush's broadcasts. If values still
freeze, include your Oral-B Live version, Home Assistant version and receiving
scanner in the issue report.

`data_source: advertisement` is expected when the integration is reading the
brush's broadcasts. Direct battery and retained-session reads require a
connection-capable route to the brush. The iO Sense bridge requires one to the
charger.

### Charger display or phone app cannot use the brush

Check whether **Home Assistant direct** is selected. If so, switch to
**Charger/app compatible** to free the handle's Bluetooth connection.

### Session details update later

Wait about 20 seconds after stopping before checking **Last session**. Direct
mode and protocol 6 use the local summary. In charger/app-compatible mode
on supported protocols, the brush's saved record can refine that summary
later. Recovery may wait for a usable brush clock. Fresh battery readings
can still update while recovery is pending.

For model 50 with protocol 6 and firmware 107, this beta includes an
[optional session selection test](docs/protocol-6-test.md). An administrator
can explicitly send a record selection command to the handle and compare the
result with the default read, the handle timer and the local duration when
available. No sessions are imported. On this firmware, background sync allows
up to 45 seconds to connect and samples the timer after brushing when
available. A valid battery read ends retries for the stale record even
during the pause window. Normal session tracking still waits for a resume.

**Sync status** on the brush device shows background connection progress
and the time of the last successful battery refresh since setup. It stays
readable while the brush sleeps. It shows **Inactive** when the iO Sense
bridge or Home Assistant direct mode handles the connection.

For a protocol-6 report, collect an `FF29`/`FF22` baseline before
brushing and another pair after one known session. Use a quiet connection window
such as charging. The [protocol-6 capture guide](docs/protocol.md#protocol-6-captures)
explains the debug flags and the measurements to record from the handle.

### Smiley or Last session display face is missing

Check `display_face` on **Last session** after the pause window. A live
**Smiley** of `off` is normal once the handle finishes its animation.
Some handles lack the direct face reading (`FF0A`) or send no result
while connected. Oral-B Live can still use a face from a broadcast.
If neither provides one, the result stays `null`. Battery and session
recovery work independently.

The card only shows recognized results reported by your toothbrush.
It never calculates a smiley from brushing duration or pressure.

### Charger reads stall or connections repeatedly drop

Check [proxy coverage](#test-proxy-coverage) and confirm that the adapter
can make active connections. If the problem persists, enable debug logging
for Oral-B Live before picking up the brush. Reproduce the issue, then
disable logging and save the log.

Include the integration version, connection mode, adapter or proxy model,
local time and time zone. For timer or mode issues, include what the
handle showed and the expected routine. Share only the log lines around
the failure and redact Bluetooth addresses and personal details.

### Entities remain unavailable

Disable another integration that is managing the same brush, verify that Home
Assistant sees the awake brush in the Advertisement Monitor, and reload the
config entry. Check for a connection-capable route if you use direct reads or
the iO Sense bridge. Debug logging for `custom_components.oralb_live` shows
charger matching, source selection and read failures without exposing cloud
credentials.

<a name="protocol-reference"></a>

## Technical documentation

<a name="picking-up-and-docking-the-brush"></a>

- [Runtime architecture and data sources](docs/protocol.md#runtime-architecture)
- [Picking up and docking the brush](docs/protocol.md#menu-pickup-and-docking)
- [Restored readings](docs/protocol.md#what-survives-a-reload) and [session storage](docs/protocol.md#stored-session-history)
- [Entity attributes](docs/protocol.md#entity-attributes) and [card behaviour](docs/protocol.md#oral-b-live-card)
- [Bluetooth protocol, charger commands and hardware tests](docs/protocol.md)

## Credits

Thanks to [@fabioscarparo](https://github.com/fabioscarparo) for contributing
the built-in [Oral-B Live card](https://github.com/thomasgregg/oralb-ha/pull/85)
and to [@mtheli](https://github.com/mtheli) for developing and maintaining
[Toothbrush Card](https://github.com/mtheli/toothbrush-card).

- [bkbilly/oralb_ble](https://github.com/bkbilly/oralb_ble)
- [Bluetooth-Devices/oralb-ble](https://github.com/Bluetooth-Devices/oralb-ble)
- [Home Assistant Oral-B integration](https://www.home-assistant.io/integrations/oralb/)
- [MatrixEditor/oralb-io](https://github.com/MatrixEditor/oralb-io)

## Disclaimer

Not affiliated with, endorsed by, or connected to Oral-B or Procter & Gamble.
Protocol behaviour may differ across models and firmware.

[marketplace-badge]: https://img.shields.io/badge/Marketplace-listed-007F9E.svg
[marketplace-docs]: https://www.home-assistant.io/integrations/marketplace/
[marketplace-install-button]: https://my.home-assistant.io/badges/marketplace_repository.svg
[marketplace-install-url]: https://my.home-assistant.io/redirect/marketplace_repository/?owner=thomasgregg&repository=oralb-ha&category=integration
[release-badge]: https://img.shields.io/github/v/release/thomasgregg/oralb-ha
[release-url]: https://github.com/thomasgregg/oralb-ha/releases
