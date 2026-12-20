# <img src="custom_components/oralb_live/brand/icon.png" width="24" height="24" alt=""> Oral-B Live

[![Marketplace listed][marketplace-badge]][marketplace-docs] [![Release][release-badge]][release-url]

**Local live brushing data for Oral-B iO toothbrushes and iO Sense chargers in Home Assistant.**

Oral-B Live combines passive Bluetooth updates, a direct toothbrush
connection, an iO Sense charger bridge, and the brush's retained session
summary. It provides live timer, pressure, pacer and mode entities, persists
the latest-session summary and daily session count, and exposes
supported battery, brush-head, display and charger diagnostics without using
the Oral-B cloud.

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
- [Comparison with Home Assistant's built-in Oral-B integration](#comparison-with-home-assistants-built-in-oral-b-integration)
- [Protocol and hardware compatibility](#protocol-and-hardware-compatibility)
- [Data sources and fallbacks](#data-sources-and-fallbacks)
- [Entities](#entities)
- [Installation](#installation)
- [Configuration](#configuration)
- [Cards and automations](#cards-and-automations)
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

Home Assistant checks each nearby iO Sense against the brush address in
the config entry. A match lets Home Assistant read through the charger
without taking over the brush's connection. Other chargers are ignored.

The live bridge aims for one pressure sample per second. It asks for up to one
other value per cycle, starting with the timer, mode and pacer sector.
The display advances locally between brush readings. A slow Bluetooth
proxy can stretch each cycle, and very short changes can fall between
samples. A suspicious timer reading never blocks a fresh sector update.

If the first sector reading says `no_sector` on a normal start, the bridge
uses an early slot to try again.
This helps capture the first interval on slow proxies. Repeating the same
implausibly high timer value no longer confirms a jump in brushing time.

Battery and brush-head life can arrive later in the session. Battery still
gets the first read when the motor stops.

The bridge reads the pacer schedule after brushing. During brushing,
it continues to read the current sector. Until a schedule is available,
the sector display relies on incoming readings for progress.
See [bridge timing](docs/protocol.md#live-bridge-timing) for the read order.

When live charger data is unavailable, Oral-B Live can fall back to brush
advertisements from any scanner that hears the brush. If no charger has been
matched and a connection-capable scanner can reach a recently quiet brush,
Oral-B Live can also make brief post-session reads.

### Home Assistant direct

Home Assistant connects directly to the brush. Timer, pressure, pacer, mode
and state arrive at the brush's fastest available update rate.

This is the highest-rate source, but Home Assistant owns the brush's single
connection slot. The iO Sense display and phone app cannot use the brush at the
same time.

A connection acquired while the brush is docked can remain active when
brushing starts, letting Home Assistant receive the session from the start. Oral-B Live
reconnects automatically if the brush releases an idle connection. It finishes
cleaning up the old Bluetooth client before reconnecting. The
complete direct BLE characteristic and advertisement findings are preserved
in the [protocol reference](docs/protocol.md#direct-toothbrush-ble).

## Protocol and hardware compatibility

Features depend on the brush's BLE protocol, firmware and available
characteristics, rather than the marketing series alone. The device information
shows the reported model, protocol and firmware. Optional readings remain
`unknown` when the handle does not provide them.

| BLE protocol | Current support and evidence | Retained session (`FF29`) |
|---|---|---|
| 6 | Live values, locally reconstructed sessions and `FF05` battery readings; earlier battery/session fixes were confirmed on firmware 107 | Observed 20- and 21-byte payloads. Field decoding remains disabled pending correlated captures. |
| 7 | Supported decoder; v0.7.39 beta testing on an iO Series 5, firmware 36 confirmed off-charger battery refresh, dates/counts and pause/separate-session handling | Registered protocol-7/8 layout |
| 8 | Supported decoder and detailed local captures on an iO Series 10 with iO Sense | Verified protocol-7/8 layout |
| 9 | Existing decoder compatibility is retained; this does not establish full hardware validation of every feature | Explicitly registered with the protocol-7/8 decoder |
| Other or unidentified | Available live/advertisement readings depend on the handle; full compatibility is not established | Unregistered versions are not decoded; missing identity can be retried |

On protocol 6, a zero remaining-runtime field means unavailable rather than zero
seconds; the valid battery percentage is preserved. Extended battery diagnostics
also depend on the returned payload and are not guaranteed on every handle.

Display-face support is independent of retained-session decoding. The tested
protocol-7 iO Series 5 did not expose `FF0A`, so direct reads could not provide a
face. Confirmed absence stops further direct FF0A reads for that connection's
service table; transient failures still get bounded retries. Capability is
reconsidered after reconnects, service changes or a real FF0A notification.
Advertisement faces can still be used when supplied; missing results remain
unavailable. This does not add face support to unsupported hardware. See the
[v0.7.42 release notes](releases/v0.7.42.md) for optional-read handling,
[v0.7.39 release notes](releases/v0.7.39.md) for the hardware feedback and
remaining observations, and the
[protocol reference](docs/protocol.md) for packet layouts and evidence.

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
| Toothbrush Card mouth graphic | Displays the brush's sequential timed sector | Displays the same sequential timed sector; physical-position protocol research is documented separately and is not exposed as an entity |
| Completed-session summary | Not provided | Last session, duration and sessions today, retained across Home Assistant restarts |
| Detailed session result | Not available | Actual duration, mode, target, pressure summary, ending battery and session ID where supported |
| Battery | Percentage | Percentage plus estimated brushing runtime remaining on the current charge, voltage, signed current and temperature where supported |
| Additional brush information | Basic toothbrush information | Smiley, brush-head remainder, pacer setup, target duration and additional iO modes |
| iO Sense charger | Not exposed | Separate charger device with connection, display, light, clock, Wi-Fi and transport diagnostics |
| Works while using the Oral-B app or charger display | Normally, because it mainly listens for broadcasts | Yes with **Charger/app compatible**; not at the same time with **Home Assistant direct** |
| Connection choice | Automatic | **Charger/app compatible** or **Home Assistant direct** |
| Oral-B cloud required | No | No |
| Changes brush or charger settings | No | No; access is read-only |

In **Charger/app compatible**, the iO Sense keeps its private brush connection
and Oral-B Live obtains live and retained data through the charger. In **Home
Assistant direct**, Home Assistant takes the brush's single connection for the
highest-rate notifications, so the app and charger display cannot use the
brush simultaneously.

Only one integration should manage a given toothbrush in Home Assistant.
Disable the other config entry for that brush to avoid duplicate devices,
entities and Bluetooth work.

## Data sources and fallbacks

On **Toothbrush state**, `connection_mode` is the configured option and
`data_source` identifies the source of the displayed data. Check
`live_connection` for a live link and each sensor's `assumed_state` for
a retained value. A source label alone cannot establish freshness.

| Data source | Meaning |
| --- | --- |
| `charger_bridge` | Charger status or handle readings forwarded through a matched iO Sense |
| `direct_brush` | Live updates from a direct toothbrush connection |
| `advertisement` | Passive manufacturer data from the toothbrush |

Sources are selected automatically inside the chosen connection option.
Entity IDs stay the same when the source changes. Starting with v0.7.43, an
advertisement-only scanner can supply brush state, time, sector and
normal or high pressure readings. While the direct brush or charger bridge
supplies live brushing data, advertisements can still refresh identity and
signal strength.

In [v0.7.44](releases/v0.7.44.md), charger/app-compatible mode queues
nearby chargers for identification after a Home Assistant restart. It
retries missed identity replies and temporary proxy failures even when
the charger repeats an unchanged advertisement. A charger is verified
against its paired brush before it can supply sensor data. When an active
charger link drops or stops returning usable data, the integration makes
up to three reconnect attempts while the charger remains reachable.
[Issue #58](https://github.com/thomasgregg/oralb-ha/issues/58)

The toothbrush can stop advertising while docked or inactive. During normal
operation, readings retained while the brush is unreachable are marked with
`assumed_state: true`.

### Picking up and docking the brush

Picking up the handle and opening
`selection_menu` alone adds no session. A fresh charging signal from the
handle or its verified iO Sense clears an unconfirmed menu. If the brush
goes silent, the menu expires after 90 seconds. Home Assistant then shows
`unknown` or `unavailable`, depending on connectivity. A later charging
report can still confirm docking. A power outage alone cannot.

When you pick up the brush again, the charger may report that charging
has stopped before the handle reports a state. The state can briefly be
unknown. Fresh running evidence takes effect immediately, even during the
charger's preliminary checks.

The paired iO Sense can confirm
charging after the motor goes idle, even if the handle sends no further
broadcast. The next pickup clears the charging display. If you lift the brush
again while the charger connection is closing, Oral-B Live finishes any
Bluetooth request already in progress and checks the handle on the same
connection. A pickup alone still does not count as brushing.

A quick stop and restart can fall between status checks. If Home Assistant
sees both docking and pickup, a reset brush timer that advances again can
confirm a separate session. A continuing timer still counts once. If a
saved record arrives later, two sessions with separate time intervals
stay distinct even when they started less than two minutes apart.

An occasional unknown charger status leaves the live display running.
If the charger keeps returning unknown and brush reads also fail, the
existing 15-second check releases the stalled connection for recovery.

Some handles keep showing the menu while the timer advances. The
integration protects those observations from expiry. For automations,
check `assumed_state` before using retained values. A reachable charger
alone cannot confirm that a brush reading is current.

The bridge rechecks Mode during brushing. An earlier mode can remain
visible as assumed while the current reading is missing. Last session can
omit the mode until the handle supplies its saved record. On a reconnect
during the pause window, the display can keep advancing from its previous
value until the brush confirms the timer. A genuine restart can correct it
downward.
[Issue #70](https://github.com/thomasgregg/oralb-ha/issues/70)

### Get completed sessions

Use **Developer tools → Actions → Oral-B Live: Get sessions** with any enabled
sensor on the brush. Pick a brush sensor even if you use an iO Sense charger.
Replace the example entity ID with yours.

```yaml
action: oralb_live.get_sessions
data:
  entity_id: sensor.oral_b_io_brushing_time
  start: "2026-12-14T00:00:00+01:00"
  end: "2026-12-21T00:00:00+01:00"
```

Both times are optional. Supply a UTC offset or `Z`. The start is inclusive
and the end exclusive. Omit both to read all available sessions from the
past 30 days. The action returns the oldest first. An empty list means no
matching sessions are available.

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

Duration, target routine length and time under high pressure are in seconds.
An unknown target or pressure time is `null`. A measured zero stays zero.
The list builds locally from completed sessions after upgrading. A later
handle read can add a missed session or correct its matching observation
at the original brushing time. The action makes no Bluetooth requests
and does not import Recorder history. Removing the brush entry removes
its local list. Recorder has its own retention settings.

Each brush has a **Session history** diagnostic sensor (translation key
`session_history`). Its value is the number of sessions returned without date
filters. Watch its `updated_at` attribute as well as the count. A correction
can change the start, duration, target or pressure without adding a session.
The attribute is a UTC timestamp, initially `null` for a new, empty history.
It is excluded from Recorder. The count follows your Recorder settings.
The sensor stays available while the brush sleeps and exposes no session list.

### Restored readings and session history

After a Home Assistant restart or integration reload, **Battery time remaining**,
**Pacer sector count**, **Target duration**, and the last usable **Mode** can
restore a saved value. Each restored reading stays assumed until the brush
confirms or explicitly clears it. For example, a battery percentage update
leaves the runtime estimate assumed. A fresh pacer sector count can confirm or
replace a saved count. If it disagrees with the number of sectors in the saved
schedule, **Target duration** waits for a new schedule. Live values such as
toothbrush state, brushing time, pressure, and pacer progress use Bluetooth data.
The previous session's smiley is available in **Last session** under `display_face`.
The same entity restores timestamped battery diagnostics from supported brushes.
See [Last session battery attributes](#last-session-battery-attributes) for the attribute names and units.

Automations can still read an assumed value. When a fresh reading matters,
check `assumed_state` as well as the sensor value. An installation without a
usable saved value needs a brush reading first. No additional Bluetooth
connection is started for restoration.
[Issue #63](https://github.com/thomasgregg/oralb-ha/issues/63)

The integration reconstructs completed sessions from the live or passive
stream. A 20-second pause window lets a continuing brush timer keep one
logical session. A confirmed timer reset starts a separate session. If the
motor resumes just before the deadline, history can wait for the remaining
timer replies from up to three early reads. Live updates continue throughout.
In direct mode and with passive advertisements, the first stop can appear
in Last session at 20 seconds. If the motor restarted inside the window,
advancing timer readings can still link the fragments and update that same
session after the final stop. With too few readings, a continuation can
still appear as two sessions.

With an iO Sense charger, the live timer estimates progress between brush
readings. If the brush timer is advancing but up to two seconds behind the
display, the display waits for it to catch up. If the brush repeats the
same positive reading after two seconds or more, the display returns to
that value and waits for the brush timer to move again.

If a motor status check times out, the display can count up to five seconds
past the last timer reading. It keeps any higher value already displayed
until the brush reports its time. If that reading shows the timer has fallen
behind by more than normal Bluetooth jitter, the display corrects immediately
and waits for timer progress or confirmation that the motor is running.
A missed timer reading alone leaves the display counting normally.

When a status check confirms a stop, the final estimate uses the time
the check began. This keeps Bluetooth reply latency from adding a second
at stop. Any ticks already displayed during the wait stay visible until
the brush supplies a new reading or resets.

Last session uses confirmed readings. After the 20-second pause window,
the first matching handle summary can add up to five seconds to the same
session if it arrives within 40 seconds of the stop. The original start
and count stay the same. A saved record from the handle still takes
precedence. This check uses existing Bluetooth advertisements.

Reloading the integration while the brush is stopped preserves a completed
session even during the pause window. After a lost direct connection, the
last motor observation can close a session if the brush goes unavailable.
A timer reset followed by progress after a gap also identifies a new run.

Sessions today uses the Home Assistant local date of the start and resets
at local midnight. If a matching retained record moves that start across
midnight, the count is corrected for the current day.

In [v0.7.44b1](releases/v0.7.44b1.md), when HA misses a passive stop, it can
end a confirmed session at the last observed brushing sample. A near-zero timer
followed by forward progress after a gap can identify a new session even if the
brush never reported a quiet state. For sessions observed in `selection_menu`,
sector samples count once timer movement confirms brushing.

On supported protocols the brush keeps one saved session. In
charger/app-compatible mode, the integration can retrieve it through the iO Sense or
during a brief read when no charger is matched. A matching record refines
the local summary without counting it twice. **Last session** then shows
`source: retained_session`. The brush can overwrite an unread record when
another session finishes.

## Entities

### Toothbrush device

| Entity | Description |
| --- | --- |
| Toothbrush state | `idle`, `running`, `charging`, `selection_menu`, summaries and diagnostic states |
| Time | Current brushing duration; locally advanced between charger timer anchors |
| Pressure | `low`, `normal` or `high` while actively brushing and `unknown` otherwise; direct and charger-forwarded reads also expose raw force as an attribute when available |
| Drive diagnostics | Brush-head oscillation angle in degrees and a raw unitless drive-target word from direct or charger-forwarded pressure samples; useful for observing mode waveforms and pressure reduction and disabled by default |
| Mode | Daily clean, sensitive, gum care, whiten, intense, super sensitive, tongue clean, Smart Adapt, gentle white and supported unknown values |
| Pacer sector | Current sequential pacer interval (`sector_1` … `sector_8`), advanced locally from the configured schedule and corrected by the brush |
| Pacer sector timer | Elapsed seconds in the current pacer interval while brushing; `unknown` outside an active session |
| Pacer sector count | Configured pacer interval count |
| Target duration | Sum of configured per-sector times |
| Smiley | Current brush display face, decoded passively from advertisements or read from FF0A over GATT |
| SmartRing color | Configured handle SmartRing LED drive levels as raw `#RRGGBB`; restored across Home Assistant restarts and refreshed through direct or charger-mediated brush reads where supported |
| Battery | Brush battery percentage |
| Battery diagnostics | Estimated brushing runtime remaining on the current charge, voltage, signed current and temperature where supported |
| Brush-head diagnostics | Estimated calendar days and active brushing hours remaining where supported |
| Last session | Start time of the latest completed session, its recorded details, and the most recent supported battery diagnostics |
| Last session duration | Duration of the latest session |
| Sessions today | Daily session counter, retained across restarts |
| Session history | Stored sessions in the past 30 days and the last change time in `updated_at` |

The **Pacer sector** entity is the brush's configured timed prompt, not a
measurement of the brush's physical position. It changes when the pacer
advances, so a short session can remain on a single sector.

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

The entities used by Toothbrush Card deliberately retain the same meanings as
Home Assistant's built-in Oral-B integration. In particular, the `sector`
translation key always carries the brush's sequential timed pacer. Physical
mouth-position inference is research-only, is not exposed as a Home Assistant
entity and never replaces the card-facing pacer value. The protocol findings
and limitations are documented in the
[protocol reference](docs/protocol.md#motion-data-and-mouth-position-inference).

Advanced battery, brush-head and pacer diagnostics are populated only after a
successful brush read. They remain `unknown` until the charger or direct brush
connection has returned the corresponding characteristic; Oral-B Live does not
invent placeholder values for unsupported or not-yet-read fields.

In charger-priority mode without a matched charger, a recent idle, charging or
post-brushing summary advertisement can trigger a brief battery read. Battery
refresh does not wait for the retained session result to settle. Connection
attempts remain at least 60 seconds apart, and retries require recent quiet
Bluetooth observations. A matched charger supplies battery through its bridge.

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

The first three `FF2B` bytes are the raw drive levels for the ring's red,
green and blue LEDs, not a screen-calibrated RGB colour. The sensor deliberately
keeps those device bytes as its state so the contract remains exact and stable
across models. Display consumers may apply a model-appropriate correction once;
Toothbrush Card 0.33.0 and newer do this for Oral-B entities. The measured
calibration and current model-scope limitation are documented in the
[protocol reference](docs/protocol.md#smartring-led-drive-levels).

The **Battery** entity keeps its last valid percentage across Home Assistant
restarts and exposes `last_read` and `source` attributes. A fresh brush reading
is preferred; the ending percentage from a newly retained session result is
used as a local fallback when a current reading is unavailable. Percentages
are reported by the brush; Oral-B Live does not smooth drops or rebounds.

The **Last session** attributes can include:

- duration and brushing mode;
- the result display face captured from an ending advertisement or FF0A;
- source and session identifier;
- configured target and sector count, based on observed sectors for a locally reconstructed session;
- high/low-pressure event counts and durations;
- average and maximum pressure in millinewtons;
- battery percentage at the end of the session.

During brushing, Oral-B Live tracks mode and pressure locally. **Last session**
normally updates after the 20-second pause window. In charger/app-compatible
mode, a matching saved record (`FF29`) can refine the mode, duration, pressure
totals, event counts and ending battery without creating a second session. The
captured display face remains attached to that session because `FF29` does not
contain it. Direct connections also make a few short FF0A reads immediately
after the session because optional notifications can be missed; the connection
is retained throughout. In [v0.7.44b1](releases/v0.7.44b1.md), a quiet-state
advertisement can replace a provisional face seen just before the stop for the
same session. Raw `standard` is the lowest valid result face. If
the handle supplies only `off` or no usable face, `display_face` remains `null`
so the previous result stays with its original session. In charger/app-compatible
mode without a matched charger, a brief connection reads battery first and
tries to capture the face before the retained record is ready. Capture remains best effort
when the connection opportunity is missed or the handle supplies no result.
Once an FF0A-not-found error is corroborated by a usable service table,
unnecessary retries stop for that client/table. Reconnects and service changes
allow a fresh capability check. Battery and retained-session reads continue
independently.

If Home Assistant first sees a running brush partway through a session, its
advertised timer is used to estimate the original start. When iO Sense
joins a run already in progress, its first valid brush timer also dates the
start, accounting for time spent waiting for that reading. Retained recovery
needs a usable brush clock to date an unfamiliar record. Until then, the
observed session and count are preserved and recovery can retry; fresh battery
reads still update independently. Recent recovered record identities survive
integration reloads so an older replay does not count as another brushing.

`FF29` is selected through an exact protocol-version decoder registry. The
verified protocol-7/8 layout remains in use there, with protocol 9 retaining
its existing compatibility. Protocol 6 uses the local session summary while
its retained layout is being mapped. In [v0.7.44b1](releases/v0.7.44b1.md), an
incomplete `FF29`/`FF22` capture can retry during a later quiet connection
window. Fresh `FF05` battery data updates independently.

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

Copy `custom_components/oralb_live` into
`config/custom_components/oralb_live` and restart Home Assistant.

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

### Toothbrush Card

<p align="center">
  <img src="https://raw.githubusercontent.com/thomasgregg/oralb-ha/main/docs/images/toothbrush-card.png" alt="Toothbrush Card showing an Oral-B Live brushing session" width="600">
  <br>
  <sub>Live brushing progress and session recap in Toothbrush Card</sub>
</p>

The main entities follow the structure expected by
[Toothbrush Card](https://github.com/mtheli/toothbrush-card):

| Card reading | Oral-B Live contract |
| --- | --- |
| State | `toothbrush_state` translation key |
| Elapsed brushing time | `brushing_time` translation key and duration device class |
| Mouth graphic | `sector` timed-pacer value |
| Sector count | `number_of_sectors` translation key |
| Pressure | `pressure` translation key |
| Mode | `mode` translation key |
| Battery | Battery device class |
| Brush-head days left | `refill_days` → `brush_head` (calendar days) |
| Brush-head time left | `refill_brushing_time` → `head_time` (hours of active brushing) |
| Routine target | `routine_length` translation key, reported in seconds |
| Session recap | `last_session` translation key, with duration in its attributes or through the `last_session_duration` translation key |
| Completion verdict | `smiley` translation key and the retained session's `display_face` attribute |
| Handle-color accent | `ring_color` translation key containing the brush's raw `#RRGGBB` LED drive levels |

Toothbrush Card 0.28.0 and newer support Oral-B Live directly, including device
selection in the visual editor. The equivalent YAML configuration is:

```yaml
type: custom:toothbrush-card
device_id: <your Oral-B Live device id>
show_subtitle: true
show_header: false
```

The card recognizes the `oralb_live` domain through the `toothbrush_state`
translation key. Oral-B Live intentionally presents the same sequential pacer
semantics as the built-in Oral-B integration. The live highlight follows the
handle's timed pacer. For example, an iO9 pacing four 30-second intervals
reports sectors 1–4, even if you brush six areas or select a six-zone card
layout. Leave the card's sector count on **Auto** to follow the reported count,
or select **4** for a confirmed four-step routine. The card's completed view
can fill all drawn zones based on brushing duration.

If the live highlight stalls, check **Pacer sector** and its `sector_raw`
attribute, **Pacer sector count** and its `sector_times_seconds` attribute,
and the toothbrush state's `data_source` while the motor is running. Include
the card version and sector-count setting when reporting a mismatch.
[Issue #61](https://github.com/thomasgregg/oralb-ha/issues/61)

**Show the brush-head countdown**

[Toothbrush Card v0.36.0](https://github.com/mtheli/toothbrush-card/releases/tag/v0.36.0)
and later can show either or both counters. Both diagnostic sensors are disabled
by default.

1. In Home Assistant, open **Settings → Devices & services → Oral-B Live** and
   select the **toothbrush** device. The counters belong to the handle, even
   when you use an iO Sense charger.
2. Expand the disabled entities and enable **Brush head remaining** for days,
   **Brush head brushing time remaining** for hours, or both.
3. In the card editor, place the readings in chips or corners. To show both
   alongside the battery, add this layout to the card configuration above
   or merge the readings into your existing layout.

```yaml
layout:
  chips: [battery, brush_head, head_time]
```

The brush reports the time left directly. It supplies no lifetime total for
calculating a wear percentage. If a counter is missing, check that the handle
has reported a value and that its refill reminder is active. The card hides
unknown or unavailable readings and counters with `refill_state: off`.

A simple session log:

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
  of the brush. Advertisement-only scanners work from v0.7.43 onward.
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
- Hardware evidence spans protocols 6, 7 and 8, with different feature coverage;
  protocol 9 retains decoder compatibility. See the
  [compatibility table](#protocol-and-hardware-compatibility) before assuming
  that a feature is available on a particular model. Unsupported characteristics
  remain unknown rather than being guessed.

## Troubleshooting

### Charger is not discovered

`charger_address: null` does not by itself mean that the charger is
unsupported or that Home Assistant received no advertisement. Oral-B Live sets
the address only after it receives a matching advertisement, finds a
connectable route, establishes GATT, reads the paired-brush identity and
verifies that the charger belongs to the configured brush.

First confirm that the entry uses **Charger/app compatible**, the iO Sense is
powered, the Oral-B phone app is closed and at least one ESPHome proxy has
`bluetooth_proxy.active: true`. Wake the brush once so the charger advertises
its paired and charging state.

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
   menu and check again after approximately one minute. Starting with v0.7.44,
   the charger identification queue can retry an unchanged advertisement.
   Wake the brush if the charger itself is absent from the scanner history.
5. Open **Developer tools → States**, select the main toothbrush state entity
   and inspect its `charger_address` attribute.

If the address populates only with the proxy nearby, improve permanent proxy
placement or antenna coverage. Starting with v0.7.44, repeated failures can
increase the retry delay to five minutes for that charger. If the address is
still `null` after that interval while a connectable proxy can see the charger,
collect the Advertisement Monitor scanner/RSSI details and an iO Sense
diagnostic report.

### iO Sense diagnostic probe

If those checks do not find a powered iO Sense, `tools/iosense_probe.py` can
find a likely charger with a computer's local Bluetooth adapter, capture its
complete advertisement, enumerate its GATT layout and request a small identity
snapshot using GET operations only. It is intended for unsupported-device and
discovery reports, including possible newer charger hardware revisions.

The tool runs independently of Home Assistant and does not use ESPHome or
Shelly Bluetooth proxies. It never sends POST/SET commands. A scan-only mode is
available when no connection or GATT write should occur. Download the standalone
script from the repository using the commands in the guide below. The
`oralb_live.zip` release asset contains the integration. The tool's separate
`--brush-pacer` mode captures raw FF02 plus initial/final FF25/FF26/FF09 reads,
and one complete stream of FF04/FF07/FF08/FF09 toothbrush notifications for
sector-count diagnostics.

See the [complete diagnostic-probe guide](tools/README.md#io-sense-diagnostic-probe)
for prerequisites, virtual-environment setup, safety details, commands, report
contents, troubleshooting and how to attach a capture to an issue. For a
sector-count investigation, follow the dedicated
[toothbrush pacer capture instructions](tools/README.md#toothbrush-pacer-capture).

### Live values freeze after setup with a passive scanner

Update to [v0.7.43 or later](releases/v0.7.43.md) and restart Home Assistant.
Older versions could show a cached brush state and time at setup, then freeze
when only an advertisement-only scanner heard the brush. In the
[Bluetooth Advertisement Monitor](https://my.home-assistant.io/redirect/bluetooth_advertisement_monitor),
look for changing advertisements from the brush while brushing. Then check
the toothbrush state entity for `data_source: advertisement` and verify that
time, sector and pressure follow the brush's broadcasts. If values still
freeze, include your Oral-B Live version, Home Assistant version and receiving
scanner in the issue report. [Issue #53](https://github.com/thomasgregg/oralb-ha/issues/53)

`data_source: advertisement` is expected when the integration is reading the
brush's broadcasts. Direct battery and retained-session reads require a
connection-capable route to the brush. The iO Sense bridge requires one to the
charger.

### Charger display or phone app cannot use the brush

The entry is using **Home Assistant direct**. Select **Charger/app compatible**
to leave the brush connection with the charger/app.

### Session details update later

Allow the pause window to finish before checking **Last session**. Direct
mode and protocol 6 use the local summary. In charger/app-compatible mode
on supported protocols, the brush's saved record can refine that summary
later. Recovery may wait for a usable brush clock. Fresh battery readings
can still update while recovery is pending.

For a protocol-6 report on v0.7.44 or later, collect an `FF29`/`FF22` baseline before
brushing and another pair after one known session. Use a quiet connection window
such as charging. The [protocol-6 capture guide](docs/protocol.md#protocol-6-captures)
explains the debug flags and the measurements to record from the handle.

### Smiley or Last session display face is missing

Some handles do not expose `FF0A`; others return `off` or provide no result in
the available capture window. An unavailable face stays `null` and does not
inherit a previous session's result. On v0.7.42 or later, confirmed missing
FF0A stops repeated direct brush reads for that client/service table, in both
live and quiet post-session capture. Generic read errors and timeouts still
retry briefly. This behavior does not disable battery or
retained-session recovery and does not require a model-specific setting.

### Charger reads stall or connections repeatedly drop

Use v0.7.42 or later to include the charger request and Bluetooth cleanup fixes.
Each charger request has one 1.5-second budget for its writes and response once
it acquires the shared request lock. A timeout releases the lock so queued
reads can proceed; it is not a deadline for an entire brushing session or for
time spent waiting in the queue.

Brush and charger clients are cleaned up even after a remote disconnect, and
reconnection waits for pending cleanup. These fixes do not establish that every
missed session or disconnect has the same cause. If problems continue, include
the installed version, connection mode, adapter/proxy setup and an Oral-B Live
debug log covering the failure. For an iO Sense timing or mode issue,
enable debug logging for Oral-B Live before pickup. Include the time and
time zone, observed mode, expected routine and the short log surrounding
the event. Redact Bluetooth addresses and any personal details before
posting. Oral-B Live logs bridge status and selected timer, mode and pacer
samples at debug level.

### Entities remain unavailable

Disable another integration that is managing the same brush, verify that Home
Assistant sees the awake brush in the Advertisement Monitor, and reload the
config entry. Check for a connection-capable route if you use direct reads or
the iO Sense bridge. Debug logging for `custom_components.oralb_live` shows
charger matching, source selection and read failures without exposing cloud
credentials.

## Credits

- [bkbilly/oralb_ble](https://github.com/bkbilly/oralb_ble)
- [Bluetooth-Devices/oralb-ble](https://github.com/Bluetooth-Devices/oralb-ble)
- [Home Assistant Oral-B integration](https://www.home-assistant.io/integrations/oralb/)
- [MatrixEditor/oralb-io](https://github.com/MatrixEditor/oralb-io)
- [mtheli/toothbrush-card](https://github.com/mtheli/toothbrush-card)

## Disclaimer

Not affiliated with, endorsed by, or connected to Oral-B or Procter & Gamble.
Protocol behaviour may differ across models and firmware.

[marketplace-badge]: https://img.shields.io/badge/Marketplace-listed-007F9E.svg
[marketplace-docs]: https://www.home-assistant.io/integrations/marketplace/
[marketplace-install-button]: https://my.home-assistant.io/badges/marketplace_repository.svg
[marketplace-install-url]: https://my.home-assistant.io/redirect/marketplace_repository/?owner=thomasgregg&repository=oralb-ha&category=integration
[release-badge]: https://img.shields.io/github/v/release/thomasgregg/oralb-ha
[release-url]: https://github.com/thomasgregg/oralb-ha/releases
