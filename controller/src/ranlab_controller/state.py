"""Lab state shared by the API service and the stores (kept apart to avoid import cycles)."""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import UTC, datetime

from .lab.models import Lab


class LabStatus(enum.StrEnum):
    DEFINED = "defined"
    DEPLOYING = "deploying"
    DEPLOYED = "deployed"
    DESTROYING = "destroying"
    FAILED = "failed"


@dataclass
class StoredLab:
    lab: Lab
    status: LabStatus = LabStatus.DEFINED
    error: str | None = None
    updated: datetime = field(default_factory=lambda: datetime.now(UTC))
