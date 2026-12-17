"""Lab operations, independent of HTTP.

The HTTP layer (app.py) only translates requests and errors; everything that
decides anything lives here, so it can be tested without a web server.

Lab lifecycle::

    defined --deploy--> deploying --> deployed --destroy--> destroying --> defined
                             \\--> failed --deploy (retry) / destroy--> ...

One lock per lab: a second deploy or destroy of the same lab while one is
running is refused (409), instead of two reconcilers racing each other.
Different labs proceed in parallel.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from .. import reconcile
from ..lab.models import Lab
from ..netd import NetdError, NetdUnavailable
from ..runtime import RuntimeError_
from ..state import LabStatus, StoredLab
from .errors import Conflict, Invalid, NotFound, Unavailable, Upstream

LINK_FIELDS = ("switch", "mode", "vlan", "vlans", "state")
IMPAIRMENT_FIELDS = ("delayUs", "jitterUs", "lossPct", "rateMbit")


class LabStore(Protocol):
    def get(self, name: str) -> StoredLab | None: ...
    def put(self, stored: StoredLab) -> None: ...
    def delete(self, name: str) -> None: ...
    def all(self) -> list[StoredLab]: ...


class MemoryStore:
    """Labs in a dict. Phase 15 replaces this with SQLite."""

    def __init__(self) -> None:
        self._labs: dict[str, StoredLab] = {}

    def get(self, name: str) -> StoredLab | None:
        return self._labs.get(name)

    def put(self, stored: StoredLab) -> None:
        self._labs[stored.lab.name] = stored

    def delete(self, name: str) -> None:
        self._labs.pop(name, None)

    def all(self) -> list[StoredLab]:
        return sorted(self._labs.values(), key=lambda s: s.lab.name)


class NetdLike(reconcile.Netd, Protocol):
    def list(self, lab: str | None = None) -> list[dict[str, Any]]: ...


class RuntimeLike(reconcile.Runtime, Protocol):
    def list_lab(self, lab: str) -> list[Any]: ...


class Publisher(Protocol):
    def publish(
        self, topic: str, lab: str | None, node: str | None, data: dict[str, Any]
    ) -> Any: ...


class _NoEvents:
    def publish(self, topic: str, lab: str | None, node: str | None, data: dict[str, Any]) -> None:
        return None


RuntimeFactory = Callable[[], RuntimeLike]
NetdFactory = Callable[[], AbstractContextManager[NetdLike]]


class LabService:
    def __init__(
        self,
        store: LabStore,
        runtime: RuntimeFactory,
        netd: NetdFactory,
        init_binary: Path | None = None,
        events: Publisher | None = None,
        packages: reconcile.Packages | None = None,
        agents: reconcile.Agents | None = None,
    ) -> None:
        # Factories, not instances: creating the app must not need Docker or netd
        # (OpenAPI export, health checks while they are down).
        self._store = store
        self._runtime = runtime
        self._netd = netd
        self._init = init_binary
        self._packages = packages
        self._agents = agents
        self._events: Publisher = events or _NoEvents()
        self.events = self._events  # for routes that report events of their own
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        self._store_guard = threading.Lock()

    # -- definitions -------------------------------------------------------------

    def list(self) -> list[StoredLab]:
        return self._store.all()

    def get(self, name: str) -> StoredLab:
        stored = self._store.get(name)
        if stored is None:
            raise NotFound(f"no lab named {name!r}")
        return stored

    def port_capture(self, lab: str, node: str, iface: str) -> list[tuple[int, int]]:
        """The port's pcapng ring from netd: (descriptor, bytes) per segment, oldest
        first. The caller closes the descriptors."""
        stored = self.get(lab)
        if not any(link.node == node and link.iface == iface for link in stored.lab.links):
            raise NotFound(f"lab {lab!r} has no port {node}:{iface}")
        try:
            with self._netd() as netd:
                return netd.capture_window(lab, node, iface)
        except NetdError as e:
            if e.code == "ENOENT":
                raise Conflict(
                    f"port {node}:{iface} is not being captured; is {lab!r} deployed?"
                ) from e
            raise _translate(e) from e
        except NetdUnavailable as e:
            raise _translate(e) from e

    def create(self, lab: Lab) -> StoredLab:
        with self._store_guard:
            if self._store.get(lab.name) is not None:
                raise Conflict(f"a lab named {lab.name!r} already exists")
            stored = StoredLab(lab=lab)
            self._store.put(stored)
        self._events.publish("lab.status", lab.name, None, {"status": "defined", "error": None})
        return stored

    def delete(self, name: str) -> None:
        with self._busy(name):
            stored = self.get(name)
            if stored.status not in (LabStatus.DEFINED,):
                raise Conflict(f"lab {name!r} is {stored.status}; destroy it before deleting")
            self._store.delete(name)
        self._events.publish("lab.status", name, None, {"status": "deleted", "error": None})

    # -- runtime changes -----------------------------------------------------------

    def patch_link(self, name: str, link_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        """Change one link: its switch, VLANs, state, impairment. The lab definition
        changes first, through the same checks as a new lab file; if the lab is
        deployed the port then follows (ensure_port and ensure_impairment, both
        idempotent), without touching anything else. Capture keeps running: the
        host port keeps its name."""
        with self._busy(name):
            stored = self.get(name)
            if stored.status in (LabStatus.DEPLOYING, LabStatus.DESTROYING):
                raise Conflict(f"lab {name!r} is {stored.status}")
            lab = _patched(stored.lab, link_id, patch)
            link = next(li for li in lab.links if li.id == link_id)
            applied = changed = False
            if stored.status == LabStatus.DEPLOYED:
                containers = {c.node: c for c in self._runtime().list_lab(name)}
                c = containers.get(link.node)
                if c is None or c.pid <= 0:
                    raise Conflict(f"node {link.node!r} is not running; redeploy the lab")
                try:
                    with self._netd() as netd:
                        r1 = netd.ensure_port(**reconcile.port_args(lab, link, c.pid))
                        r2 = netd.ensure_impairment(**reconcile.impairment_args(lab, link))
                except Exception as e:
                    raise _translate(e) from e
                applied, changed = True, bool(r1["changed"] or r2["changed"])
            stored.lab = lab
            stored.updated = datetime.now(UTC)
            self._store.put(stored)
        result = {
            "lab": name,
            "link": link.model_dump(by_alias=True, exclude_none=True, mode="json"),
            "impairment": impairment_view(lab, link),
            "applied": applied,
            "changed": changed,
        }
        self._events.publish(
            "link.changed",
            name,
            link.node,
            {"link": link_id, "patch": patch, "applied": applied, "changed": changed},
        )
        return result

    # -- deploy / destroy --------------------------------------------------------

    def deploy(self, name: str) -> reconcile.UpReport:
        with self._busy(name):
            stored = self.get(name)
            self._set(stored, LabStatus.DEPLOYING)
            try:
                with self._netd() as netd:
                    report = reconcile.up(
                        stored.lab, self._runtime(), netd, self._init, self._packages, self._agents
                    )
            except Exception as e:
                self._set(stored, LabStatus.FAILED, str(e))
                raise _translate(e) from e
            for c in report.containers:
                self._events.publish(
                    "node.status",
                    name,
                    c.node,
                    {"state": "running", "container": c.name, "pid": c.pid},
                )
            self._set(stored, LabStatus.DEPLOYED)
            return report

    def destroy(self, name: str) -> reconcile.DownReport:
        with self._busy(name):
            stored = self.get(name)
            self._set(stored, LabStatus.DESTROYING)
            try:
                with self._netd() as netd:
                    report = reconcile.down(name, self._runtime(), netd, self._agents)
            except Exception as e:
                self._set(stored, LabStatus.FAILED, str(e))
                raise _translate(e) from e
            for node in stored.lab.nodes:
                self._events.publish("node.status", name, node.name, {"state": "removed"})
            self._set(stored, LabStatus.DEFINED)
            return report

    def recover(self) -> list[str]:
        """After a restart: labs caught mid-operation are marked failed.

        A deploy or destroy that was running when the process died did not
        finish, and nothing will finish it. Saying "deploying" forever would be
        a lie; "failed" tells the user to deploy or destroy again, which is safe
        because both are idempotent.
        """
        fixed = []
        for stored in self._store.all():
            if stored.status in (LabStatus.DEPLOYING, LabStatus.DESTROYING):
                was = stored.status
                self._set(
                    stored,
                    LabStatus.FAILED,
                    f"interrupted: ranlab-api restarted while {was}; deploy or destroy again",
                )
                fixed.append(stored.lab.name)
        return fixed

    # -- observed state ----------------------------------------------------------

    def topology(self, name: str) -> dict[str, Any]:
        """The lab as defined, joined with what Docker and netd report right now."""
        stored = self.get(name)
        lab = stored.lab
        warnings: list[str] = []
        containers: dict[str, Any] = {}
        links_by_alias: dict[str, dict[str, Any]] = {}
        try:
            containers = {c.node: c for c in self._runtime().list_lab(name)}
        except RuntimeError_ as e:
            warnings.append(f"docker: {e}")
        try:
            with self._netd() as netd:
                links_by_alias = {link["alias"]: link for link in netd.list(name)}
        except (NetdUnavailable, NetdError) as e:
            warnings.append(f"netd: {e}")

        def node_info(n: Any) -> dict[str, Any]:
            c = containers.get(n.name)
            container = (
                {"name": c.name, "id": c.id, "pid": c.pid, "running": c.pid > 0} if c else None
            )
            return {"name": n.name, "image": n.image, "package": n.package, "container": container}

        def switch_info(s: Any) -> dict[str, Any]:
            link = links_by_alias.get(f"ranlab:{name}/{s.name}")
            return {"name": s.name, "bridge": link["name"] if link else None, "present": bool(link)}

        def link_info(li: Any) -> dict[str, Any]:
            port = links_by_alias.get(f"ranlab:{name}/{li.node}/{li.iface}")
            return {
                "id": li.id,
                "node": li.node,
                "iface": li.iface,
                "switch": li.switch,
                "mode": li.mode,
                "vlan": li.vlan,
                "vlans": li.vlans,
                "mtu": li.mtu,
                "state": li.state,
                "impairment": impairment_view(lab, li),
                "port": port["name"] if port else None,
                "present": bool(port),
                "up": bool(port and port["up"]),
            }

        return {
            "lab": name,
            "status": stored.status,
            "error": stored.error,
            "nodes": [node_info(n) for n in lab.nodes],
            "switches": [switch_info(s) for s in lab.switches],
            "links": [link_info(li) for li in lab.links],
            "warnings": warnings,
        }

    # -- helpers -----------------------------------------------------------------

    @contextmanager
    def _busy(self, name: str) -> Iterator[None]:
        with self._locks_guard:
            lock = self._locks.setdefault(name, threading.Lock())
        if not lock.acquire(blocking=False):
            raise Conflict(f"lab {name!r} is busy with another operation; try again")
        try:
            yield
        finally:
            lock.release()

    def _set(self, stored: StoredLab, status: LabStatus, error: str | None = None) -> None:
        stored.status = status
        stored.error = error
        stored.updated = datetime.now(UTC)
        self._store.put(stored)
        self._events.publish(
            "lab.status", stored.lab.name, None, {"status": str(status), "error": error}
        )


def impairment_view(lab: Lab, link: Any) -> dict[str, Any] | None:
    """The link's impairment as the API shows it (lab-file names, zeros left
    out), or None."""
    imp = reconcile.impairment_args(lab, link)
    for key in ("lab", "node", "iface"):
        imp.pop(key)
    return {_camel(k): v for k, v in imp.items()} or None


def _camel(snake: str) -> str:
    head, *rest = snake.split("_")
    return head + "".join(w.capitalize() for w in rest)


def _patched(lab: Lab, link_id: str, patch: dict[str, Any]) -> Lab:
    """The lab with one link changed, checked like a new lab file (schema and
    semantics), so a PATCH can't store what POST would refuse."""
    from ..lab import LabValidationError, parse

    doc = lab.model_dump(by_alias=True, exclude_none=True, mode="json")
    entry = next((li for li in doc["links"] if f"{li['node']}:{li['iface']}" == link_id), None)
    if entry is None:
        raise NotFound(f"lab {lab.name!r} has no link {link_id!r}")
    for key in LINK_FIELDS:
        if key in patch:
            entry[key] = patch[key]
    if "mode" in patch:  # changing mode replaces the VLAN fields of the other mode
        entry.pop("vlans" if patch["mode"] == "access" else "vlan", None)
    if "impairment" in patch:
        doc["impairments"] = [
            i
            for i in doc.get("impairments", [])
            if (i["node"], i["iface"]) != (entry["node"], entry["iface"])
        ]
        settings = {k: v for k, v in (patch["impairment"] or {}).items() if v}
        if settings:  # all zero (or null) means none
            doc["impairments"].append({"node": entry["node"], "iface": entry["iface"], **settings})
    try:
        return parse(json.dumps(doc))
    except LabValidationError as e:
        raise Invalid(
            f"the change leaves the lab with {len(e.problems)} problem(s)",
            problems=[{"path": p.path, "message": p.message} for p in e.problems],
        ) from e


def _translate(e: Exception) -> Exception:
    """Maps lower-layer failures to HTTP problems; other exceptions pass unchanged."""
    from ..packages import PackageError
    from ..packages.images import ImageBuildError
    from ..packages.store import PackageNotFound

    if isinstance(e, (reconcile.LabError, PackageNotFound, PackageError)):
        return Conflict(str(e))
    if isinstance(e, ImageBuildError):
        return Upstream(str(e))
    if isinstance(e, NetdUnavailable):
        return Unavailable(str(e))
    if isinstance(e, NetdError):
        return Upstream(str(e), code=e.code)
    if isinstance(e, RuntimeError_):
        msg = str(e)
        return Unavailable(msg) if msg.startswith("cannot reach Docker") else Upstream(msg)
    return e
