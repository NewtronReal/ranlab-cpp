# ranlab SDK for Python

Pure Python, standard library only. Implements `proto/agent.md`.

```python
import ranlab

node = ranlab.connect()  # a no-op handle when not running under ranlab
node.stage("boot", "ok")
with node.stage_span("netconf-up"):
    start_netconf()  # running, then ok (or failed if this raises)
node.metric("ptp_offset_ns", 42, labels={"port": "fh0"})
node.log.warn("PRACH late", slot=3)
```

Calls never block: messages go into a bounded queue that a background thread
sends. When the queue is full the oldest message is dropped and counted; the
count reaches the controller with the next heartbeat.
