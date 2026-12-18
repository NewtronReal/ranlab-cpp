# open5gs-core

The [Open5GS](https://open5gs.org/) 5G core: NRF, SCP, AMF, SMF, UPF, AUSF, UDM,
UDR, PCF, NSSF and BSF as separate daemons in one container, talking to each other
over loopback addresses. Only N2 and N3 face the lab. MongoDB holds the
subscriber database, with one subscriber: the `srsue` package's SIM.

Needs the base image: `scripts/ran-images.sh open5gs` (see `examples/images/`).

| Interface | VLAN in the lab | Carries |
|---|---|---|
| `n2` | 100 | NGAP over SCTP from the gNB (the AMF listens on 38412) |
| `n3` | 101 | GTP-U from the gNB (the UPF listens on UDP 2152) |

- **Stages:** `boot` → `core-ready` (the AMF opens its NGAP listener) →
  `gnb-connected` (`gNB-N2 accepted`; it fails when the gNB goes away) →
  `ue-registered` (`[gmm] … Registration complete`).
- **Setup** (`context/core-setup.sh`): starts MongoDB, adds the subscriber, creates
  `ogstun`, the UPF's tunnel to the UEs (gateway `10.45.0.1`).
- **`context/core-run.sh`** starts the daemons and stops them all if one exits, so the
  node fails visibly instead of half-working.
- **Settings:** `N2_ADDR`, `N3_ADDR`, `MCC`, `MNC`, `TAC`, `UE_SUBNET`, `UE_GATEWAY`,
  and the subscriber: `UE_IMSI`, `UE_K`, `UE_OPC`, `APN`. These are the public
  test credentials from the OCUDU tutorial; they protect nothing.
