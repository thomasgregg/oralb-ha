# Running the test suite

CI runs the complete suite once on the latest stable Home Assistant Core.
It reads the [stable channel](https://version.home-assistant.io/stable.json)
on every run and installs that exact Core version with the dependency
constraints from the matching Core tag. A regression test compares the
installed Bleak and habluetooth versions with Core's Bluetooth manifest.
If the runner's Python version cannot run Core, the job fails. See the
[installation requirements](../README.md#requirements) for the minimum
Core version that Oral-B Live supports.

For a local run, use Python 3.14 (at least 3.14.2) and the same stable
Core release as CI. To reproduce a previous run, use the Core version
printed in its installation step.

```bash
python3.14 -m venv .venv-test
version=$(curl -fsSL https://version.home-assistant.io/stable.json | .venv-test/bin/python -c 'import json, sys; print(json.load(sys.stdin)["homeassistant"]["default"])')
.venv-test/bin/python -m pip install --upgrade -r requirements-test.txt "homeassistant==$version" \
  --constraint "https://raw.githubusercontent.com/home-assistant/core/$version/homeassistant/package_constraints.txt"
.venv-test/bin/python -m pip check
.venv-test/bin/python -m pytest
```

The tests use simulated Bluetooth devices and proxy slots. Missing Home
Assistant dependencies fail test collection so coordinator and session
tests cannot silently disappear from the results.

## Oral-B Live card

```bash
.venv-test/bin/python -m pytest tests/test_card.py -q
CHROME_BIN=google-chrome node --test tests/card.test.mjs
```

The Python tests simulate direct and iO Sense sessions, including a restart
during a pause and a late face notification. The JavaScript tests cover
session transitions and missing readings. The browser test renders both
layouts in five languages at 12 widths from 150 to 540 px and exercises
the editor and tap targets. Outside CI, omitting `CHROME_BIN` skips that test.

## Issue 63: sensor restoration

```bash
.venv-test/bin/python -m pytest tests/test_sensor_restart.py -q
```

The tests save and reload Home Assistant's restore state across independent
instances. They cover native and legacy display units, restart with two
brushes, repeated restarts while asleep, updates during sensor setup, and
explicit clears. Simulated Bluetooth frames exercise late protocol discovery,
battery packets without runtime, and fresh pacer observations versus cached
advertisements. The live electrical entities use current-run data.

The same suite covers issue #68 through direct notifications and iO Sense
passthrough. It checks per-field timestamps, zero and signed samples, a
short packet, invalid fields, two independent brushes, repeated restarts
before the first session, and a delayed FF05 read racing with a newer value.
Malformed saved values and dates are isolated to the affected attribute.
Session duration and smiley use their existing attributes on the same entity.

## Issues 53 and 61: passive Bluetooth scanner updates and pacer counts

Run the advertisement callback tests with:

```bash
.venv-test/bin/python -m pytest tests/test_advertisement_callbacks.py -q
```

The tests feed advertisements through Home Assistant's Bluetooth manager.
They cover cached setup, passive and mixed scanner sources, session tracking,
live GATT priority, and charger reachability. Pacer regressions cover running
counts replacing cached or older hints, a missed sector transition, quiet
frames, missing and inconsistent counts, and precedence for FF26 and FF09.
Bluetooth transport is simulated.

## Completed sessions and dashboard refresh

```bash
.venv-test/bin/python -m pytest tests/test_session_history.py -q
```

These tests exercise [Get sessions](../README.md#get-completed-sessions)
with real Home Assistant service registration and local storage. They cover
an older observation corrected after reload, replay protection, unavailable
pressure data, date filters across the repeated autumn hour, and expiry.
Check that a corrected duration changes `updated_at` even if the session
count stays the same. Replaying identical public data must leave it unchanged.

## Charger transaction deadlines

`test_charger_request_deadlines.py` covers stalled writes, a shared
write/response budget, queued post-session reads, cancellation, response
cleanup and late unrelated responses. The
1.5-second transaction budget starts after acquiring the shared request lock.

```bash
.venv-test/bin/python -m pytest tests/test_charger_request_deadlines.py -q
```

## Issue 58 and BLE connection ownership

```bash
.venv-test/bin/python -m pytest tests/test_charger_discovery_retry.py tests/test_connection_ownership.py -q
```

The restart regression replays two cached charger advertisements through
Home Assistant's Bluetooth manager, shares a simulated proxy slot, and
uses 850 ms charger responses. The charger frames stay unchanged and the
handle advertises only selection menu. Both bridges identify their charger,
and timer, pacer, pressure and battery update through the correct charger.

Other cases cover transient Bluetooth failures, independent retry timing and
the hard cap, a disappearing route, serialization with eager tasks, foreign
and placeholder identities, re-pairing during and after discovery, and
shutdown. The three-charger contention matrix covers every replay order, one
or two shared proxy slots, and 850 ms or 1.4-second replies. One route recovers
without a new advertisement.

The ownership tests cover old callbacks, queued requests, idle release and
diagnostic retention, contradictory native status, loss during live reads,
late startup samples across brushing sessions, source handoffs, deferred
session recovery and the valid later-clock case. The tests run the production
state machines over virtual deadlines and simulated BLE transport.

Connected-route tests expire Home Assistant's scanner history during a
working link and exercise re-verification on an identical returning frame.
Discovery also checks a returning previously foreign charger, an identity
read interrupted by route loss and a stale timeout after the same address
returns. Request tests reject early, unrelated and duplicate replies while
accepting a valid notification during the delimiter write itself. An empty
status frame leaves the request open for a valid status byte.
Slow-reconnect cases check that continuing timers count once, a reset counts
as a new session, and normal battery reads still run after timer recovery.
They include 1.4-second responses and a lost first timer reply.
Live transport cases cover short and persistent silence, failed passthrough
with or without native status, and silent initial probes and reconnects.
Recovery checks that the displayed timer does not inflate the saved duration
or prevent a genuine continuation from counting once.

Setup-deadline cases stall each charger notification subscription and check
both the next queued charger and the failing candidate's retry. Direct-mode
cases cover mandatory and optional subscription timeouts and a stalled first
startup read. A slow, responsive charger can still finish both subscriptions
under their individual deadlines.

## Issue 39: battery refresh regression coverage

`test_battery_refresh.py` was added before the production fix, with 21 failing
bug reproductions. The fix and subsequent review now satisfy those cases and
the additional connection, retry and timestamp checks. No cases are skipped or
marked as expected failures. Run the focused cases with:

```bash
.venv-test/bin/python -m pytest tests/test_battery_refresh.py
```

The tests use Home Assistant's Bluetooth manager for callback replay and
unchanged-advertisement filtering. A simulated clock advances real coordinator
tasks through the normal 20-second pause grace, 30-second record delay,
60-second connection cooldown and six-hour maintenance interval. It does not
replace the session tracker or sync scheduler, or globally change asyncio's
clock. Transport and storage are faked; no physical Bluetooth connection is made.

Coverage includes both summary states and the complete off-dock sequence;
idle/charging and direct-mode compatibility; confirmed brushing in selection
menu; charger ownership and scanner connectability; unchanged-payload retries;
sleep, contention, changes while waiting for the connection lock, unload,
cancelled reads, service-cache recovery and stalled-read deadlines;
current versus retained battery;
empty/invalid status and genuine zero percent; protocol 6/7/8 and unknown-record
compatibility; optional-read failures; restoration races; and normal-grace
pause/resume and consecutive-session accounting. Retries enforce the same
60-second minimum interval as the first connection. Quiet history expires
after 15 seconds; each maintenance read has a three-second deadline and the
default connection attempt has a 20-second deadline, with a separate bounded
three-second disconnect. These bounds do not apply to the direct mode's ongoing
notification connection.

An existing session-record test now expects an unknown battery measurement
time when RTC is missing. The retained percentage remains useful, but reading
it again must not invent fresh metadata or overwrite a newer current sample.

The ten-second prompt-refresh assertion is a software scheduling contract with
instant fake transport, not a hardware latency guarantee. These tests do not
establish Bluetooth connection timing, phone/charger contention behavior, or
whether all firmware provides FF05 in its summary window. Hardware validation
remains required. Broader FF29 identity, RTC and asynchronous generation races
are separate session-recovery work; the battery fix must not bring record
application forward merely to make a battery test pass.

## Issue 38: passive sessions and protocol-6 captures

The tests in `test_battery_refresh.py` also exercise missed passive stops,
a lone stale timer sample versus a coherent new timer, and a menu wake during
pause grace. They reproduce a short session with pre-run sectors and a face
that changes at the quiet-state transition. Capture tests verify that an absent
clock or a placeholder record keeps the retry pending, FF05 still publishes,
and debug logs distinguish an incomplete pair, a timed-out stage and a stale
quiet window. These tests simulate Bluetooth transport.

`test_handle_capabilities.py` checks the protocol defaults, the exact model 50
firmware 107 exception, 45-second connection boundary, early and settled
battery reads, retry status, timer loss during a read, pause and resume,
and a lift and redock before manual comparison. Sensor tests exercise
sleeping brushes and inactive direct mode in Home Assistant.
`test_protocol6_probe.py` covers the optional FF08 comparison, pressure totals,
identity changes, explicit confirmation and interrupted scans. The timer's
meaning after stopping still needs confirmation on the physical handle.

## Issue 49: disconnected client cleanup

`test_disconnect_cleanup.py` began with eight cases for brush and iO Sense
charger lifecycles: six failed before the production fix and the two
connected-client controls passed. All 37 cases now pass, without skips or
expected-failure markers.

```bash
.venv-test/bin/python -m pytest tests/test_disconnect_cleanup.py -q
```

Coverage includes explicit cleanup after remote loss, remote-disconnect
callbacks, stale-client replacement, waiting for in-flight cleanup before
reconnect, late and duplicate callbacks, repeated remote losses, callback
handoff from another thread, intentional disconnect without reconnect,
cancellation during cleanup or connection setup, unload while cleanup is
pending, cleanup errors, connections returned after remote loss or shutdown,
eager Home Assistant task creation, and charger session ownership cleanup.

The fake client keeps connectivity separate from resource ownership and only
releases resources when `disconnect()` is awaited. This verifies explicit
cleanup calls, not actual BlueZ notification duplication on physical hardware.
The fake models the explicit bus cleanup required by Bleak 3.0.2.
The integration uses the Bleak version supplied by Home Assistant.

The linked [Sonicare fix](https://github.com/mtheli/philips_sonicare_ble/commit/76e32f1)
uses the same three cleanup paths and removes an outer five-second timeout
that could cancel cleanup before bleak closes its bus. Sonicare issue #45 ends
with the reporter confirming no duplicates after v0.32.1. The brush and charger
cleanup tasks likewise have no short outer timeout and survive cancellation
of their callers; reconnect and unload await them. Temporary history/battery
connections retain their existing separate deadline policy.

## Issue 45: unavailable FF0A capability contracts

`test_ff0a_capability.py` started with 26 cases, including three failing
reproductions. All 47 cases now pass without skips or expected-failure markers.
The shared Bluetooth advertisement fixture accepts multiple BLEDevice
and service-info constructor forms.

```bash
.venv-test/bin/python -m pytest tests/test_ff0a_capability.py -q
```

A matching FF0A-not-found error must be corroborated by the same service table
containing state and battery but not FF0A before further reads are suppressed.
Negative evidence belongs to that client/table only. Generic errors, timeouts,
empty/off results and uncertain discovery preserve the bounded retry budget.
A rebuilt connection/table, in-place addition of FF0A, or an actual FF0A
notification invalidates previous absence evidence. Discarded clients are not
retained by the capability cache.

Coverage includes both capture paths, repeated capture on the same live
client, initial-read suppression, misleading error text, lazy/incomplete/
erroring/missing lookup APIs, service changes during an outstanding read,
reused and replacement client objects, no inheritance of a previous face,
delayed old-session reads, independent battery publication, and later
retained-record recovery. Tests use the production tracker and retry delays
with a virtual clock, simulated transport, and bleak's service-lookup container.

These tests cover software decisions, not firmware capability validation or
physical service-discovery reliability. Hardware observations remain necessary
to establish support on a particular handle/firmware.

## Issue #70 – menu expiry and bridge readings

Run `python -m pytest -q tests/test_iosense_state.py tests/test_post_session_beta.py tests/test_connection_ownership.py`.
The virtual clock and simulated radio cover late charging, mismatched chargers,
outages, timer expiry, pending sessions, delayed motor confirmation, invalid
mode samples, timer resets, conflicting sector hints and reconnects.

For hardware validation, lift and redock the paired handle without starting
the motor. Check for charging or menu expiry and an unchanged session count.
Then change mode and run a six-sector routine past 120 seconds. Check Mode,
Time, Pacer sector and Last session before and after the retained record arrives.
A short pause and a separate session should preserve their respective counts.

### iO Sense interruptions and docking

Run `python -m pytest -q tests/test_bridge_recovery.py tests/test_bridge_timing.py`.

The simulated transport tests cover states 9 and 10, stale and unrelated
charging reports, pressure expiry on two handles, an interrupted timer,
a fresh or replayed reconnect, and one bounded retry of the stored record.
The 48-to-79 second correction is synthetic. The test runs both sides of
the pause deadline with and without explicit motor confirmation.

On hardware, compare the handle's final timer with **Last session**. Keep
the integration debug log from pickup until 45 seconds after docking.
Check whether the pressure changed to unknown during an actual interruption,
whether the dock cleared the summary and whether a late correction kept the
session count and person assignment. Remove addresses before sharing logs.

### Rapid restart and retained record checks

Run `python -m pytest -q tests/test_iosense_state.py tests/test_session_reconciliation.py`.
The simulated radio replays one- to three-second dock and pickup gaps with
a reset timer, a continuing timer and a single low reply. It also checks
unknown status bytes with and without usable brush data, stale charging
reports and unrelated chargers. History cases cover touching sessions,
starts 90, 120 and 121 seconds apart, either session missed, reload,
repeated recovery and five seconds of clock drift in both directions.

On hardware, compare a quick redock and restart with a pause that preserves
the timer. Check whether both charger edges reached Home Assistant and
compare Sessions today and Last session before and after the saved record.

### Live bridge timing regressions

Run `python -m pytest -q tests/test_bridge_timing.py` for the focused suite.
Run `python -m pytest -q` for all integration tests. These tests use a
virtual clock and simulated Bluetooth replies.

- Replay the 18 December timer samples from #70. Hold the first low
  reading, accept the advancing lower timer and save one 126-second session.
  This checks the response to the readings. Testing whether the request
  triggers them requires a real handle.
- Replay the [20 December follow-up](https://github.com/thomasgregg/oralb-ha/issues/70#issuecomment-7910819740)
  with independent one-second display ticks. Verify all 21 timer readings
  are accepted, the display advances through every second from 0 to 60,
  and live sector reports reach sector 4 without a pacer schedule.
- Check startup and ten repeated polling schedules with and without a
  usable mode, a reconnect and a lost first sector. Check the maximum gaps
  between timer, sector and status requests, including across schedule boundaries.
- Run a 125-second, six-sector session at 0.33, 0.85 and 1.4 seconds per
  reply. Drop the first sector response and return a stale initial mode.
  Verify the pressure sequence, corrected mode, battery, post-session schedule, actual
  sector observations, session count and locally saved duration.
- Exercise missing, truncated and `0xF0` first replies, plus valid first
  and final sectors, with up to 1.4 seconds of latency per request.
  Check both pressure-only slots (6 or 12) and verify that the bridge skips
  live FF26 while preserving the other requests.
- Stop after duplicate spikes and after a brief burst of advancing stale
  values. Verify that the first good reading restores the local duration,
  that a genuine correction sticks and that the old anchor expires.
- Inject isolated timer spikes, backwards sectors and empty pacer samples.
  Confirm that unrelated fields still update, a real correction sticks and
  extrapolated display time never inflates the saved duration.
- Replay the iO Sense display sequence 20 → 21 → 22 → 20. Delay the idle
  poll and check that estimates stay paused until native progress or a new
  run. Cover short duplicate replies, advancing readings and real rollbacks.
- Replay the recorded 20s and 25s bridge runs with independent display ticks.
  After a status timeout, check for a single 22 → 20 correction. After a
  missed timer read alone, verify continuous counting through the 13.638s
  gap. Check recovery on timer progress, a running reply and a new session.
- Replay the two recorded Tongue Clean stops. Check the live peaks of 19 and
  25 seconds, then verify the handle summaries update the same history
  rows from 19 to 20 and 24 to 25. Simulate idle and charging replies
  at three latencies, including a display tick during the request.
- Deliver a simulated 25-second handle summary 35.64 seconds after idle
  with a final native reading of 20. Check the 40-second cutoff, five-second
  fallback limit, elapsed time at stop, stale packets, duplicate summaries,
  intervening runs, retained records and persistence after reload.
- Resume after 1, 17 or 19.9 seconds with a continuing or reset timer,
  varying reply latency and losing up to one early response. Drop all three
  replies separately to verify that accounting can finish without a new timer.
- Deliver charging evidence before, at and after menu expiry. Exercise a
  deduplicated second pickup, provisional FF04 docking, a fresh running
  advertisement and advancing versus repeated direct timer notifications.

For a hardware check, compare the live values against the handle and record
the receiving proxy, the time of each physical start and stop, and when
Last session changes. Check whether a later retained result corrected the
local estimate. A simulation cannot establish radio reliability or how long
a particular firmware keeps forwarding values after the motor stops.

### Pickup, reload and session boundaries

Run `python -m pytest -q tests/test_session_boundaries.py tests/test_sensor_restart.py`.

- Lift the handle during post-session reads, just before release and after
  disconnection. Check client reuse, quiet replies and provisional menu status.
- Replay a missed stop in direct mode and scanner fallback with and without
  an unavailable callback. Keep a working direct owner through scanner loss.
- Resume at 12, 18 and 19.9 seconds. Compare a continuing timer with a reset
  when the confirming sample falls on either side of the original deadline.
- Remove and restore Home Assistant sensors during the pause grace. Check the
  session timestamp, duration and count with and without a menu wake.
- Join up to 135 seconds into a session. Replay its retained record twice
  and check local date changes in UTC, Berlin and New York.

## Oral-B Live card

```bash
node --test tests/card.test.mjs
.venv-test/bin/python -m pytest tests/test_card.py -q
```

The Node suite requires Node.js 22 or newer with no external packages. It
covers locale string and placeholder parity, duration unit conversion, pacer
interval resolution, time-zone day boundaries (including DST transitions),
device and entity resolution, and HTML escaping. Lifecycle tests use mock
clocks and service responses to exercise multi-brush switching, stale replies,
retries, delayed summaries, dashboard navigation and history updates.
Regression cases cover reconnects on the same connection, interrupted
requests, reattaching a card 50 times, disabled summary sensors, missing
timers, assumed pressure and the German pressure labels. Smiley tests cover
every display code, Tongue Clean and brushing or pausing. The Chrome test
also checks the day navigation targets, both ends of the chart, actual zero
versus unavailable time, and recovery when a missing sensor returns.
The picker test checks the registered suggestion with two handles, renamed
and unavailable sensors, unrelated entities, an update entity and a linked charger.
On GitHub Actions, a headless Chrome test renders the card at widths from
150 to 540 pixels in all five languages and checks dial labels, history,
automatic and fixed heights, alerts, offline states and the compact timer.
It switches between layouts, expands a day, hides and restores history, and
checks the editor's fit action for current and legacy dashboard options. Set `CHROME_BIN` to your Chrome executable
to include this check locally.
The Python tests verify idempotent static-path and frontend registration, graceful degradation when
`http`, `frontend`, or the bundle file is unavailable, and alignment between
the card's `translation_key` lookups and the integration's sensor definitions.
They also cover registration failures and a simulated passive session that
stays in the selection menu while the timer advances.

## Brush head reset

`test_head_reset.py` runs the two #100 captures through a simulated handle,
the coordinator and Home Assistant service checks. It covers authorization,
exact commands, rejected states and identities, interruption between writes,
mismatched readback, duplicate requests and preservation of history and
assignments. These tests never contact a brush and cannot establish persistence.
