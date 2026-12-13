"""DB-backed literature catalog and capability primitives."""

from .catalog import LiteratureCatalog
from .capability import LiteratureCapability, LiteratureConfig
from .models import IDENTIFIER_PRIORITY, Identifiers, Paper, SearchHit, parse_identifier, sanitize_folder

__all__ = [
    "IDENTIFIER_PRIORITY",
    "Identifiers",
    "LiteratureCatalog",
    "LiteratureCapability",
    "LiteratureConfig",
    "Paper",
    "SearchHit",
    "parse_identifier",
    "sanitize_folder",
]
