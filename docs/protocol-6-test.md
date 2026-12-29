# Test stored sessions on a protocol 6 brush

This beta checks whether choosing a record on the handle returns the brushing
session you expect. It never imports the response into Home Assistant.
Your normal sync, session assignments and live readings continue as before.

## Before you start

- Check **model 50 (0x32), protocol 6, firmware 107**. The test verifies
  the advertisement and the connected handle. Other combinations are blocked.
- Use an administrator account, **Charger/app compatible** mode, a connectable
  Bluetooth adapter or proxy and no matched iO Sense bridge.
- Close the Oral-B app. Leave the handle awake and quiet on its regular charger.
  Allow normal sync to finish. Wait at least 60 seconds after any connection
  attempt. If the brush falls asleep, lift it briefly and dock it again.
- Only run the test on a handle you have permission to test. Selecting a slot
  sends a Bluetooth command. Installing the beta does not select anything.

## Slow connections

The manual test allows up to 45 seconds to connect. Once connected, it has
30 seconds for the entire scan, including the optional earlier sessions.
Each read or selection still has a three-second limit. A timeout tells you
which step stopped the test, such as connecting, reading FF22 or selecting
a particular slot on FF21. An adapter may stop the connection sooner.

Both the latest overall and connectable advertisements must be no more than
15 seconds old when you start. The brush can then stop advertising. The test
checks the handle’s identity (FF02) once per connection and reads its state
(FF04) before each selection. A conflicting advertisement still stops the test.

## Compare two normal sessions

1. Open **Developer tools → Actions → Oral-B Live: Test protocol 6 session selection**.
2. Choose a sensor on the handle. Enable **Allow session selection for this test**.
   Leave **Check up to five earlier sessions** off. Run the action once.
3. Brush as usual. Note the duration, mode and battery. Wait about two minutes
   after stopping, then run the test again. Compare the first row with the handle.
4. Repeat after a different length session. If the first two results make sense,
   optionally enable the earlier sessions check. See if index 1 matches your
   previous session. The last read checks index 0 again.

If interrupted, an older slot might remain selected on the handle. Once idle,
run the latest-only test to select index 0 again. There is no automatic retry.
Stop if you see unexpected behaviour. No manual Bluetooth commands are needed.

<details>
<summary>YAML for the latest session only</summary>

Replace the sensor with one on your brush.

```yaml
action: oralb_live.probe_protocol6
data:
  entity_id: sensor.oral_b_io_brushing_time
  confirm_selection: true
  include_older: false
```

</details>

## What to report in [issue #38](https://github.com/thomasgregg/oralb-ha/issues/38)

Please share only the fields you are comfortable posting. No debug logs,
addresses, person names, raw records or brushing times are needed.

- Did the selected duration, mode and battery match the handle? Did the
  session ID change after the next brushing?
- What were `baseline`, `selection_changed_bytes`, `clock` and
  `clock_consistent`? A candidate has the expected shape. A matching baseline
  alone does not establish that it is recent.
- For an extended scan, did the previous slot match? Report `latest_recheck`
  and any repeated identity, unexpected length or reversed start order.
  A revised result has the same brush timestamp and packed ID with changed bytes.
- If blocked, share the error text with any personal details removed.

The action returns a diagnostic response only. It omits raw packets, dates,
brush user numbers and person references. The integration does not save the
response. Keep any Home Assistant automation traces or screenshots private.

## What we know about missed sessions

[@mtheli’s captures](https://github.com/thomasgregg/oralb-ha/issues/93#issuecomment-8077533965)
show eight reads of seven records on one handle. Two reads of session 1712
changed from 46 to 50 seconds. The clock read zero, the time went backwards
between 1706 and 1707, and all eight low-pressure times exceeded the recorded
duration. A longer record can be a revision of the same session.

The Android Bluetooth implementations in Oral-B 9.8.1 and 10.7.1 issue a
two-byte READ_DATA selector on FF21, then read FF29. Both use a 21-byte
minimum for protocols 6 and 7. Both consider up to 250 indices for protocols
6, 7 and 8. That software limit does not establish hardware capacity or
compatibility on any particular model.

The beta uses acknowledged writes only. It selects index 0 by default.
An extended scan requests indices 1 through 5 in order, then reselects 0.
It stops going deeper on an empty, malformed, zero-ID or repeated record.
There is no cleanup write after a transport failure or loss of the quiet
connection. The action never writes a clock, user account, light setting
or configuration value. It uses the normal connection lock and cooldown.
Background sync keeps its 20-second limit and never selects a slot.

For automatic recovery we still need multiple captures with a usable clock,
including at least one session genuinely missed by Home Assistant. For a
controlled test a volunteer can compare an existing known gap with the earlier
slots. No need to turn off Home Assistant. An elapsed time derived from FF22
is meaningful only if the clock has stayed continuous since the session.
A reset, inconsistent order or changing latest slot makes the batch ambiguous.

Future recovery should match existing local observations before adding rows,
keep assignments when the same record changes, and handle counter wrap,
replays, local midnight and the 30-day cutoff. An older record must never
overwrite current battery or Last session. Other protocols require their
own paired captures before enabling writes.
