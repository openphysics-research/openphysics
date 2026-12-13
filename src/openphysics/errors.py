"""Project-local exception types."""


from dataclasses import dataclass


@dataclass(frozen=True)
class UnreadableEngineRecord:
    path: str
    reason: str


class OpenPhysicsError(RuntimeError):
    """Base OpenPhysics error."""


class ProjectNotInitializedError(OpenPhysicsError):
    """Raised when a OpenPhysics project has not been initialized."""


class SchemaVersionMismatchError(OpenPhysicsError):
    """The project's database is stamped at another schema version than this
    build's, so a tool call is refused before its handler runs.

    The MCP server runs no migration itself. Below this build's version the
    database is updated by an engine's start, or, where no engine is running,
    by the start-up migration the server starts as a process of its own; above
    it the server is the older side. The message names both versions and the
    way forward. Below this build's version it goes on by what the server
    knows (``situation``): :attr:`UPDATING`, nothing known, an engine that has
    gone or its own migration running, the default; :attr:`ENGINE_RUNNING`, an
    engine is running that has not updated the database; :attr:`NOT_UPDATED`,
    the migration the server started did not succeed.
    """

    UPDATING = "updating"
    ENGINE_RUNNING = "engine_running"
    NOT_UPDATED = "not_updated"

    def __init__(self, stamped: int | None, expected: int, situation: str | UnreadableEngineRecord = UPDATING) -> None:
        self.stamped = stamped
        self.expected = expected
        self.situation = situation
        if stamped is None or stamped <= 0:
            message = (
                "OpenPhysics could not establish the project database's schema version. "
                "Check OpenPhysics readiness before opening the graph."
            )
        elif stamped < expected:
            head = (
                f"This project's database is at schema version {stamped}; this "
                f"OpenPhysics build needs version {expected}. "
            )
            if isinstance(situation, UnreadableEngineRecord):
                rest = (f"OpenPhysics could not read {situation.path} ({situation.reason}). "
                        "Ask the user to restore access to the engine record, then call the tool again.")
            elif situation == self.ENGINE_RUNNING:
                rest = (
                    "An OpenPhysics engine is running and has not updated it. Ask "
                    "the user to restart the engine, which updates the database as "
                    "it starts: in VS Code, OpenPhysics: Restart Engine; in a "
                    "terminal, `openphysics daemon stop`, then `openphysics target "
                    "list`. If this message stays after that, the update failed and "
                    "the project log says why."
                )
            elif situation == self.NOT_UPDATED:
                rest = (
                    "OpenPhysics tried to update it and did not succeed. Tell the "
                    "user; the project log is the place to look first. Once the "
                    "cause is fixed, a restart of the OpenPhysics engine or of this "
                    "agent session runs the update again."
                )
            else:
                rest = (
                    "OpenPhysics updates it where no engine from before the update "
                    "is running: call the tool again in about 10 seconds. A large "
                    "project can take a minute, and this message stays until the "
                    "update is done."
                )
            message = head + rest
        else:
            message = (
                f"This project's database is at schema version {stamped}, newer "
                "than this OpenPhysics server understands (version "
                f"{expected}). Ask the user to restart this agent session, which "
                "starts the current server. If this message stays, the installed "
                "OpenPhysics is older than the project and needs updating."
            )
        super().__init__(message)

    def __reduce__(self) -> tuple[type, tuple[int, int, str | UnreadableEngineRecord]]:
        return (type(self), (self.stamped, self.expected, self.situation))


class ValidationError(OpenPhysicsError):
    """Raised for invalid write requests."""


REASON_MUST_BE_TEXT = "The reason must be a string."


class InvalidReasonError(ValidationError):
    """A disposition reason is neither text nor absent."""


class StagedEditRefused(ValidationError):
    """An accept or a reject of a staged edit refused before anything is
    applied or cleared: nothing is staged, the ``edit_token`` it carries is no
    string, an accept that must carry one carries none, or its token is not the
    staged edit's.

    The writer that judges these inside its transaction tells the transaction
    to expect this class, so such a refusal is no failed write; a refusal of
    the apply itself stays a ``ValidationError`` and is logged as one.
    """


class NotFoundError(OpenPhysicsError):
    """Raised when a requested record is missing."""


class LiteratureTimeoutError(OpenPhysicsError):
    """A literature network request exceeded its total wall-clock deadline.

    httpx's ``timeout`` is per-read, not a bound on total elapsed time, so a
    stalled or throttled upstream can keep a request open indefinitely. The
    literature clients wrap each request in ``asyncio.wait_for`` and raise this
    when the deadline elapses — the safety net that keeps a slow provider from
    hanging the tool and, transitively, the whole MCP server.
    """


class ComposeLockTimeout(OpenPhysicsError):
    """A compose could not take the project's compose mutex in time.

    Composition and ``openphysics upgrade``'s drift-checked regeneration write
    the same adapter-owned files, so they serialize on one in-process lock plus
    one cross-process lock file. Both waits are bounded: a compose is a hot path
    (settings writes, readiness, installs), and an unbounded wait would wedge
    the daemon behind a stuck holder with no recovery but a restart.
    """


class ConflictError(OpenPhysicsError):
    """Raised when an operation violates graph or lifecycle constraints."""


class PreviewStaleError(ConflictError):
    """A Pull or Move Base install met local state its preview did not account for.

    Its inputs moved before the commit, a path it writes is not placeable here,
    or the roster it brings is one this workspace's validation refuses. The
    install is discarded before the durable decision; `apply_preview` answers
    with the refreshed preview, whose `notice` carries this message.
    """


class DatabaseModifiedError(ConflictError):
    """An apply or a restore of a checkpoint whose database does not hash to its
    manifest's value was asked without the user's `load_modified` answer.

    The database is well-formed and appears to have been changed outside
    OpenPhysics (ruling R63): the user is asked whether to load it anyway, every
    time. Nothing is installed; the message is the warning the user is asked
    with.
    """


class InstallIncompleteError(ConflictError):
    """A committed install could not complete some of its journal steps.

    A destination a local file or directory came to occupy, or a roster refused
    after all: the research state and the draft have committed, the marker has
    cleared, and only the placements this message names are missing. The
    transition happened, so it is never reported as a clean refusal.
    """


class InstallInProgressError(OpenPhysicsError):
    """A store connection was refused while an install held the marker.

    A Pull or Move Base install is one logical transition over the database,
    the files, and the origin draft. Once its marker reaches `committing`, a
    reader must observe either the complete old state or the complete new one,
    so a connection that is not the installer's waits for the marker and then
    refuses.
    """


class PublicationInProgressError(OpenPhysicsError):
    """A write to an origin's draft, or another Push's confirmation, was refused.

    A confirmed Push publishes a manifest built from its origin's draft, and its
    step 5 adopts that manifest as the draft's base and consumes the pending
    work it carries. Until the attempt is recorded or abandoned, the draft takes
    no consideration, base adoption, scope selection or restore, and no other
    Push of that origin is confirmed; finishing the attempt, or abandoning it
    before publication, lifts the refusal.
    """


class UnresolvedRoleSetKey(OpenPhysicsError):
    """A stored role-set key matches no retained provider-artifact manifest.

    Role-set keys resolve to their elementary roles by matching the opaque key
    against every retained manifest's ``bundle_subscriptions`` (append-only,
    scanned in full; never by re-parsing the key). A key that was ever staffed
    therefore always resolves; one absent from every retained manifest is
    unresolvable — a corrupt or hand-inserted row. The write path lets this
    propagate (a brief whose own role-set is in no manifest is an invariant
    breach); read-only dashboards catch it, surface a warning, and skip the row
    rather than aborting.
    """


class OriginUnavailableError(OpenPhysicsError):
    """A sharing origin's folder does not resolve.

    An attached origin whose folder is not currently bound, or whose bound
    folder is gone or no longer carries ``openphysics-origin.json``, stays
    attached: the row keeps its base, its scope and its pending sources, and an
    operation that needs the origin's history reports it as unavailable rather
    than as an empty history.
    """


class CheckpointIncompleteError(OpenPhysicsError):
    """The selected checkpoint is ``arriving``, or history it needs has not arrived.

    Folder transport delivers a checkpoint and its objects independently, so a
    manifest can be readable while the objects it names are still moving, and a
    checkpoint can arrive before the ancestors its provenance names. The remedy
    is to wait for the rest of the arrival.
    """


class CheckpointInvalidError(OpenPhysicsError):
    """The selected checkpoint is ``invalid``.

    Its bytes do not hash to its name, its payload does not parse, a required
    key is absent or ill-typed, or one of the objects it names arrived whole and
    settled with the wrong digest.
    """


class CheckpointUnsupportedError(OpenPhysicsError):
    """The selected checkpoint needs semantics this build does not have.

    Its format version is one this build cannot read, or it names a family,
    scope key, anchor kind or disposition value this build does not know. Such a
    checkpoint stays visible in the history view and is never installed, since
    importing it would silently drop the fields it carries.
    """


class CaptureUnstableError(OpenPhysicsError):
    """A captured file's bytes moved across three successive copies.

    A capture must represent one coherent combination of database records and
    research files. A file whose ``(size, mtime_ns)`` signature keeps moving
    across its own copy has an active writer, so the operation is refused naming
    the path rather than published against a torn read. A planned root that
    changed between one file and a directory before its copy is refused the
    same way.
    """


class MaterializationEvictedError(OpenPhysicsError):
    """A checkpoint's materialization, or a build of one, lost its directory.

    The materialization cache evicts a directory whose lease has lapsed, which a
    reader or a build that stalls past the lease — a machine asleep — can meet.
    The remedy is to materialize the checkpoint again.
    """


class PublicationUnverifiedError(OpenPhysicsError):
    """A Push attempt's outcome cannot be established against its origin.

    The origin stopped answering part-way through a publication, or an object
    written there does not verify. Publication is the irreversible boundary, so
    the attempt keeps the state it reached: a retry verifies and finishes the
    same publication under the same checkpoint id rather than creating a second
    checkpoint.
    """
