# Base images for the 5G examples

The `open5gs-core`, `ocudu-gnb` and `srsue` packages run real 5G software. That
software is too large to compile during a deploy, so each package is `FROM` a
base image you build once:

```sh
scripts/ran-images.sh            # all three, one after another
JOBS=4 scripts/ran-images.sh     # more parallel compile jobs if you have the RAM
```

| Image | Built from | Licence | Build time (8 cores, `JOBS=2`) |
|---|---|---|---|
| `ranlab-ex/open5gs:2.7.6` | [open5gs/open5gs](https://github.com/open5gs/open5gs) `v2.7.6`, plus MongoDB 7.0 from mongodb.org | AGPL-3.0 (MongoDB: SSPL) | see the Phase 31 guide |
| `ranlab-ex/srsue:23.11` | [srsran/srsRAN_4G](https://github.com/srsran/srsRAN_4G) `release_23_11` (only `srsue`) | AGPL-3.0 | see the Phase 31 guide |
| `ranlab-ex/ocudu-gnb:26.10` | [gitlab.com/ocudu/ocudu](https://gitlab.com/ocudu/ocudu) `release_26_10` (only `gnb`) | BSD-3-Clause | see the Phase 31 guide |

**ranlab ships these recipes, never the binaries.** The images stay on the
machine that built them. If you push them to a registry, you are distributing
that software, and its licence applies (AGPL-3.0 requires you to offer the source).

**The images are for the machine that built them.** OCUDU compiles with
`-mcpu=native` (arm64) or `-march=native` (x86-64), which is its upstream default.
An image built on one CPU may crash with "illegal instruction" on an older one.

**Pinned versions.** Each Dockerfile clones one tag (an `ARG`). To try a newer
release, pass `--build-arg OCUDU_REF=…` (or `OPEN5GS_REF`, `SRSRAN_REF`), and
re-run `scripts/ran-smoke.sh` to check the packages still work with it.
