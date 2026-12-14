# Contributing

## Developer Certificate of Origin (DCO)

Every commit must carry a `Signed-off-by:` line. By adding it you certify the
[Developer Certificate of Origin 1.1](https://developercertificate.org/): that you wrote
the change, or otherwise have the right to submit it under the project's license
(Apache-2.0). There is no CLA.

Add the line automatically with `-s`:

```sh
git commit -s -m "netfab: add veth helper"
```

The name and email must match your git identity. A CI check rejects commits without it.

## What never goes in this repo

O-RAN Alliance spec text, vendor YANG models, proprietary or employer code, and real
captured traffic. Ship only your own dummy nodes and synthetic pcaps.

## Workflow

- One branch per phase or concern: `phase/NN-short-name`.
- Small commits, one concern each, prefixed with the area: `netfab:`, `api:`, `web:`, `ci:`.
- `make all` must pass before you open a pull request.
- Contracts (`schema/`, `proto/`, `api/openapi.yaml`) change deliberately: bump
  `schemaVersion` and update the examples in the same commit.

## Host safety

Anything you create on the host is prefixed `rl`, `rlbr-` or `ranlab-`, and tests clean up
after themselves even when they fail. See "Notes for coding agents" in the README.
