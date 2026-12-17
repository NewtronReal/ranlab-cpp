"""Response bodies. Declaring them makes the OpenAPI spec describe real shapes,
which the frontend's TypeScript client is generated from (Phase 24)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class Problem(BaseModel):
    """RFC 9457 problem details; ``problems`` only on 422."""

    type: str = "about:blank"
    title: str
    status: int
    detail: str
    problems: list[dict[str, Any]] | None = None


class PackageInfo(BaseModel):
    name: str
    version: str
    ref: str = Field(description="name@version, as used in a lab's node.package")
    kind: str
    sha256: str = Field(description="digest of the .rlpkg file; identifies it exactly")
    imported: str
    manifest: dict[str, Any] = Field(description="node.json")


class ImpairmentSettings(BaseModel):
    """tc netem on the port's host end (traffic going to the node); lab-file units."""

    model_config = {"extra": "forbid"}
    delayUs: int = Field(default=0, ge=0, le=60_000_000)
    jitterUs: int = Field(default=0, ge=0, le=60_000_000)
    lossPct: float = Field(default=0, ge=0, le=100)
    rateMbit: float = Field(default=0, ge=0, le=1_000_000, description="0 = no rate limit")


class LinkPatch(BaseModel):
    """Only the fields given change. ``impairment: null`` (or all zero) removes it."""

    model_config = {"extra": "forbid"}
    switch: str | None = Field(default=None, pattern=r"^[a-z]([a-z0-9-]{0,30}[a-z0-9])?$")
    mode: Literal["access", "trunk"] | None = None
    vlan: int | None = Field(default=None, ge=1, le=4094, description="access ports")
    vlans: list[int] | None = Field(default=None, description="trunk ports")
    state: Literal["up", "down"] | None = None
    impairment: ImpairmentSettings | None = None


class LinkPatchResult(BaseModel):
    lab: str
    link: dict[str, Any] = Field(description="the link as the lab file now has it")
    impairment: dict[str, Any] | None
    applied: bool = Field(description="true when the lab is deployed and the port followed")
    changed: bool = Field(description="whether the port actually changed (read back first)")


class InvokeRequest(BaseModel):
    kind: Literal["inspector", "action"]
    name: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,64}$")
    args: dict[str, Any] = Field(default_factory=dict, description="actions only")
    timeout: float = Field(default=10.0, gt=0, le=120, description="seconds")


class InvokeResult(BaseModel):
    lab: str
    node: str
    kind: str
    name: str
    result: Any = Field(description="whatever the node's function returned (JSON)")


class Count(BaseModel):
    packets: int
    bytes: int


class PortStats(BaseModel):
    """One captured port (proto/netd.md, capture_stats), with rates added."""

    node: str
    iface: str
    name: str = Field(description="The host-side interface, e.g. rl3fa91c02")
    running: bool
    error: str = ""
    packets: int
    bytes: int
    drops: int = Field(description="Frames lost because capture fell behind")
    from_node: Count
    to_node: Count
    vlans: dict[str, Count] = Field(description='By VLAN id; "0" is untagged')
    ethertypes: dict[str, Count] = Field(description='By EtherType, e.g. "0xaefe" (eCPRI)')
    pps: float
    bps: float = Field(description="Bits per second")
    drops_per_s: float


class Vlan(BaseModel):
    id: int
    pcp: int = Field(description="Priority code point (0-7)")


class PacketSummary(BaseModel):
    """One captured frame, decoded lightly (Ethernet, VLAN, ARP, IP, eCPRI, PTP)."""

    index: int = Field(description="Position in the port's capture ring")
    ts_ns: int = Field(description="Capture time, nanoseconds since the epoch")
    direction: Literal["from_node", "to_node", ""]
    length: int = Field(description="Length on the wire, VLAN tags included")
    captured: int
    src: str | None = None
    dst: str | None = None
    vlans: list[Vlan]
    ethertype: str | None
    protocol: str
    info: str


class PacketList(BaseModel):
    total: int = Field(description="Frames in the capture ring")
    packets: list[PacketSummary] = Field(description="The newest `limit` frames, oldest first")


class DecodedFrame(BaseModel):
    """One frame as tshark decodes it (`tshark -T ek`)."""

    index: int = Field(description="Position in the port's capture ring (as in /packets)")
    timestamp: str | None = None
    layers: dict[str, Any] = Field(
        description="By protocol, then field: e.g. layers.ecpri.ecpri_ecpri_type"
    )


class DecodeResult(BaseModel):
    total: int = Field(description="Frames in the capture ring")
    frames: list[DecodedFrame]


class CatalogEntry(BaseModel):
    """One way to talk to a node (README, API discovery)."""

    node: str
    source: Literal["manifest", "sdk"]
    kind: Literal["api", "inspector", "action"]
    name: str
    protocol: str = Field(description="http, grpc, netconf, or ranlab (via the SDK)")
    port: int | None = None
    spec: str | None = None
    ui: str | None = None
    description: str | None = None
    inputSchema: dict[str, Any] | None = None
    outputSchema: dict[str, Any] | None = None


class LabSummary(BaseModel):
    name: str
    description: str
    status: str = Field(description="defined, deploying, deployed, destroying or failed")
    error: str | None = None
    nodes: int
    links: int
    updated: str


class LabDetail(LabSummary):
    definition: dict[str, Any] = Field(description="the lab file, with defaults filled in")


class ContainerInfo(BaseModel):
    node: str
    name: str
    id: str
    pid: int


class DeployResult(BaseModel):
    lab: str
    status: str
    containers: list[ContainerInfo]
    changed: list[str] = Field(description="fabric changes made; empty when already in place")


class DestroyResult(BaseModel):
    lab: str
    status: str
    containers_removed: int
    links_deleted: list[str]


class NodeContainerState(BaseModel):
    name: str
    id: str
    pid: int
    running: bool


class TopologyNode(BaseModel):
    name: str
    image: str | None
    package: str | None
    container: NodeContainerState | None


class TopologySwitch(BaseModel):
    name: str
    bridge: str | None
    present: bool


class TopologyLink(BaseModel):
    id: str
    node: str
    iface: str
    switch: str
    mode: str
    vlan: int | None
    vlans: list[int] | None
    mtu: int
    state: str
    impairment: dict[str, Any] | None = Field(
        description="tc netem settings (delayUs, jitterUs, lossPct, rateMbit; zeros left out)"
    )
    port: str | None = Field(description="host interface name, when present")
    present: bool
    up: bool


class Topology(BaseModel):
    lab: str
    status: str
    error: str | None
    nodes: list[TopologyNode]
    switches: list[TopologySwitch]
    links: list[TopologyLink]
    warnings: list[str] = Field(description="parts that could not be observed, and why")


class EventModel(BaseModel):
    """The event envelope (README, "Event envelope")."""

    seq: int = Field(description="increases by one per event; resume after the last one seen")
    ts: str = Field(description="ISO 8601 UTC, milliseconds")
    topic: str
    lab: str | None
    node: str | None
    data: dict[str, Any]


class EventPage(BaseModel):
    events: list[EventModel]
    last_seq: int = Field(description="the newest seq that exists, for polling")


class Health(BaseModel):
    status: str = Field(description="ok, or degraded when Docker or netd is unreachable")
    version: str
    docker: str
    netd: str
    netd_capabilities: dict[str, bool] | None = None
