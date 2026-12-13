"""SQLite-backed artifact store for OpenPhysics."""

from __future__ import annotations

import threading
from pathlib import Path

from ..common import (
    Actor,
    DraftHandleRecord,
    DraftResolutionState,
    NodeRecord,
    ReviewState,
    Status,
    normalize_draft_handle,
    normalize_label,
    relative_path,
    stable_hash,
    utc_now,
)
from ..logging import ProjectLogger
from ..project import ProjectPaths
from ._internal import (
    ATTRIBUTION_SEVERITY,
    BUSY_TIMEOUT_MS,
    GUIDANCE_ID,
    GUIDANCE_RENDERED_PATH,
    IDENTIFIER_FIELDS,
    REVISION_KEYS,
    WriteResult,
    _InternalMixin,
    normalize_ordered_text_list,
)
from .attention import _AttentionAcksMixin
from .changelog import ChangeLogEntry, _ChangelogMixin
from .communications import _CommunicationsMixin
from .drafts import DraftWriteResult, _DraftsMixin
from .flags import _FlagsMixin
from .graph_hierarchy import _GraphHierarchyMixin
from .migration import SCHEMA_SQL, SCHEMA_VERSION, _MigrationMixin
from .node_annotations import _NodeAnnotationsMixin
from .node_deletion import _NodeDeletionMixin
from .node_layout import _NodeLayoutMixin
from .node_lifecycle import _NodeLifecycleMixin
from .node_metadata import _NodeMetadataMixin
from .node_models import (
    AnnotationRecord,
    BatchItemOutcome,
    BatchWriteResult,
    DeleteInventory,
    DeleteResult,
    FlagHistoryRecord,
    GraphIndex,
    HumanNodeDetail,
    NodeDetail,
    NodeLinkRecord,
    NodeReviewJudgmentRecord,
    NodeWriteResult,
    ProvenanceRecord,
)
from .node_reads import _NodeReadsMixin
from .node_review_judgments import _NodeReviewJudgmentsMixin
from .node_repository import _NodeRepositoryMixin
from .node_writes import _NodeWritesMixin
from .clusters import _ClustersMixin
from .paper_notes import _PaperNotesMixin
from .papers import _PapersMixin
from .product_judgments import _ProductJudgmentsMixin
from .project_guidance import _ProjectGuidanceMixin
from .proposals import _ProposalsMixin
from .project_state import _ProjectStateMixin
from .provenance import _ProvenanceMixin
from .provider_manifests import _ProviderManifestsMixin
from .sessions import _SessionsMixin
from .sharing import _SharingMixin
from .targets import _TargetsMixin

# Public re-export surface of the store package. The private ``_*Mixin`` classes
# are imported for ``OpenPhysicsStore`` to inherit, not to re-export.
__all__ = (
    "OpenPhysicsStore",
    "ensure_project",
    "Actor",
    "DraftHandleRecord",
    "DraftResolutionState",
    "NodeRecord",
    "ReviewState",
    "Status",
    "normalize_draft_handle",
    "normalize_label",
    "relative_path",
    "stable_hash",
    "utc_now",
    "ATTRIBUTION_SEVERITY",
    "BUSY_TIMEOUT_MS",
    "GUIDANCE_ID",
    "GUIDANCE_RENDERED_PATH",
    "IDENTIFIER_FIELDS",
    "REVISION_KEYS",
    "WriteResult",
    "normalize_ordered_text_list",
    "ChangeLogEntry",
    "DraftWriteResult",
    "SCHEMA_SQL",
    "SCHEMA_VERSION",
    "AnnotationRecord",
    "BatchItemOutcome",
    "BatchWriteResult",
    "DeleteInventory",
    "DeleteResult",
    "FlagHistoryRecord",
    "GraphIndex",
    "HumanNodeDetail",
    "NodeDetail",
    "NodeLinkRecord",
    "NodeReviewJudgmentRecord",
    "NodeWriteResult",
    "ProvenanceRecord",
)


def ensure_project(project_root: str | Path | ProjectPaths) -> "OpenPhysicsStore":
    store = OpenPhysicsStore(project_root)
    store.ensure_project()
    return store


class OpenPhysicsStore(
    _MigrationMixin,
    _AttentionAcksMixin,
    _SharingMixin,
    _ChangelogMixin,
    _ProvenanceMixin,
    _ProviderManifestsMixin,
    _FlagsMixin,
    _CommunicationsMixin,
    _SessionsMixin,
    _ProductJudgmentsMixin,
    _NodeReviewJudgmentsMixin,
    _DraftsMixin,
    _GraphHierarchyMixin,
    _NodeLifecycleMixin,
    _NodeDeletionMixin,
    _NodeWritesMixin,
    _ProposalsMixin,
    _NodeReadsMixin,
    _NodeAnnotationsMixin,
    _NodeLayoutMixin,
    _NodeMetadataMixin,
    _NodeRepositoryMixin,
    _PapersMixin,
    _PaperNotesMixin,
    _ClustersMixin,
    _ProjectGuidanceMixin,
    _ProjectStateMixin,
    _TargetsMixin,
    _InternalMixin,
):
    """Primary SQLite store surface."""

    def __init__(
        self,
        project_root: str | Path | ProjectPaths,
        *,
        logger: ProjectLogger | None = None,
    ) -> None:
        self.paths = project_root if isinstance(project_root, ProjectPaths) else ProjectPaths(Path(project_root).resolve())
        self.logger = logger or ProjectLogger(self.paths, process="daemon")
        self._write_batch_local = threading.local()
        # The install-marker claim, per thread: the daemon shares one store
        # object, and only the thread carrying an install through its phases
        # passes the marker its own connections would otherwise wait for.
        self._install_holder_local = threading.local()
        # Labels whose dependency edges have been rewritten since the last cycle
        # sweep — the marker the daemon's reconcile tick drains and walks. Held
        # in this process's memory: it is a hint about where to look, never
        # state, so a daemon that dies with dirt in hand loses nothing a fresh
        # daemon's opening full sweep does not recover.
        self._dependency_dirt: set[str] = set()
        self._dependency_dirt_lock = threading.Lock()
