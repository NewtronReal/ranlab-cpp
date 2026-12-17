"""Lab nodes as Docker containers, through the Docker Engine API (docker-py).

Two layers:

* Pure functions (``container_spec``, names, labels) decide *what* a node's
  container should look like. They need no Docker and are unit tested.
* ``DockerRuntime`` makes Docker match that decision, idempotently: calling
  ``ensure_node`` twice leaves one container, and a changed spec replaces it.

Ownership is recorded in labels, never guessed from names: everything ranlab
creates carries ``io.ranlab.managed=true`` and ``io.ranlab.lab=<lab>``, and
``remove_lab`` only deletes objects with both labels. A container someone
happened to name ``ranlab-x-y`` is never touched.

Networking: each lab gets one Docker network, ``ranlab-mgmt-<lab>``, for
management traffic (the agent hub, logs). Fronthaul and other lab links are
*not* Docker networks: netd adds them later as veths into the container's
network namespace, which it finds through the PID returned here.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import docker.errors
from docker.models.containers import Container

import docker

from ..lab.models import Lab, Node
from .init import CONTAINER_PATH as INIT_CONTAINER_PATH
from .init import wrap_command

LABEL_MANAGED = "io.ranlab.managed"
LABEL_LAB = "io.ranlab.lab"
LABEL_NODE = "io.ranlab.node"
LABEL_SPEC = "io.ranlab.spec"  # hash of the ContainerSpec the container was made from


class RuntimeError_(Exception):  # trailing _ : the builtin RuntimeError is a different thing
    """A container runtime operation failed. The message says which and why."""


def mgmt_network_name(lab: str) -> str:
    return f"ranlab-mgmt-{lab}"


def container_name(lab: str, node: str) -> str:
    return f"ranlab-{lab}-{node}"


@dataclass(frozen=True)
class ContainerSpec:
    """Everything that decides a node's container. Equal specs, equal containers."""

    name: str
    image: str
    command: tuple[str, ...] | None
    hostname: str
    env: tuple[tuple[str, str], ...]
    labels: tuple[tuple[str, str], ...]
    network: str
    cap_add: tuple[str, ...] = field(default=())
    entrypoint: tuple[str, ...] | None = None  # None: the image's own
    mounts: tuple[tuple[str, str], ...] = ()  # (host path, container path), read-only
    security_opt: tuple[str, ...] = ()

    def digest(self) -> str:
        """A short, stable hash of the spec, stored as a label to detect drift."""
        extra = {"security_opt": self.security_opt} if self.security_opt else {}
        canonical = json.dumps(
            {
                **extra,
                "name": self.name,
                "image": self.image,
                "command": self.command,
                "hostname": self.hostname,
                "env": self.env,
                "labels": self.labels,
                "network": self.network,
                "cap_add": self.cap_add,
                "entrypoint": self.entrypoint,
                "mounts": self.mounts,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode()).hexdigest()[:16]


AGENT_CONTAINER_DIR = "/run/ranlab"
SELINUX_ENFORCE = Path("/sys/fs/selinux/enforce")


def selinux_blocks_agent_socket() -> bool:
    """True when SELinux is enforcing and RANLAB_AGENT_SELINUX isn't ``keep``.

    Under SELinux a container process (type container_t) may not connect to a Unix
    socket served by an ordinary user process (unconfined_t): relabeling the socket
    file is not enough, because ``connectto`` is checked against the *serving
    process's* type. So node containers with an agent socket run unlabeled
    (``label=disable``). RANLAB_AGENT_SELINUX=keep keeps the confinement; then the
    SDK can't reach the hub and runs as a no-op.
    """
    if os.environ.get("RANLAB_AGENT_SELINUX", "") == "keep":
        return False
    try:
        if SELINUX_ENFORCE.read_text().strip() == "1":
            return True
    except OSError:
        pass
    return _daemon_labels_containers()


@functools.cache
def _daemon_labels_containers() -> bool:
    """Whether the Docker daemon puts SELinux labels on containers (``docker info``
    lists ``name=selinux``). The fallback for when selinuxfs can't be read: Docker
    hides /sys/fs/selinux inside containers, so ranlab-api in its own container
    would otherwise think SELinux is off and leave its nodes unable to connect."""
    try:
        info = docker.from_env().info()
    except docker.errors.DockerException:
        return False
    return "name=selinux" in (info.get("SecurityOptions") or [])


def container_spec(
    lab: Lab,
    node: Node,
    cap_add: tuple[str, ...] = (),
    init_binary: Path | None = None,
    image_command: tuple[str, ...] = (),
    package: Any = None,
    agent_dir: Path | None = None,
) -> ContainerSpec:
    """Decides the container for ``node``. Package nodes arrive in Phase 17.

    With ``init_binary``, ranlab-init becomes the entrypoint and waits for the
    node's lab interfaces before running the node's command (or, when the node
    gives none, ``image_command``: the image's own ENTRYPOINT + CMD).

    With ``agent_dir`` (the node's directory in the agent hub), that directory is
    mounted at /run/ranlab, so the SDK finds its socket at /run/ranlab/agent.sock.
    """
    labels = {LABEL_MANAGED: "true", LABEL_LAB: lab.name, LABEL_NODE: node.name}
    if package is not None:  # a ResolvedPackage (packages.images)
        image = package.image
        command: tuple[str, ...] | None = package.command or None
        env = {"RANLAB_LAB": lab.name, "RANLAB_NODE": node.name, **package.env, **node.env}
        cap_add = tuple(sorted(set(cap_add) | set(package.capabilities)))
        labels["io.ranlab.package"] = package.ref
    elif node.image is not None:
        image = node.image
        command = tuple(node.command) if node.command is not None else None
        env = {"RANLAB_LAB": lab.name, "RANLAB_NODE": node.name, **node.env}
    else:
        raise RuntimeError_(f"node {node.name!r}: package {node.package} was not resolved")
    entrypoint = None
    mounts: tuple[tuple[str, str], ...] = ()
    if init_binary is not None:
        run = command if command is not None else image_command
        if not run:
            raise RuntimeError_(
                f"node {node.name!r}: no command, and image {image} has none either"
            )
        ifaces = [link.iface for link in lab.links if link.node == node.name]
        entrypoint = (INIT_CONTAINER_PATH,)
        command = wrap_command(ifaces, run)
        mounts = ((str(init_binary), INIT_CONTAINER_PATH),)
    security_opt: tuple[str, ...] = ()
    if agent_dir is not None:
        # The directory, not the socket file: a restarted hub creates a new socket
        # (a new inode), which a file bind mount would not follow.
        mounts += ((str(agent_dir), AGENT_CONTAINER_DIR),)
        if selinux_blocks_agent_socket():
            security_opt = ("label=disable",)
    return ContainerSpec(
        name=container_name(lab.name, node.name),
        image=image,
        command=command,
        hostname=node.name,
        env=tuple(sorted(env.items())),
        labels=tuple(sorted(labels.items())),
        network=mgmt_network_name(lab.name),
        cap_add=tuple(sorted(cap_add)),
        entrypoint=entrypoint,
        mounts=mounts,
        security_opt=security_opt,
    )


@dataclass(frozen=True)
class NodeContainer:
    node: str
    id: str
    name: str
    pid: int  # the container's init process on the host; its netns is /proc/<pid>/ns/net


class DockerRuntime:
    def __init__(self, client: docker.DockerClient | None = None) -> None:
        try:
            self._client = client or docker.from_env()
            self._client.ping()
        except docker.errors.DockerException as e:
            raise RuntimeError_(f"cannot reach Docker: {e}") from e

    # -- networks ---------------------------------------------------------------

    def ensure_network(self, lab: str) -> None:
        name = mgmt_network_name(lab)
        existing = self._client.networks.list(names=[name])
        # names= is a substring filter in the Docker API, so compare exactly.
        if any(n.name == name for n in existing):
            return
        try:
            self._client.networks.create(
                name,
                driver="bridge",
                labels={LABEL_MANAGED: "true", LABEL_LAB: lab},
            )
        except docker.errors.APIError as e:
            raise RuntimeError_(f"create network {name}: {e.explanation or e}") from e

    # -- containers -------------------------------------------------------------

    def ensure_node(self, spec: ContainerSpec) -> NodeContainer:
        """Makes the container match ``spec`` and be running. Returns its PID."""
        digest = spec.digest()
        current = self._find(spec.name)
        if current is not None and current.labels.get(LABEL_SPEC) != digest:
            current.remove(force=True)  # drifted: replace it
            current = None
        if current is None:
            self._pull_if_missing(spec.image)
            try:
                current = self._client.containers.create(
                    spec.image,
                    command=list(spec.command) if spec.command is not None else None,
                    name=spec.name,
                    hostname=spec.hostname,
                    environment=dict(spec.env),
                    labels={**dict(spec.labels), LABEL_SPEC: digest},
                    network=spec.network,
                    cap_add=list(spec.cap_add) or None,
                    entrypoint=list(spec.entrypoint) if spec.entrypoint is not None else None,
                    volumes={src: {"bind": dst, "mode": "ro"} for src, dst in spec.mounts},
                    security_opt=list(spec.security_opt) or None,
                    detach=True,
                )
            except docker.errors.APIError as e:
                raise RuntimeError_(f"create container {spec.name}: {e.explanation or e}") from e
        if current.status != "running":
            try:
                current.start()
            except docker.errors.APIError as e:
                raise RuntimeError_(f"start container {spec.name}: {e.explanation or e}") from e
        return self._describe(current)

    def image_command(self, image: str) -> tuple[str, ...]:
        """The image's default ENTRYPOINT + CMD (pulling the image if needed)."""
        self._pull_if_missing(image)
        cfg = self._client.images.get(image).attrs.get("Config") or {}
        return tuple((cfg.get("Entrypoint") or []) + (cfg.get("Cmd") or []))

    def node_pid(self, lab: str, node: str) -> int:
        c = self._find(container_name(lab, node))
        if c is None:
            raise RuntimeError_(f"node {node!r} of lab {lab!r} has no container")
        return self._describe(c).pid

    def list_lab(self, lab: str) -> list[NodeContainer]:
        found = self._client.containers.list(
            all=True, filters={"label": [f"{LABEL_MANAGED}=true", f"{LABEL_LAB}={lab}"]}
        )
        return sorted(
            (self._describe(c, require_running=False) for c in found), key=lambda n: n.node
        )

    def remove_lab(self, lab: str) -> int:
        """Removes the lab's containers and network. Idempotent. Returns containers removed."""
        selector = {"label": [f"{LABEL_MANAGED}=true", f"{LABEL_LAB}={lab}"]}
        removed = 0
        for c in self._client.containers.list(all=True, filters=selector):
            try:
                c.remove(force=True)
                removed += 1
            except docker.errors.NotFound:
                pass  # removed meanwhile
        for n in self._client.networks.list(filters=selector):
            with contextlib.suppress(docker.errors.NotFound):  # removed meanwhile
                n.remove()
        return removed

    # -- helpers ----------------------------------------------------------------

    def _find(self, name: str) -> Container | None:
        try:
            c = self._client.containers.get(name)
        except docker.errors.NotFound:
            return None
        if c.labels.get(LABEL_MANAGED) != "true":
            raise RuntimeError_(
                f"a container named {name!r} exists but ranlab did not create it; "
                "remove or rename it"
            )
        return c

    def _pull_if_missing(self, image: str) -> None:
        try:
            self._client.images.get(image)
        except docker.errors.ImageNotFound:
            try:
                self._client.images.pull(image)
            except docker.errors.APIError as e:
                raise RuntimeError_(f"pull {image}: {e.explanation or e}") from e

    @staticmethod
    def _describe(c: Container, require_running: bool = True) -> NodeContainer:
        c.reload()  # attrs are a snapshot; refresh State.Pid
        pid = int(c.attrs["State"]["Pid"])
        if require_running and pid == 0:
            state = c.attrs["State"]
            raise RuntimeError_(
                f"container {c.name} is not running (status {state.get('Status')}, "
                f"exit code {state.get('ExitCode')}); see: docker logs {c.name}"
            )
        return NodeContainer(
            node=c.labels.get(LABEL_NODE, ""), id=c.id or "", name=c.name or "", pid=pid
        )
