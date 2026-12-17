# dummy-smo

A simulated SMO. It consumes `node.log` and `node.stage` events that the lab routes
to it (`lab.json` `streams[]`), prints them, and exposes an `alarms` inspector that
counts alarms per node. See `examples/labs/smo-alarms.json`.
