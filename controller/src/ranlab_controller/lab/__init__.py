"""Load and validate lab files (lab.json).

The JSON Schema checks structure; :func:`check_semantics` checks meaning
(cross-references and duplicates). :func:`load` runs both.
"""

from .errors import LabFileError, LabValidationError, Problem
from .load import MAX_FILE_SIZE, load, parse
from .models import Lab, Link, Node, Stream, Switch
from .semantic import check_semantics

__all__ = [
    "MAX_FILE_SIZE",
    "Lab",
    "LabFileError",
    "LabValidationError",
    "Link",
    "Node",
    "Problem",
    "Stream",
    "Switch",
    "check_semantics",
    "load",
    "parse",
]
