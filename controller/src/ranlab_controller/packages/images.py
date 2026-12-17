"""From package to runnable image: build (cached by digest) or pull, then resolve
everything a node's container needs."""

from __future__ import annotations

import platform
import tempfile
from dataclasses import dataclass
from pathlib import Path
from posixpath import normpath

import docker
import docker.errors

from .archive import PackageError
from .manifest import check_capabilities
from .store import PackageNotFound, PackageRecord, PackageStore

LABEL_PKG_SHA = "io.ranlab.pkg.sha256"
LABEL_PKG_REF = "io.ranlab.pkg.ref"


class ImageBuildError(Exception):
    pass


@dataclass(frozen=True)
class ResolvedPackage:
    ref: str
    image: str
    command: tuple[str, ...]
    env: dict[str, str]
    capabilities: tuple[str, ...]
    interfaces: frozenset[str]
    log_level: str | None = None  # node.json logging.level, the node's default
    consumes: frozenset[str] | None = None  # node.json consumes (None: not declared)


def host_platform() -> str:
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(
        machine, machine
    )
    return f"linux/{arch}"


def image_tag(record: PackageRecord) -> str:
    # The digest is in the tag, so a different package can never reuse this image.
    return f"ranlab-pkg/{record.name}:{record.version}-{record.sha256[:12]}"


class PackageResolver:
    def __init__(self, store: PackageStore, client: docker.DockerClient | None = None) -> None:
        self._store = store
        self._client = client
        self.builds = 0  # images actually built (tests check the cache with it)

    def _docker(self) -> docker.DockerClient:
        if self._client is None:
            self._client = docker.from_env()
        return self._client

    def resolve(self, ref: str) -> ResolvedPackage:
        record = self._store.get(ref)
        m = record.manifest
        check_capabilities(m)  # policy may have changed since import
        rt = m.runtime
        return ResolvedPackage(
            ref=record.ref,
            image=self.ensure_image(record),
            command=tuple(rt.get("command") or ()),
            env=dict(rt.get("env") or {}),
            capabilities=m.capabilities,
            interfaces=frozenset(i["name"] for i in m.interfaces),
            log_level=(m.raw.get("logging") or {}).get("level"),
            consumes=frozenset(m.raw["consumes"]) if "consumes" in m.raw else None,
        )

    def ensure_image(self, record: PackageRecord) -> str:
        m = record.manifest
        client = self._docker()
        if m.image:
            try:
                client.images.get(m.image)
            except docker.errors.ImageNotFound:
                try:
                    client.images.pull(m.image)
                except docker.errors.APIError as e:
                    raise ImageBuildError(
                        f"{record.ref}: pull {m.image}: {e.explanation or e}"
                    ) from e
            return m.image

        tag = image_tag(record)
        try:
            img = client.images.get(tag)
            if img.labels.get(LABEL_PKG_SHA) == record.sha256:
                return tag  # cache hit: built from exactly these bytes before
        except docker.errors.ImageNotFound:
            pass
        self._build(record, tag)
        return tag

    def _build(self, record: PackageRecord, tag: str) -> None:
        build = record.manifest.build or {}
        platforms = build.get("platforms")
        if platforms and host_platform() not in platforms:
            raise ImageBuildError(
                f"{record.ref} supports {', '.join(platforms)}, not this host ({host_platform()})"
            )
        archive = self._store.open(record)
        with tempfile.TemporaryDirectory(prefix="ranlab-build-") as tmp:
            root = Path(tmp) / "pkg"
            archive.extract(root)
            context = root / normpath(build.get("context", "."))
            # docker build wants the Dockerfile inside the context; the package keeps
            # it next to the context, so copy it in under a name that can't collide.
            dockerfile = context / ".ranlab.Dockerfile"
            dockerfile.write_bytes((root / normpath(build["dockerfile"])).read_bytes())
            try:
                self._docker().images.build(
                    path=str(context),
                    dockerfile=dockerfile.name,
                    tag=tag,
                    buildargs=build.get("args") or {},
                    labels={
                        LABEL_PKG_SHA: record.sha256,
                        LABEL_PKG_REF: record.ref,
                        "io.ranlab.managed": "true",
                    },
                    rm=True,
                    forcerm=True,
                )
            except docker.errors.BuildError as e:
                tail = "".join(str(c.get("stream", c.get("error", ""))) for c in e.build_log)[
                    -1500:
                ]
                raise ImageBuildError(f"{record.ref}: image build failed: {e.msg}\n{tail}") from e
            except docker.errors.APIError as e:
                raise ImageBuildError(
                    f"{record.ref}: image build failed: {e.explanation or e}"
                ) from e
        self.builds += 1


__all__ = [
    "ImageBuildError",
    "PackageError",
    "PackageNotFound",
    "PackageResolver",
    "ResolvedPackage",
    "host_platform",
    "image_tag",
]
