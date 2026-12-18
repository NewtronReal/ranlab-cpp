# ocudu-gnb

The [OCUDU](https://docs.ocudu.org/) gNB, CU and DU in one process, with a
ZeroMQ virtual radio in place of an SDR. Unmodified upstream code: the wrapper
`context/ran_node.py` turns its console output into ranlab stages and logs.

Needs the base image: `scripts/ran-images.sh ocudu` (see `examples/images/`).

| Interface | VLAN in the lab | Carries |
|---|---|---|
| `n2` | 100 | NGAP over SCTP to the AMF (port 38412) |
| `n3` | 101 | GTP-U user data to the UPF (UDP 2152) |
| `radio` | 200 | ZeroMQ IQ samples to and from the UE (TCP 2000/2001, ~92 MB/s each way) |

- **Stages:** `boot` → `amf-connected` (console: `N2: Connection to AMF on … completed`)
  → `cell-up` (`==== gNB started ===`).
- **Inspector `ran`:** settings, addresses, process id and exit code.
- **Action `ping`:** ping any address from the node (for example the AMF, `10.53.1.2`).
- **Settings** (node `env`, defaults in `context/role.json`): `AMF_ADDR`, `N2_ADDR`,
  `N3_ADDR`, `RADIO_ADDR`, `UE_RADIO_ADDR`, `PLMN`, `TAC`, `LOG_LEVEL`. The
  interface addresses themselves are `RAN_ADDR_<iface>=cidr`.
- The cell is FDD band 3, 10 MHz, 15 kHz subcarrier spacing: the settings the OCUDU
  srsUE tutorial uses, because srsUE supports little else.
- The full gNB log is `/tmp/gnb.log` inside the container
  (`docker exec ranlab-<lab>-gnb tail /tmp/gnb.log`).
