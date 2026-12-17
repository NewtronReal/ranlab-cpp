"""The ``ranlab`` command line.

ranlab version             print the version
ranlab validate FILE...    check lab files without deploying them
ranlab up FILE             start a lab: containers, then switches and ports via ranlab-netd
ranlab down LAB            remove a lab, given its file or its name
ranlab serve               run ranlab-api (HTTP) on 127.0.0.1:8080

up and down work directly (Docker + ranlab-netd from this process) or, with
--api URL or $RANLAB_API, through a running ranlab-api.
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import sys
from pathlib import Path
from typing import TextIO

from . import __version__
from .lab import LabFileError, LabValidationError, load

EXIT_OK = 0  # success
EXIT_INVALID = 1  # ran fine, but the input is wrong
EXIT_USAGE = 2  # the command line itself is wrong (argparse also uses 2)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ranlab", description="ranlab: an O-RAN node lab")
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")
    sub.add_parser("version", help="print the version")
    v = sub.add_parser("validate", help="check lab files without deploying them")
    v.add_argument("files", nargs="+", metavar="FILE")
    u = sub.add_parser("up", help="start a lab")
    u.add_argument("file", metavar="FILE")
    u.add_argument("--no-init", action="store_true", help="don't wrap node commands in ranlab-init")
    d = sub.add_parser("down", help="remove a lab")
    d.add_argument("lab", metavar="LAB", help="lab file or lab name")
    srv = sub.add_parser("serve", help="run ranlab-api")
    srv.add_argument("--host", default="127.0.0.1", help="address to bind (default 127.0.0.1)")
    srv.add_argument("--port", type=int, default=8080)
    srv.add_argument(
        "--db",
        metavar="PATH",
        help="SQLite file (default $RANLAB_DB or ~/.local/state/ranlab/ranlab.db)",
    )
    pkg = sub.add_parser("pkg", help="node packages (.rlpkg)")
    psub = pkg.add_subparsers(dest="pkg_command", required=True, metavar="ACTION")
    pb = psub.add_parser("build", help="validate a package directory and zip it")
    pb.add_argument("dir", metavar="DIR")
    pb.add_argument("-o", "--output", metavar="FILE", help="default: NAME-VERSION.rlpkg here")
    pi = psub.add_parser("import", help="check and store a .rlpkg")
    pi.add_argument("file", metavar="FILE")
    pl = psub.add_parser("list", help="list imported packages")
    for sp in (pi, pl):
        sp.add_argument("--db", metavar="PATH", help="SQLite file (default $RANLAB_DB)")
        sp.add_argument("--api", metavar="URL", default=None, help="go through ranlab-api at URL")
    for sp in (u, d, srv):
        sp.add_argument(
            "--netd-socket",
            metavar="PATH",
            help="ranlab-netd socket (default $RANLAB_NETD_SOCKET or /run/ranlab/netd.sock)",
        )
    for sp in (u, d):
        sp.add_argument(
            "--api", metavar="URL", default=None, help="go through ranlab-api at URL ($RANLAB_API)"
        )
    return p


def run(argv: list[str], stdout: TextIO, stderr: TextIO) -> int:
    """``main`` without side effects: returns an exit code, so tests can call it."""
    try:
        args = _parser().parse_args(argv)
    except SystemExit as e:  # argparse exits on bad usage or --help
        return int(e.code or 0)

    if args.command == "version":
        print(f"ranlab {__version__}", file=stdout)
        return EXIT_OK
    if args.command == "serve":
        return _serve(args.host, args.port, args.netd_socket, args.db, stderr)
    api = getattr(args, "api", None) or os.environ.get("RANLAB_API")
    if args.command == "pkg":
        return _pkg(args, api, stdout, stderr)
    if args.command == "up":
        if api:
            return _up_api(args.file, api, stdout, stderr)
        return _up(args.file, args.netd_socket, not args.no_init, stdout, stderr)
    if args.command == "down":
        if api:
            return _down_api(args.lab, api, stdout, stderr)
        return _down(args.lab, args.netd_socket, stdout, stderr)
    return _validate(args.files, stdout, stderr)


def _package_errors() -> tuple[type[Exception], ...]:
    from .packages import PackageError
    from .packages.images import ImageBuildError
    from .packages.store import PackageConflict, PackageNotFound

    return (PackageError, ImageBuildError, PackageConflict, PackageNotFound)


def _local_packages(db: str | None):  # -> PackageStore
    from pathlib import Path

    from .packages.store import PackageStore, default_package_dir
    from .store import Database, default_db_path

    path = Path(db) if db else default_db_path()
    return PackageStore(Database(path), default_package_dir(path))


def _pkg(args: argparse.Namespace, api: str | None, stdout: TextIO, stderr: TextIO) -> int:
    from pathlib import Path

    from .packages import PackageError
    from .packages.build import build_package

    try:
        if args.pkg_command == "build":
            data, m, archive = build_package(Path(args.dir))
            out = Path(args.output or f"{m.name}-{m.version}.rlpkg")
            out.write_bytes(data)
            print(
                f"{out}  {m.ref}  {len(archive.files)} files  sha256:{archive.sha256}", file=stdout
            )
            return EXIT_OK
        if api:
            from .api.client import ApiClient, ApiProblem

            client = ApiClient(api)
            try:
                if args.pkg_command == "import":
                    r = client.request(
                        "POST",
                        "/api/v1/packages",
                        Path(args.file).read_bytes(),
                        content_type="application/zip",
                    )
                    print(f"{r['ref']}  sha256:{r['sha256']}", file=stdout)
                else:
                    for r in client.request("GET", "/api/v1/packages"):
                        print(
                            f"{r['ref']:<32} {r['kind']:<12} {r['sha256'][:12]}  {r['imported']}",
                            file=stdout,
                        )
            except ApiProblem as e:
                print(f"ranlab pkg {args.pkg_command}: {e}", file=stderr)
                for p in e.body.get("problems") or []:
                    print(f"      {p.get('message')}", file=stderr)
                return EXIT_INVALID
            return EXIT_OK
        store = _local_packages(args.db)
        if args.pkg_command == "import":
            record, created = store.import_bytes(Path(args.file).read_bytes())
            note = "imported" if created else "already imported"
            print(f"{record.ref}  sha256:{record.sha256}  ({note})", file=stdout)
        else:
            for r in store.list():
                print(f"{r.ref:<32} {r.kind:<12} {r.sha256[:12]}  {r.imported}", file=stdout)
        return EXIT_OK
    except PackageError as e:
        print(
            f"FAIL  {getattr(args, 'dir', None) or args.file}: {len(e.problems)} problem(s)",
            file=stderr,
        )
        for p in e.problems:
            print(f"      {p}", file=stderr)
        return EXIT_INVALID
    except (OSError, *_package_errors(), ConnectionError) as e:
        print(f"ranlab pkg {args.pkg_command}: {e}", file=stderr)
        return EXIT_INVALID


def _load_or_report(f: str, stderr: TextIO):  # -> Lab | None
    try:
        return load(f)
    except LabValidationError as e:
        print(f"FAIL  {f}: {len(e.problems)} problem(s)", file=stderr)
        for p in e.problems:
            print(f"      {p}", file=stderr)
    except (OSError, LabFileError) as e:
        print(f"FAIL  {f}: {e}", file=stderr)
    return None


def _up(f: str, socket: str | None, use_init: bool, stdout: TextIO, stderr: TextIO) -> int:
    # Imported here so `ranlab validate` works without docker-py installed.
    from . import reconcile
    from .netd import NetdClient, NetdError, NetdUnavailable
    from .runtime import DockerRuntime, RuntimeError_
    from .runtime.init import InitBinaryError, find_init_binary

    lab = _load_or_report(f, stderr)
    if lab is None:
        return EXIT_INVALID
    try:
        init = find_init_binary() if use_init else None
        if use_init and init is None:
            print(
                "note: no static ranlab-init found (make init-static); "
                "nodes start without waiting for their interfaces",
                file=stderr,
            )
        resolver = None
        if any(n.package for n in lab.nodes):
            from .packages.images import PackageResolver

            resolver = PackageResolver(_local_packages(None))
        with NetdClient(socket) as netd:
            report = reconcile.up(lab, DockerRuntime(), netd, init_binary=init, packages=resolver)
    except (
        RuntimeError_,
        NetdError,
        NetdUnavailable,
        InitBinaryError,
        reconcile.LabError,
        *_package_errors(),
    ) as e:
        print(f"ranlab up: {e}", file=stderr)
        return EXIT_INVALID
    for c in report.containers:
        print(f"{c.node:<16} {c.name:<32} pid {c.pid}", file=stdout)
    for change in report.changed:
        print(f"  + {change}", file=stdout)
    what = f"{len(report.changed)} fabric changes" if report.changed else "fabric unchanged"
    print(f"lab {lab.name!r} is up ({len(lab.nodes)} nodes, {what})", file=stdout)
    return EXIT_OK


def _down(target: str, socket: str | None, stdout: TextIO, stderr: TextIO) -> int:
    from . import reconcile
    from .netd import NetdClient, NetdError, NetdUnavailable
    from .runtime import DockerRuntime, RuntimeError_

    name = target
    if Path(target).exists():
        lab = _load_or_report(target, stderr)
        if lab is None:
            return EXIT_INVALID
        name = lab.name
    try:
        with NetdClient(socket) as netd:
            report = reconcile.down(name, DockerRuntime(), netd)
    except NetdUnavailable as e:
        # Still remove the containers: that also removes every veth's node end.
        try:
            removed = DockerRuntime().remove_lab(name)
        except RuntimeError_ as e2:
            print(f"ranlab down: {e2}", file=stderr)
            return EXIT_INVALID
        print(f"ranlab down: removed {removed} containers, but {e}", file=stderr)
        print(
            "ranlab down: bridges may remain; run `ranlab down` again with netd running",
            file=stderr,
        )
        return EXIT_INVALID
    except (RuntimeError_, NetdError) as e:
        print(f"ranlab down: {e}", file=stderr)
        return EXIT_INVALID
    print(
        f"lab {name!r} is down ({report.containers_removed} containers, "
        f"{len(report.links_deleted)} links removed)",
        file=stdout,
    )
    return EXIT_OK


def _serve(host: str, port: int, socket: str | None, db: str | None, stderr: TextIO) -> int:
    import uvicorn

    from .api.main import build_app

    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    if not loopback:
        print(
            f"warning: ranlab-api has no authentication; anyone who can reach {host}:{port} "
            "can start containers on this machine",
            file=stderr,
        )
    uvicorn.run(build_app(socket, db), host=host, port=port)
    return EXIT_OK


def _up_api(f: str, url: str, stdout: TextIO, stderr: TextIO) -> int:
    from .api.client import ApiClient, ApiProblem

    lab = _load_or_report(f, stderr)  # fail fast, with file-relative messages
    if lab is None:
        return EXIT_INVALID
    client = ApiClient(url)
    try:
        try:
            client.request("POST", "/api/v1/labs", Path(f).read_bytes())
        except ApiProblem as e:
            if e.status != 409:
                raise
            stored = client.request("GET", f"/api/v1/labs/{lab.name}")["definition"]
            if stored != lab.model_dump(by_alias=True, exclude_none=True):
                print(
                    f"ranlab up: the API already has a different lab named {lab.name!r}; "
                    f"run `ranlab down {lab.name} --api {url}` first",
                    file=stderr,
                )
                return EXIT_INVALID
        result = client.request("POST", f"/api/v1/labs/{lab.name}/deploy")
    except (ApiProblem, ConnectionError) as e:
        print(f"ranlab up: {e}", file=stderr)
        return EXIT_INVALID
    for c in result["containers"]:
        print(f"{c['node']:<16} {c['name']:<32} pid {c['pid']}", file=stdout)
    for change in result["changed"]:
        print(f"  + {change}", file=stdout)
    n = len(result["changed"])
    what = f"{n} fabric changes" if n else "fabric unchanged"
    print(f"lab {lab.name!r} is up ({len(lab.nodes)} nodes, {what}) via {url}", file=stdout)
    return EXIT_OK


def _down_api(target: str, url: str, stdout: TextIO, stderr: TextIO) -> int:
    from .api.client import ApiClient, ApiProblem

    name = target
    if Path(target).exists():
        lab = _load_or_report(target, stderr)
        if lab is None:
            return EXIT_INVALID
        name = lab.name
    client = ApiClient(url)
    try:
        result = client.request("POST", f"/api/v1/labs/{name}/destroy")
        client.request("DELETE", f"/api/v1/labs/{name}")
    except (ApiProblem, ConnectionError) as e:
        print(f"ranlab down: {e}", file=stderr)
        return EXIT_INVALID
    print(
        f"lab {name!r} is down ({result['containers_removed']} containers, "
        f"{len(result['links_deleted'])} links removed) via {url}",
        file=stdout,
    )
    return EXIT_OK


def _validate(files: list[str], stdout: TextIO, stderr: TextIO) -> int:
    code = EXIT_OK
    for f in files:
        lab = _load_or_report(f, stderr)
        if lab is None:
            code = EXIT_INVALID
        else:
            print(
                f"ok    {f} (lab {lab.name!r}: {len(lab.nodes)} nodes, {len(lab.links)} links)",
                file=stdout,
            )
    return code


def main() -> None:
    sys.exit(run(sys.argv[1:], sys.stdout, sys.stderr))
