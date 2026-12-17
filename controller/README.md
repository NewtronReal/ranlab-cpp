# ranlab-controller

The unprivileged half of ranlab ([ADR 0002](../docs/adr/0002-cpp-python-split.md)):
the `ranlab` CLI and, in later phases, the `ranlab-api` FastAPI service. It
loads and validates labs, drives Docker, and sends network requests to the
privileged C++ daemon `ranlab-netd`.

```sh
python3 -m venv .venv && .venv/bin/pip install -e "controller[dev,api]"
.venv/bin/ranlab validate examples/labs/*.json
.venv/bin/pytest controller
```
