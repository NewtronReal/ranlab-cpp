"""node.json: schema validation, checks the schema can't express, capability policy."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from posixpath import normpath
from typing import Any

from ..schemas import node_validator
from .archive import PackageError

# Capabilities a package may ask for without admin action. All of them act only
# inside the node's own namespaces. Anything else (SYS_ADMIN, SYS_MODULE, SYS_TIME,
# SYS_PTRACE ...) could reach the host, and needs RANLAB_ALLOW_CAPS=CAP1,CAP2.
DEFAULT_ALLOWED_CAPS = frozenset(
    {"NET_RAW", "NET_ADMIN", "NET_BIND_SERVICE", "SYS_NICE", "IPC_LOCK"}
)


def allowed_capabilities() -> frozenset[str]:
    extra = os.environ.get("RANLAB_ALLOW_CAPS", "")
    return DEFAULT_ALLOWED_CAPS | {c.strip().upper() for c in extra.split(",") if c.strip()}


@dataclass(frozen=True)
class Manifest:
    raw: dict[str, Any]

    @property
    def name(self) -> str:
        return str(self.raw["name"])

    @property
    def version(self) -> str:
        return str(self.raw["version"])

    @property
    def ref(self) -> str:
        return f"{self.name}@{self.version}"

    @property
    def kind(self) -> str:
        return str(self.raw["kind"])

    @property
    def image(self) -> str | None:
        return self.raw.get("image")

    @property
    def build(self) -> dict[str, Any] | None:
        return self.raw.get("build")

    @property
    def runtime(self) -> dict[str, Any]:
        return self.raw.get("runtime") or {}

    @property
    def capabilities(self) -> tuple[str, ...]:
        return tuple(self.runtime.get("capabilities") or ())

    @property
    def interfaces(self) -> list[dict[str, Any]]:
        return list(self.raw.get("interfaces") or [])


def _rel(path: str) -> str | None:
    """A package-relative path, normalized; None if it leaves the package."""
    p = normpath(path.strip("/")) if path not in ("", ".") else "."
    if p.startswith("..") or path.startswith("/"):
        return None
    return p


def parse_manifest(data: bytes, files: set[str] | None = None) -> Manifest:
    """Validates node.json. With ``files`` (the package's file names), also checks
    that every file the manifest points at is really in the package."""
    try:
        doc = json.loads(data)
    except ValueError as e:
        raise PackageError([f"node.json: not valid JSON: {e}"]) from e
    errors = sorted(node_validator().iter_errors(doc), key=lambda e: list(e.path))
    if errors:
        raise PackageError(
            [f"node.json: /{'/'.join(str(p) for p in e.path)}: {e.message}" for e in errors]
        )
    m = Manifest(doc)
    problems: list[str] = []

    names = [i["name"] for i in m.interfaces]
    for dup in sorted({n for n in names if names.count(n) > 1}):
        problems.append(f"node.json: interface {dup!r} is declared twice")

    health = doc.get("health") or {}
    if health.get("type") == "stage" and health.get("stage") not in (doc.get("stages") or []):
        problems.append(f"node.json: health stage {health.get('stage')!r} is not in stages")

    if files is not None:
        if m.build:
            dockerfile = _rel(m.build["dockerfile"])
            context = _rel(m.build.get("context", "."))
            if dockerfile is None or dockerfile not in files:
                problems.append(
                    f"node.json: build.dockerfile {m.build['dockerfile']!r} is not in the package"
                )
            if context is None:
                problems.append(
                    f"node.json: build.context {m.build.get('context')!r} leaves the package"
                )
            elif context != "." and not any(f.startswith(context + "/") for f in files):
                problems.append(
                    f"node.json: build.context {m.build.get('context')!r} is empty or missing"
                )
        for api in doc.get("apis") or []:
            spec = api.get("spec")
            if spec is not None and _rel(spec) not in files:
                problems.append(
                    f"node.json: api {api['name']!r} spec {spec!r} is not in the package"
                )
    if problems:
        raise PackageError(problems)
    return m


def check_capabilities(m: Manifest, allowed: frozenset[str] | None = None) -> None:
    allow = allowed if allowed is not None else allowed_capabilities()
    denied = [c for c in m.capabilities if c not in allow]
    if denied:
        raise PackageError(
            [
                f"{m.ref} asks for capabilities outside the allowlist: {', '.join(denied)}. "
                f"An admin can allow them with RANLAB_ALLOW_CAPS={','.join(denied)}"
            ]
        )
