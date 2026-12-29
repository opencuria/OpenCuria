"""The identity of an image deletion target and the graph a deletion approves."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TypedDict


@dataclass(frozen=True)
class DeletionTarget:
    """The owner-scoped object a deletion request is about.

    ``kind`` is ``image``, ``assignment``, ``definition`` or ``captured_image``.
    Owner ``None`` scopes the instance's targets: a global recipe's builds on
    instance runners and their versions.
    """

    organization_id: uuid.UUID | None
    kind: str
    target_id: uuid.UUID


class GraphEntity(TypedDict):
    """An image version or workspace the deletion removes."""

    id: str
    runner_id: str
    owner_id: str | None
    owner_label: str
    name: str


class GraphResource(TypedDict):
    """A physical runner resource inside the cascade."""

    key: str
    image_id: str | None
    workspace_id: str | None
    kind: str
    managed: bool
    aliases: list[str]


class GraphSnapshot(TypedDict):
    """The inventory snapshot that proved one runner's resources."""

    runner_id: str
    snapshot_id: int


class GraphCounts(TypedDict):
    """Number of images and workspaces the deletion removes."""

    images: int
    workspaces: int


class DeletionGraph(TypedDict):
    """Structural approval; observation times do not affect its fingerprint."""

    roots: list[str]
    images: list[GraphEntity]
    workspaces: list[GraphEntity]
    resources: list[GraphResource]
    edges: list[list[str]]
    pins: list[list[str]]
    blockers: list[str]
    snapshots: list[GraphSnapshot]
    counts: GraphCounts
    fingerprint: str
