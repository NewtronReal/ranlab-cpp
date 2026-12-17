# dummy-odu (simulated)

The demo lab's O-DU. It waits in `ptp-locked` until the lab routes it a
`ptp.announce` from the grandmaster with `clockClass` 6 or 7, then goes through
`carrier-setup` to `cplane-active`. If the grandmaster degrades (clockClass > 7)
or goes quiet for 5 s, `ptp-locked` fails and a warning is logged. It locks again
when the clock recovers.

- Inspector `sync` (kv): lock state, grandmaster, clock class, age of the last
  announce.
- Inspector `alarms` (table): the warnings the O-RU's route delivers.
- Metric `sync_offset_ns{port=fh0}` while locked.
