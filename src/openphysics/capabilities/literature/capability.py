"""Literature capability plugin and tool implementations."""

from __future__ import annotations

import asyncio
import os
import re
import time
from collections.abc import Awaitable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from openphysics.common import ReadyCheck, relative_path
from openphysics.errors import LiteratureTimeoutError, NotFoundError, OpenPhysicsError, ValidationError
from openphysics.logging import ProjectLogger
from openphysics.oscompat import expand_user
from openphysics.oscompat.regular_files import path_kind
from openphysics.project import DEFAULT_CONFIG, ProjectPaths

from ..base import (
    CapabilityDefinition,
    CapabilityInstructionBlock,
    CapabilityPlugin,
    CapabilityTool,
    inspection_reason,
)
from .arxiv import (
    ARXIV_API,
    ARXIV_MAX_PAGE_SIZE,
    ArxivClient,
    ArxivError,
    MinIntervalLimiter,
    find_main_tex,
    reclassify_single_file_payload,
)
from .catalog import LiteratureCatalog
from .inspire import INSPIRE_BASE, INSPIRE_MAX_PAGE_SIZE, InspireClient, InspireError, TokenBucket
from .latex import (
    EQ_INDEX_READY,
    EQ_INDEX_UNVERIFIED_PREFIX,
    first_cause as _first_cause,
)
from .models import Identifiers, Paper, SearchHit, parse_identifier
from .pdf import extract_text as extract_pdf_text_impl
from .scholar import ScholarClient


SUPPORTED_LATEX_ENGINES: frozenset[str] = frozenset({"pdflatex", "xelatex", "lualatex"})

# INSPIRE's ``ac`` operator filters on author count; multiple ``ac`` clauses
# AND together (``ac 1->2 and ac 2->3`` keeps only 2-author papers), so an
# injected clause never contradicts an existing one — the tighter bound wins,
# in INSPIRE, not here. Word boundaries keep the detector off substrings like
# "compact" or "Maccarone".
_AC_OPERATOR_RE = re.compile(r"\bac\b\s*\d", re.IGNORECASE)

LITERATURE_TOOL_NAMES: tuple[str, ...] = (
    "search_inspire",
    "search_arxiv",
    "search_scholar",
    "register_papers",
    "fetch_paper",
    "extract_pdf_text",
    "get_references",
    "get_citations",
    "find_papers_citing_all",
    "find_papers_cited_by_all",
    "list_papers",
    "get_paper_metadata",
    "update_paper",
    "resolve_equation",
    "check_literature_consistency",
    "check_citations",
)

_LITERATURE_TOOL_DESCRIPTIONS: dict[str, str] = {
    "search_inspire": "Search INSPIRE-HEP and return compact literature hits.",
    "search_arxiv": "Search arXiv and return compact literature hits.",
    "search_scholar": "Best-effort Google Scholar search when explicitly enabled.",
    "register_papers": "Resolve identifiers, add papers to the catalog, and optionally fetch tier-2 assets.",
    "fetch_paper": "Resolve or register a paper, then download its arXiv source tree (or PDF) and mark it tier 2.",
    "extract_pdf_text": "Extract text from a literature PDF path or a paper identifier, fetching the PDF if absent, which registers the paper and marks it tier 2.",
    "get_references": "Fetch INSPIRE references for a paper with an INSPIRE identity.",
    "get_citations": "Fetch INSPIRE citations for a paper with an INSPIRE identity.",
    "find_papers_citing_all": "Find INSPIRE papers that cite every supplied paper identifier.",
    "find_papers_cited_by_all": "Find INSPIRE papers cited by every supplied paper identifier.",
    "list_papers": "List local literature catalog entries with optional filters.",
    "get_paper_metadata": "Return one local literature catalog entry by identifier.",
    "update_paper": "Update local catalog relevance, tags, or tier for a paper.",
    "resolve_equation": "Resolve a LaTeX equation label or file line for a cataloged source paper.",
    "check_literature_consistency": "Run diagnostic-only consistency checks for the local literature catalog.",
    "check_citations": "Audit paper_references on graph nodes against their cited sources.",
}


@dataclass(slots=True)
class LiteratureConfig:
    enabled: bool = False
    scholar_enabled: bool = False
    default_build_policy: str = "buildable"
    user_agent: str | None = None
    inspire_rate_tokens: int = 14
    arxiv_min_interval_s: float = 3.0
    search_default_limit: int = 20
    citation_result_limit: int = 100
    include_abstracts: bool = False
    default_max_authors: int = 20
    max_pdf_pages: int = 200
    # Outbound-call metering + resilience knobs. ``request_deadline_s`` is the
    # hard wall-clock ceiling on any single literature network call — it spans the
    # concurrency-gate wait, the rate-limit wait, connect, and all retries — so a
    # slow or throttled upstream can never hang the tool (and, transitively, the
    # whole MCP server). ``*_concurrency`` cap concurrent in-flight requests per
    # provider, replacing the accidental serialization the old blocking bridge
    # gave us. The citation knobs bound INSPIRE citation/reference paging: the page
    # size sent to the API, the most pages walked, and a polite delay between them.
    request_deadline_s: float = 30.0
    inspire_concurrency: int = 2
    arxiv_concurrency: int = 1
    citation_page_size: int = 250
    citation_max_pages: int = 4
    citation_inter_page_delay_s: float = 0.2
    # Reachability-probe knobs: how long a cached per-service reachability
    # result is reused before the next readiness refresh re-probes, and the
    # per-service bounded request timeout. Cache-gating means an ordinary refresh
    # reuses the result and at most one bounded probe per service fires per TTL.
    # A *failed* probe gets its own, shorter TTL: an unreachable verdict gates
    # Scout dispatch, so holding it for the full success window keeps the
    # capability degraded long after a transient outage has cleared, whereas a
    # success is stable and costs a request to re-confirm.
    reachability_ttl_s: float = 60.0
    reachability_failure_ttl_s: float = 10.0
    reachability_timeout_s: float = 3.0
    # Lines either side of a cited line searched for the eqLabel token by the
    # citation linter (lit.check_citations); a label outside this window is drift.
    citation_window: int = 8

    @classmethod
    def from_project(cls, paths: ProjectPaths) -> "LiteratureConfig":
        raw = dict(DEFAULT_CONFIG["capabilities"]["literature"])
        raw.update(paths.load_config().get("capabilities", {}).get("literature", {}))
        return cls(
            enabled=bool(raw.get("enabled", False)),
            scholar_enabled=bool(raw.get("scholar_enabled", False)),
            default_build_policy=str(raw.get("default_build_policy") or "buildable"),
            user_agent=raw.get("user_agent"),
            inspire_rate_tokens=int(raw.get("inspire_rate_tokens", 14)),
            arxiv_min_interval_s=float(raw.get("arxiv_min_interval_s", 3.0)),
            search_default_limit=int(raw.get("search_default_limit", 20)),
            citation_result_limit=int(raw.get("citation_result_limit", 100)),
            include_abstracts=bool(raw.get("include_abstracts", False)),
            default_max_authors=int(raw.get("default_max_authors", 20)),
            max_pdf_pages=int(raw.get("max_pdf_pages", 200)),
            request_deadline_s=float(raw.get("request_deadline_s", 30.0)),
            inspire_concurrency=int(raw.get("inspire_concurrency", 2)),
            arxiv_concurrency=int(raw.get("arxiv_concurrency", 1)),
            citation_page_size=int(raw.get("citation_page_size", 250)),
            citation_max_pages=int(raw.get("citation_max_pages", 4)),
            citation_inter_page_delay_s=float(raw.get("citation_inter_page_delay_s", 0.2)),
            reachability_ttl_s=float(raw.get("reachability_ttl_s", 60.0)),
            reachability_failure_ttl_s=float(raw.get("reachability_failure_ttl_s", 10.0)),
            reachability_timeout_s=float(raw.get("reachability_timeout_s", 3.0)),
            citation_window=int(raw.get("citation_window", 8)),
        )


def _probe_failure_detail(exc: BaseException, url: str) -> str:
    """Render a reachability-probe transport failure into the check message.

    The failure class alone ("ConnectError") does not separate the three cases
    the operator has to tell apart: no network, the service down, DNS failing.
    They differ in the underlying message ("Temporary failure in name
    resolution" / "Connection refused" / "timed out"), so the exception type and
    the first cause both appear, alongside the host actually contacted — the
    check labels the *service*, and INSPIRE and arXiv each serve more than one.
    ``first_cause`` bounds it to one line so a long chain cannot swamp the row.
    """
    from urllib.parse import urlsplit

    host = urlsplit(url).hostname or url
    cause = _first_cause(exc)
    kind = type(exc).__name__
    detail = cause if cause == kind else f"{kind}: {cause}"
    return f"{host}: {detail}"


def _tier2_fetch_status(
    source_exc: Exception | None, pdf_exc: Exception | None
) -> str:
    """The registered row's ``status`` after a tier-2 inline fetch of both
    artifacts. Both failing leaves the row at ``registered``: the catalog entry
    exists, nothing was downloaded."""
    if source_exc is None and pdf_exc is None:
        return "downloaded_both"
    if source_exc is None:
        return "downloaded_source"
    if pdf_exc is None:
        return "downloaded_pdf"
    return "registered"


def _tier2_failed_stage(
    source_exc: Exception | None, pdf_exc: Exception | None
) -> str:
    if source_exc is not None and pdf_exc is not None:
        return "source_and_pdf"
    return "source" if source_exc is not None else "pdf"


class LiteratureCapability(CapabilityPlugin):
    """Built-in Literature capability wrapper."""

    definition = CapabilityDefinition(
        capability_id="literature",
        display_name="Literature",
        description="Search and fetch papers from INSPIRE and arXiv.",
        tool_surface=tuple(
            CapabilityTool(name=name, description=_LITERATURE_TOOL_DESCRIPTIONS[name], surface="mcp")
            for name in LITERATURE_TOOL_NAMES
        ),
        instruction_blocks=(
            CapabilityInstructionBlock(
                block_id="capability.literature.search_guidance",
                title="Literature Search Guidance",
                summary="INSPIRE primary for HEP; arXiv fallback; Scholar opt-in only.",
            ),
            CapabilityInstructionBlock(
                block_id="capability.literature.citation_discipline",
                title="Literature Citation Discipline",
                summary="Prefer source over PDF and cite by paper key plus source coordinates.",
            ),
        ),
        provider_constraints=(
            "Network access required. Equation indexing scans source with no requirements and verifies against the paper's PDF; both compile fallbacks (LaTeX engine, pdftex for plain TeX) require the enabled LaTeX capability.",
        ),
    )

    def __init__(
        self,
        paths: ProjectPaths,
        store: Any,
        config: LiteratureConfig | None = None,
        *,
        registry: Any | None = None,
        logger: ProjectLogger | None = None,
    ) -> None:
        self.paths = paths
        self.store = store
        # Live config (read per access) so a config change — search/citation
        # limits, abstract inclusion, author caps, PDF page cap, user agent, the
        # deadline and reachability knobs — takes effect on the next tool call
        # with no MCP restart; an injected config pins the value.
        self._config_override = config
        self.registry = registry
        self.logger = logger or ProjectLogger(paths, process="daemon")
        self.catalog = LiteratureCatalog(store, paths)
        # The limiters and concurrency gates are per-process throttle state that
        # must persist across tool calls rather than reset, so they cannot be a
        # plain re-derived property like `config`. They are instead rebuilt only
        # when the config value that sizes them changes (C90) — see
        # `_limiter_for`. Each slot holds `(sizing_value, object)`; a `None` slot
        # is "not built yet".
        self._inspire_bucket_slot: tuple[int, TokenBucket] | None = None
        self._arxiv_limiter_slot: tuple[float, MinIntervalLimiter] | None = None
        # Per-provider outbound-concurrency gates, shared across all calls on the
        # MCP server's single event loop and passed into the per-call clients like
        # the limiters above. Acquired around each HTTP request so a burst of
        # parallel tool emissions cannot fan out unbounded onto the provider — the
        # explicit replacement for the serialization the old blocking bridge gave
        # us for free. Scholar is best-effort and easily blocked, so it is fully
        # serialized — and takes no config, so it is built once here.
        self._inspire_semaphore_slot: tuple[int, asyncio.Semaphore] | None = None
        self._arxiv_semaphore_slot: tuple[int, asyncio.Semaphore] | None = None
        self._scholar_semaphore = asyncio.Semaphore(1)
        # Cached-on-demand reachability results, keyed by service id. Each entry
        # is ``(ReadyCheck, probed_at_monotonic)``; ``readiness_checks`` reuses a
        # fresh entry (within ``reachability_ttl_s``) and otherwise runs one
        # bounded sync probe. Instance-level so the daemon's long-lived capability
        # keeps the cache warm across readiness refreshes.
        self._reachability_cache: dict[str, tuple[ReadyCheck, float]] = {}

    @property
    def config(self) -> LiteratureConfig:
        return self._config_override or LiteratureConfig.from_project(self.paths)

    # --- Rebuild-on-config-change limiters (C90) ----------------------------
    #
    # The scalar knobs go live through the `config` property above; these do not,
    # because they are not values but *objects carrying state* — a token
    # bucket's remaining tokens, a semaphore's outstanding permits. Re-deriving
    # one per access would reset that state on every call and defeat the
    # throttle entirely. So the object is kept and rebuilt only when the config
    # value that sizes it actually changes.
    #
    # In-flight safety: a client captures the object it was constructed with and
    # both acquires and releases *that* reference (`async with self._semaphore`
    # in `InspireClient`/`ArxivClient`), so replacing the attribute cannot leave
    # a request acquiring one object and releasing another. A request already in
    # flight simply finishes under the limit it started with, and the next
    # request takes the new one — which is the intended semantics for a
    # mid-flight limit change, not a compromise.
    #
    # The two file-backed limiters are additionally safe across the swap because
    # their real state lives in the shared XDG cache file, not the object: a
    # rebuilt `TokenBucket` re-reads the same `ratelimit/inspire.json` and so
    # inherits the tokens already spent rather than granting a fresh burst.

    @staticmethod
    def _limiter_for(slot: Any, sizing: Any, build: Any) -> tuple[Any, Any]:
        """Return ``(slot, object)`` for a config-sized limiter.

        Rebuilds only when ``sizing`` differs from the value the held object was
        built with, so the object — and the throttle state inside it — survives
        every call that did not change the knob.
        """
        if slot is not None and slot[0] == sizing:
            return slot, slot[1]
        built = build()
        return (sizing, built), built

    @property
    def _inspire_bucket(self) -> TokenBucket:
        from . import _rate_limit_state

        tokens = max(1, self.config.inspire_rate_tokens)
        self._inspire_bucket_slot, bucket = self._limiter_for(
            self._inspire_bucket_slot,
            tokens,
            lambda: TokenBucket(
                tokens=tokens,
                # Shared cross-project limiter state under the user XDG cache
                # (`StandardDirs.app_cache_dir("openphysics") / "ratelimit"`).
                state_path=_rate_limit_state.state_file("inspire"),
            ),
        )
        return bucket

    @property
    def _arxiv_limiter(self) -> MinIntervalLimiter:
        from . import _rate_limit_state

        interval = max(0.0, self.config.arxiv_min_interval_s)
        self._arxiv_limiter_slot, limiter = self._limiter_for(
            self._arxiv_limiter_slot,
            interval,
            lambda: MinIntervalLimiter(
                interval, state_path=_rate_limit_state.state_file("arxiv")
            ),
        )
        return limiter

    @property
    def _inspire_semaphore(self) -> asyncio.Semaphore:
        count = max(1, self.config.inspire_concurrency)
        self._inspire_semaphore_slot, semaphore = self._limiter_for(
            self._inspire_semaphore_slot, count, lambda: asyncio.Semaphore(count)
        )
        return semaphore

    @property
    def _arxiv_semaphore(self) -> asyncio.Semaphore:
        count = max(1, self.config.arxiv_concurrency)
        self._arxiv_semaphore_slot, semaphore = self._limiter_for(
            self._arxiv_semaphore_slot, count, lambda: asyncio.Semaphore(count)
        )
        return semaphore

    def enabled(self) -> bool:
        return self.config.enabled

    def mcp_tools(self) -> tuple[CapabilityTool, ...]:
        tools = super().mcp_tools()
        if not self.config.scholar_enabled:
            tools = tuple(tool for tool in tools if tool.name != "search_scholar")
        return tools

    def disabled_readiness_checks(self) -> list[ReadyCheck]:
        return [
            ReadyCheck(
                id="capability_literature_disabled",
                label="Literature",
                status="ready",
                message="Literature capability is disabled for this project.",
            )
        ]

    def host_readiness_checks(self) -> list[ReadyCheck]:
        return self._host_checks(reachability=True)

    def host_screening_checks(self) -> list[ReadyCheck]:
        """The host checks less the two reachability rows, which are the
        network requests and are never ``blocking``."""
        return self._host_checks(reachability=False)

    def _host_checks(self, *, reachability: bool) -> list[ReadyCheck]:
        checks = [
            ReadyCheck(
                id="capability_literature_enabled",
                label="Literature",
                status="ready",
                message="Literature capability is enabled. Network access is required for live search/fetch tools.",
            )
        ]
        # Pre-init, screening must be a pure read: the wizard's page-1 capability
        # section calls capabilities_report before the project exists (the
        # pre-init `capabilities_report` serve), and literature ships enabled, so
        # the write-probe and reachability probes below would create a stray
        # `literature/` dir and fire network I/O in a folder the user has not yet
        # committed to. Those are activation concerns, not screening — skip them
        # until the project is initialized.
        if not self.paths.exists():
            return checks
        try:
            self.paths.literature_dir.mkdir(parents=True, exist_ok=True)
            probe = self.paths.literature_dir / ".openphysics-write-probe"
            probe.write_text("", encoding="utf-8")
            probe.unlink(missing_ok=True)
        except OSError as exc:
            # `warning`, not `blocking`: a write-probe failure is an error-shaped
            # condition (often transient — permissions, disk), and the availability
            # screen (`screen_availability`) strips a capability from role files only
            # on a `blocking` check. The rule is omit-on-confident-absence, fail
            # open on errors — so this degrades (a visible note) rather than strips.
            checks.append(
                ReadyCheck(
                    id="capability_literature_writable",
                    label="Literature folder",
                    status="warning",
                    message=f"literature/ is not writable: {exc}",
                )
            )
        if reachability:
            checks.extend(self._reachability_checks())
        plain_engine = self._plain_tex_engine_check()
        if plain_engine is not None:
            checks.append(plain_engine)
        return checks

    def _plain_tex_engine_check(self) -> ReadyCheck | None:
        """Warn when no pdftex is available for plain-TeX papers. Never blocking.

        Owned by literature, not latex: a plain-TeX engine matters only because
        this capability compiles *foreign* source. A project compiling its own
        LaTeX write-up never needs one, so the check is present only where the
        LaTeX capability is enabled and silent otherwise.

        Absence is never blocking. Most plain-TeX papers index from their source
        with no engine at all; pdftex is the fallback tier for those that do not,
        and a plain-TeX compile that needs it fails with its own clear message.
        """
        latex = self.registry.get("latex") if self.registry is not None else None
        if latex is None or not latex.enabled():
            return None
        resolver = getattr(latex, "resolve_plain_tex_engine", None)
        if resolver is None or resolver() is not None:
            return None
        named = getattr(latex, "plain_tex_engine_not_inspected", None)
        not_inspected = named() if named is not None else None
        if not_inspected is not None:
            path, reason = not_inspected
            return ReadyCheck(
                id="capability_literature_plain_tex_engine",
                label="Plain-TeX engine",
                status="warning",
                message=(
                    f"Plain-TeX engine: {path} could not be accessed ({reason}), "
                    "so plain-TeX papers (harvmac, phyzzx, bare plain TeX) cannot "
                    "be compiled. Most still index from their source without one."
                ),
            )
        return ReadyCheck(
            id="capability_literature_plain_tex_engine",
            label="Plain-TeX engine",
            status="warning",
            message=(
                "No pdftex found, so plain-TeX papers (harvmac, phyzzx, bare "
                "plain TeX) cannot be compiled. Most still index from their "
                "source without one."
            ),
            remedy=(
                "Install TeX Live, or name an existing pdftex with "
                "capabilities.latex.plain_tex_engine_path in the project config."
            ),
        )

    # --- Per-service reachability -------------------------------------------
    #
    # The Orchestrator gates Scout dispatch on whether INSPIRE / arXiv are
    # reachable; the dispatched Scout does not need the signal. INSPIRE and arXiv
    # fail independently (arXiv is INSPIRE's fallback), so they get one check
    # each. Generic internet is provably up (the harness is cloud-backed), so the
    # probe tests per-service *health* — a bounded request proving the service
    # answers — not generic connectivity.
    #
    # Cache-gated: a fresh cached result is reused; only the first refresh after
    # expiry runs a live probe, so an ordinary refresh does no network I/O — the
    # literature contract keeps live INSPIRE/arXiv exercises off the per-refresh
    # path. The probe bypasses the shared rate-limiter — TTL-gating makes its
    # frequency negligible, and it must not compete with real Scout searches for
    # tokens.
    #
    # The two verdicts get different windows. A success holds for
    # ``reachability_ttl_s``; a failure holds only for
    # ``reachability_failure_ttl_s``, because an unreachable verdict is the one
    # that gates Scout dispatch and a transient outage would otherwise keep the
    # capability degraded for the full success window after the service came
    # back. The asymmetry costs at most one extra bounded request per failure
    # window, and only while the service is actually down.
    _REACHABILITY_SERVICES = (
        ("inspire", "INSPIRE", INSPIRE_BASE),
        ("arxiv", "arXiv", ARXIV_API),
    )

    def _reachability_cache_ttl(self, check: ReadyCheck) -> float:
        """How long ``check`` may be reused. Read off the verdict itself so the
        window can never drift from what was cached."""
        config = self.config
        ttl = (
            config.reachability_ttl_s
            if check.status == "ready"
            else config.reachability_failure_ttl_s
        )
        return max(0.0, ttl)

    def _reachability_checks(self) -> list[ReadyCheck]:
        """The two per-service rows, probing only while the capability is on.

        The one probe that stays gated on ``enabled``. Every other host probe
        answers "what is on this machine", which is true of the machine whatever
        the project has switched on, so it runs unconditionally and a toggle
        re-renders from the cached answer. Reachability answers "does this
        service respond to us right now" — a fact about the network, and one
        that costs an outbound request to a third party. A project that has
        switched literature off is not asking INSPIRE or arXiv anything, so
        neither are we.

        The rows stay present so the snapshot carries the same shape either way;
        ``unknown`` is a non-verdict that the availability screen ignores, since
        only a ``blocking`` check screens a capability out.

        The inert row speaks in the past tense because it outlives the state it
        describes: it is frozen into the host snapshot at probe time, and
        switching the capability back on refreshes the reports without
        re-probing the machine, so the row is served for the rest of the
        snapshot's life beside ``enabled: true``.
        """
        if not self.enabled():
            return [
                ReadyCheck(
                    id=f"capability_literature_{service_id}_reachable",
                    label=f"{label} reachability",
                    status="unknown",
                    message=(
                        f"{label} reachability was not probed while the "
                        "Literature capability was disabled."
                    ),
                )
                for service_id, label, _url in self._REACHABILITY_SERVICES
            ]
        now = time.monotonic()
        resolved: dict[str, ReadyCheck] = {}
        pending: list[tuple[str, str, str]] = []
        for service_id, label, url in self._REACHABILITY_SERVICES:
            cached = self._reachability_cache.get(service_id)
            if cached is not None and (now - cached[1]) < self._reachability_cache_ttl(
                cached[0]
            ):
                resolved[service_id] = cached[0]
                continue
            pending.append((service_id, label, url))
        # Each probe is a blocking HTTP round trip bounded at
        # `reachability_timeout_s`, so a miss on both services costs two bounds
        # in series on one worker. One thread per pending service pays one
        # bound for the whole tick. The executor exists only when something is
        # to be probed: an all-cached tick spawns no thread.
        if pending:
            with ThreadPoolExecutor(max_workers=len(pending)) as pool:
                probed = pool.map(
                    lambda service: self._probe_service(*service), pending
                )
                for (service_id, _label, _url), check in zip(pending, probed):
                    self._reachability_cache[service_id] = (check, now)
                    resolved[service_id] = check
        return [resolved[service_id] for service_id, _, _ in self._REACHABILITY_SERVICES]

    def _probe_service(self, service_id: str, label: str, url: str) -> ReadyCheck:
        """One bounded sync reachability probe; never raises.

        A 2xx/3xx/4xx response proves the service answers (a 4xx to a HEAD on the
        API root still means the host is serving). Only a transport failure or
        timeout marks the service unreachable. ``warning`` (not ``blocking``):
        unreachability degrades but does not hard-block — the Orchestrator weighs
        it (e.g. INSPIRE down + arXiv up still allows a fallback Scout).
        """
        import httpx

        from . import _tls

        check_id = f"capability_literature_{service_id}_reachable"
        timeout = max(0.1, self.config.reachability_timeout_s)
        try:
            response = httpx.head(
                url,
                timeout=timeout,
                follow_redirects=True,
                headers={"User-Agent": self.user_agent()},
                verify=_tls.ssl_context(),
            )
            reachable = response.status_code < 500
            detail = f"HTTP {response.status_code}"
        except Exception as exc:  # noqa: BLE001 — probe is advisory; any failure = unreachable
            reachable = False
            detail = _probe_failure_detail(exc, url)
        if reachable:
            return ReadyCheck(
                id=check_id,
                label=f"{label} reachability",
                status="ready",
                message=f"{label} is reachable ({detail}).",
            )
        return ReadyCheck(
            id=check_id,
            label=f"{label} reachability",
            status="warning",
            message=f"{label} is not reachable ({detail}); live search/fetch via {label} will fail.",
        )

    async def search_inspire(
        self,
        query: str,
        *,
        max_results: int | None = None,
        include_abstracts: bool | None = None,
        sort: str = "mostcited",
        max_authors: int | None = None,
    ) -> dict[str, Any]:
        self._require_enabled()
        if sort not in ("mostcited", "mostrecent"):
            raise ValidationError("sort must be 'mostcited' or 'mostrecent'.")
        if max_authors is not None and max_authors < 0:
            raise ValidationError("max_authors must be 0 (no limit) or a positive integer.")
        query = self._apply_author_count(query, max_authors)
        limit = self._search_limit(max_results)
        async with self._inspire_client() as inspire:
            hits, total = await inspire.search(
                query, max_results=limit if limit >= 0 else INSPIRE_MAX_PAGE_SIZE, sort=sort
            )
        return self._search_payload(hits, total=total, include_abstracts=include_abstracts)

    def _apply_author_count(self, query: str, max_authors: int | None) -> str:
        """Fold the author-count policy into the verbatim ``q=`` string.

        - ``max_authors`` unset (``None``): append ``ac 1->{default}`` only
          when the query carries no ``ac`` clause of its own.
        - ``max_authors == 0``: append nothing (caller opts into large
          collaborations).
        - ``max_authors == N > 0``: append ``ac 1->N`` unconditionally; an
          existing ``ac`` in the query intersects with it harmlessly.

        Detection of an existing ``ac`` is a conservative heuristic: a false
        negative only adds a redundant clause INSPIRE intersects away, and a
        false positive merely skips the default — neither changes correctness.

        An empty/whitespace-only query is left untouched: there is nothing to
        AND an ``ac`` clause onto, and a leading ``and ac ...`` would be a
        malformed INSPIRE expression. INSPIRE handles the empty query itself.
        """
        if not query.strip():
            return query
        if max_authors is None:
            limit = self.config.default_max_authors
            if limit <= 0 or _AC_OPERATOR_RE.search(query):
                return query
            return f"{query} and ac 1->{limit}"
        if max_authors == 0:
            return query
        return f"{query} and ac 1->{max_authors}"

    async def search_arxiv(
        self,
        query: str,
        *,
        category: str | list[str] | None = None,
        max_results: int | None = None,
        include_abstracts: bool | None = None,
    ) -> dict[str, Any]:
        self._require_enabled()
        limit = self._search_limit(max_results)
        async with self._arxiv_client() as arxiv:
            hits, total = await arxiv.search(
                query, category=category, max_results=limit if limit >= 0 else ARXIV_MAX_PAGE_SIZE
            )
        return self._search_payload(hits, total=total, include_abstracts=include_abstracts)

    async def search_scholar(self, query: str, *, max_results: int | None = None) -> dict[str, Any]:
        self._require_enabled()
        if not self.config.scholar_enabled:
            raise ValidationError("Scholar search is disabled for this project.")
        limit = self._search_limit(max_results)
        async with ScholarClient(
            semaphore=self._scholar_semaphore, deadline_s=self.config.request_deadline_s
        ) as scholar:
            return await scholar.search(query, max_results=limit if limit >= 0 else 1000)

    async def register_papers(
        self, papers: list[Mapping[str, Any]], *, relevance_only_if_new: bool = False
    ) -> dict[str, Any]:
        """Register one or more papers, each with its own relevance and tier.

        ``papers`` is a list of entries ``{identifiers: [...], relevance: str,
        tier?: 1|2, tags?: [str]}`` (``tier`` defaults to 1; ``tags`` are added
        to the catalog entry at registration, unioned with any tags the row
        already carries — ``update_paper``'s ``add_tags`` semantics).
        One entry registers ONE paper:
        its ``identifiers`` list holds aliases for that paper (INSPIRE texkey,
        arXiv id, …), tried in order until one resolves. One call may mix
        tiers and relevances, so the agent registers a whole batch in a single
        round-trip.

        Identifiers and relevance are whitespace-stripped at the boundary. The
        same identifier appearing in two entries is rejected (the caller would
        otherwise see only the later entry's relevance/tier with no diagnostic).
        Per-paper result rows, errors, and fetch failures carry ``paper_index``
        — the original position in ``papers`` — for cross-entry attribution.
        """
        self._require_enabled()
        if not papers:
            raise ValidationError("papers must contain at least one entry.")
        work: list[tuple[int, list[str], str, int, list[str]]] = []
        for index, paper_spec in enumerate(papers):
            identifiers, relevance_note, tier, tags = self._normalize_register_entry(
                paper_spec, index
            )
            work.append((index, identifiers, relevance_note, tier, tags))
        # Reject the same identifier appearing twice anywhere in the call — the
        # caller would otherwise see only the later entry's relevance/tier with
        # no diagnostic.
        seen: set[str] = set()
        duplicates: list[str] = []
        for _, identifiers, _, _, _ in work:
            for identifier in identifiers:
                if identifier in seen:
                    duplicates.append(identifier)
                else:
                    seen.add(identifier)
        if duplicates:
            raise ValidationError(
                f"papers entries contain duplicate identifier(s): {sorted(set(duplicates))!r}. "
                "Combine them into one entry or remove the duplicates."
            )
        results: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        fetch_failures: list[dict[str, Any]] = []
        # Read the registration default fresh per call — the capability's own
        # config is baked at construction, and this knob must honor a settings
        # change without a daemon restart.
        default_build_policy = LiteratureConfig.from_project(self.paths).default_build_policy
        for paper_index, identifiers, relevance_note, tier, tags in work:
            # Aliases of one paper: first successful resolution wins; the
            # remaining aliases are not resolved (the resolved record already
            # carries the canonical identifier set).
            paper = None
            identifier = identifiers[0]
            alias_failures: list[str] = []
            last_exc: Exception | None = None
            for candidate in identifiers:
                try:
                    paper = await self._resolve_with_fallback(candidate)
                    identifier = candidate
                    break
                except Exception as exc:
                    alias_failures.append(f"{candidate}: {exc}")
                    last_exc = exc
            if paper is None:
                errors.append(
                    {
                        "identifier": "; ".join(identifiers),
                        "paper_index": paper_index,
                        "error": (
                            str(last_exc)
                            if len(identifiers) == 1
                            else "; ".join(alias_failures)
                        ),
                        "type": type(last_exc).__name__,
                    }
                )
                continue
            try:
                paper.relevance = relevance_note
                paper.build_policy = default_build_policy
                # The catalog upsert unions incoming tags with the row's own, so
                # setting them here adds without displacing a curated set — the
                # same semantics `update_paper`'s `add_tags` has.
                paper.tags = tags
                stored = await self.catalog.upsert_metadata(
                    paper, relevance_only_if_new=relevance_only_if_new
                )
                entry: dict[str, Any] = {
                    "identifier": identifier,
                    "paper_index": paper_index,
                    "status": "registered",
                }
                if tier == 2:
                    # Tier 2 means both artifacts: the source tree for the agent
                    # and the PDF for the user. Each is attempted on its own —
                    # neither outcome gates the other. Both read the row this
                    # entry's own resolve just landed.
                    (
                        source_result,
                        source_exc,
                        pdf_result,
                        pdf_exc,
                    ) = await self._attempt_both(
                        self._fetch_source_for(
                            stored, stored.paper_key, defer_prewarm=True
                        ),
                        self._fetch_pdf_for(stored, stored.paper_key),
                    )
                    # Both legs have settled, so the index can be verified
                    # against the PDF this call just downloaded.
                    await self._prewarm_after_both(stored.paper_key, source_result)
                    if source_result is not None:
                        entry["fetch_source"] = source_result
                    if pdf_result is not None:
                        entry["fetch_pdf"] = pdf_result
                    entry["status"] = _tier2_fetch_status(source_exc, pdf_exc)
                    if source_exc is not None and pdf_exc is not None:
                        entry["fetch_error"] = f"source: {source_exc}; pdf: {pdf_exc}"
                    elif source_exc is not None:
                        entry["fetch_warning"] = f"source fetch failed: {source_exc}"
                    elif pdf_exc is not None:
                        entry["fetch_warning"] = f"pdf fetch failed: {pdf_exc}"
                    if source_exc is not None or pdf_exc is not None:
                        failure: dict[str, Any] = {
                            "identifier": identifier,
                            "paper_index": paper_index,
                            "paper_key": stored.paper_key,
                            "stage": _tier2_failed_stage(source_exc, pdf_exc),
                        }
                        if source_exc is not None:
                            failure["source_error"] = str(source_exc)
                        if pdf_exc is not None:
                            failure["pdf_error"] = str(pdf_exc)
                        fetch_failures.append(failure)
                # Snapshot the row *after* the inline fetch, not before: the
                # fetch is what sets tier 2, main_tex, and the equation-index
                # status, so a pre-fetch snapshot reports a tier-2 registration
                # as tier 1 with no source.
                refreshed = await self.catalog.find(stored.paper_key)
                entry["paper"] = (refreshed or stored).to_dict()
                results.append(entry)
            except Exception as exc:
                errors.append(
                    {
                        "identifier": identifier,
                        "paper_index": paper_index,
                        "error": str(exc),
                        "type": type(exc).__name__,
                    }
                )
        return {
            "registered": results,
            "errors": errors,
            "fetch_failures": fetch_failures,
            "count": len(results),
            "error_count": len(errors),
            "fetch_failure_count": len(fetch_failures),
        }

    @staticmethod
    def _normalize_register_entry(
        paper_spec: Mapping[str, Any], index: int
    ) -> tuple[list[str], str, int, list[str]]:
        """Validate one register_papers entry → (identifiers, relevance, tier, tags).

        Identifiers, relevance and tags are whitespace-stripped at the boundary,
        so downstream resolution and the catalog write see clean values.
        """
        if not isinstance(paper_spec, Mapping):
            raise ValidationError(
                f"papers[{index}] must be an object, got {type(paper_spec).__name__}."
            )
        identifiers = paper_spec.get("identifiers")
        if not isinstance(identifiers, list) or not identifiers or not all(
            isinstance(i, str) and i.strip() for i in identifiers
        ):
            raise ValidationError(
                f"papers[{index}].identifiers must be a non-empty list of non-empty strings."
            )
        relevance = paper_spec.get("relevance")
        if not isinstance(relevance, str) or not relevance.strip():
            raise ValidationError(f"papers[{index}].relevance must be a non-empty string.")
        tier = paper_spec.get("tier", 1)
        # Reject bool (True == 1 in Python) and float; require an exact int.
        if isinstance(tier, bool) or not isinstance(tier, int) or tier not in (1, 2):
            raise ValidationError(f"papers[{index}].tier must be 1 or 2.")
        tags = paper_spec.get("tags", [])
        if not isinstance(tags, list) or not all(
            isinstance(tag, str) and tag.strip() for tag in tags
        ):
            raise ValidationError(
                f"papers[{index}].tags must be a list of non-empty strings."
            )
        return (
            [i.strip() for i in identifiers],
            relevance.strip(),
            tier,
            [tag.strip() for tag in tags],
        )

    async def _registered(self, identifier: str) -> Paper:
        """Refresh metadata upstream, falling back to an existing catalog row.

        Both artifact fetches share the same row. A new row uses the current
        registration default build policy."""
        try:
            paper = await self._resolve_with_fallback(identifier)
        except (InspireError, ArxivError, LiteratureTimeoutError) as exc:
            try:
                identifiers = parse_identifier(identifier)
            except ValueError:
                identifiers = None
            stored = await self.catalog.find(identifiers) if identifiers is not None else None
            if stored is not None:
                return stored
            raise OpenPhysicsError(
                f"Could not resolve metadata for {identifier!r} from the literature services."
            ) from exc
        paper.build_policy = LiteratureConfig.from_project(self.paths).default_build_policy
        return await self.catalog.upsert_metadata(paper)

    @staticmethod
    async def _attempt_both(
        source: Awaitable[dict[str, Any]], pdf: Awaitable[dict[str, Any]]
    ) -> tuple[
        dict[str, Any] | None,
        Exception | None,
        dict[str, Any] | None,
        Exception | None,
    ]:
        """Run both downloads, each on its own, returning what each produced.

        The two artifacts serve different readers, so neither failure cancels
        the other attempt. Classifying the four outcomes is the caller's: a
        registration reports them per paper in its own lists, a fetch merges
        them into one result — deliberately different shapes over this one
        skeleton."""
        source_result: dict[str, Any] | None = None
        source_exc: Exception | None = None
        try:
            source_result = await source
        except Exception as exc:  # noqa: BLE001 — classified by the caller
            source_exc = exc
        pdf_result: dict[str, Any] | None = None
        pdf_exc: Exception | None = None
        try:
            pdf_result = await pdf
        except Exception as exc:  # noqa: BLE001 — classified by the caller
            pdf_exc = exc
        return source_result, source_exc, pdf_result, pdf_exc

    async def fetch_source(self, identifier: str) -> dict[str, Any]:
        self._require_enabled()
        return await self._fetch_source_for(await self._registered(identifier), identifier)

    async def _fetch_source_for(
        self, stored: Paper, identifier: str, *, defer_prewarm: bool = False
    ) -> dict[str, Any]:
        """Download the source tree and (unless deferred) prewarm its eqmap.

        ``defer_prewarm`` is for the both-artifact flows: the index wants the
        PDF to verify against, and the source leg runs first, so prewarming
        here would gate on an artifact that has not arrived yet. Those callers
        run the prewarm once after both legs settle and re-inject its two keys
        into the response, so every entry point returns the same shape.
        """
        arxiv_id = stored.identifiers.arxiv_id
        if not arxiv_id:
            raise ValidationError(f"Paper {identifier!r} has no arXiv ID; source download is unavailable.")
        folder_path = self.catalog.literature_dir / stored.folder
        try:
            async with self._arxiv_client() as arxiv:
                source_dir = await arxiv.download_source(arxiv_id, folder_path)
        except ArxivError as exc:
            raise OpenPhysicsError(str(exc)) from exc
        if stored.main_tex:
            from .latex import _read_main_tex

            await asyncio.to_thread(_read_main_tex, source_dir, stored.main_tex)
        else:
            # A non-empty `source/` is returned as it stands, so re-fetching a
            # paper whose single-file payload was misfiled as `main.txt` would
            # otherwise download nothing and find nothing again. Re-run the
            # classifier over the tree already on disk; the heal is in place.
            await asyncio.to_thread(reclassify_single_file_payload, source_dir)
        main_tex = await asyncio.to_thread(find_main_tex, source_dir)
        final = await self.catalog.update_paper(
            stored.paper_key,
            set_tier=2,
            main_tex=main_tex,
            audit_operation="paper_fetch_source",
        )
        result: dict[str, Any] = {
            "paper": final.to_dict(),
            "source_dir": relative_path(source_dir, self.paths.root),
            "main_tex": main_tex,
            "main_tex_full_path": relative_path(source_dir / main_tex, self.paths.root) if main_tex else None,
        }
        if defer_prewarm:
            return result
        # The prewarm is the one place that learns whether this paper's equation
        # numbers can be indexed at all, so its verdict is persisted on the row
        # rather than discarded with the call. Every later reader — metadata,
        # listing, a failing resolve_equation — quotes it instead of rediscovering
        # it by rebuilding.
        eq_index_status = await self._prewarm_eqmap_cache(
            final.paper_key, main_tex=main_tex
        )
        final = await self.catalog.update_paper(
            final.paper_key,
            eq_index_status=eq_index_status,
            audit_operation="paper_fetch_source",
        )
        result["paper"] = final.to_dict()
        result["eqmap_prewarmed"] = eq_index_status == EQ_INDEX_READY
        result["eq_index_status"] = eq_index_status
        return result

    async def _prewarm_after_both(
        self, paper_key: str, source_result: dict[str, Any] | None
    ) -> str | None:
        """Run the deferred prewarm once both artifacts have settled.

        Returns the recorded status, or ``None`` when there was no source leg
        to index. The two response keys the source leg would have carried are
        re-injected by the caller, so the established response contract holds
        at every entry point.
        """
        if source_result is None:
            return None
        main_tex = source_result.get("main_tex")
        status = await self._prewarm_eqmap_cache(paper_key, main_tex=main_tex)
        final = await self.catalog.update_paper(
            paper_key,
            eq_index_status=status,
            audit_operation="paper_fetch_source",
        )
        source_result["paper"] = final.to_dict()
        # Injected under the source leg's own keys, so the response contract
        # holds identically whether the prewarm ran inside that leg or after it.
        source_result["eqmap_prewarmed"] = status == EQ_INDEX_READY
        source_result["eq_index_status"] = status
        return status

    async def _prewarm_eqmap_cache(self, paper_key: str, *, main_tex: str | None) -> str:
        """Build the eqmap cache eagerly and return the paper's equation-index status.

        Prewarming spares the first ``resolve_equation`` call the ~2.6s cold-compile
        cost; the cache is an optimization, not a correctness gate, so every failure
        is caught. The returned status is the durable product: ``ready`` when the
        index built, and otherwise the reason it could not — no ``.tex`` in the
        source archive, no usable LaTeX engine, an index that could not be
        verified, or the first cause of a failed compile. A failure that is none
        of those — a defect in the build itself — records ``internal_error`` and
        puts its diagnosis in the log rather than on the row.
        """
        from .latex import (
            EQ_INDEX_COMPILE_FAILED_PREFIX,
            EQ_INDEX_INTERNAL_ERROR,
            EQ_INDEX_LATEX_UNAVAILABLE,
            EQ_INDEX_NO_TEX_SOURCE,
            resolve_equation,
        )

        if not main_tex:
            return EQ_INDEX_NO_TEX_SOURCE
        try:
            # A sentinel file_line that will not match any real equation
            # forces the cache build via the standard resolver path
            # without claiming a record was found. We accept either the
            # "available_count" payload (cache built) or any LatexError
            # (engine failure / source issue).
            #
            # Both engine providers are passed unresolved: the resolver invokes
            # one only where a compile probe is actually taken, so a paper whose
            # source scan verifies prewarms with LaTeX disabled.
            await resolve_equation(
                self.catalog,
                paper_key,
                latex_argv=self._latex_argv,
                plain_tex_engine=self._plain_tex_engine,
                file_line="__openphysics_prewarm__:0",
            )
            return EQ_INDEX_READY
        except ValidationError:
            # The provider's own refusal, raised unwrapped from inside the
            # resolver: this paper needs an engine it cannot have. A distinct
            # fact from a compile that ran and failed.
            return EQ_INDEX_LATEX_UNAVAILABLE
        except OpenPhysicsError as exc:
            # A domain refusal: the paper, its source, or the host is what
            # failed, and the message is written for the agent that will read it
            # back off the row.
            settled = getattr(exc, "index_status", None)
            if isinstance(settled, str) and settled:
                return settled
            return f"{EQ_INDEX_COMPILE_FAILED_PREFIX}{_first_cause(exc)}"
        except Exception as exc:  # noqa: BLE001 — best-effort prewarm
            # A defect in the index build itself. Stringifying it under the
            # `compile_failed:` prefix would dress a Python fault as a TeX
            # diagnosis and send the reader hunting through the paper's macros;
            # the row says only that the failure was internal, and the diagnosis
            # goes where a maintainer can act on it.
            self.logger.error(
                "capability.literature",
                "eq_index_internal_error",
                "Equation-index prewarm failed on an internal error.",
                context={
                    "paper_key": paper_key,
                    "main_tex": main_tex,
                    "exception_type": type(exc).__name__,
                    "detail": _first_cause(exc),
                },
            )
            return EQ_INDEX_INTERNAL_ERROR

    async def fetch_pdf(self, identifier: str) -> dict[str, Any]:
        self._require_enabled()
        stored = await self._registered(identifier)
        result = await self._fetch_pdf_for(stored, identifier)
        # A row left `index_unverified:` is a row whose index was built but
        # could not be checked against a PDF that had not arrived. It just
        # arrived, so the verdict is re-derived here rather than waiting for a
        # re-fetch of the source. Only this standalone entry point does it: the
        # both-artifact flows already run one prewarm after both legs, and
        # putting the re-trigger in the shared helper would double-build inside
        # a single call.
        refreshed = await self.catalog.find(stored.paper_key)
        if (
            refreshed is not None
            and refreshed.main_tex
            and str(refreshed.eq_index_status or "").startswith(
                EQ_INDEX_UNVERIFIED_PREFIX
            )
        ):
            status = await self._prewarm_eqmap_cache(
                refreshed.paper_key, main_tex=refreshed.main_tex
            )
            final = await self.catalog.update_paper(
                refreshed.paper_key,
                eq_index_status=status,
                audit_operation="paper_fetch_pdf",
            )
            result["paper"] = final.to_dict()
            result["eq_index_status"] = status
        return result

    async def _fetch_pdf_for(self, stored: Paper, identifier: str) -> dict[str, Any]:
        arxiv_id = stored.identifiers.arxiv_id
        if not arxiv_id:
            raise ValidationError(f"Paper {identifier!r} has no arXiv ID; PDF download is unavailable.")
        folder_path = self.catalog.literature_dir / stored.folder
        try:
            async with self._arxiv_client() as arxiv:
                pdf_path = await arxiv.download_pdf(arxiv_id, folder_path)
        except ArxivError as exc:
            raise OpenPhysicsError(str(exc)) from exc
        pdf_bytes = pdf_path.stat().st_size
        final = await self.catalog.update_paper(
            stored.paper_key,
            set_tier=2,
            audit_operation="paper_fetch_pdf",
        )
        return {
            "paper": final.to_dict(),
            "pdf_path": relative_path(pdf_path, self.paths.root),
            "pdf_bytes": pdf_bytes,
        }

    async def fetch_both(self, identifier: str) -> dict[str, Any]:
        """Fetch the source tree and the PDF, each on its own.

        The two artifacts serve different readers, so neither failure cancels
        the other attempt: one artifact landing is a success carrying a warning
        for the other. Only both failing is a failure.

        Both downloads use the same metadata row. With no upstream or catalog
        metadata the fetch refuses before attempting either artifact.
        """
        self._require_enabled()
        stored = await self._registered(identifier)
        source, source_exc, pdf, pdf_exc = await self._attempt_both(
            self._fetch_source_for(stored, identifier, defer_prewarm=True),
            self._fetch_pdf_for(stored, identifier),
        )
        if source is None and pdf is None:
            raise OpenPhysicsError(
                f"Fetching {identifier!r} failed for both artifacts — "
                f"source: {source_exc}; pdf: {pdf_exc}"
            )
        # The index is verified against the paper's PDF, so it is built once
        # both legs have settled rather than inside the source leg, which runs
        # first. It refreshes the source leg's own snapshot in place.
        await self._prewarm_after_both(stored.paper_key, source)
        result: dict[str, Any] = dict(source or {})
        result.update(pdf or {})
        if source is not None:
            # The prewarm ran after the PDF leg took its snapshot, so the
            # source leg now holds the only row state carrying this call's
            # equation-index verdict.
            result["paper"] = source["paper"]
        warnings: list[str] = []
        if source_exc is not None:
            warnings.append(f"source fetch failed: {source_exc}")
        if pdf_exc is not None:
            warnings.append(f"pdf fetch failed: {pdf_exc}")
        if warnings:
            result["warnings"] = warnings
        return result

    async def extract_pdf_text(
        self, path_or_identifier: str, *, max_pages: int | None = None
    ) -> dict[str, Any]:
        self._require_enabled()
        if self._looks_like_pdf_path(path_or_identifier):
            pdf_path = self._resolve_literature_path(path_or_identifier)
        else:
            pdf_path = await self._pdf_path_for_identifier(path_or_identifier)
        cap = self.config.max_pdf_pages
        effective_pages = max_pages
        if cap >= 0:
            effective_pages = cap if effective_pages is None else min(int(effective_pages), cap)
        return await _to_thread_extract_pdf(pdf_path, effective_pages)

    @staticmethod
    def _looks_like_pdf_path(arg: str) -> bool:
        """Distinguish a literature PDF path from a paper identifier.

        A literature path always ends in ``.pdf``; identifiers (arXiv id,
        INSPIRE texkey, DOI, paper_key) never do. Keying on the suffix avoids
        the trap that old-style arXiv ids (``hep-th/9711200``) and DOIs
        (``10.1103/…``) contain ``/`` and would fool a separator-based check.
        """
        return str(arg).lower().endswith(".pdf")

    async def _local_pdf_path(self, identifier: str) -> Path | None:
        """Local-only (no network) lookup: a registered paper's PDF on disk.

        Returns the deterministic ``literature/<folder>/paper.pdf`` path when
        the identifier resolves to a catalog entry whose PDF is already
        downloaded, else ``None``.
        """
        paper = await self.catalog.find(identifier)
        if paper is None:
            return None
        pdf = self.catalog.literature_dir / paper.folder / "paper.pdf"
        # A PDF that could not be inspected is not taken for one never
        # downloaded, which the caller would fetch again.
        found = path_kind(pdf)
        if found.error is not None:
            raise found.error
        return pdf if found.is_file else None

    async def _pdf_path_for_identifier(self, identifier: str) -> Path:
        local = await self._local_pdf_path(identifier)
        if local is not None:
            return local
        # --- AUTO-FETCH POLICY SEAM (currently: full auto) -------------------
        # The single point that decides what happens when an identifier has no
        # local PDF. Snip or gate here to change strategy without touching the
        # routing above:
        #   * registered-only: raise if catalog.find(identifier) is None
        #   * error out:       raise NotFoundError("no local PDF; run lit.fetch_paper(kind='pdf') first")
        #   * config setting:  branch on e.g. self.config.auto_fetch_on_extract
        result = await self.fetch_pdf(identifier)  # the one fetch util: resolve+register+download(+tier-2)
        # Rebuild the path from fetch_pdf's own result (pdf_path is relative to
        # the project root) rather than re-resolving the identifier: fetch_pdf
        # raises when the paper has no arXiv id, and using its result keeps the
        # path correct even if INSPIRE canonicalized the stored row's
        # identifiers away from the string the caller passed.
        return self.paths.root / result["pdf_path"]
        # ---------------------------------------------------------------------

    async def get_references(self, identifier: str, *, max_results: int | None = None) -> dict[str, Any]:
        self._require_enabled()
        ids = await self._resolve_inspire_identifiers(identifier)
        limit = self._citation_limit(max_results)
        async with self._inspire_client() as inspire:
            hits, total = await inspire.references(ids, max_results=limit)
        return self._citation_payload(hits, total=total, max_results=max_results)

    async def get_citations(self, identifier: str, *, max_results: int | None = None) -> dict[str, Any]:
        self._require_enabled()
        ids = await self._resolve_inspire_identifiers(identifier)
        limit = self._citation_limit(max_results)
        async with self._inspire_client() as inspire:
            hits, total = await inspire.citations(ids, max_results=limit)
        return self._citation_payload(hits, total=total, max_results=max_results)

    async def find_papers_citing_all(self, identifiers: list[str], *, max_results: int | None = None) -> dict[str, Any]:
        self._require_enabled()
        if not identifiers:
            raise ValidationError("identifiers must contain at least one entry.")
        limit = self._citation_limit(max_results)
        ids = [await self._resolve_inspire_identifiers(identifier) for identifier in identifiers]
        async with self._inspire_client() as inspire:
            hits, total = await inspire.papers_citing_all(ids, max_results=limit)
        payload = self._citation_payload(hits, total=total, max_results=max_results)
        payload["input_count"] = len(identifiers)
        return payload

    async def find_papers_cited_by_all(self, identifiers: list[str], *, max_results: int | None = None) -> dict[str, Any]:
        self._require_enabled()
        if not identifiers:
            raise ValidationError("identifiers must contain at least one entry.")
        limit = self._citation_limit(max_results)
        ids = [await self._resolve_inspire_identifiers(identifier) for identifier in identifiers]
        async with self._inspire_client() as inspire:
            hits, total = await inspire.papers_cited_by_all(ids, max_results=limit)
        payload = self._citation_payload(hits, total=total, max_results=max_results)
        payload["input_count"] = len(identifiers)
        return payload

    async def list_papers(
        self,
        *,
        tier: int | None = None,
        tag: str | None = None,
        author: str | None = None,
        year: int | None = None,
        limit: int | None = 100,
        fields: str | None = None,
    ) -> dict[str, Any]:
        self._require_enabled()
        papers = await self.catalog.list(tier=tier, tag=tag, author=author, year=year, limit=limit)
        full = fields == "all"
        rows = [paper.to_dict() if full else paper.to_list_dict() for paper in papers]
        return {"papers": rows, "count": len(papers)}

    async def get_paper(self, identifier: str) -> dict[str, Any]:
        self._require_enabled()
        paper = await self.catalog.find(identifier)
        if paper is None:
            raise NotFoundError(f"No catalog entry for {identifier!r}")
        return paper.to_dict()

    async def update_paper(
        self,
        identifier: str,
        *,
        relevance: str | None = None,
        add_tags: list[str] | None = None,
        remove_tags: list[str] | None = None,
        set_tier: int | None = None,
        set_build_policy: str | None = None,
        main_tex: str | None = None,
    ) -> dict[str, Any]:
        self._require_enabled()
        if main_tex is not None:
            main_tex = await self._validated_main_tex(identifier, main_tex)
        paper = await self.catalog.update_paper(
            identifier,
            relevance=relevance,
            add_tags=add_tags,
            remove_tags=remove_tags,
            set_tier=set_tier,
            set_build_policy=set_build_policy,
            main_tex=main_tex,
        )
        if main_tex is not None:
            # `eq_index_status` is the fetch-time prewarm's verdict about a
            # source tree that had no indexable file. Naming one is a different
            # tree, so the verdict is re-derived here rather than left standing.
            paper = await self.catalog.update_paper(
                paper.paper_key,
                eq_index_status=await self._prewarm_eqmap_cache(
                    paper.paper_key, main_tex=main_tex
                ),
                audit_operation="paper_main_tex_recovered",
            )
        return paper.to_dict()

    async def _validated_main_tex(self, identifier: str, main_tex: str) -> str:
        """Normalize a caller-supplied ``main_tex`` to a path under ``source/``.

        The value drives a compile, so it is checked against the paper's own
        source tree here rather than surfacing as a compile failure later:
        the path must resolve inside ``literature/<folder>/source/`` and name an
        existing file. Accepted either bare (``ms.tex``) or ``source/``-prefixed;
        both are stored in the bare form the resolver expects.
        """
        paper = await self.catalog.find(identifier)
        if paper is None:
            raise NotFoundError(f"No catalog entry for {identifier!r}")
        source_dir = self.catalog.literature_dir / paper.folder / "source"
        if not os.path.isdir(source_dir):
            raise ValidationError(
                f"Paper {paper.paper_key!r} has no downloaded source tree, so "
                "main_tex cannot be set. Download it with lit.fetch_paper first."
            )
        relative = Path(str(main_tex).strip())
        if relative.parts and relative.parts[0] == "source":
            relative = Path(*relative.parts[1:])
        candidate = Path(os.path.realpath(source_dir / relative))
        source_root = Path(os.path.realpath(source_dir))
        if relative.is_absolute() or not candidate.is_relative_to(source_root):
            raise ValidationError(
                f"main_tex must be a path inside the paper's source tree; "
                f"{main_tex!r} is outside literature/{paper.folder}/source/."
            )
        found = path_kind(candidate)
        if found.error is not None:
            raise ValidationError(
                f"main_tex {main_tex!r} could not be accessed "
                f"({inspection_reason(found.error)})."
            )
        if not found.is_file:
            raise ValidationError(
                f"main_tex {main_tex!r} does not exist under "
                f"literature/{paper.folder}/source/."
            )
        return candidate.relative_to(source_root).as_posix()

    async def resolve_equation(
        self,
        paper_key: str,
        *,
        label: str | None = None,
        file_line: str | None = None,
        auto_promote: bool = False,
    ) -> dict[str, Any]:
        from .latex import resolve_equation as _resolve_equation

        self._require_enabled()
        if auto_promote:
            existing = await self.catalog.find(paper_key)
            if existing is not None and existing.tier == 1:
                # Both artifacts, which is what tier 2 means: the source tree
                # for the agent and the PDF for the user. The index also needs
                # the PDF — a scan-verified map is a claim about it — and the
                # paper's format is not knowable before the source is on disk,
                # so a source-only promotion would strand exactly the papers
                # this call exists to make resolvable.
                await self.fetch_both(existing.paper_key)
        return await _resolve_equation(
            self.catalog,
            paper_key,
            # Engines are acquired lazily, and only where a compile probe is
            # actually taken: a paper whose source scan verifies indexes with
            # the LaTeX capability disabled, whatever its format. Both probe
            # tiers need it enabled.
            latex_argv=self._latex_argv,
            plain_tex_engine=self._plain_tex_engine,
            label=label,
            file_line=file_line,
        )

    async def check_literature_consistency(self, *, check_inspire: bool = False) -> dict[str, Any]:
        self._require_enabled()
        if check_inspire:
            async with self._inspire_client() as inspire:
                return await self.catalog.check_consistency(inspire_client=inspire)
        return await self.catalog.check_consistency()

    async def check_citations(self, *, label: str | None = None) -> dict[str, Any]:
        """Audit paper_references on graph nodes against their cited sources."""
        self._require_enabled()
        from .citations import check_citations as _check_citations

        return await _check_citations(
            self.store, self.catalog, window=self.config.citation_window, label=label
        )

    async def _resolve_with_fallback(self, identifier: str) -> Paper:
        try:
            async with self._inspire_client() as inspire:
                paper = await inspire.resolve(identifier)
                paper.bibtex = await inspire.fetch_bibtex(paper.identifiers)
                return paper
        except InspireError as inspire_exc:
            try:
                parsed = parse_identifier(identifier)
            except ValueError:
                raise inspire_exc
            if not parsed.arxiv_id:
                raise inspire_exc
            async with self._arxiv_client() as arxiv:
                paper = await arxiv.fetch_by_arxiv(parsed.arxiv_id)
            return paper

    async def _resolve_inspire_identifiers(self, identifier: str) -> Identifiers:
        catalog_paper = await self.catalog.find(identifier)
        if catalog_paper and not catalog_paper.identifiers.inspire_texkey:
            raise ValidationError(
                f"Paper {catalog_paper.paper_key!r} is arXiv-only; INSPIRE citation graph is unavailable until it resolves through INSPIRE."
            )
        try:
            async with self._inspire_client() as inspire:
                return (await inspire.resolve(identifier)).identifiers
        except InspireError:
            if catalog_paper is not None:
                raise ValidationError(
                    f"INSPIRE citation graph unavailable for {catalog_paper.paper_key!r}; this row has no live INSPIRE resolution."
                )
            raise

    def _search_payload(
        self, hits: list[SearchHit], *, total: int, include_abstracts: bool | None
    ) -> dict[str, Any]:
        include = self.config.include_abstracts if include_abstracts is None else bool(include_abstracts)
        shown = len(hits)
        total = max(total, shown)
        return {
            "hits": [hit.to_dict(include_abstract=include) for hit in hits],
            "total_count": total,
            "shown_count": shown,
            "omitted_count": total - shown,
            "truncated": shown < total,
        }

    def _citation_payload(
        self, hits: list[SearchHit], *, total: int, max_results: int | None
    ) -> dict[str, Any]:
        limit = self._citation_limit(max_results)
        shown = hits if limit < 0 else hits[:limit]
        return {
            "hits": [hit.to_dict(include_abstract=False) for hit in shown],
            "total_count": total,
            "shown_count": len(shown),
            "omitted_count": max(0, total - len(shown)),
            "truncated": len(shown) < total,
            # True when we deliberately stopped fetching before exhausting the
            # upstream set (result cap or page cap) — the graph is bounded, not
            # complete. Distinct from ``truncated`` (display slice).
            "capped_upstream": len(hits) < total,
        }

    def _search_limit(self, requested: int | None) -> int:
        raw = self.config.search_default_limit if requested is None else int(requested)
        if raw < 0:
            return raw
        return max(1, raw)

    def _citation_limit(self, requested: int | None) -> int:
        raw = self.config.citation_result_limit if requested is None else int(requested)
        max_limit = self.config.citation_result_limit
        if raw < 0 or max_limit < 0:
            return raw
        return max(1, min(raw, max_limit))

    def _resolve_literature_path(self, raw_path: str) -> Path:
        path = expand_user(raw_path)
        if not path.is_absolute():
            path = self.paths.root / path
        literature_root = Path(os.path.realpath(self.paths.literature_dir))
        try:
            # ``realpath`` raises ValueError for a path that holds a null
            # character; ``relative_to`` for one outside the tree.
            resolved = Path(os.path.realpath(path))
            resolved.relative_to(literature_root)
        except ValueError as exc:
            raise ValidationError("PDF extraction is restricted to the project literature/ tree.") from exc
        return resolved

    def _inspire_client(self) -> InspireClient:
        return InspireClient(
            user_agent=self.user_agent(),
            bucket=self._inspire_bucket,
            semaphore=self._inspire_semaphore,
            deadline_s=self.config.request_deadline_s,
            page_size=self.config.citation_page_size,
            max_pages=self.config.citation_max_pages,
            inter_page_delay_s=self.config.citation_inter_page_delay_s,
        )

    def _arxiv_client(self) -> ArxivClient:
        return ArxivClient(
            user_agent=self.user_agent(),
            limiter=self._arxiv_limiter,
            semaphore=self._arxiv_semaphore,
            deadline_s=self.config.request_deadline_s,
        )

    def _plain_tex_engine(self) -> str | None:
        """Resolve pdftex for the plain-TeX probe tier, or ``None``.

        ``None`` rather than a raise, at every step: this tier is a *fallback*
        that runs only after a plain-TeX scan has already failed to verify, and
        its absence leaves that refusal standing with its own diagnostic. A
        raise here would replace an accurate message about the paper with one
        about the host.

        The LaTeX capability owns TeX engine resolution, including this one —
        the plain-TeX engine sits in the same install as the LaTeX engines — and
        its enabled toggle is the user's one knob over every TeX child the
        backend spawns. A disabled capability withholds this engine exactly as a
        host without pdftex does, and the scan's refusal stands terminal.
        """
        latex = self.registry.get("latex") if self.registry is not None else None
        if latex is None or not latex.enabled():
            return None
        resolver = getattr(latex, "resolve_plain_tex_engine", None)
        if resolver is None:
            return None
        try:
            return resolver()
        except Exception:  # noqa: BLE001 - a fallback tier never raises
            return None

    def _latex_argv(self) -> list[str]:
        latex = self.registry.get("latex") if self.registry is not None else None
        if latex is None or not latex.enabled():
            raise ValidationError("resolve_equation requires the LaTeX capability to be enabled.")
        engine = getattr(getattr(latex, "config", None), "engine", "pdflatex")
        if str(engine) not in SUPPORTED_LATEX_ENGINES:
            supported = ", ".join(sorted(SUPPORTED_LATEX_ENGINES))
            raise ValidationError(f"Configured LaTeX engine {engine!r} is unsupported. Choose one of: {supported}.")
        # Resolve through the LaTeX capability's own operating-mode-aware resolver
        # (auto / binary path / routing command) so a configured
        # override actually drives the engine invocation, not just the readiness
        # signal. The *whole* command vector is taken, not just ``argv[0]``: a
        # multi-token routing command receives the probe's flags after its own
        # tokens. In auto mode this is the same PATH lookup
        # as before, as a one-element vector.
        resolved = latex.engine_argv()
        if resolved is None:
            raise ValidationError(
                f"Configured LaTeX engine {engine!r} could not be resolved. Set a binary path "
                "or routing command in Settings → Capabilities, or install it on PATH."
            )
        return resolved

    def user_agent(self) -> str:
        if self.config.user_agent:
            return self.config.user_agent
        try:
            installed = version("openphysics")
        except PackageNotFoundError:
            installed = "0.1.0"
        return f"openphysics/{installed}"

    def _require_enabled(self) -> None:
        if not self.enabled():
            raise ValidationError("Literature capability is disabled for this project.")


async def _to_thread_extract_pdf(path: Path, max_pages: int | None) -> dict[str, Any]:
    import asyncio

    return await asyncio.to_thread(extract_pdf_text_impl, path, max_pages=max_pages)
