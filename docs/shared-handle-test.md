# Testing a shared Oral-B iO handle

This read-only experiment checks whether a handle exposes the Bluetooth characteristic labelled User Account (FF03), whether its contents change and whether the brush provides a fresh session record (FF29). A change in one field alone does not identify a person.

## Set up the test

Install the diagnostic prerelease through HACS and restart Home Assistant. In **Settings → Devices & services → Oral-B Live**, configure the brush you want to test. Select **Charger/app compatible** and turn on **Collect shared handle diagnostics**. Keep the Oral-B app closed for the first tests.

Use a connectable Bluetooth adapter or proxy. The test runs during the integration’s normal brief connection to an idle handle. **Home Assistant direct** keeps a continuous connection and does not run this sync. A matched iO Sense takes over the connection, so this test cannot run through that bridge. Leave a working iO Sense setup paired.

## Collect comparable samples

1. Wake the brush without starting the motor. Leave it idle or on its regular charger for about two minutes. Use the three-dot menu on the integration entry to **Download diagnostics**. Check the last entry in `shared_handle_samples`. A baseline may still contain yesterday’s session.
2. Complete a normal session. Note the displayed duration, mode, pressure or result if available, number of sectors and battery before and after. Return the brush to its regular charger for about two minutes. Download diagnostics again. Check that the sample time advanced.
3. For a household sharing a handle, repeat in A → B → A order over normal sessions. Use separate personal heads. Keep colour and mode constant if possible. Label each sample A or B in your notes. If testing alone, a baseline and two ordinary sessions of different lengths are useful for [#38](https://github.com/thomasgregg/oralb-ha/issues/38).
4. Compare a sample after sleep or charging when another normal sync occurs. If two people already use separate app accounts, an optional second pass can compare the same brusher with different phones. Disconnect the phone before the quiet sync. Record which variable changed.
5. Download the last report **before** restarting, reloading or turning off the option. These actions clear the in-memory samples and comparison baseline. Turn the option off when finished.

Do not change FF03 manually or try writing 0, 1, 2 and 0. A write flag tells us only what the handle advertises. We have no verified value format or procedure to restore the prior setting.

## Read the report

Downloading uses cached data only. It never wakes the handle. Up to 12 recent samples are kept per enabled entry. The first successful account comparison baseline lasts until reload even if its sample leaves that window. Failed reads do not replace it.

| Field or status | Interpretation |
| --- | --- |
| `disabled`, `not_loaded` | Check the selected integration entry and its options. |
| `requires_charger_app_compatible`, `iosense_owns_connection` | This connection path does not run the test. |
| `waiting_for_quiet_sync` | No sample yet. Wake the handle and allow it to settle. If the battery was just read, there is a one-minute cooldown. A new download does not force a read. |
| `ff03.status` | `read` means a nonempty value was read. `not_listed` means this Bluetooth service table did not list FF03. `not_readable` means it lacked the read property. An incomplete discovery, timeout, empty reply or unavailable read proves neither absence nor lack of support. |
| `ff03.properties`, `length` | Advertised operations and the number of bytes read. No raw account value or comparison token is exported. |
| `matches_first`, `matches_previous` | Compare with the first and preceding successful FF03 reads since setup. A null result means no comparison is possible. |
| `ff29_changed` | Compares the raw record with the preceding usable record. A different record may be a correction. An unchanged record may be stale. Null means no usable comparison. |
| `ff29`, `ff22`, `ff05` | Session bytes (up to 64), brush clock (first four bytes) and battery sample (up to 32 bytes) from the same connection. Read times are UTC. A missing read stays empty. |
| `generation`, `last_local_*` | Home Assistant’s session generation and most recent summary before this sync reconciles the record. These are comparison points. They do not prove the retained record belongs to that session. |

Protocol 6 can return 20- or 21-byte records. The beta keeps the data opaque. It does not derive a user, duration or battery from that record. All normal device readings retain their existing priority.

## Share a summary on [#93](https://github.com/thomasgregg/oralb-ha/issues/93)

Please share only the fields below after reviewing them. Keep the full report, raw records, Bluetooth addresses, names, account information and exact brushing times private.

| Sample | Model / protocol / firmware | FF03 status, properties, length | Matches first / previous | FF29 length / changed | Duration / mode |
| --- | --- | --- | --- | --- | --- |
| Baseline | | | | | |
| A | | | | | |
| B | | | | | |
| A again | | | | | |

For protocol 6, please retain the original file locally so we can agree on a private comparison if needed. A single unchanged account, a missing characteristic or a single shared handle cannot settle support for all iO models.
