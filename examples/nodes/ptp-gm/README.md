# ptp-gm (simulated)

The demo lab's grandmaster. Once a second it emits a `ptp.announce` event
(`clockIdentity`, `clockClass`, `priority1`, `domain`, `sequenceId`), and the lab
file routes it to the O-DU.

- Inspector `clock` (kv): what it announces.
- Action `set_clock_class`: 6 is locked, 7 is holdover, and above 7 is not
  trustworthy. Set 248 and the O-DU drops `ptp-locked`.

It simulates PTP over ranlab events. It does not send real PTP frames on `ptp0`.
A real grandmaster would be a linuxptp (`ptp4l`) package.
