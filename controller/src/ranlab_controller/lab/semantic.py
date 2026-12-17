"""Checks the JSON Schema cannot express: unique names and references."""

from __future__ import annotations

from collections.abc import Iterable

from .errors import Problem
from .models import Lab


def _unique_names(problems: list[Problem], path: str, names: Iterable[str]) -> set[str]:
    """Report duplicate names in a list and return the set of names."""
    seen: set[str] = set()
    for i, name in enumerate(names):
        if name in seen:
            problems.append(Problem(f"{path}/{i}/name", f"duplicate name {name!r}"))
        seen.add(name)
    return seen


def check_semantics(lab: Lab) -> list[Problem]:
    """Return every semantic problem in ``lab``; an empty list means valid.

    Assumes the lab already passed the schema.
    """
    problems: list[Problem] = []
    switches = _unique_names(problems, "/switches", (s.name for s in lab.switches))
    nodes = _unique_names(problems, "/nodes", (n.name for n in lab.nodes))

    # Links: real node and switch, and each node port wired once.
    ports: dict[str, int] = {}  # "node:iface" -> index of the first link that used it
    for i, link in enumerate(lab.links):
        at = f"/links/{i}"
        if link.node not in nodes:
            problems.append(Problem(f"{at}/node", f"unknown node {link.node!r}"))
        if link.switch not in switches:
            problems.append(Problem(f"{at}/switch", f"unknown switch {link.switch!r}"))
        if link.id in ports:
            problems.append(
                Problem(
                    f"{at}/iface", f"port {link.id} is already wired by /links/{ports[link.id]}"
                )
            )
        else:
            ports[link.id] = i

    # Impairments: on a wired port, at most once each.
    impaired: set[str] = set()
    for i, imp in enumerate(lab.impairments):
        port = f"{imp.node}:{imp.iface}"
        if port not in ports:
            problems.append(Problem(f"/impairments/{i}", f"no link for port {port}"))
        if port in impaired:
            problems.append(Problem(f"/impairments/{i}", f"port {port} already has an impairment"))
        impaired.add(port)

    # Streams: unique names, real nodes, no node routed to itself.
    _unique_names(problems, "/streams", (s.name for s in lab.streams))
    for i, stream in enumerate(lab.streams):
        at = f"/streams/{i}"
        if stream.to.node not in nodes:
            problems.append(Problem(f"{at}/to/node", f"unknown node {stream.to.node!r}"))
        for j, src in enumerate(stream.from_.nodes):
            if src not in nodes:
                problems.append(Problem(f"{at}/from/nodes/{j}", f"unknown node {src!r}"))
            if src == stream.to.node:
                problems.append(
                    Problem(f"{at}/from/nodes/{j}", f"node {src!r} cannot stream to itself")
                )
    return problems
