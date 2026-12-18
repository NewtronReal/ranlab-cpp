# Phase 31: A real 5G network (OCUDU, Open5GS, srsUE)

## What was built
Until now every node in the examples was ours: dummy O-RU, O-DU and grandmaster.
This phase runs **real, unmodified 5G software** as ranlab nodes:

| Node | Program | Package | Base image |
|---|---|---|---|
| `core` | Open5GS 2.7.6: NRF, SCP, AMF, SMF, UPF, AUSF, UDM, UDR, PCF, NSSF, BSF | `open5gs-core` | `ranlab-ex/open5gs:2.7.6` |
| `gnb` | OCUDU 26.10 gNB (CU and DU in one process) | `ocudu-gnb` | `ranlab-ex/ocudu-gnb:26.10` |
| `ue` | srsUE (srsRAN 4G 23.11), 5G SA mode | `srsue` | `ranlab-ex/srsue:23.11` |

```
 core ──n2 (VLAN 100: NGAP/SCTP)── gnb ──radio (VLAN 200: ZeroMQ IQ)── ue
      ──n3 (VLAN 101: GTP-U/UDP)──
```

- **`examples/images/*/Dockerfile`** compile each program from a pinned upstream
  tag. `scripts/ran-images.sh` (`make ran-images`) builds them one at a time.
- **`examples/nodes/*/`**: a package per program, `FROM` its base image. Each one adds
  the SDK, a config template, a `role.json`, and **`ran_node.py`**, the same
  wrapper in all three.
- **`examples/labs/ocudu-zmq.json`**: the lab, with each node's addresses in its `env`.
- **`scripts/ran-smoke.sh`** (`make ran-smoke`): the three package images on Docker
  networks, without root. The UE attaches and pings the UPF through the tunnel.
- Tests:
  - `test_ran_examples.py` (31 tests): the wrapper; stage patterns against the
    programs' real output lines; the lab's addresses agree with the roles'
    defaults; each Dockerfile copies what its role uses.
  - `test_ran_packages_docker.py`: each package built by ranlab's own
    `PackageResolver`, with the wrapper importing under the image's Python.

The smoke run, as it passes now:
```
  ok  core: ngap_server() [10.53.1.2]:38412
  ok  gnb: Connection to AMF on 10.53.1.2:38412 completed
  ok  core: gNB-N2 accepted[10.53.1.1]
  ok  ue: Random Access Complete
  ok  ue: PDU Session Establishment successful. IP: 10.45.0.2
  ok  core: Registration complete
  ok  ue (10.45.0.2) pings 10.45.0.1 through the 5G user plane: 3 received
ran smoke passed                                                   (11 s)
```

## Concepts

### What happens when a 5G phone attaches
1. **N2 setup.** The gNB opens an **SCTP** association to the AMF (port 38412) and
   sends *NG Setup*. SCTP is like TCP but keeps message boundaries and can use several
   addresses. NGAP (the N2 protocol) is plain ASN.1, not encrypted, so the Traffic
   view's decode shows it field by field.
2. **The cell.** The gNB transmits its sync signal (SSB) and system information. The UE
   searches the band for that SSB (ARFCN 368410 in band 3) and reads the cell.
3. **Random access.** The UE sends a preamble on the PRACH and gets a temporary
   identity (`c-rnti=0x4601`). Then RRC connects.
4. **Registration and security.** NAS messages (UE↔AMF, carried inside NGAP) run
   **5G-AKA**. The network sends a challenge. The SIM computes a response from its
   secret key **K** and the operator key **OPc**, and checks the network's MAC.
   Only matching keys on both sides succeed.
5. **PDU session.** The SMF assigns the UE an address (`10.45.0.2`), and the UPF
   installs a GTP-U tunnel to the gNB.
6. **User plane.** A UE packet goes over the radio to the gNB, is wrapped in **GTP-U**
   (UDP 2152) on N3 to the UPF, and comes out of `ogstun` at `10.45.0.1`. The smoke
   test's ping crosses all of that.

### The ZeroMQ virtual radio
A real radio turns IQ samples (the digitised waveform) into RF and back. Here
the gNB and UE send each other those samples over TCP with ZeroMQ: complex
float32 at 11.52 million samples per second, about **92 MB/s each way**. We
measured 87 MB/s on the link. The sides take turns (request/reply), so nothing
runs in real time. A slow machine slows the "air" down instead of losing it.

### Wrapping a program you can't change
`ran_node.py` is the adapter between an ordinary program and ranlab:
- **Addresses:** `RAN_ADDR_<iface>=cidr` from the lab file becomes `ip addr replace`.
  The program just binds to its address.
- **Config:** a `string.Template` render of the node's env over `role.json`
  defaults. A missing name raises `KeyError` instead of leaving a blank.
- **Stages from output:** each line is logged, and regexes in `role.json` turn lines
  into stage changes (`N2: Connection to AMF … completed` → `amf-connected ok`).
  Named groups become the stage detail: the UE's IP, the C-RNTI, the gNB's address.
- **Failure rules:** for example `Authentication failure` → `ue-registered failed`.
- **Exit:** the first unfinished stage fails with the exit code.

The patterns were taken from the programs' **source** (`fmt::print` in OCUDU,
`ogs_info` in Open5GS) and then confirmed in a real run. Lines that go only to a
log file never reach the console, so matching them would never work.

### Base images and licences
The packages are thin (`FROM ranlab-ex/…`), because compiling OCUDU inside a deploy
request would take 15 minutes. The classic Docker builder that ranlab's deploy
uses resolves `FROM` against local images, so building the bases once is enough.
- OCUDU is BSD-3-Clause; Open5GS and srsRAN 4G are **AGPL-3.0**.
- Shipping *Dockerfiles that fetch and build them* keeps ranlab's own Apache-2.0
  code separate.
- Pushing the built images would distribute AGPL software, so the README says so.

## Problems hit
| # | Symptom | Cause | Fix |
|---|---|---|---|
| 1 | Would the 5G stack even build on arm64? | OCUDU supports ARM NEON (`-mcpu=native`), so it was a resources question | Only the `gnb` target, `JOBS=2`: 15 min, 339 MB image |
| 2 | Open5GS's `5gc` test app needs the build tree | It forks `MESON_BUILD_ROOT/src/*/open5gs-*d` | Run the *installed* daemons from `core-run.sh`, which stops them all if one dies |
| 3 | Image build failed: `libprom.so => not found` | A meson subproject ignores `--libdir` (installs to `lib/aarch64-linux-gnu`) | Flatten that directory into `lib/`. The image's `ldd` check caught it at build time |
| 4 | Core died at start | Open5GS refuses to start without `smf.dns` | Set it to the UE gateway, so nothing points at the internet |
| 5 | No stage ever matched in Open5GS output | ANSI colour codes even without a terminal | Strip `\x1b[…m` before matching and logging |
| 6 | The smoke waited forever for a line that was there | `grep -q` exits at the first match; `docker logs` dies of SIGPIPE; `pipefail` reports failure | `grep … >/dev/null`, which reads everything |
| 7 | The gNB printed nothing | stdout to a pipe is block-buffered (4 KiB) | Run every program under `stdbuf -oL -eL` |
| 8 | The UE sat silent for minutes | srsUE plans FFTs with `FFTW_MEASURE` (benchmarks each size): 3+ min | A visible one-line patch to `FFTW_ESTIMATE` in the image: attach in seconds |
| 9 | A replaced UE never attached | Upstream quirk: a stale ZeroMQ stream needs the gNB restarted too | Documented in the srsue README; the smoke always starts fresh |
| 10 | Wait loop "succeeded" too early | `Release` matched `Built in Release mode` | Match `RRC Release` |
| 11 | Loading `ran_node.py` by path broke `@dataclass` | It looks the module up in `sys.modules` | Register the module before running it |

## Sabotage checks
| Sabotage | Caught by |
|---|---|
| The gNB's radio address in the lab no longer matches the UE's peer | `test_lab_addresses_agree_with_the_roles_defaults` |
| A stage pattern no longer matches the gNB's real line | `test_gnb_stages_from_ocudu_output` |
| `ue-setup.sh` dropped from the srsue Dockerfile | `test_the_dockerfile_copies_every_file_the_role_needs` |
| The SDK `COPY` removed from a package | `test_ran_packages_docker` (`No module named 'ranlab'`) |
| **Wrong OPc on the UE** | The unit test (keys must match), **and** the smoke: the AMF logs `Authentication failure(MAC failure)`, the UE gets `Received RRC Release`, and the smoke fails at the PDU session |

## Gates
- `make ran-smoke`: passes in about 11 s and leaves no containers or networks.
- `make all`: green (controller 284 tests).
- **Not run:** the lab inside ranlab's real fabric. That needs root (netd), so it
  is on your list below. In the dry stand-in the nodes get no lab interfaces, and
  the wrapper fails at `boot` with a clear `ip` error.

## Debugging
- **Which step failed?** The stages tell you: `amf-connected` is N2/SCTP,
  `random-access` is the radio, `pdu-session` and `ue-registered` are NAS and
  subscriber data.
- **`amf-connected` stays running:** check the AMF address and VLAN 100 in the lab.
  `ping` action on the gnb node, target `10.53.1.2`.
- **UE stuck before `random-access`:** restart the gNB with the UE (ZeroMQ quirk).
  Check that `RADIO_ADDR`/`GNB_RADIO_ADDR` agree. The radio link should show about
  90 MB/s each way; if it shows none, the ZeroMQ ports don't meet.
- **`Authentication failure (MAC failure)`:** K or OPc differ between the core's
  `UE_*` settings and the UE's.
- **Full logs:** `/tmp/gnb.log` and `/tmp/ue.log` in the containers, at `LOG_LEVEL`
  (`warning` by default; `info` for more).
- **Kernel:** NGAP needs SCTP. On this machine the `sctp` module auto-loaded the
  first time a socket was opened; on hosts that blacklist it (some Fedora
  installs), `sudo modprobe sctp` and remove the blacklist.

## For you to do
1. Deploy the lab on the real fabric: `docker compose up -d --build`. Then upload the
   three packages and the lab, and deploy. In the Traffic view, decode `n2` with
   `ngap` and `n3` with `gtp`.
2. Try the impairments: 50 ms on `gnb:n3` (the ping time should rise by 100 ms, there
   and back), or take `gnb:n2` down. The core's `gnb-connected` should fail once SCTP
   gives up on the association, and recover when the link returns. Neither has been
   run yet; both need the real fabric.
