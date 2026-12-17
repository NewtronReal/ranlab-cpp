"""The FastAPI application.

Thin on purpose: each route parses the request, calls LabService, and shapes
the answer. Blocking work (Docker, netd) runs in a thread pool
(``run_in_threadpool``), so one slow deploy doesn't stall every other request on
the event loop.
"""

from __future__ import annotations

import os
import threading
from collections import deque
from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import FastAPI, Header, Path, Query, Request, Response, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import __version__
from ..lab import LabFileError, LabValidationError, parse
from ..lab.models import Lab
from ..packages import Limits
from ..store import Database, EventLog
from .errors import (
    ApiError,
    Conflict,
    GatewayTimeout,
    Invalid,
    NotFound,
    PayloadTooLarge,
    TooManyRequests,
    Unavailable,
    UnsupportedMediaType,
    Upstream,
)
from .events import EventBus
from .models import (
    CatalogEntry,
    DecodeResult,
    DeployResult,
    DestroyResult,
    EventPage,
    Health,
    InvokeRequest,
    InvokeResult,
    LabDetail,
    LabSummary,
    LinkPatch,
    LinkPatchResult,
    PackageInfo,
    PacketList,
    PortStats,
    Problem,
    Topology,
)
from .service import LabService, StoredLab
from .stream import sse_route, stream_events

MAX_BODY = 1 << 20
LAB_NAME = r"^[a-z]([a-z0-9-]{0,30}[a-z0-9])?$"
IFACE_NAME = r"^[a-zA-Z][a-zA-Z0-9_.-]{0,14}$"  # as in the lab schema
LINK_ID = r"^[a-z]([a-z0-9-]{0,30}[a-z0-9])?:[a-zA-Z][a-zA-Z0-9_.-]{0,14}$"  # node:iface
PROBLEM = "application/problem+json"
ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": Problem, "content": {PROBLEM: {}}} for code in (404, 409, 422, 502, 503)
}

LabName = Path(pattern=LAB_NAME, description="lab name")
NodeName = Path(pattern=LAB_NAME, description="node name (unique within its lab)")
IfaceName = Path(pattern=IFACE_NAME, description="interface name inside the node")


PCAPNG = "application/x-pcapng"
CHUNK = 1 << 20


def _read_pieces(pieces: list[tuple[int, int]]) -> Iterator[bytes]:
    """Streams each segment's complete bytes, then closes the descriptors. pread():
    an offset per call, so no shared file position to get wrong."""
    try:
        for fd, size in pieces:
            off = 0
            while off < size:
                chunk = os.pread(fd, min(CHUNK, size - off), off)
                if not chunk:
                    break
                off += len(chunk)
                yield chunk
    finally:
        for fd, _ in pieces:
            os.close(fd)


def _packet_list(pieces: list[tuple[int, int]], limit: int) -> dict[str, Any]:
    from ..capture import PcapngError, read_packets, summarize

    data = b"".join(_read_pieces(pieces))
    newest: deque[tuple[int, Any]] = deque(maxlen=limit)
    total = 0
    try:
        for i, pkt in enumerate(read_packets(data)):
            newest.append((i, pkt))
            total += 1
    except PcapngError as e:
        raise Upstream(f"capture ring is unreadable: {e}") from e
    direction = {"in": "from_node", "out": "to_node"}  # as the host end saw it
    return {
        "total": total,
        "packets": [
            {
                "index": i,
                "ts_ns": p.ts_ns,
                "direction": direction.get(p.direction, ""),
                "length": p.length,
                "captured": len(p.data),
                **summarize(p.data),
            }
            for i, p in newest
        ],
    }


MAX_DECODE = 200  # frames per tshark run
DECODE_SLOTS = 2  # tshark processes at once, per API


def _ring_packets(pieces: list[tuple[int, int]]) -> list[Any]:
    from ..capture import PcapngError, read_packets

    data = b"".join(_read_pieces(pieces))
    try:
        return list(read_packets(data))
    except PcapngError as e:
        raise Upstream(f"capture ring is unreadable: {e}") from e


def _decode(
    pieces: list[tuple[int, int]], index: int | None, last: int, display_filter: str | None
) -> dict[str, Any]:
    from ..capture.tshark import FilterError, TsharkError, TsharkMissing, decode

    packets = _ring_packets(pieces)
    if index is not None:
        if index >= len(packets):
            raise NotFound(f"the capture ring has {len(packets)} frames; no index {index}")
        window = [(index, packets[index])]
    else:
        start = max(0, len(packets) - last)
        window = list(enumerate(packets))[start:]
    try:
        frames = decode(window, display_filter or None)
    except FilterError as e:
        raise Invalid(f"invalid display filter: {e}", problems=[]) from e
    except TsharkMissing as e:
        raise Unavailable(str(e)) from e
    except TsharkError as e:
        raise Upstream(str(e)) from e
    return {"total": len(packets), "frames": frames}


def _summary(s: StoredLab) -> dict[str, Any]:
    return {
        "name": s.lab.name,
        "description": s.lab.description,
        "status": s.status,
        "error": s.error,
        "nodes": len(s.lab.nodes),
        "links": len(s.lab.links),
        "updated": s.updated.isoformat(),
    }


def _package(r: Any) -> dict[str, Any]:  # PackageRecord
    return {
        "name": r.name,
        "version": r.version,
        "ref": r.ref,
        "kind": r.kind,
        "sha256": r.sha256,
        "imported": r.imported,
        "manifest": r.manifest.raw,
    }


def create_app(
    service: LabService,
    health: Any = None,
    bus: EventBus | None = None,
    packages: Any = None,  # packages.store.PackageStore
    agents: Any = None,  # agenthub.AgentHub
    ports: Any = None,  # portstats.PortStatsPoller
) -> FastAPI:
    decode_slots = threading.BoundedSemaphore(DECODE_SLOTS)
    app = FastAPI(
        title="ranlab-api",
        version=__version__,
        description="Control plane for ranlab, an O-RAN node lab.",
    )
    # Without a bus (some tests, the OpenAPI export) events go to a throwaway log.
    app.state.bus = bus or EventBus(EventLog(Database(":memory:")))

    # -- errors: one shape (problem+json) for everything --------------------------

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, e: ApiError) -> JSONResponse:
        return JSONResponse(e.body(), status_code=e.status, media_type=PROBLEM, headers=e.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, e: RequestValidationError) -> JSONResponse:
        problems = [
            {"path": "/".join(str(p) for p in err["loc"]), "message": err["msg"]}
            for err in e.errors()
        ]
        body = Invalid("the request is invalid", problems=problems).body()
        return JSONResponse(body, status_code=422, media_type=PROBLEM)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, e: StarletteHTTPException) -> JSONResponse:
        from http import HTTPStatus

        body = {
            "type": "about:blank",
            "title": HTTPStatus(e.status_code).phrase,
            "status": e.status_code,
            "detail": str(e.detail),
        }
        return JSONResponse(body, status_code=e.status_code, media_type=PROBLEM)

    # -- routes ----------------------------------------------------------------

    @app.get("/api/v1/health", response_model=Health, tags=["system"])
    async def get_health() -> dict[str, Any]:
        """Whether Docker and netd are reachable. Always 200; see ``status``."""
        if health is None:
            return {"status": "ok", "version": __version__, "docker": "unknown", "netd": "unknown"}
        return await run_in_threadpool(health)

    @app.get("/api/v1/labs", response_model=list[LabSummary], tags=["labs"])
    async def list_labs() -> list[dict[str, Any]]:
        return [_summary(s) for s in service.list()]

    @app.post(
        "/api/v1/labs",
        status_code=201,
        response_model=LabSummary,
        responses={**ERRORS, 413: ERRORS[409], 415: ERRORS[409]},
        tags=["labs"],
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Lab"}}},
            }
        },
    )
    async def create_lab(request: Request, response: Response) -> dict[str, Any]:
        """Store a lab definition (a ``lab.json`` document). Doesn't deploy it."""
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            raise UnsupportedMediaType("send the lab file as application/json")
        body = await request.body()
        if len(body) > MAX_BODY:
            raise PayloadTooLarge(f"lab files are limited to {MAX_BODY} bytes")
        try:
            lab = parse(body)  # the same schema + semantic checks as `ranlab validate`
        except LabValidationError as e:
            raise Invalid(
                f"the lab has {len(e.problems)} problem(s)",
                problems=[{"path": p.path, "message": p.message} for p in e.problems],
            ) from e
        except LabFileError as e:
            raise Invalid(str(e), problems=[]) from e
        stored = service.create(lab)
        response.headers["Location"] = f"/api/v1/labs/{lab.name}"
        return _summary(stored)

    @app.get("/api/v1/labs/{lab}", response_model=LabDetail, responses=ERRORS, tags=["labs"])
    async def get_lab(lab: str = LabName) -> dict[str, Any]:
        s = service.get(lab)
        return {**_summary(s), "definition": s.lab.model_dump(by_alias=True, exclude_none=True)}

    @app.delete("/api/v1/labs/{lab}", status_code=204, responses=ERRORS, tags=["labs"])
    async def delete_lab(lab: str = LabName) -> Response:
        """Forget a lab definition. It must not be deployed."""
        await run_in_threadpool(service.delete, lab)
        return Response(status_code=204)

    @app.post(
        "/api/v1/labs/{lab}/deploy", response_model=DeployResult, responses=ERRORS, tags=["labs"]
    )
    async def deploy_lab(lab: str = LabName) -> dict[str, Any]:
        """Bring the lab up. Idempotent: deploying a deployed lab changes nothing."""
        report = await run_in_threadpool(service.deploy, lab)
        return {
            "lab": lab,
            "status": service.get(lab).status,
            "containers": [vars(c) for c in report.containers],
            "changed": report.changed,
        }

    @app.post(
        "/api/v1/labs/{lab}/destroy", response_model=DestroyResult, responses=ERRORS, tags=["labs"]
    )
    async def destroy_lab(lab: str = LabName) -> dict[str, Any]:
        """Remove the lab's containers and fabric. The definition stays."""
        report = await run_in_threadpool(service.destroy, lab)
        return {
            "lab": lab,
            "status": service.get(lab).status,
            "containers_removed": report.containers_removed,
            "links_deleted": report.links_deleted,
        }

    @app.get(
        "/api/v1/labs/{lab}/topology", response_model=Topology, responses=ERRORS, tags=["labs"]
    )
    async def get_topology(lab: str = LabName) -> dict[str, Any]:
        """The lab as defined, joined with what Docker and netd report now."""
        return await run_in_threadpool(service.topology, lab)

    def _store() -> Any:
        if packages is None:
            raise NotFound("this server has no package store")
        return packages

    @app.get("/api/v1/packages", response_model=list[PackageInfo], tags=["packages"])
    async def list_packages() -> list[dict[str, Any]]:
        return [_package(r) for r in await run_in_threadpool(_store().list)]

    @app.post(
        "/api/v1/packages",
        response_model=PackageInfo,
        status_code=201,
        responses={
            **ERRORS,
            200: {"description": "already imported (same sha256)"},
            413: ERRORS[409],
            415: ERRORS[409],
        },
        tags=["packages"],
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
            }
        },
    )
    async def import_package(request: Request, response: Response) -> dict[str, Any]:
        """Import a ``.rlpkg``. Re-importing identical bytes is a no-op (200); a
        different package under an existing ``name@version`` is a conflict."""
        from ..packages import PackageError
        from ..packages.store import PackageConflict

        store = _store()
        ctype = request.headers.get("content-type", "").split(";")[0].strip()
        if ctype not in ("application/zip", "application/octet-stream"):
            raise UnsupportedMediaType("send the package as application/zip")
        limit = Limits().max_zip_bytes
        body = bytearray()
        async for chunk in request.stream():  # count while receiving, never trust Content-Length
            body += chunk
            if len(body) > limit:
                raise PayloadTooLarge(f"packages are limited to {limit} bytes")
        try:
            record, created = await run_in_threadpool(store.import_bytes, bytes(body))
        except PackageError as e:
            raise Invalid(
                f"the package has {len(e.problems)} problem(s)",
                problems=[{"path": "", "message": p} for p in e.problems],
            ) from e
        except PackageConflict as e:
            raise Conflict(str(e)) from e
        response.status_code = 201 if created else 200
        response.headers["Location"] = f"/api/v1/packages/{record.ref}"
        if created:
            service.events.publish(
                "package.imported", None, None, {"ref": record.ref, "sha256": record.sha256}
            )
        return _package(record)

    @app.get(
        "/api/v1/packages/{ref}", response_model=PackageInfo, responses=ERRORS, tags=["packages"]
    )
    async def get_package(ref: str) -> dict[str, Any]:
        from ..packages.store import PackageNotFound

        try:
            return _package(await run_in_threadpool(_store().get, ref))
        except PackageNotFound as e:
            raise NotFound(str(e)) from e

    def _node(lab: str, node: str) -> Any:  # -> lab.models.Node
        stored = service.get(lab)  # NotFound for an unknown lab
        for n in stored.lab.nodes:
            if n.name == node:
                return n
        raise NotFound(f"lab {lab!r} has no node {node!r}")

    @app.get(
        "/api/v1/labs/{lab}/ports",
        response_model=list[PortStats],
        responses=ERRORS,
        tags=["ports"],
    )
    async def lab_ports(lab: str = LabName) -> list[dict[str, Any]]:
        """Traffic counters of every port of the lab, captured on the host side, with
        rates over the last second. Live updates arrive as `port.stats` events."""
        service.get(lab)  # NotFound for an unknown lab
        return ports.latest(lab) if ports is not None else []

    @app.get(
        "/api/v1/labs/{lab}/nodes/{node}/ports/{iface}/pcap",
        response_class=StreamingResponse,
        responses={200: {"content": {PCAPNG: {}}, "description": "A pcapng file"}, **ERRORS},
        tags=["ports"],
    )
    async def port_pcap(
        lab: str = LabName, node: str = NodeName, iface: str = IfaceName
    ) -> StreamingResponse:
        """The newest traffic of a port (its capture ring, up to 16 MiB) as one pcapng
        file. Opens in Wireshark; VLAN tags are in the frames."""
        pieces = await run_in_threadpool(service.port_capture, lab, node, iface)
        return StreamingResponse(
            _read_pieces(pieces),
            media_type=PCAPNG,
            headers={"Content-Disposition": f'attachment; filename="{lab}-{node}-{iface}.pcapng"'},
        )

    @app.get(
        "/api/v1/labs/{lab}/nodes/{node}/ports/{iface}/packets",
        response_model=PacketList,
        responses=ERRORS,
        tags=["ports"],
    )
    async def port_packets(
        lab: str = LabName,
        node: str = NodeName,
        iface: str = IfaceName,
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    ) -> dict[str, Any]:
        """The newest frames of a port, one summary line each."""
        pieces = await run_in_threadpool(service.port_capture, lab, node, iface)
        return await run_in_threadpool(_packet_list, pieces, limit)

    @app.get(
        "/api/v1/labs/{lab}/nodes/{node}/ports/{iface}/decode",
        response_model=DecodeResult,
        responses=ERRORS,
        tags=["ports"],
    )
    async def port_decode(
        lab: str = LabName,
        node: str = NodeName,
        iface: str = IfaceName,
        index: Annotated[int | None, Query(ge=0, description="One frame, by ring index")] = None,
        last: Annotated[int, Query(ge=1, le=MAX_DECODE)] = 20,
        filter: Annotated[
            str | None, Query(max_length=256, description="A Wireshark display filter")
        ] = None,
    ) -> dict[str, Any]:
        """Deep decode with tshark: one frame (`index`), or the newest `last` frames,
        field by field, optionally narrowed by a display filter (e.g. `ecpri || ptp`).

        Each decode runs a tshark process, so at most DECODE_SLOTS run at once;
        beyond that the answer is 429 with Retry-After, at once (no queue to pile
        up behind a busy UI)."""
        if not decode_slots.acquire(blocking=False):
            raise TooManyRequests(f"{DECODE_SLOTS} decodes are already running", retry_after=1)
        try:
            pieces = await run_in_threadpool(service.port_capture, lab, node, iface)
            return await run_in_threadpool(_decode, pieces, index, last, filter)
        finally:
            decode_slots.release()

    @app.patch(
        "/api/v1/labs/{lab}/links/{link}",
        response_model=LinkPatchResult,
        responses=ERRORS,
        tags=["labs"],
    )
    async def patch_link(
        body: LinkPatch,
        lab: str = LabName,
        link: str = Path(pattern=LINK_ID, description="node:iface, as in the topology"),
    ) -> dict[str, Any]:
        """Change one link at runtime: move it to another switch or VLAN, take it
        down or up, set or clear its impairment (tc netem). The lab definition is
        updated (and checked like a new lab file); a deployed lab's port follows
        at once, the rest of the lab untouched."""
        patch = body.model_dump(exclude_unset=True)
        if not patch:
            raise Invalid("nothing to change", problems=[])
        return await run_in_threadpool(service.patch_link, lab, link, patch)

    @app.get(
        "/api/v1/labs/{lab}/nodes/{node}/apis",
        response_model=list[CatalogEntry],
        responses=ERRORS,
        tags=["nodes"],
    )
    async def node_apis(lab: str = LabName, node: str = NodeName) -> list[dict[str, Any]]:
        """The node's API catalog: APIs its package declares, and the inspectors and
        actions its SDK registered (if it is connected)."""
        n = _node(lab, node)
        out: list[dict[str, Any]] = []
        if n.package and packages is not None:
            from ..packages.store import PackageNotFound

            try:
                record = await run_in_threadpool(packages.get, n.package)
            except PackageNotFound:
                record = None
            for api in (record.manifest.raw.get("apis") or []) if record else []:
                out.append(
                    {
                        "node": node,
                        "source": "manifest",
                        "kind": "api",
                        "name": api["name"],
                        "protocol": api["protocol"],
                        "port": api["port"],
                        "spec": api.get("spec"),
                    }
                )
        session = agents.session(lab, node) if agents is not None else None
        if session is not None:
            for kind, regs in (("inspector", session.inspectors), ("action", session.actions)):
                for r in regs:
                    out.append(
                        {
                            "node": node,
                            "source": "sdk",
                            "kind": kind,
                            "name": r["name"],
                            "protocol": "ranlab",
                            "ui": r.get("ui"),
                            "description": r.get("description"),
                            "inputSchema": r.get("inputSchema"),
                            "outputSchema": r.get("outputSchema"),
                        }
                    )
        return out

    @app.post(
        "/api/v1/labs/{lab}/nodes/{node}/invoke",
        response_model=InvokeResult,
        responses={**ERRORS, 429: ERRORS[409], 504: ERRORS[409]},
        tags=["nodes"],
    )
    async def invoke(
        body: InvokeRequest, lab: str = LabName, node: str = NodeName
    ) -> dict[str, Any]:
        """Call an inspector (read state) or an action (do something) on a node,
        through its SDK connection. Action arguments are checked against the
        action's ``inputSchema`` before the node sees them."""
        from jsonschema import Draft202012Validator
        from jsonschema.exceptions import SchemaError

        from .. import agenthub as ah

        _node(lab, node)
        session = agents.session(lab, node) if agents is not None else None
        if session is None:
            raise Conflict(
                f"node {node!r} has no SDK connection (is it running, and using the SDK?)"
            )
        if body.kind == "action":
            reg = next((a for a in session.actions if a.get("name") == body.name), None)
            schema = reg.get("inputSchema") if reg else None
            if schema:
                try:
                    errors = list(Draft202012Validator(schema).iter_errors(body.args))
                except SchemaError as e:
                    raise Upstream(f"{node} registered an invalid inputSchema: {e.message}") from e
                if errors:
                    raise Invalid(
                        f"the arguments have {len(errors)} problem(s)",
                        problems=[
                            {"path": "/" + "/".join(map(str, e.path)), "message": e.message}
                            for e in errors
                        ],
                    )
        elif body.args:
            raise Invalid("inspectors take no arguments", problems=[])
        try:
            result = await run_in_threadpool(
                agents.invoke, lab, node, body.kind, body.name, body.args, body.timeout
            )
        except ah.UnknownTarget as e:
            raise NotFound(str(e)) from e
        except ah.NotConnected as e:
            raise Conflict(str(e)) from e
        except ah.Busy as e:
            raise TooManyRequests(str(e)) from e
        except ah.InvokeTimeout as e:
            raise GatewayTimeout(str(e)) from e
        except ah.InvokeFailed as e:
            raise Upstream(f"{body.kind} {body.name!r} failed in {node}: {e}") from e
        return {"lab": lab, "node": node, "kind": body.kind, "name": body.name, "result": result}

    @app.get("/api/v1/labs/{lab}/streams", responses=ERRORS, tags=["streams"])
    async def list_streams(lab: str = LabName) -> list[dict[str, Any]]:
        """The lab's stream routes with live counters (queued, delivered, acked)
        while the lab is deployed, else as declared."""
        stored = service.get(lab)
        live = agents.routes(lab) if agents is not None else []
        if live:
            return live
        from ..agenthub.routes import Route

        return [
            {**Route.from_stream(lab, s).describe(), "to": s.to.node} for s in stored.lab.streams
        ]

    @app.get(
        "/api/v1/streams",
        responses={
            **ERRORS,
            200: {"content": {"text/event-stream": {}}, "description": "Server-Sent Events"},
        },
        response_class=Response,
        tags=["streams"],
    )
    async def sse_stream(
        request: Request,
        lab: Annotated[str, Query(pattern=LAB_NAME)],
        route: Annotated[str, Query(description="a stream name from the lab's streams[]")],
        last_event_id: Annotated[int | None, Header(ge=0)] = None,
    ) -> Response:
        """A stream route's events as Server-Sent Events, for tools outside the lab
        (``curl -N``, log shippers, a browser's EventSource). Resumable with the
        ``Last-Event-ID`` header."""
        from fastapi.responses import StreamingResponse

        from ..agenthub.routes import Route

        if bus is None:
            raise NotFound("this server has no event bus")
        stream = next((s for s in service.get(lab).lab.streams if s.name == route), None)
        if stream is None:
            raise NotFound(f"lab {lab!r} has no stream {route!r}")
        return StreamingResponse(
            sse_route(request, bus, Route.from_stream(lab, stream), last_event_id),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/v1/events", response_model=EventPage, tags=["events"])
    async def list_events(
        after: Annotated[int, Query(ge=0, description="return events with seq > after")] = 0,
        lab: Annotated[str | None, Query(pattern=LAB_NAME)] = None,
        node: Annotated[
            str | None, Query(pattern=LAB_NAME, description="one node's events")
        ] = None,
        topic: Annotated[list[str] | None, Query(description="repeat for several topics")] = None,
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
        newest: Annotated[
            bool, Query(description="the last `limit` matches instead of the first")
        ] = False,
    ) -> dict[str, Any]:
        """Stored events, oldest first. Poll with ``after`` = the last seq you saw.

        ``last_seq`` is read *before* the query, so it is a safe place to resume
        the WebSocket from: every event up to it was visible to this query. (Events
        newer than it may appear in both; drop repeats by seq.)
        """
        log: EventLog = app.state.bus.log
        last_seq = await run_in_threadpool(log.last_seq)
        events = await run_in_threadpool(
            log.after, after, lab=lab, node=node, topics=topic, limit=limit, newest=newest
        )
        return {"events": [e.to_dict() for e in events], "last_seq": last_seq}

    @app.websocket("/api/v1/ws")
    async def ws_events(
        ws: WebSocket,
        after: Annotated[int, Query(ge=0)] = 0,
        lab: Annotated[str | None, Query(pattern=LAB_NAME)] = None,
        node: Annotated[str | None, Query(pattern=LAB_NAME)] = None,
        topic: Annotated[list[str] | None, Query()] = None,
    ) -> None:
        """Event stream; see api/stream.py. (WebSockets don't appear in OpenAPI.)"""
        await stream_events(ws, app.state.bus, after, lab, topic or [], node)

    # -- OpenAPI: publish the Lab request schema in components -------------------

    def openapi() -> dict[str, Any]:
        if app.openapi_schema:
            return app.openapi_schema
        spec = get_openapi(
            title=app.title, version=app.version, description=app.description, routes=app.routes
        )
        lab_schema = Lab.model_json_schema(
            by_alias=True, ref_template="#/components/schemas/{model}"
        )
        schemas = spec.setdefault("components", {}).setdefault("schemas", {})
        schemas.update(lab_schema.pop("$defs", {}))
        schemas["Lab"] = lab_schema
        app.openapi_schema = spec
        return spec

    app.openapi = openapi  # type: ignore[method-assign]
    return app
