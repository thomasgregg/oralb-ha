# <img src="custom_components/oralb_live/brand/icon.png" width="24" height="24" alt=""> Oral-B Live

[![Marketplace listed][marketplace-badge]][marketplace-docs] [![Release][release-badge]][release-url]

**Local live brushing data for Oral-B iO toothbrushes and iO Sense chargers in Home Assistant.**

Watch brushing time, pressure, mode and pacer progress as you brush.
Check the last session and today's count, or use up to 30 days of local
history in dashboards and automations. Depending on your brush, you can
also see the remaining battery runtime, brush-head life and iO Sense
charger status. No Oral-B account or cloud connection is required.

[Check compatibility](#protocol-and-hardware-compatibility) · [Install](#installation) · [Configure](#configuration) · [View session history](#get-completed-sessions)

<p align="center">
  <img src="https://raw.githubusercontent.com/thomasgregg/oralb-ha/main/docs/images/toothbrush-device.png" alt="Oral-B Live toothbrush device page in Home Assistant" width="900">
  <br>
  <sub>Toothbrush entities and session activity</sub>
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/thomasgregg/oralb-ha/main/docs/images/io-sense-charger-device.png" alt="Oral-B Live iO Sense charger device page in Home Assistant" width="900">
  <br>
  <sub>iO Sense charger entities and diagnostics</sub>
</p>

## Contents

- [How it works](#how-it-works)
- [Connection options](#connection-options)
- [Protocol and hardware compatibility](#protocol-and-hardware-compatibility)
- [Comparison with Home Assistant's built-in Oral-B integration](#comparison-with-home-assistants-built-in-oral-b-integration)
- [Data sources and fallbacks](#data-sources-and-fallbacks)
- [Entities](#entities)
- [Installation](#installation)
- [Configuration](#configuration)
- [Cards and automations](#cards-and-automations)
  - [Oral-B Live card](#oral-b-live-card)
  - [Toothbrush Card](#toothbrush-card)
  - [Home Assistant tiles and history graph](#home-assistant-tiles-and-history-graph)
  - [ADHD Toothbrush Tracker blueprint](#adhd-toothbrush-tracker-blueprint)
- [Requirements](#requirements)
- [Protocol reference](#protocol-reference)
- [Known limitations](#known-limitations)
- [Troubleshooting](#troubleshooting)

## How it works

Both connection options listen for Bluetooth advertisements from the
handle. The brush accepts only one active Bluetooth client at a time.
Choose who uses that connection under **Configure**.

| Connection option | During brushing | After brushing |
| --- | --- | --- |
| **Charger/app compatible** with a matched iO Sense | Home Assistant reads through the charger, leaving the brush connection to iO Sense. | The charger can forward battery readings and the brush's saved session when available. |
| **Charger/app compatible** without a match | Home Assistant uses handle advertisements. | A connectable adapter or proxy can make brief reads from a quiet brush for battery and history. |
| **Home Assistant direct** | Home Assistant connects to the handle for the fastest updates. The charger and phone app cannot connect to the handle at the same time. | Home Assistant builds the session summary locally. This mode does not fetch the brush's saved session record. |

See the [runtime architecture](docs/protocol.md#runtime-architecture) for
how the integration selects data sources, confirms brushing and restores history.

## Connection options

Choose the behaviour under *Settings → Devices & services → Oral-B Live →
Configure*.

### Charger/app compatible (recommended)

Choose this option to keep using the iO Sense display or Oral-B app.
Oral-B Live automatically checks which nearby charger is paired with
your brush. With a match, it reads through the charger.

Oral-B Live requests pressure about once a second. The timer advances
between readings and can briefly pause or correct itself on a slow
Bluetooth connection. The brush reports the current pacer sector during
brushing. Oral-B Live reads the full pacer schedule after brushing.
See [bridge timing](docs/protocol.md#live-bridge-timing) for details.

When live charger data is unavailable, Oral-B Live can use Bluetooth
broadcasts from the handle. Without a matched charger, a connectable
adapter or proxy can also make brief reads for battery and session data
while the brush is idle.

### Home Assistant direct

Choose this option for the fastest updates to time, pressure, pacer,
mode and state. Home Assistant uses the handle's only Bluetooth connection,
so the charger display and phone app cannot connect to it at the same time.

Home Assistant can stay connected while the brush is docked and reconnects
automatically if the brush releases the connection. In this mode, session
history comes from readings Home Assistant observes. See the
[direct connection reference](docs/protocol.md#direct-toothbrush-ble).

## Protocol and hardware compatibility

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

## Comparison with Home Assistant's built-in Oral-B integration

Home Assistant already includes an official **Oral-B** integration. Both
integrations work locally without the Oral-B cloud, but they are intended for
different needs:

- Choose **Home Assistant Oral-B** if you want the integration included with
  Home Assistant and only need basic live toothbrush information.
- Choose **Oral-B Live** if you use an iO Sense charger, want completed-session
  history, need the additional brush diagnostics, or want to choose whether
  Home Assistant or the charger/app owns the brush connection.

| What matters to you | Home Assistant Oral-B | Oral-B Live |
| --- | --- | --- |
| Installation | Included with Home Assistant | Home Assistant Marketplace or manual installation |
| Live brushing | Time, pressure, timed pacer sector, mode and state when broadcast by the brush | The same card-compatible values through the charger or a direct brush connection |
| Dashboard cards | Home Assistant cards and [Toothbrush Card](#toothbrush-card) | Includes the [Oral-B Live card](#oral-b-live-card) and also works with Home Assistant cards and [Toothbrush Card](#toothbrush-card) |
| Completed sessions | Not provided | Last session, duration, sessions today and up to 30 days of [local history](#get-completed-sessions) |
| Detailed session result | Not available | Actual duration, mode, target, pressure summary, ending battery and session ID where supported |
| Battery | Percentage | Percentage plus estimated brushing runtime remaining on the current charge, voltage, signed current and temperature where supported |
| Additional brush information | Basic toothbrush information | Smiley, brush-head remainder, pacer setup, target duration and additional iO modes |
| iO Sense charger | Not exposed | Separate charger device with connection, display, light, clock, Wi-Fi and transport diagnostics |
| Works while using the Oral-B app or charger display | Normally, because it mainly listens for broadcasts | Yes with **Charger/app compatible**; not at the same time with **Home Assistant direct** |
| Connection choice | Automatic | **Charger/app compatible** or **Home Assistant direct** |
| Oral-B cloud required | No | No |
| Changes brush or charger settings | No | No; access is read-only |

Only one integration should manage a given toothbrush in Home Assistant.
Disable the other config entry for that brush to avoid duplicate devices,
entities and Bluetooth work.

## Data sources and fallbacks

Oral-B Live switches sources automatically within your chosen connection
mode. Your entity IDs stay the same. On **Toothbrush state**, check
`connection_mode` for the configured option and `data_source` for the
source of the displayed reading.

| Data source | Where the reading came from |
| --- | --- |
| `charger_bridge` | A paired iO Sense charger, including readings it forwards from the handle |
| `direct_brush` | A direct Bluetooth connection to the handle |
| `advertisement` | A Bluetooth broadcast from the handle |

Check `live_connection` for an active link. If an automation needs a fresh
reading, also check the individual sensor. A value marked
`assumed_state: true` may be left over from before the brush went to sleep.
See [how Oral-B Live chooses a source](docs/protocol.md#which-source-controls-the-brush).

### Picking up and docking the brush

Opening the mode menu alone does not count as brushing. Docking clears
the menu when the brush or paired charger confirms charging. If neither
reports back, the unconfirmed menu expires after 90 seconds. The state
can show `unknown` or `unavailable` until the next report. See the
[pickup and docking rules](docs/protocol.md#menu-pickup-and-docking).

### Get completed sessions

Open **Developer tools → Actions → Oral-B Live: Get sessions** and select
an enabled sensor on the **toothbrush** device, even if you use iO Sense.
Replace the example entity ID with yours.

```yaml
action: oralb_live.get_sessions
data:
  entity_id: sensor.oral_b_io_brushing_time
```

This returns up to 30 days of completed sessions, oldest first. History
builds locally as you use the brush. The action works while the brush
sleeps and does not import older sessions from Home Assistant Recorder.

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
and its `updated_at` attribute. A corrected duration changes the timestamp
even when the count stays the same. Removing the brush integration entry
deletes its local history. Recorder has separate retention settings.

</details>

### Restored readings and session history

After a restart, **Battery time remaining**, **Pacer sector count**,
**Target duration** and **Mode** can show saved values. Each stays assumed
until the brush confirms or clears it. For example, a fresh battery
percentage alone cannot confirm the remaining runtime.

**Last session** normally updates 20 seconds after you stop. This lets
a short pause and restart count as one session if the timer continues.
A later handle report can correct the same entry. In charger/app-compatible
mode, a supported brush can also supply its most recent missed session
before another one overwrites it.

**Sessions today** counts sessions by their start time in Home Assistant's
local time zone and resets at midnight. See [how sessions are matched](docs/protocol.md#session-reconciliation)
and [what survives a reload](docs/protocol.md#what-survives-a-reload).

## Entities

See the [entity attribute reference](docs/protocol.md#entity-attributes)
for exact names, units and when each reading is available.

### Toothbrush device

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

#### Last session battery attributes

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

### iO Sense Charger device

A successfully matched charger appears as a separate device connected through
the toothbrush device. Its read-only entities include:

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
4. Open **Configure** and choose one of the two connection options.

The default charger/app-compatible option discovers and matches an iO Sense
automatically. The charger must be within range of a connectable Home Assistant
Bluetooth adapter or proxy.

## Cards and automations

### Oral-B Live card

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/thomasgregg/oralb-ha/main/docs/images/card/wall-dark.svg">
    <img src="https://raw.githubusercontent.com/thomasgregg/oralb-ha/main/docs/images/card/wall-light.svg" alt="Oral-B Live card in full and compact layouts showing live brushing, high pressure feedback, and 30-day session history" width="100%">
  </picture>
  <br>
  <sub>Live brushing, last session recap, and session history in full and compact layouts</sub>
</p>

The **Oral-B Live card** comes with the integration. It reads up to 30 days of
[local session history](#get-completed-sessions) directly from Oral-B Live,
so you can use it without Home Assistant Recorder.

#### Add the card

After installation, restart Home Assistant and refresh your browser.
Open **Edit dashboard → Add card** and choose either method.

- **By card** — Search for **Oral-B Live** and select your toothbrush.
- **By entity** — Select a toothbrush sensor such as **Battery** or **Last session**, then choose **Oral-B Live** under community suggestions. The card selects the matching toothbrush automatically.

Choose the toothbrush even if you connect through iO Sense. Charger sensors
and the Marketplace update entity do not suggest the brushing card.

#### Choose a layout

| Layout | While brushing | Between sessions |
| --- | --- | --- |
| **Full** | A circular timer follows the brush’s pacer intervals and shows pressure feedback below the ring. | Review duration, mode and time spent brushing too lightly or too hard. Choose **7 days** or **30 days** and tap a day for individual sessions. |
| **Compact** | A timer and a slim pacer bar fit in one row. | Check the toothbrush status and battery level. |

**Full** shows a low battery alert at 20% or less unless the brush is
charging. On supported handles, enable **Brush head remaining** on
the toothbrush device for a replacement reminder with seven days or less
remaining. This sensor is disabled by default.

Keep **Toothbrush state** and **Time** enabled for the live timer and
**Last session** enabled for the recap. Readings depend on the brush
and enabled sensors. The timer shows a dash in Compact or a message in
Full if the time is unavailable. A missing recap does not erase saved history.

Tap a bar to see that day’s sessions. Use the arrows beside the date to move
one day at a time. An outlined bar marks a session that ended before its
target. If the target is unknown, the session details show the duration
without judging completion.

On a Sections dashboard, the card grows and shrinks with its content.
If you previously set a fixed height, select **Fit height to content**
in the card editor to keep your width and let the height adjust.
Switching to Compact and back preserves your configured history settings.
Tap a reading to open its Home Assistant details.

#### Card settings

The card and its visual editor support English, French, German, Italian and Spanish.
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
| `show_history` | `true` | Show the session history chart in the `full` layout |
| `period` | `7` | Default history window in days (`7` or `30`) |

### Toothbrush Card

[Toothbrush Card](https://github.com/mtheli/toothbrush-card) by
[@mtheli](https://github.com/mtheli) is the better choice if you use several
toothbrush integrations or want more features and layout options.
It supports Oral-B Live, Home Assistant’s built-in Oral-B integration,
Philips Sonicare, Xiaomi, Laifen, quip and Oclean.

<p align="center">
  <img src="https://raw.githubusercontent.com/thomasgregg/oralb-ha/main/docs/images/toothbrush-card.png" alt="Toothbrush Card showing an Oral-B Live brushing session" width="600">
  <br>
  <sub>Live brushing progress and session recap in Toothbrush Card</sub>
</p>

Follow the pacer on a mouth diagram, build a streak by brushing morning
and evening, or show today’s sessions as rings. You can also choose which readings
appear in chips and corners. On supported Oral-B handles the recap can
show the same face you see on the toothbrush.

#### Add Toothbrush Card

1. Install **Toothbrush Card** separately from **Settings → Marketplace** and refresh your dashboard.
2. Open **Edit dashboard → Add card → Toothbrush Card** and select the Oral-B Live **toothbrush** device, even if you connect through iO Sense.

For YAML, replace the placeholder with your toothbrush’s device ID.

```yaml
type: custom:toothbrush-card
device_id: <your_toothbrush_device_id>
```

Leave the sector count on **Auto** to follow the handle’s timed prompts.
On Oral-B Live, the highlighted area represents the current pacer interval.
It does not measure where the brush is in your mouth. If the highlight stalls,
check **Pacer sector** and **Pacer sector count** while the motor runs.

#### Why session totals can differ

Toothbrush Card combines Oral-B Live’s saved sessions with Home Assistant
Recorder history for its weekly view. By default it groups runs up to five
minutes apart in the same morning or evening, skips runs shorter than ten
seconds and counts sessions before 03:00 toward the previous evening.
Oral-B Live counts each day from midnight.

Tap a day to see its sessions, or set `idle_view: today` for rings.
Set `merge_touch_ups: false` to keep separate runs apart. For more options,
see [Toothbrush Card settings](https://github.com/mtheli/toothbrush-card#configuration)
and the [Oral-B Live entity mapping](docs/protocol.md#toothbrush-card-entity-mapping).

#### Brush-head countdown

On supported handles you can display days left, brushing hours left or both.
Both sensors are disabled by default.

1. Open **Settings → Devices & services → Oral-B Live** and select the
   **toothbrush** device.
2. Expand the disabled entities. Enable **Brush head remaining** for days,
   **Brush head brushing time remaining** for hours, or both.
3. In the card editor, place the readings in chips or corners. To show both
   alongside the battery in YAML, add this to the example above or merge the
   readings into your existing layout.

```yaml
layout:
  chips: [battery, brush_head, head_time]
```

If a counter is missing, check that the handle has reported a value and
that its refill reminder is active. The card hides unknown or unavailable
readings and counters with `refill_state: off`.

### Home Assistant tiles and history graph

Replace the example entity IDs with your brush's IDs. The history graph
uses Home Assistant Recorder, so its coverage depends on your Recorder
settings. [Get sessions](#get-completed-sessions) reads the separate list
stored by Oral-B Live.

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

### ADHD Toothbrush Tracker blueprint

The [ADHD Toothbrush Tracker blueprint](https://github.com/CoatsyJnr/home-assistant-blueprints)
provides persistent morning and evening brushing reminders and can use Oral-B
Live to detect when brushing starts.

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

### Bluetooth proxy recommendations

Merge the following components into an existing ESP32 device configuration:

```yaml
esp32_ble_tracker:

bluetooth_proxy:
  active: true
```

Use the ESP-IDF framework and keep the `board` value matched to the physical
device. For example, an M5Stack ATOM Lite uses `board: m5stack-atom`; in the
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
enable the suggested option to reclaim 40 KB of instruction RAM:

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

Hardware choices:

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

## Protocol reference

See [the full protocol reference](docs/protocol.md) for all UUIDs, packet
layouts, charger commands, firmware formatting, captured benchmarks, queue and
Wi-Fi experiments, motion research, safety boundaries and the distinction
between captured, reconstructed and inferred behaviour. Protocol details are
kept there rather than duplicated in this user guide.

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
  retry; the integration disconnects from an idle charger to minimise this.
- Feature coverage varies across protocols 6–9, even within a model series.
  Check the [compatibility table](#protocol-and-hardware-compatibility)
  if a reading stays unknown.

## Troubleshooting

### Charger is not discovered

Check that **Charger/app compatible** is selected, the iO Sense is powered
and a Bluetooth adapter or proxy can make active connections nearby. For
ESPHome, check `bluetooth_proxy.active: true`. Close the Oral-B app and
wake the brush once.

A charger can appear in the Bluetooth monitor before Oral-B Live knows
which brush it belongs to. The `charger_address` attribute stays `null`
until the integration connects and verifies the pairing.

#### Test proxy coverage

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
