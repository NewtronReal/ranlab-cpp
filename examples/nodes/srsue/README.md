# srsue

srsUE from [srsRAN 4G](https://github.com/srsran/srsRAN_4G) as a 5G standalone
UE, on a ZeroMQ virtual radio. Upstream marks srsUE's 5G support as maintenance
only: it supports FDD bands with 15 kHz spacing and 5 to 20 MHz cells, which is
why the gNB is configured the way it is.

Needs the base image: `scripts/ran-images.sh srsue` (see `examples/images/`).

| Interface | VLAN in the lab | Carries |
|---|---|---|
| `radio` | 200 | ZeroMQ IQ samples to and from the gNB |

- **Stages:** `boot` → `random-access` (`Random Access Complete. c-rnti=…`) →
  `pdu-session` (`PDU Session Establishment successful. IP: …`, the UE's address
  in the detail). `pdu-session` fails if the network releases or rejects the UE.
- **Action `ping`:** `{"target": "10.45.0.1"}` pings the UPF's gateway through the
  5G tunnel (`tun_srsue`): radio → gNB → GTP-U on N3 → UPF. This is the end-to-end
  user-plane test.
- **Settings:** `RADIO_ADDR`, `GNB_RADIO_ADDR`, the SIM (`UE_IMSI`, `UE_K`, `UE_OPC`,
  `APN`, which must match the core's) and `LOG_LEVEL`.
- **Known upstream quirk:** after the UE detaches, the gNB has to restart too: a
  stale ZeroMQ stream stops the next random access. Destroy and deploy the lab
  again (ranlab has no single-node restart yet).
