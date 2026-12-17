"""Typed lab model, mirroring schema/lab.schema.json.

Pydantic plays the role of the Go structs: field names are snake_case in
Python and camelCase in JSON (``delay_us`` <-> ``delayUs``). ``extra="forbid"``
matches DisallowUnknownFields in Go: if the schema allows a field the model
lacks, loading fails, so drift between the two is caught by the tests.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

DEFAULT_DRIVER = "linux-bridge"
DEFAULT_MTU = 1500
DEFAULT_LINK_STATE = "up"
DEFAULT_MAX_RATE_PER_SEC = 200

LogLevel = Literal["debug", "info", "warn", "error"]
Topic = Literal[
    "node.status",
    "node.stage",
    "node.metric",
    "node.log",
    "node.event",
    "port.stats",
    "api.catalog",
]


class _Model(BaseModel):
    model_config = ConfigDict(
        extra="forbid", alias_generator=to_camel, populate_by_name=True, frozen=True
    )


class Switch(_Model):
    name: str
    driver: Literal["linux-bridge"] = DEFAULT_DRIVER


class Logging(_Model):
    level: LogLevel


class Node(_Model):
    name: str
    package: str | None = None  # "name@version"
    image: str | None = None
    command: list[str] | None = None
    env: dict[str, str] = Field(default_factory=dict)
    logging: Logging | None = None  # None means "use the package default"


class Link(_Model):
    node: str
    iface: str
    switch: str
    mode: Literal["access", "trunk"]
    vlan: int | None = None  # access ports
    vlans: list[int] | None = None  # trunk ports
    mtu: int = DEFAULT_MTU
    state: Literal["up", "down"] = DEFAULT_LINK_STATE

    @property
    def id(self) -> str:
        """How the API names a link: ``<node>:<iface>``."""
        return f"{self.node}:{self.iface}"


class Impairment(_Model):
    node: str
    iface: str
    delay_us: int = 0
    jitter_us: int = 0
    loss_pct: float = 0.0
    rate_mbit: float | None = None


class StreamFrom(_Model):
    nodes: list[str]
    topics: list[Topic]


class StreamFilter(_Model):
    min_level: LogLevel | None = None


class StreamTo(_Model):
    node: str


class Stream(_Model):
    name: str
    from_: StreamFrom = Field(alias="from")  # "from" is a Python keyword
    filter: StreamFilter | None = None
    to: StreamTo
    max_rate_per_sec: int = DEFAULT_MAX_RATE_PER_SEC


class Lab(_Model):
    schema_version: Literal["0.1"]
    name: str
    description: str = ""
    switches: list[Switch]
    nodes: list[Node]
    links: list[Link] = Field(default_factory=list)
    impairments: list[Impairment] = Field(default_factory=list)
    streams: list[Stream] = Field(default_factory=list)
