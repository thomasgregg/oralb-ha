# Oral-B iO and iO Sense local protocol reference

This document records the protocol evidence used by Oral-B Live. Runtime
operation is entirely local: Home Assistant does not require an Oral-B
account, cloud token, GraphQL request or internet connection.

Normal operation reads data. The [protocol 6 test](protocol-6-test.md)
adds an explicit admin action that writes a record selector to the handle.
The [brush head reset](../README.md#reset-brush-head-counters) is a separate
confirmed administrator action that changes two counters directly on the handle.
Charger requests use GATT writes to read data. They never change charger
settings or forward configuration writes to the brush.

## Verified architecture

An iO toothbrush has one BLE client slot. An iO Sense normally owns that slot
during a charger-managed session. The charger exposes a second BLE peripheral
connection and can forward individual reads to the brush:

```text
toothbrush <-- private BLE --> iO Sense <-- local BLE --> Home Assistant
```

This makes the charger a stable local request/response bridge without making
Home Assistant compete for the toothbrush connection. The charger's Wi-Fi is
not involved in this path.

Evidence in this reference is classified as:

| Level | Meaning |
| --- | --- |
| Captured | Observed in a local BLE or network capture |
| Reconstructed | Recovered from the vendor application's protocol model |
| Inferred | Best explanation consistent with captures, but not decrypted or directly exposed |

The test pair was an iO Series 10 and iO Sense charger on firmware `0.3.4`.
The brush returned `36 08 52` from `FF02`: model ID `0x36`, protocol version
`0x08` and firmware revision `0x52`. The physical product identified it as a
Series 10; that marketing model is not encoded by this generic model ID.

## Runtime architecture

Each brush has one Home Assistant config entry. It owns one
[`OralBLiveCoordinator`](../custom_components/oralb_live/coordinator.py),
which tracks the brush state, current session and history. Both connection
options listen for handle advertisements. The option determines which
active connection Home Assistant may use.

```mermaid
flowchart TD
    Entry["Brush config entry"] --> Passive["Handle advertisements"]
    Entry --> Option{"Connection option"}
    Option -->|Direct| Direct["Brush notifications and reads"]
    Option -->|Charger/app compatible| Match{"Verified iO Sense?"}
    Match -->|Yes| Bridge["Serial reads through iO Sense"]
    Match -->|No| Quiet["Brief reads when the brush is quiet"]
    Direct --> State["Brush coordinator"]
    Passive --> State
    Bridge --> State
    Quiet --> State
    Bridge --> Diagnostics["Charger sensors"]
    State --> Live["Live brush sensors"]
    State --> History["Last session and Sessions today"]
```

### Which source controls the brush?

Oral-B Live can change sources within the configured connection mode
without changing entity IDs. Check `data_source` on **Toothbrush state**
to identify the current source.

| Data source | Where the reading came from |
| --- | --- |
| `charger_bridge` | A paired iO Sense charger, including readings it forwards from the handle |
| `direct_brush` | A direct Bluetooth connection to the handle |
| `advertisement` | A Bluetooth broadcast from the handle |

| Path | When it can supply data | What it can update |
| --- | --- | --- |
| Handle advertisement | Both modes, including during provisional charger checks | Fresh frames can start or end sessions. Cached setup frames seed values only. While a live connection owns the brush state, advertisements still update identity and signal strength. |
| Home Assistant direct | A connection to the handle occupies its single slot | Notifications, initial reads and result-face capture feed local session tracking. This mode does not schedule retained-record recovery. |
| Verified iO Sense | Charger/app-compatible mode after matching the stored brush address | Native status and forwarded brush reads drive live updates and can supply the saved record. A reachable charger alone cannot confirm a fresh handle reading. |
| Brief brush connection | Charger/app-compatible mode without a verified charger | A short connection can refresh battery, capture a result face and recover history. It does not subscribe to a live stream. |

For a brief connection, the latest overall and connectable advertisements
must both show idle, charging or a summary and be at most 15 seconds old.
The scheduler spaces connection attempts at least 60 seconds apart. After
a normal stop it can read battery before the 30-second wait for the saved
record ends. Discovering a paired charger blocks further brief connections
and prevents an outstanding read from taking over the charger's data.

### From pickup to history

1. **Confirm brushing.** A menu or `pre_run` alone does not count. The
   bridge checks brush state and timer progress. Fresh handle advertisements
   can still update the state during these checks. A confirmed stream starts its own polling sequence.
2. **Update the display.** The bridge reads pressure and one other value
   per live cycle. Timer and sector validators operate independently.
   The display can tick between readings. Those ticks cannot prove a
   continuation or increase the recorded duration. The coordinator pushes
   updates to brush sensors through Home Assistant dispatcher signals.
   The bridge publishes charger diagnostics separately.
3. **Resolve a stop.** A normal stop opens the 20-second pause window.
   Live state can change immediately while history waits for evidence of
   continuation or a reset. [Session reconciliation](#session-reconciliation)
   describes deadline crossings and missed stops.
4. **Reconcile the record.** In charger/app-compatible mode, a supported
   `FF29` summary and the `FF22` brush clock can refine an observed session
   or recover a missed one. Before applying a deferred record, the coordinator
   checks that the pairing and session still match the original request.

### What survives a reload?

Before removing the sensors, the integration publishes a pending stop if
no confirmed session is active. Home Assistant restores selected readings,
the latest summary and the daily count. The integration separately stores
up to 64 retained-record identities per brush to recognize replays. Each
identity combines the brush timestamp, session ID and user ID.

The coordinator keeps up to ten unmatched local observations in memory.
When matching a saved handle record, it also searches the unmatched entries
in the brush's stored 30-day history. This allows a later read to correct
an older session after a reload without overwriting a newer **Last session**.

Restoring a sensor does not start a Bluetooth connection or resume a live
timer. Battery runtime, mode, pacer count and target duration can remain
assumed until the brush confirms or clears each reading. If a fresh sector
count conflicts with the saved schedule, the target waits for a new schedule.
The [battery attributes](../README.md#last-session-battery-attributes) on
**Last session** keep their individual timestamps.

See [implementation mapping](#implementation-mapping) for the source files
and [live bridge timing](#live-bridge-timing) for the request order.

## Direct toothbrush BLE

Home Assistant direct mode connects to the toothbrush itself. It is the
highest-rate local path because changing values arrive as GATT notifications
rather than sequential charger requests.

### Connection lifecycle

The tested toothbrush accepts one BLE client. While that slot is held by Home
Assistant, an iO Sense or the phone app, the brush stops advertising. Other
clients cannot discover or connect to it until the slot is released.

When the slot is free, the brush advertises continuously while idle or
charging and reports itself as connectable. A pending connection normally
completes in under a second.

Two captured behaviours shape direct mode:

- A connection established while the brush is docked remains active when the
  brush is picked up and used. State, timer, pressure, mode and zone
  notifications continue through the session.
- The brush can disconnect an idle client approximately 30 seconds after
  activity stops. Oral-B Live schedules reconnection after that callback,
  waiting for the old client's backend cleanup first, and also retries every
  30 seconds while it has no direct connection. A separate stale-link watchdog rebuilds a connection that remains present but stops
  delivering activity.

Direct mode deliberately reacquires the brush slot. The charger display and
phone app therefore cannot use the brush at the same time. The connection is
released for sleeping and transport states.

No pairing or bonding is required for the normal read/notify characteristics
used by the integration.

Both the direct brush and charger bridge call `disconnect()` even when the
radio link is already down. Pending cleanup survives cancellation of its
caller. Reconnect and unload wait for cleanup to finish. Late or duplicate
disconnect callbacks from an old client cannot clear a replacement connection.

Home Assistant supplies the Bleak version. On Linux, Bleak 3.0.2's BlueZ
backend closes the private bus on explicit disconnect. Bleak 0.21.1
closed it during remote cleanup. The
[automated tests](../tests/README.md) check that the integration calls
`disconnect()` after link loss. They do not measure duplicate notifications
on physical Linux hardware. Persistent connections have no short outer
cleanup timeout. Temporary battery and history connections keep their
separate disconnect deadlines.

### Toothbrush vendor service

The primary brush service is:

`A0F0FF00-5047-4D53-8208-4F72616C2D42`

| Characteristic | Access | Content |
| --- | --- | --- |
| `FF01` | read | Device MAC in byte-reversed wire order |
| `FF02` | read | Model identifier, protocol version and firmware revision |
| `FF04` | notify, read | Toothbrush state and substate |
| `FF05` | notify, read | Battery percentage, estimated brushing runtime remaining and supported electrical diagnostics |
| `FF06` | notify, read | Button state: none, power or mode |
| `FF07` | notify, read | Brushing mode |
| `FF08` | notify, read | Brushing timer as `[minutes, seconds]`, normally 1 Hz while running |
| `FF09` | notify, read | Sequential pacer sector, elapsed interval seconds and configured sector count |
| `FF0A` | notify, read | Smiley/display face |
| `FF0B` | notify, read | Pressure state and, on protocol 8/9, pressure/drive fields |
| `FF0C` | read, write, notify | Authentication-gated cache; not used |
| `FF0D` | notify, read | Motion and gyroscope data, approximately 30 Hz |
| `FF0E` | notify | Configurable batched motion/gyroscope dashboard stream |
| `FF29` | read | Retained latest-session summary |

The configuration service is:

`A0F0FF20-5047-4D53-8208-4F72616C2D42`

| Characteristic | Access | Content |
| --- | --- | --- |
| `FF21` | read, write, notify | Control channel for manual session selection and brush head reset |
| `FF22` | read, write | Brush real-time clock |
| `FF25` | read, write | Available brushing modes |
| `FF26` | read, write | Per-sector pacer times |
| `FF2B` | read, write | Three handle SmartRing LED drive levels plus one uninterpreted byte; read only by Oral-B Live |
| `FF2D` | read, write | Brush-head state, remaining days and brushing seconds |

Service `A0F0FF80-5047-4D53-8208-4F72616C2D42` is the firmware-update channel.
Its `FF81` command and `FF82` payload characteristics are not used.

Automatic sync never writes settings. The manual brush head reset uses
only the two exact model, protocol and firmware combinations reported in
[#100](https://github.com/thomasgregg/oralb-ha/issues/100). This capability
is independent of session selection. Both actions share exclusive connection
ownership, advertisement checks, cancellation on unload and time limits.

The reset requires charging advertisements, matching connected FF02 identity,
readable FF04 and FF2D, and acknowledged writes on FF21 and FF2D. A live
five-byte FF2D must have state 0 (reminders on), 0–90 days and 0–21600 seconds.
The two counters are unsigned little-endian words. A full reading skips both
writes. Otherwise the action checks FF04 for `04 00` before each write,
selects only `37 31` on FF21 and writes `00 5a 00 60 54` to FF2D. It reads
FF2D again after two seconds and publishes only an exact match through the
existing refill sensors. There is no queue, automatic retry or rollback.
An interruption after selection can leave the result unknown.

The two reported handles accepted the values and the original counters were
restored before reconnecting. Persistence and countdown from a reset remain
unverified. The beta has no facility to write arbitrary selectors or counters.

### Direct notification stream

At connection setup, Oral-B Live subscribes to:

- `FF04` state;
- `FF07` mode;
- `FF08` timer;
- `FF09` pacer sector;
- `FF0B` pressure;
- optional `FF05` battery and `FF0A` smiley notifications.

It also performs initial reads of `FF02`, `FF05`, `FF08`, `FF0A`, `FF0B`,
`FF25`, `FF26`, `FF2B` and `FF2D`. These populate identity, battery
diagnostics, current timer and pressure, display face, mode availability,
target/pacer configuration, SmartRing LED drive levels and brush-head remainder
without waiting for each value to change.

When a directly connected session ends, Oral-B Live also reads `FF0A`
immediately with a few short retries. The optional notification is not reliable
on every observed session. These reads retain the existing brush connection;
the integration does not disconnect to force an advertisement and risk losing
the brush's single connection slot.

For both direct-live and quiet post-session capture, a specific FF0A-not-found
error suppresses further reads only when the same connected client's service
table contains `FF04` state and `FF05` battery but no `FF0A`. A table alone or
a generic read error does not establish absence. Timeouts, empty/off values,
lazy/incomplete discovery and failed lookup APIs retain bounded retries.
Negative evidence is scoped to the client/table and revalidated on use;
reconnects, changed tables (including in-place addition of FF0A), and actual
FF0A notifications invalidate it. A table changed during an outstanding read
cannot inherit that old read's negative evidence. Initial FF0A reads share this
handling with post-session capture. This does not blacklist models/protocols,
change battery or FF29 recovery, or apply direct GATT capability assumptions to
charger passthrough responses.

`FF02` and the corresponding advertisement bytes identify the protocol model,
not necessarily the marketing model printed on the brush. In the reconstructed
model map, `0x34` and `0x35` identify iO Series 4 and 5 respectively, while
`0x30`, `0x31`, `0x32` and the captured `0x36` report only the generic iO
Series family.

The length-gated `FF05` battery layout is:

| Offset | Encoding | Content |
| --- | --- | --- |
| `0` | unsigned byte | battery percentage |
| `1..2` | little-endian unsigned 16-bit | estimated brushing runtime remaining on the current charge, in seconds; `0xFFFF` means unavailable |
| `3..4` | little-endian unsigned 16-bit | battery voltage in millivolts |
| `5..6` | little-endian signed 16-bit | battery current in milliamperes; `-1` means unavailable |
| `7` | signed byte | battery temperature in degrees Celsius |

Protocol 6 introduced the remaining-runtime field. Protocol 8 extended the
payload with voltage, signed current and temperature. Older or differently
featured brushes can return a shorter payload, so fields are decoded only when
their bytes are present.

Protocol 6 can report zero for an unavailable runtime estimate. Other known
protocols can report a genuine zero. When FF05 arrives before the brush's
protocol is known, the percentage is published immediately and the zero runtime
is resolved when the protocol is identified. A shorter FF05 leaves the last
runtime estimate in place. An explicit unavailable runtime or current clears
that field. If a notification arrives while a read is pending, the read can
still supply fields the notification did not report.

For the Last session summary, each accepted FF05 voltage, current and temperature
carries its own UTC reception time. Both direct GATT and iO Sense passthrough
use the same decoder. Voltage must be 1–9999 mV and temperature must be
−40 through 125 °C. Zero or negative current is valid except for the −1 mA
sentinel. A missing or invalid field preserves its previous valid historical
value and timestamp. FF29 supplies session-end percentage only and cannot
refresh these timestamps. Home Assistant restores the pairs as historical
attributes independently of the session timestamp and live diagnostic entities.

`FF06` is the button characteristic, not pressure. Pressure is `FF0B`; its
first byte is `0` low, `1` normal or `2` high. A captured protocol-8/9 payload
also contains a timestamp, force, oscillation-angle word, drive-target word and
identifier.
Oral-B Live exposes the pressure state and, when the longer payload is
available, raw force as an attribute for both direct and charger-forwarded
`FF0B` values. A direct `FF06` read during hard brushing returned `00 00 00 00`;
that capture helped confirm that a constant zero there is a button state, not a
failed pressure sensor.

The recognized `FF0A` display-face values are:

| Value | Face |
| ---: | --- |
| `0` | off |
| `1` | standard |
| `2..11` | `special_2` through `special_11` |

Values through `special_10` were confirmed in captured charger-forwarded
reads. Raw `0` means that the display is off and is not a session verdict. Raw
`1` (`standard`) is the lowest, frowning result on the observed handles and is
retained as a valid completed-session verdict. Unknown future values remain
visible as their raw face number.

`FF08` is elapsed time for the active brushing session. It is unrelated to the
estimated battery runtime carried by `FF05`.

For the observed `FF09` representation, direct notifications and charger
passthrough both carry the zero-based pacer-sector value documented under
[Pacer numbering](#pacer-numbering). The sector is the brush's configured pacer
prompt, not a spatial measurement of where the brush is in the mouth. It
normally notifies only when the pacer advances at the intervals configured
through `FF26`; a short session can therefore report only one sector.

### Motion data and mouth-position inference

`FF0D` contains raw inertial samples, not a zone identifier. The normal
20-byte form carries four samples of `[uint16 timestamp, int8 x, int8 y,
int8 z]`. The captured Comino form carries two timestamped records with three
additional signed gyroscope axes per record and the marker bytes `10 80` at
offsets 18 and 19. In both the Comino `FF0D` form and `FF0E`, each record is
ordered as timestamp, gyroscope X/Y/Z, then motion X/Y/Z. `FF0E` is the
configurable direct dashboard stream used for batches of these calibrated
features.

The reconstructed direct-stream setup is a write to `FF21` followed by
notifications from `FF0E`:

```text
38 SESSION_HI SESSION_LO DIVIDER 00
```

The session identifier is big-endian and valid from `1` through `65535`.
Observed divider values are `0` for the full rate, `2` for half rate and `4`
for quarter rate. `38 00 00` cancels the stream. An `FF0E` notification is
`[status, record_count, records...]`, where each record is eight bytes:

```text
uint16_le timestamp, int8 gyro_x, int8 gyro_y, int8 gyro_z,
int8 motion_x, int8 motion_y, int8 motion_z
```

Reconstructed status values are `F0` invalid session, `01` first package,
`02` packages pending and `08` last package. These writable stream-control
details are retained for research only. The shipped integration does not start
the dashboard stream. The protocol 6 test uses a separate command on `FF21`.

The vendor app feeds 26-sample windows into its Comino GRU3/GRU6 classifier
and maps each result to one of 20 detailed labels, including upper/lower,
left/centre/right, inside/outside/onside and out of mouth. Local validation
reproduced the application's feature order, scaling, normalization, recurrent
topology, per-sample argmax and 26-sample majority vote.

Charger passthrough cannot forward `FF0E` notifications, but repeated `FF0D`
reads return two timestamped records newest-first. Interpolating the measured
gap between consecutive snapshots reconstructs a 25 Hz input timeline and
produced approximately one classified result per second in local testing. This
is validation evidence, not a claim that interpolated samples contain the same
information as a continuous direct stream.

The vendor model assets are proprietary and are not distributable with the
integration. Mouth-position inference therefore remains protocol research and
is not exposed as a Home Assistant entity. The public `sector` entity remains
`FF09`'s timed pacer, matching Home Assistant's built-in Oral-B integration and
Toothbrush Card. It must not be relabelled as physical mouth position.

On the tested direct connection, `FF29` changed within seconds of a completed
session and the latest record was anonymously readable without first issuing
an `FF21` control command. Charger passthrough has the separate post-session
availability constraint described under
[Availability after a session](#availability-after-a-session).

### Toothbrush advertisement

The toothbrush also uses manufacturer ID `0x00DC`. Its 11-byte manufacturer
value is:

| Offset | Content |
| --- | --- |
| `0` | brush protocol version |
| `1` | model identifier |
| `2` | firmware revision |
| `3` | state |
| `4` | pressure/status flags |
| `5..6` | brushing time as `[minutes, seconds]` |
| `7` | brushing mode |
| `8` | sector in bits 0–2; display face in bits 3–5 |
| `9` | seconds elapsed in the current sector |
| `10` | configured number of sectors |

Advertisements provide the passive fallback and are the data source used by
Home Assistant's built-in Oral-B integration. The brush stops broadcasting
while a client owns the toothbrush connection slot.

Oral-B Live subscribes by brush address with `connectable=False`, so
Home Assistant delivers changed advertisements from both scanner types.
During setup, cached advertisements can seed the displayed values without
starting a session or triggering a read. While direct GATT or the charger
bridge supplies live data, advertisements refresh identity and signal
strength and the live source owns the brushing state. Direct GATT lookups
and iO Sense discovery require a connection-capable route. [Issue #53](https://github.com/thomasgregg/oralb-ha/issues/53)

The low three bits of byte 10 provide a count hint. A fresh running frame can
replace a previous advertisement hint and use the new count immediately to
resolve byte 8's final-sector marker (low bits `7`). A zero hint or a count
smaller than the explicitly reported sector leaves the existing count in place.
Quiet frames can seed a missing count. A valid FF26 schedule takes priority
over count hints. A consistent FF09 count can replace an advertisement hint
or an older FF09 count. An empty FF26 schedule disables the FF09 count hint
because some firmware sends the maximum number of slots in that case. Before
FF26 is available, a count of eight is confirmed only when FF09 explicitly
reports sector eight.
[Issue #61](https://github.com/thomasgregg/oralb-ha/issues/61)

Byte 4 is a status bit field, not an enum. Bit 7 (`0x80`) indicates high
pressure, bit 2 (`0x04`) indicates the mode button and bit 3 (`0x08`) indicates
the power button. The remaining bits vary with other handle state. Button bits
do not change Oral-B Live's pressure reading: while brushing, bit 7 clear is
`normal` and bit 7 set is `high`. Advertisements have no distinct equivalent
of FF0B state `0` (`low`), so pressure remains `unknown` outside an active
session rather than turning an idle status byte into a brushing measurement.

The display face is decoded as `(payload[8] & 0x38) >> 3` and uses the same
numbering as `FF0A`: `0` is `off`, `1` is `standard` and `2..7` are
`special_2` through `special_7`. The three-bit advertisement field cannot
represent the additional values available through FF0A. The face remains
useful outside the running state because the brush advertises its session
result after brushing, while the low sector bits are decoded independently.

## iO Sense advertisement

The iO Sense advertises Procter & Gamble manufacturer ID `0x00DC`. Its
manufacturer value is 14 bytes:

| Offset | Content |
| --- | --- |
| `0` | charger protocol version |
| `1` | device type; `0xA2` identifies Stargate/iO Sense |
| `2..4` | firmware major, minor and patch |
| `5` | server-mode enum |
| `6..11` | advertised BLE MAC |
| `12` | body colour |
| `13` | connection/status bit field |

The status byte is decoded as:

| Bit | Meaning |
| ---: | --- |
| `0` | Wi-Fi connected |
| `1` | internet connected |
| `2` | cloud connected |
| `3` | brush connected |
| `4` | brush charging |
| `5` | touchpad active |
| `6` | brush paired |
| `7` | demo mode |

Advertisements provide availability and coarse connection state. They do not
contain timer, pressure, zone, score or completed-session data.

## iO Sense GATT transport

The charger service is:

`A0F03E00-5047-4D53-8208-4F72616C2D42`

| Characteristic | Role | Properties |
| --- | --- | --- |
| `A0F03C00` | command header and delimiter | write |
| `A0F03C01` | returned data | read, notify |
| `A0F03C02` | command payload | write |
| `A0F03C03` | command status | read, notify |

Protocol-2 command headers are `[operation, command]`:

| Operation | Byte |
| --- | ---: |
| GET | `0xC0` |
| POST | `0xC1` |
| EXECUTE | `0xC2` |

Returned data reverses those fields:

```text
[command, operation, payload...]
```

Status is `[command, operation, result]`; captured success uses `0x01`.
Payload writes are sent through `C02` and the transaction ends with `E0` on
`C00`.

## Charger command map

The integration implements the useful read-only subset of this reconstructed
command surface:

| ID | Command | Local value |
| ---: | --- | --- |
| `0x03` | device ID | charger identity text |
| `0x14` | Wi-Fi status | disabled/connecting/connected state |
| `0x15` | Wi-Fi RSSI | encoded signal strength, decoded to dBm |
| `0x16` | IoT status | cloud transport state |
| `0x1A` | internet type | Wi-Fi/cellular/Ethernet enum |
| `0x1B` | timezone | configured timezone text |
| `0x1E` | firmware version | semantic version |
| `0x1F` | uptime | seconds |
| `0x20` | free heap | bytes; diagnostic research only |
| `0x25` | hardware version | hardware revision |
| `0x26` | server mode | full/limited/Wi-Fi-only/AWS-only |
| `0x30` | clock brightness | percent |
| `0x31` | clock display mode | 12/24-hour setting |
| `0x33` | brush status | not connected/pre-run/idle/charging/run |
| `0x34` | brush connection policy | allowed/temporarily forbidden/forbidden |
| `0x36` | charger ring colour | RGB colour for the iO Sense ring/night light; separate from the handle's `FF2B` SmartRing colour |
| `0x37` | brush passthrough | forwarded brush-characteristic operation |
| `0x39` | brush data | paired-brush identity and firmware metadata |
| `0x3A` | session status | inactive/active-running/active-idle |
| `0x3B` | automatic update | enabled/disabled |
| `0x3D` | touchpad status | touch state |
| `0x3F` | date display mode | disabled/month-day/day-month |
| `0x42` | night-light mode | disabled/solid/breathing/rainbow/cool/custom |
| `0x44` | clock text | text currently shown by the charger |
| `0x46` | brush paired | boolean |

On the tested firmware, `SESSION_STATUS` sometimes remained `inactive` for an
entire genuine 77-second session while `BRUSH_STATUS` reported `pre_run`.
`BRUSH_STATUS` is therefore the live-session authority: `pre_run` and `run`
keep forwarding active, while `idle`, `charging` and `not_connected` end it.
The native session status remains a fallback when brush status is unavailable.
Selection-menu/pre-run observations remain provisional until the brush timer
advances or an explicit running state confirms real brushing. Static retained
timer values, menu visits and docking blips are discarded regardless of length,
so they cannot replace the latest real session. A ten-second elapsed-time
minimum remains as a secondary guard when a confirmed session has no usable
brush-timer duration.

Other reconstructed commands include provisioning credentials, Wi-Fi SSID
and security, OTA discovery, low-power mode, night-light schedules, custom
animations, demo mode, debug logging and system maintenance. Oral-B Live does
not request secret material or issue writes, EXECUTE operations, resets,
updates, flash erasure, data clearing, reboots or connection-policy changes.

### `BRUSH_DATA` (`0x39`)

The captured 64-byte value contains paired-brush metadata, including:

- brush MAC and device UUID;
- internal model/type and colour;
- display language;
- brush protocol, software, hardware, bootloader, media-content, memory-map,
  information-sector and second-controller versions.

After the charger's two-byte command header has been removed, the verified
payload offsets used by the integration are:

| Offset | Field |
| ---: | --- |
| `16` | model identifier |
| `39` | brush protocol version |
| `40` | software version |
| `41` | hardware version |
| `43` | bootloader version |
| `46` | media-content version |
| `47` | hardware-configuration version |
| `49` | memory-map version |
| `52` | information-sector version |
| `59` | second-controller version |

For an iO/Sonos brush, the Android app formats the user-visible handle firmware
as zero-padded `second-controller.software.media-content`. The captured values
`0`, `82` and `26` therefore appear as `00.82.26`. This is the app's composite
handle version, not a semantic-version interpretation of `FF02`'s single
software byte.

Despite its name, it is not brushing history. It contains no duration,
pressure distribution, zone times, score or session list. Oral-B Live uses the
brush MAC to associate a charger with the correct toothbrush config entry and
ignores chargers paired to other brushes.

### Charger discovery and connection ownership

Home Assistant can replay several cached iO Sense advertisements at entry
setup and suppress later broadcasts with the same payload. Oral-B Live
identifies one candidate at a time per bridge and retries skipped candidates
after a two-second delay. Failures such as missing proxy routes, GATT errors,
and missing or placeholder brush MACs use a per-address delay that starts at
15 seconds, doubles, applies ±20% jitter and is capped at five minutes.
Ordinary advertisement changes preserve the delay. Candidates that disappear
from Home Assistant's Bluetooth history wait for a new advertisement. If a
candidate loses its connectable route during identification, a reply or
failure from that attempt cannot affect a returning candidate.

A valid foreign brush MAC excludes that candidate until an observed pairing
change, a return after its connectable route disappears, or an integration
reload. On either change in discovery the bridge rechecks the identity
before applying charger state or forwarding brush values. The
integration publishes the verified charger's own advertisement and preserves
the charger entities associated with the brush's config entry. A live link
lost during brushing has a separate recovery policy of up to three attempts
with a five-second interval between attempts while the charger is reachable.
An advertisement that changes only unrelated fields leaves this recovery
pending.

When a verified charger reports `not_connected` during a confirmed run,
the bridge releases its live stream and uses the same retry budget during
the existing pause grace. The first interval includes time spent on stop
reads. A returning charger must provide two plausible, increasing `FF08`
values within three attempts. A continuing timer can resume the session.
A clear timer reset goes through the normal new-session checks. Docking,
a different owner or expiry prevents recovery against the old session.

Scanner history can expire while a verified GATT connection still carries
live data. That connection keeps its session and availability. If the link
also goes away, the charger is verified again when it returns, including
when the returning advertisement has the same payload.

The brush and charger bind notifications, timed release and response
handling to the client that started the work. Charger session decisions use
native status from the current connection. The initial probe reads
`BRUSH_STATUS` first so a stale active `SESSION_STATUS` cannot override a
fresh idle brush status. Charger status sensors keep their last sampled
values through an intentional idle disconnect.

During live polling, the bridge releases a connection after about 15 seconds
without a recognized brush or session status or a successful, nonempty
brush read. A status of `0xFF` or an unrecognized status byte completes
the request and preserves an active stream, but leaves the watchdog clock
unchanged. This allows a complete status-poll cycle of timeouts. If a route is still available, the bridge uses the existing
active retry budget. During active recovery, a connection must answer at
least one status probe before the bridge proceeds to its optional diagnostics
snapshot.

Each notification subscription has a five-second deadline. If a charger
subscription times out, the bridge cleans up its client and retries that
candidate through the normal queue. Direct mode reconnects after a mandatory
subscription timeout and continues setup when an optional subscription fails.
Each direct characteristic read has its own three-second deadline during
startup, quiet maintenance and display-face capture.

A direct startup read yields to a newer valid notification. Startup display
face, pressure and timer reads also belong to the brushing session in which
they started. A brief direct read completing after the charger takes over
cannot replace the charger's current values.

## Read-only brush passthrough (`0x37`)

A characteristic read is framed as three writes:

```text
C00: C1 37
C02: uuid_lsb uuid_msb 01 00
C00: E0
```

`0x01` is the brush-characteristic read operation and `0x00` is its zero-length
request body. For example, `08 FF 01 00` reads `FF08`.

A successful command status is:

```text
37 C1 01
```

The returned value is:

```text
37 C1 uuid_lsb uuid_msb operation success length data...
```

The tested firmware rejects a request containing several records but accepts
the same records as sequential commands. The implementation sends one
outstanding request on the current link. Native read replies must match the
command and GET operation. Passthrough replies must match the outer operation,
the read operation in the record and the short UUID. The bridge starts
accepting replies when it sends the `E0` delimiter. Only the first matching
reply completes the request or updates native charger state. Status replies
must contain their status byte.

Each production native GET or brush passthrough transaction has one 1.5-second
deadline after acquiring the shared request lock. The deadline covers every
Bluetooth write and the response wait together. A timeout or cancellation
clears the pending response state and releases the lock, allowing queued
post-session reads to continue. Time waiting to acquire the lock is outside
that transaction budget. Cancellation cannot retract commands already sent.
An identical late response that arrives after the next command's delimiter
remains indistinguishable because the protocol has no transaction IDs.
Debug logging includes native brush status and live `FF07`, `FF08` and
`FF09` replies with stream and cycle numbers. The bridge also logs
the skipped live `FF26` slot, elapsed request time, rejected replies, errors
and accepted timer corrections. Request time includes writes and the reply
wait. Redact Bluetooth addresses and personal information before sharing logs.

Passthrough succeeds only while the charger is connected to the brush. It does
not force the charger to establish that private connection.

## Confirmed brush characteristics through the charger

| UUID | Content | Captured result |
| --- | --- | --- |
| `FF04` | state | running state confirmed |
| `FF05` | battery diagnostics | percentage, estimated brushing runtime remaining on the current charge, voltage, signed current and temperature confirmed |
| `FF07` | brushing mode | live mode confirmed |
| `FF08` | timer | `[minutes, seconds]` confirmed live |
| `FF09` | pacer sector | zero-based interval ID, elapsed sector timer and configured count confirmed live |
| `FF0A` | brush display face/smiley | values through `special_10` confirmed |
| `FF0B` | pressure/drive | pressure state, timestamp, force and drive fields confirmed live |
| `FF0D` | motion | timestamped motion and gyroscope snapshots confirmed; local research tooling demonstrated the inference pipeline described above |
| `FF22` | brush real-time clock | confirmed |
| `FF25` | available modes | confirmed |
| `FF26` | per-sector pacer configuration | confirmed |
| `FF29` | retained latest-session summary | confirmed |
| `FF2B` | configured handle SmartRing LED drive levels | raw `#9BFF00` with fourth byte `0` confirmed post-session |
| `FF2D` | brush-head/refill remainder | days and brushing seconds confirmed |

The original 13-characteristic benchmark completed all reads sequentially in
one active charger-managed session. `FF2B` was confirmed later in a separate
post-session hardware test. Together they prove feature breadth, but the bridge
is polled request/response rather than a notification-rate stream.

The live bridge schedules `FF05` after the initial timer, mode, sector and
status checks on a normal start. It uses a 30-cycle repeat during sustained
brushing. See [live bridge timing](#live-bridge-timing) for exceptions.
When native state first changes to idle, `FF05` is the first passthrough
read, before the charger disconnect delay. This matters because tested charger
firmware stops forwarding brush reads shortly after it releases the private
brush connection. Home Assistant retains the last valid percentage across
restarts because a quiet, disconnected brush cannot provide a fresh `FF05`.

The production post-session sequence reads the transient `FF0A` result
immediately after the first `FF05` battery read, then attempts `FF2B` third.
Giving `FF0A` second priority improves result-face capture before the handle
display changes. Hardware testing confirmed that the iO Sense can forward the
handle SmartRing LED drive levels, but also showed that the request can miss the
charger's short forwarding window when left behind the slower session and
diagnostic reads or when the handle is docked. Keeping `FF2B` immediately after
`FF0A` preserves the toothbrush entity's raw value without adding another
request to the timing-sensitive one-second live loop.

### SmartRing LED drive levels

The first three `FF2B` bytes are the drive levels for the SmartRing's red,
green and blue LEDs. They are not screen-calibrated RGB values: unequal channel
levels are required to make the physical ring appear white. Oral-B Live keeps
the exact three device bytes as the sensor's `#RRGGBB` state and exposes the
fourth byte separately without assigning it a meaning. It does not apply a
display conversion.

Two tested iO handles returned the same drive levels for all six named colours:

| Name shown on handle | Raw `FF2B` | Display colour after measured correction |
| --- | --- | --- |
| White | `#44CF63` | `#FFFFFF` |
| Yellow | `#80FF00` | `#FFFF00` |
| Orange | `#FC7000` | `#FF8A00` |
| Blue | `#0F5BCC` | `#3870FF` |
| Turquoise | `#00FF3D` | `#00FF9D` |
| Pink | `#B2091A` | `#FF0B43` |

Using the raw white value as the per-channel calibration, a display-only
conversion is:

```text
display[channel] = min(255, round(raw[channel] * 255 / white[channel]))
white = [0x44, 0xCF, 0x63]
```

The other five named colours land at their expected hues using factors derived
only from white. That supports interpreting the values as LED drive levels,
but the calibration has not yet been verified across every iO model. Consumers
that display the colour may apply this correction once for confirmed Oral-B
values. Toothbrush Card already applies the correction when it uses the
ring colour as its accent. Keep the sensor state raw to avoid correcting
the same colour twice.

### Pressure payload

The first `FF0B` byte is the pressure state:

| Value | State |
| ---: | --- |
| `0` | low |
| `1` | normal |
| `2` | high |

The observed protocol-8/9 payload is length-gated and little-endian:

| Offset | Field | Encoding |
| --- | --- | --- |
| `0` | pressure state | unsigned byte |
| `1..2` | timestamp | unsigned 16-bit raw value |
| `3..4` | force | signed 16-bit raw value |
| `5..6` | oscillation angle | unsigned 16-bit raw value |
| `7..8` | drive target | unsigned 16-bit raw value |
| `9` | identifier | unsigned byte |

The integration exposes the captured force word as a Pressure attribute. It
also exposes the two drive words as disabled-by-default diagnostic sensors
named **Oscillation angle** (degrees) and **Drive target (raw)** (unitless).
Short negative force readings can occur while the motor settles at startup.
They remain visible in the live raw force attribute but are excluded from the
session average and maximum, which represent applied brushing force.
Their historical entity keys remain `motor_angle_raw` and `motor_target_raw` so
existing entity IDs, dashboards and automations do not break. Unitless angle
samples recorded by version 0.7.32 remain as their original raw values in
recorder history; new samples are recorded in degrees.

The first word is not handle orientation. On the tested brush it matches
published iO brush-head oscillation angles after division by 100: for example,
Daily Clean reports `2800` against a published `28°`, Sensitive reports `2000`
against `20°`, and Intense reports `3300` against `33°`. Gum Care's alternating
word and Whiten's varying word also match their published angle ranges. This is
strong evidence for a centidegree encoding. The integration divides the raw
word by 100 and exposes the result in degrees; the original word remains
available as the sensor's `raw` attribute.

The second word is related to the drive operating point, but its physical
meaning and unit remain unresolved. The reconstructed vendor model calls the
field a motor target; **Drive target (raw)** preserves that limited knowledge
without claiming it is speed, frequency or amplitude.

References:

- [Electric Teeth's mode measurements](https://www.electricteeth.com/uk/oral-b-cleaning-modes-explained/)
  list iO oscillation angles that closely match the captured first word after
  division by 100.
- [The iO development paper](https://pmc.ncbi.nlm.nih.gov/articles/PMC9379190/)
  explains that excessive pressure makes the variable-speed drive reduce the
  oscillation angle and operate in Sensitive mode.

#### Observed drive behaviour

Controlled captures on the tested protocol-8 iO Series 10 produced the
following pairs, shown as raw `oscillation angle / drive target`:

| Mode | Low or normal pressure | High pressure | Observed behaviour |
| --- | --- | --- | --- |
| Sensitive | `2000 / 3755` | `1600 / 2745` | fixed level, reduced again by pressure protection |
| Smart Adapt | `2000 / 3755` | `1600 / 2745` | one captured operating point; the adaptive mode may select other levels in other conditions |
| Daily Clean | `2800 / 5654` | `2000 / 3755` | fixed level with pressure reduction |
| Intense | `3300 / 6663` | `2000 / 3755` | highest captured fixed level with pressure reduction |
| Whiten | sampled `1165..3479 / 2353..7027` | sampled `1926..2264 / 3890..4573` | continuously modulated waveform; the ranges are approximately 1 Hz samples, not guaranteed extrema |
| Gum Care | alternates `1649 / 3330` and `2800 / 5654` | the same two captured pairs | deliberately pulsed waveform |
| Tongue Clean | `1600 / 3230` | not applicable in the capture | fixed low level; stopped automatically after about 30 seconds |

The steady modes show discrete drive operating points rather than a live
handle-orientation angle. Excessive pressure steps Sensitive, Daily Clean and Intense
down to a lower point. Whiten continuously varies both words, while Gum Care
alternates between two repeatable points. Tongue Clean kept pressure state `0`
(`low`) even while the force word increased and then stopped automatically, so
the normal three-state pressure feedback appears inactive in that mode.

The target word is related to, but not redundant with, the oscillation-angle
word. Tongue Clean and pressure-limited Sensitive can both report angle `1600`
while reporting different targets (`3230` and `2745`). The two words may encode
separate drive parameters, but only the first word currently has a strongly
supported physical interpretation.

At present these entities are useful for protocol research, comparing drive
waveforms between modes, confirming pressure-triggered drive reduction and
spotting model or firmware differences. They are not suitable for mouth
position, brushing score or automation control. Whiten and Gum Care can change
the values frequently, so enabling the diagnostics also creates relatively
dense recorder history.

### Pacer numbering

Direct toothbrush notifications and charger passthrough use the same `FF09`
presentation rules in the observed payloads. Pacer IDs are zero-based: raw `0`
is `sector_1`, raw `3` is `sector_4`, and `0xFF` denotes the configured last
sector. `0xF0` means that no sector is defined. The three-byte value is
`[sector, elapsed sector seconds, configured sector count]`. Oral-B Live
advances this pacer state locally from the `FF26` schedule between reads and
uses each valid `FF09` sector as a progress correction. For the configured
count, a decoded FF26 schedule takes precedence. An explicitly empty FF26 also
suppresses the FF09 count hint. Before FF26 is known, a consistent FF09 count
of 1–7 can replace a cached hint. A count of eight is accepted from FF09 once
the brush actually reports sector eight.

## Sustained polling benchmark

One real 150.065-second session requested raw timer, zone and pressure values
sequentially, with cycle starts paced to 1 Hz:

| Measurement | Result |
| --- | ---: |
| Complete cycles | 148 / 148 |
| Successful requests | 444 / 444 |
| Request errors | 0 |
| Full-cycle p50 | 992.603 ms |
| Full-cycle p95 | 1140.772 ms |
| Full-cycle maximum | 1347.251 ms |
| Maximum individual-field gap | 1347.987 ms |
| Timer p95 | 450.200 ms |
| Zone p95 | 450.361 ms |
| Pressure p95 | 420.541 ms |

The data remained fresh: timer advanced from 33 to 182 seconds, the maximum
observed timer step was two seconds, multiple zones appeared, all three
pressure states appeared, and force ranged from 720 to 3175.

Three raw fields do not all fit strictly inside every one-second cycle. The
derived two-read timings are:

| Tick | p50 | p95 | Maximum |
| --- | ---: | ---: | ---: |
| pressure + timer | 655.522 ms | 779.035 ms | 894.694 ms |
| pressure + zone | 662.129 ms | 808.012 ms | 899.585 ms |

### Live bridge timing

During live brushing, the bridge aims for one cycle per second. Each cycle
requests pressure (`FF0B`) and at most one auxiliary value. A slow pair of
requests stretches the cycle. Requests run one at a time and the bridge
never adds a third read to catch up. Motion (`FF0D`)
stays outside the live loop.

Cycle numbers start at zero after confirmation and any continuation reads.
Provisional polling does not consume startup slots.

| Reading | Scheduled cycles |
| --- | --- |
| Timer `FF08` | 0, 5, 9, 14 and 17 during startup |
| Mode `FF07` | 1 and 11, then 40 and every 30 cycles. An unconfirmed mode also gets 20 and 30 in each 30-cycle repeat. |
| Sector `FF09` | 2, 7, 10, 12 and 15 during startup |
| Native `BRUSH_STATUS` | 3 and every 5 cycles thereafter |
| Battery `FF05` | 4, then 34 and every 30 cycles |
| Pacer schedule `FF26` | After brushing |
| Brush-head remainder `FF2D` | 16 |

From cycle 19, timer and sector share the remaining slots in a repeating
30-cycle schedule. Mode is rechecked even after a valid first reply because
the handle can initially report the previous mode. On a normal start, an
absent first sector reply, a reply shorter than three bytes or a full
`0xF0` placeholder moves a sector retry to cycle 4, battery to 6 and the
pressure-only cycle to 12. A final-sector marker (`0xFF`) is valid. The retry
keeps pressure and status slots intact. On a reconnect that already
used timer attempts, battery and timer swap cycles 0 and 4 and the extra
sector retry is omitted. See [polling.py](../custom_components/oralb_live/polling.py).

The bridge requests pressure alone in cycle 6 (cycle 12 after an early
sector retry). It reads the pacer schedule (`FF26`) after brushing.
Without a known schedule, live `FF09` readings can still supply sector
and count, but local interpolation waits for a schedule.

In [issue #70](https://github.com/thomasgregg/oralb-ha/issues/70#issuecomment-7910819740),
one iO Sense handle showed an early timer drop in all seven sessions on
v0.7.50. With the live `FF26` read skipped on v0.7.51b1, the reporter saw
no drops in four sessions. The handle and bridge durations agreed within
two seconds. Read reliability also improved, so these observations support
deferring the request without establishing what triggered the resets.

A separate 1 Hz ticker advances the display between brush readings.

- If the brush timer advances but trails the display by up to two seconds,
  the display normally waits for it to catch up. A repeated positive reading
  after at least two seconds resets the display to that value and pauses
  estimates until the brush timer moves again.
- A missed motor status check limits estimates to five seconds beyond the
  last brush reading. Another missed check cannot extend the limit. A missed
  timer read alone does not impose this limit.
- While limited, a timer that advances more than two seconds less than the
  elapsed time and still trails the display can correct it immediately.
  Estimates then wait for timer progress or confirmation that the motor
  is running.

When a status reply ends a session, the final display estimate uses the
request start time and preserves any higher value already displayed.
The pause and summary windows still start when the reply arrives.
Display estimates never supply the stored duration.

The existing 1.5-second request deadline covers writes and reply together.
The live watchdog checks for 15 seconds without useful replies. The idle
disconnect delay remains 3 seconds. These limits do not delay publication
of a valid response.

Each live bridge pressure reading covers at most three polling intervals
(three seconds). A fresh reading renews that limit. The timer tick clears
stale pressure, and time accounting uses the same deadline even if the
tick runs late. If high and low pressure time together exceed the recorded
duration, both durations are unknown. This leaves the reading counts intact.

### Menu, pickup and docking

Handle state 8 starts a provisional menu. A newer verified charger
advertisement with charging bit `0x10`, native `BRUSH_STATUS=charging`,
forwarded `FF04=4` or a handle charging advertisement can resolve it.
Reads use the request start time so an old reply cannot clear a newer
menu. Neither `not_connected` nor `SESSION_STATUS=inactive` proves docking.
A verified transition from charging to connected without charging clears
a stale charging display. A subsequent `FF04=8` can restore the menu if
Home Assistant deduplicated the handle advertisement. A native charging
report can establish the dock timestamp even without a handle broadcast.
When a confirmed stream ends in idle, a charging report from the paired
charger can resolve that idle state too. A report sampled before the stop
cannot clear it. A newer handle state supersedes that idle observation.

The three-second idle delay starts after the initial post-session reads.
Active recovery after contact loss can release the connection sooner. A
pickup during those reads or the idle delay triggers a status check on the
verified client. The bridge finishes an in-flight request,
skips remaining optional stop reads and cancels release before checking
fresh status. Prior motor status cannot confirm this pickup. A quiet
reply releases the client. A pickup during connection cleanup can trigger
a new connection once cleanup finishes.

While `pre_run` remains provisional, fresh handle evidence can still start
or end a passive session. Once the bridge confirms brushing, it owns
live state. A menu or post-brushing summary (states 9 and 10) without
further evidence expires after 90 seconds. A verified charging report
sampled strictly after a summary immediately replaces it with charging.
Advancing direct timer notifications refresh that deadline. Expiry clears
the display without starting a sync or adding a session. A later verified
charging report can resolve the unknown state. A later summary with
matching elapsed time can still recover a missed start.

### Timer and sector validation

The two validators in [validation.py](../custom_components/oralb_live/validation.py)
keep separate evidence for each stream. A timer rollback or advance beyond
elapsed monotonic time plus five seconds needs corroboration. The next
reading must advance in step with elapsed time within two seconds of
tolerance. Identical high replies cannot confirm a jump. During this check
the display continues to tick and history keeps the last accepted time.

Two delayed readings can advance together. After accepting a forward jump,
the validator keeps the previous anchor for one more valid timer sample.
If that sample returns to the original progression within two seconds,
it corrects the display and the local duration immediately, even if the
motor stops before another reply arrives. Other rollbacks still require
corroboration. Neither check changes the polling schedule.

When the start is unknown, the first timer can legitimately be high. A
bad first reading may briefly appear until subsequent progress corrects it.

A dock and pickup can both fall between two running status replies. The
dock report may coincide with the last accepted timer sample. A final timer
reply can also arrive while docked. Two advancing lower readings after
pickup must pass the rollback check. The new timer must be more than five seconds below
the old one and within elapsed time since pickup plus five seconds. The
first session then closes at docking with its last accepted duration. The
new timer dates the second start. A continuing timer clears the edge pair.
Without both edges a rollback can still correct a stale clock.

A backward sector needs a second consistent observation. The reference is
the last accepted sector, even after a correction. An empty `0xF0` placeholder
cannot erase a confirmed sector. A count hint cannot contradict sectors
already seen, and a decoded `FF26` schedule retains priority. A held timer
or pending session decision never blocks a valid sector. Only observed
sectors contribute to the local history count. Missing an entire interval
can leave that count low until a matching `FF29` arrives.

## Retained session summary (`FF29`)

The verified protocol-7/8 payload is 21 bytes, little-endian:

| Offset | Field | Encoding |
| --- | --- | --- |
| `0..3` | session start on brush clock | seconds |
| `4..5` low 13 bits | session ID | integer |
| `4..5` high 3 bits | user ID | integer |
| `6..7` low 13 bits | target duration | seconds |
| `6..7` high 3 bits | number of sectors | integer |
| `8..9` | duration | seconds |
| `10..11` | high-pressure time | 100 ms units |
| `12..13` | low-pressure time | 100 ms units |
| `14` | average pressure | 100 mN units |
| `15` | maximum pressure | 100 mN units |
| `16` | high-pressure event count | integer |
| `17` | low-pressure event count | integer |
| `18` | power-on event count | integer |
| `19` | brushing mode | mode ID |
| `20` | battery at session end | percent |

The decoder registry assigns this layout to protocols 7 and 8 and retains the
integration's prior protocol-9 compatibility. Protocol-6 captures include 20- and
21-byte payloads. The same 21-byte payload has been read after different sessions,
so automatic decoding stays disabled. Unregistered
protocol versions keep the locally reconstructed session.

### Brush capabilities

`BrushIdentity` resolves protocol defaults and exact model, protocol and
firmware overrides in `protocol.py`. The decoder, battery runtime semantics,
diagnostic capture policy, manual selector and silent-link battery check
are independent. Unknown protocols get no retained decoder or selection.
A new firmware revision inherits only its protocol defaults. Both direct
and iO Sense recovery consult the same decoder. Direct-only exceptions
never authorize charger writes or extend the charger's idle window.

Service discovery, connection ownership, current state and administrator
confirmation remain runtime checks. Both advertisements and the connected
FF02 must agree on the exact identity for a selection. The presence of a
writable characteristic alone does not establish support.

### Protocol-6 captures

The [one-shot test](protocol-6-test.md) compares a baseline read with selected
records from model 50, firmware 107. Only its response uses the 21-byte
decoder. No selected bytes enter normal reconciliation. Direct reads on
other hardware and charger passthrough remain unchanged.

For protocol 6, direct-sync debug lines show
raw `FF29` and `FF22` with read timestamps, same-connection `FF05` when available,
and the last locally reconstructed session. Fresh `FF05` is applied independently.
By default, an incomplete record/clock pair remains eligible for a bounded retry.
On model 50, protocol 6, firmware 107, an unselected slot can stay stale.
A successful direct FF05 after the stop ends diagnostic retries for that
generation, even if the record is still settling. A failed connection or
battery read can still retry. Pause handling and session publication are
independent. If the motor resumes, the next stop requests a new refresh.
The first successful post-stop refresh can also sample a readable FF08.
This optional timer stays in memory for comparison only. It never advances
the live timer, changes a duration or selects a record.

If both advertisement histories were fresh at connection start and this
handle goes quiet, the coordinator verifies FF02 and idle FF04 before
FF05 and the optional FF08. Each gets up to three seconds, at most twelve
seconds total. A conflicting packet, loss of ownership, new stop or motor
start invalidates a pending timer read. This handle gets up to 45 seconds
to connect, then up to 20 seconds for reads if still advertising. Other
profiles keep the shared 20-second deadline.
Attempts still require recent, connectable observations in idle, charging or
one of the two summary states. `selection_menu` can be used while brushing and
therefore does not authorize a quiet read.

| Debug flag | Meaning |
| --- | --- |
| `changed=None` | No usable comparison. This includes the first usable FF29 after setup or reload, and an unusable current FF29. |
| `changed=False` | The usable FF29 bytes match the prior usable FF29 from this coordinator. |
| `changed=True` | The usable FF29 bytes differ from that prior read. |
| `complete_pair=True` | A non-placeholder record and clock were read. A complete pair can still return an older session. |

Enable Oral-B Live debug logging and get an `FF29`/`FF22` baseline before
brushing. Complete one full session in a different mode and note the start time,
duration, mode, verdict, sectors shown on the handle and battery before/after.
If you have a regular charger, leave the brush on it for about two minutes
following the session to give HA a quiet connection window after the cooldown.
Compare the baseline, the changed bytes and the handle observations before
inferring any field. If the read fails, capture the debug log from the stop
through the next two minutes.

### Session reconciliation

The brush clock can drift. The wall-clock start is calculated relative to a
compatible `FF22` sample from the same brush:

```text
wall_start = wall_time_at_rtc_read - (brush_rtc - session_timestamp)
```

The wall timestamp is stored with the RTC sample. A later charger request can
supply the clock for a pending record from the same verified association and
session generation. A pairing change discards the pending pair. Deferred
recovery carries the original generation so a late record cannot close a
newer session's recovery request.

The live stream constructs the local HA session. Once its logical stop is
finalized, a later `FF29` record is matched to it and refines it without
increasing `sessions_today` twice. When joining without an observed start,
the first valid bridge timer estimates the start relative to the read
time. A confirmed rollback also corrects the estimate. A resumed session
keeps its predecessor's start. For an unseen record, the nearest local
start within two minutes qualifies only if the two brushing intervals
overlap when both durations are known. Touching endpoints are separate.
The same check applies to stored observations after a reload. An older,
disjoint record can increase today's count while leaving the latest
summary and display face intact.
When an authoritative correction crosses local midnight, only the matching
session changes the current day's count. A duplicate record does not move it
again. Before a config entry reload, the coordinator publishes a stopped
session while the sensors can still save it for restoration.

A physical stop opens a 20-second pause window. Two advancing timer
samples can confirm continuation. A coherent reset, including one first
seen several seconds into a new bridge session, can establish a new session.
Merged fragments retain the original start, sectors and pressure summaries.
The interim display face is discarded. Display ticks never prove continuity
or add to the stored duration.

If the motor resumes inside the window, the bridge gives `FF08` up to
three early attempts alongside pressure. When the deadline falls during
those attempts, only history waits for the remaining attempts. Missing
replies consume the same budget. With insufficient evidence at expiry the
fragments can count separately. The bridge adds no sleep or extra request
to the cycle.

For direct and passive streams, the first stop is published on schedule.
If motor activity resumed before expiry, the existing two-minute recovery
window allows an advancing timer pair to reconnect that active fragment to
its counted predecessor. A restart after expiry gets no such extension.
There is no polling or additional sleep for this check.

A single `SummaryWindow` validates handle summaries while a bridge session
is pending and after publication. A summary must match the brush mode,
charger association and session, arrive within 40 seconds of the stop,
and be at most 15 seconds old. A new run, docking or a retained result
prevents an old summary from rewriting the session. Rejected summaries
cannot advance the pending duration through the general timer handler.

The last native timer anchors the total gain across repeated packets.
A confirmed quiet response bounds progress at request time, with one
second for rounding. After `not_connected`, the summary sample time
bounds possible progress. Gains over five seconds require positive
`BRUSH_STATUS=run` samples after the timer reading, with no gap longer
than the 15-second watchdog up to that bound. An unrelated charger reply
or a display tick cannot prove continued brushing. A matching stored
record can still refine the same row, including a downward correction,
without changing its assignment or counting another session.

After a missed stop, a confirmed session can end at the last motor sample
when the brush goes unavailable beyond the pause grace and no live owner
remains. This applies to direct notifications and scanner fallback. If
availability never changes, a near-zero timer followed by forward progress
after a gap can identify the next session. For menu-only
advertisements, sector samples count after the brush timer confirms movement.

If a summary advertisement (state 9 or 10) first confirms brushing after
a provisional selection menu, the local record takes the brushing mode
from that summary. This also applies when the timer recovers an expired
menu. A confirmed run keeps its observed mode. Idle, charging, off,
settings and unknown values cannot supply a replacement through this path.
See the [iO 10 Tongue Clean captures](smiley-hardware-validation.md#december-2026-tongue-clean-tests).

`FF29` belongs to the brush and retains its latest summary. It is not a dump
of a charger queue and does not contain per-second pressure distribution or
per-zone pressure time. It also has no display-face field, so Oral-B Live keeps
a transient result delivered by the ending advertisement, direct `FF0A`
notification/read or charger-forwarded `FF0A` with the matching Home Assistant
session record. `off` leaves the result unset and `standard` is the lowest valid
verdict. A face from an active advertisement immediately before the stop can
supply a provisional result. A valid face from the quiet state for that same
session can replace it within the capture window. A later menu wake cannot
replace a confirmed result.

### Stored session history

The [Get sessions action](../README.md#get-completed-sessions) reads the
local history for one loaded brush. It accepts an enabled Oral-B Live
sensor on the handle, including **Session history**. Charger sensors are
excluded. For user calls, Home Assistant checks read access to the selected
sensor and to **Last session** when registered.

The store keeps completed sessions by UTC start time for up to 30 days.
A saved handle record can replace a matching observation. The private
record identity prevents duplicate entries and stays out of the action
response. **Sessions today** counts by local start date. A corrected start
can move a session across midnight and change that count.

Every row has a random, opaque `session_uid`, including observations without
a handle record and sessions migrated from earlier releases. Use this ID
with the same brush in [Assign session](../README.md#assign-a-session-to-a-person).
The handle's `session_id` and the mutable `started_at` cannot identify a row
reliably. Resuming a session or matching it to a retained record preserves
its ID and assignment. Unknown, expired and wrong-brush IDs fail.

For user calls, `oralb_live.assign_session` requires read and control access
to the selected sensor and **Last session** when registered. Setting a
person also requires read access to that enabled person entity. Omit
`person` or send an empty string or `null` to clear. The integration stores
the entity registry entry ID locally and resolves it for each caller.
An unassigned, deleted, disabled or unreadable person is omitted from the
response. All sessions remain in order. Entity renames follow the same
entry, and a new person reusing a deleted entity name inherits no sessions.

The `session_history` diagnostic sensor reports the unfiltered count.
Its `updated_at` attribute starts at `null` for a new history and changes
when the public data changes, including assignments, corrections and expiry.
Repeating the same assignment leaves the timestamp unchanged. A replay
or a change to the private identity alone does not trigger a refresh.
The sensor schedules expiry even while the brush sleeps. Recorder can
record the count but excludes the timestamp. Removing the brush entry
removes its local list independently of Recorder.

### Availability after a session

`SESSION_STATUS=inactive` alone cannot establish that the handle has
disconnected. Once the charger releases the private connection, passthrough
reads fail. Cached `BRUSH_DATA` cannot reconnect the brush. If the charger
cannot retrieve the completed `FF29` at the stop, Oral-B Live keeps its
local summary and can retry on a subsequent charger-managed connection.

For a supported protocol and a pending bridge session, the normal stop
reads still start with battery and display face. When the stored record
or clock is missing, invalid or from a previous session, a connected
bridge can retry `FF29` and `FF22` once. The retry starts one second into
the existing three-second idle delay. It checks the client, association,
stream and pending session before using either reply. A pickup interrupts
the retry. An incomplete pair cannot overwrite the original pair.
This adds no periodic poll or dedicated connection. A reload allows an
already received record to finish updating the history before sensors unload.

## Charger-native diagnostics

Confirmed local charger reads include:

- firmware and hardware versions, uptime and free heap;
- Wi-Fi, internet and cloud transport state plus RSSI;
- current clock text, timezone and 12/24-hour mode;
- date-display format, clock brightness, night-light mode and ring colour;
- update settings, touchpad state and brush connection policy;
- paired, connected, charging, brush-status and session-status values.

`CLOCK_TEXT` returns the displayed time. `DATE_SHOW_MODE` is the display-format
setting; no read command returning a complete calendar date has been found.

## Internal queue and Wi-Fi findings

The charger can retain richer session objects for its normal upload path, but
no local command for enumerating that durable queue was found.

A controlled internet-blocked session established that:

- the charger continues normal retry/backoff behaviour while offline;
- its working-data-size value is a fixed buffer capacity, not queue occupancy;
- free-heap changes reflect the live working set, not durable session count;
- no completed-session object appears on the BLE notification channel;
- the brush's `FF29` record remains recoverable locally on its next managed
  connection.

On the LAN, the charger behaves as an outbound client. A targeted scan found
no listening HTTP, HTTPS, SSH, MQTT or common embedded-management service.
Captured traffic was outbound encrypted TLS/MQTT-style traffic plus normal
DNS/NTP maintenance. There was no charger-to-LAN application stream or inbound
local API.

The normal vendor route appears to use mutual TLS for outbound upload and an
authenticated cloud API for app retrieval. Oral-B Live deliberately does not
intercept, redirect or depend on that route.

Public charger firmware containers are encrypted, have near-uniform entropy
and expose no useful plaintext protocol strings. Simple key derivations from
public discovery metadata did not produce a valid image. Firmware decryption,
hardware extraction, MQTT redirection and certificate replacement are outside
the integration's runtime design.

## Safety boundary

The charger firmware is timing-sensitive. A controlled same-value brightness
write showed that a success status can acknowledge transport before a setting
is applied as intended. The value was restored during research. Charger write support
is not part of the Home Assistant integration. A separate guarded
[maintainer-only night-light tester](../tools/README.md#io-sense-night-light-tester)
preserves the two audited write experiments, requires an explicit `--apply`
flag and verifies changes by reading them back.

For that reason the iO Sense bridge:

- emits GET commands and read-only brush passthrough records only;
- serialises every request and waits for the matching response;
- never sends charger configuration or brush-configuration writes;
- never requests or modifies provisioning credentials;
- never performs reset, update, erase, reboot, clear-data or low-power
  commands.

## Entity attributes

Use the names below in Home Assistant templates and dashboards. A missing
attribute or `null` means the value is unknown. Keep a measured zero when
filtering or calculating totals. Sensor names follow the [entity list](../README.md#entities).

### Last session

The state is the start time of the latest completed session. A later
[handle record](#session-reconciliation) can correct the same session.
For a list of sessions, use [Get sessions](../README.md#get-completed-sessions).

| Last session attribute | Meaning and availability |
| --- | --- |
| `duration_seconds`, `target_duration_seconds` | Actual brushing time and configured routine length in seconds. The target can be unknown even when the duration is known. |
| `mode` | Brushing mode for this session. |
| `display_face`, `display_face_source` | Result face and the source that supplied it. Both can be unknown if the result was missed. |
| `display_face_current` | True when a face was captured and no new brushing has started. Starting or resuming brushing sets it to false without clearing the saved result. |
| `quadrants_covered` | Number of distinct timed sectors observed. A handle record can supply the configured count when observations are missing. This does not measure mouth coverage. |
| `high_pressure_events`, `low_pressure_events` | Count of times pressure became high or low, or the counts reported by the handle. |
| `high_pressure_seconds`, `low_pressure_seconds` | Time spent brushing too hard and too lightly, respectively, in seconds to one decimal place. Without samples or a handle record both are unknown. Passive advertisements cannot distinguish low from normal pressure. |
| `pressure_seconds` | Compatibility alias for `high_pressure_seconds`. [Toothbrush Card](#toothbrush-card-entity-mapping) reads this name for its recap. It excludes low-pressure time. |
| `average_pressure_millinewtons`, `maximum_pressure_millinewtons` | Mean and peak force in mN from nonnegative force samples or a handle record. Pressure states alone cannot supply force. |
| `battery_percent_at_end` | Battery percentage at the end of this session, when known. |
| `session_id` | Handle's session number, which can be missing on a locally observed session. |
| `source` | Source of the summary (`advertisement`, `direct_brush`, `charger_bridge` or `retained_session`). The face may come from a different source. |

Use `high_pressure_seconds` in new templates and automations. Both names
read the same measurement, including `0`, `null` and later corrections.
On restart, Oral-B Live restores `high_pressure_seconds` first and falls
back to `pressure_seconds` only if the primary key is absent, as in v0.8.0.

The following readings on **Last session** update independently, even
before the first session and with their individual sensors disabled.
Each pair appears after the first valid reading and can be older or newer
than the session. See [battery attributes](../README.md#last-session-battery-attributes).

| Reading | Unit | Received at (UTC) |
| --- | --- | --- |
| `battery_voltage` | V | `battery_voltage_read_at` |
| `battery_current` | signed mA | `battery_current_read_at` |
| `battery_temperature` | °C | `battery_temperature_read_at` |

### Session counts and history

| Sensor | Attribute | Meaning |
| --- | --- | --- |
| Sessions today | `count_date` | Local calendar date of the count (`YYYY-MM-DD`), based on session starts. |
| Session history | `updated_at` | UTC time of the last change to the public list, initially `null`. Corrections can change it without changing the count. Recorder excludes this attribute. |

Each row from `oralb_live.get_sessions` uses its own field names.

| History field | Corresponding value for the same session |
| --- | --- |
| `session_uid` | Stable ID for this session on this brush |
| `person` | Optional current Home Assistant person entity ID, such as `person.alex` |
| `started_at` | **Last session** state, expressed as an ISO 8601 timestamp in UTC |
| `duration` | `duration_seconds` |
| `routine_length` | `target_duration_seconds` |
| `pressure_seconds` | `high_pressure_seconds` on **Last session**. A session with 15 seconds of low pressure and no high pressure returns `0` when measured. Missing pressure data returns `null`. |

### Live readings and device details

After a restart, **Mode**, **Pacer sector count**, **Target duration** and
**Battery time remaining** can show [assumed values](#what-survives-a-reload)
until the handle confirms or clears them. A new battery percentage alone
does not confirm the remaining runtime.

| Sensor | Attributes | Meaning and availability |
| --- | --- | --- |
| Toothbrush state | `brushing_active` | Live timer and pressure feedback apply while running, including a confirmed passive session in `selection_menu`. Ignore retained values marked `assumed_state`. |
| Toothbrush state | `connection_mode`, `live_connection`, `data_source` | Configured mode (`live` or `charger_priority`), live connection flag and source of the current data. |
| Toothbrush state | `charger_address`, `charger_bridge_latency_ms`, `rssi` | Matched charger address, bridge latency in ms when available and brush signal strength in dBm. |
| Toothbrush state | `state_raw`, `mode_raw` | Numeric state and mode codes. |
| Toothbrush state | `model`, `model_id`, `protocol_version` | Model name, numeric model ID and BLE protocol version when identified. |
| Toothbrush state | `firmware_revision`, `firmware_version`, `second_controller_version`, `media_content_version` | Version details as reported by the handle. Support varies by model. |
| Mode | `mode_raw`, `available_modes`, `available_modes_raw` | Current mode code, list of mode names and matching codes. The list requires a supported mode read. |
| Pacer sector count and Target duration | `sector_times_seconds`, `target_duration_seconds` | Ordered list of interval lengths and their total in seconds. A sector count alone does not establish a schedule. |
| Pacer sector | `sector_raw`, `sector_timer_seconds` | [Sector code](#pacer-numbering) and elapsed seconds in the current interval. |
| Pacer sector | `measurement_type`, `sector_semantics`, `supports_revisits` | Both labels are `timed_pacer`. The revisit flag is `false` because intervals advance in order. |
| Pressure | `force`, `raw`, `source` | Signed [force word](#pressure-payload) when present, hexadecimal sample and transport. Advertisements supply no force word. |
| Oscillation angle | `raw` | Hundredths of a degree before conversion to degrees. This diagnostic is disabled by default. |
| Smiley | `smiley_raw`, `source` | Live face code and transport. The live face can change after the session ends. |
| SmartRing color | `fourth_byte` | Additional byte from the [handle colour reading](#smartring-led-drive-levels), separate from the RGB channels. |
| Battery | `last_read`, `source` | Time of the sample and its source. For a retained result, the time is the estimated session end or unknown without a usable brush clock. |
| Brush head remaining and Brush head brushing time remaining | `refill_state`, `refill_state_raw`, `brushing_time_remaining_seconds` | Brush-head status, its numeric code and remaining active use in seconds. The two sensors show days and hours respectively. Both are disabled by default. |

### iO Sense charger state

The matched charger's read-only **State** sensor exposes these details
as they become available. The charger and handle have separate devices.

| Attributes | Meaning |
| --- | --- |
| `address`, `mac`, `rssi` | Charger address, reported MAC address and signal strength in dBm. |
| `firmware`, `hardware_version`, `body_color` | Charger firmware, hardware revision and housing colour. |
| `server_mode`, `internet_connected`, `cloud_connected` | Charger server mode and connectivity flags. Oral-B Live operates locally. |
| `brush_connected`, `brush_charging`, `brush_paired` | Connection, charging and pairing flags for the handle. |
| `bridge_connected`, `last_response_latency_ms` | Bridge connection flag and most recent response latency in ms. |

## Implementation mapping

| Component | Responsibility |
| --- | --- |
| `config_flow.py` and `__init__.py` | brush discovery, connection option, entry setup, reload and publication of a pending stop before sensor removal |
| `charger_protocol.py` | charger packet encoding and decoding, native status interpretation and motor confirmation |
| `client_cleanup.py` | per-client disconnect tasks and cleanup before reconnect or unload |
| `availability.py` | availability and assumed-state rules for retained readings |
| `charger.py` | pairing, connection ownership, serial requests and charger diagnostics |
| `polling.py` | startup, reconnect and steady live read order |
| `validation.py` | independent timer and sector checks for each bridge stream |
| `tests/test_bridge_timing.py` | proxy latency, read budgets, dropped replies, docking and pause boundaries |
| `protocol.py` | brush capabilities and pure payload decoders including exact `FF29` and zero-based `FF09` pacer sectors |
| `coordinator.py` | source selection, live state, timer/pacer extrapolation, sampled pressure tracking and retained-session reconciliation |
| `history.py` | per-brush summaries, matching by identity, retention and change notifications |
| `services.py` | history queries, assignments, permission checks and the explicit protocol 6 action |
| `protocol6_probe.py` | bounded slot selection and diagnostic results for the tested handle |
| `tests/test_session_history.py` | history correction, reload, service responses, date boundaries and sensor expiry |
| `sensor.py` | push updates, restored readings and separate brush and matched charger devices |
| `tests/test_iosense_state.py` | provisional menus, docking, rapid restarts and unknown charger status |
| `tests/test_session_boundaries.py` | pickup during release, pause deadlines, late joins and missed stops |
| `tests/test_session_reconciliation.py` | retained-record matching, replay protection and reloads |
| `tests/test_protocol.py` | captured-packet regression tests with no Home Assistant dependency |
| `tools/iosense_probe.py` | standalone read-only advertisement, GATT and identity capture |
| `tools/iosense_night_light.py` | guarded maintainer-only tester for two audited charger settings |

### Oral-B Live card

The [built-in card](../README.md#oral-b-live-card) uses the selected
toothbrush’s entities in either connection mode. **Compact** replaces
the battery level with elapsed time during brushing. **Full** shows the
timer separately and uses **Last session** for the recap.

Between sessions, **Full** shows two reminders when the readings are available.

- **Low battery** appears at 20% or less unless the brush is charging.
- **Brush head replacement** appears with seven days or less remaining.
  On supported handles, enable **Brush head remaining** on the toothbrush
  device. This sensor is disabled by default.
  Postponing the reminder on the handle hides it on the card too.
  Once the days are used up, the card shows the remaining brushing time.

The smiley comes from `display_face` on **Last session** and stays until the
next session starts. The card draws only the codes matched with a real
handle. `special_6` is a smile after Tongue Clean and star eyes after other
modes, so it needs a known mode. `special_9` is known only after Tongue Clean.
Without a result, or with a code nobody has matched yet, there is no smiley. See the
[display-face validation](smiley-hardware-validation.md).

**Full** places the face between the ends of the pacer ring. **Compact**
places it beside the battery and hides it at widths of 210 px or less.
Both layouts respect `display_face_current` across pauses and restarts.
A late face can still appear after the session is saved. Turning off
**Show last session smiley** affects only that card.

The history chart reads [stored sessions](#stored-session-history).
An outlined bar marks a session shorter than its recorded target.
When the target is unknown, the card shows the duration without rating
the session. Switching to **Compact** preserves the history settings.

### Toothbrush Card entity mapping

[Toothbrush Card](../README.md#toothbrush-card) finds the handle by the
`toothbrush_state` translation key on the `oralb_live` device. It looks up
readings on that device even when iO Sense supplies the data. The keys
below are entity registry translation keys, independent of the entity ID
or the name shown in Home Assistant.

| Card reading | Oral-B Live source |
| --- | --- |
| State | `toothbrush_state` |
| Elapsed time | `brushing_time` (duration sensor) |
| Highlighted interval | `sector` (timed pacer) |
| Interval count and timing | `number_of_sectors` and its `sector_times_seconds` attribute |
| Live pressure | `pressure` |
| Mode | `mode` |
| Battery percentage | Sensor with the `battery` device class |
| Brush-head days left | `refill_days` → `brush_head` (calendar days) |
| Brush-head time left | `refill_brushing_time` → `head_time` (hours of active brushing) |
| Routine target | `routine_length` (seconds) |
| Session recap | `last_session` gives the start time. Duration comes from its `duration_seconds` attribute or `last_session_duration`. |
| High-pressure time | The card reads `pressure_seconds` in both places. On `last_session` it aliases `high_pressure_seconds`. In the [history response](#session-counts-and-history) it is the only high-pressure field. |
| Display face | `last_session` attribute `display_face` or the live `smiley` reading |
| Accent colour | `ring_color` supplies [raw SmartRing LED drive levels](#smartring-led-drive-levels) when no accent is configured. |

For a recap, read `mode`, `target_duration_seconds`, `session_id` and
`source` from [Last session](#last-session) when available. A late
handle report can correct `pressure_seconds` on the same session. Treat
`0` as a measured value and `null` as unknown.

For a stalled highlight, compare `sector_raw` on **Pacer sector** with
`sector_times_seconds` on **Pacer sector count**. Include the card version,
sector setting and `data_source` on **Toothbrush state** in a report.

A card can reconstruct history from Home Assistant Recorder. For direct
access to [stored sessions](#stored-session-history), use
[`oralb_live.get_sessions`](../README.md#get-completed-sessions). Watch
both the `session_history` count and its `updated_at` attribute. A late
handle report can correct a duration without changing the count.
