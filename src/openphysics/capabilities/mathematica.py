"""Mathematica capability and WolframScript-backed compute backend."""

from __future__ import annotations

import asyncio
import atexit
import base64
from collections import OrderedDict
from contextlib import contextmanager, suppress
from contextvars import ContextVar
import json
import math
import os
import random
import re
import signal
import struct
import subprocess
import sys
import threading
import time
import warnings
import weakref
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Iterator, Mapping

from . import _compute_children, _wolfram_runtime
from .child_env import mathematica_child_environment

from openphysics.common import ReadyCheck, utc_now
from openphysics.logging import ProjectLogger
from openphysics.oscompat import (
    MemoryWatchResult,
    MemoryWatchState,
    ProcessTreeController,
    detect_platform_profile,
    expand_user,
    project_executable_path,
)
from openphysics.oscompat.regular_files import path_kind
from openphysics.project import DEFAULT_CONFIG, ProjectPaths

from .base import (
    CallTimeout,
    CapabilityDefinition,
    CapabilityInstructionBlock,
    CapabilityOverrideDescriptor,
    CapabilityPlugin,
    CapabilityTool,
    ComputeBackend,
    ComputeResult,
    LICENSE_VERDICT_TTL_S,
    NamedExecutable,
    PersistedLicenseVerdict,
    StreamCollector,
    StreamLimitExceeded,
    TrustedLibrary,
    coerce_command,
    directory_entries,
    effective_operating_mode,
    host_executable_check,
    inspection_reason,
    invalid_timeout_message,
    kernel_identity_state_key,
    license_verdict_state_key,
    normalize_operating_mode,
    reap_after_kill,
    recorded_settings_revision,
    resolve_call_timeout,
    resolve_with_override,
    timeout_warning,
    trusted_library_dirs_message,
)
from .mathematica_paths import (
    WOLFRAMSCRIPT_ENV_VARS,
    discover_wolfram_kernel_candidates,
    resolve_wolframscript_path,
)
from .provenance import write_run_sidecar


_SANDBOX_BLOCK_MARKER = "__OPENPHYSICS_SANDBOX_BLOCKED__"
_CAPTURE_START_MARKER = "__OPENPHYSICS_CAPTURE_START__"
_CAPTURE_END_MARKER = "__OPENPHYSICS_CAPTURE_END__"
# What the capture wrapper writes, as it happens, for each print and each
# message of the evaluation: one line, the marker, a kind, a colon, and the
# text in base64 (`_read_capture_stream`).
_CAPTURE_EVENT_MARKER = "__OPENPHYSICS_CAPTURE_EVENT__"
_CAPTURE_EVENT_PRINT = "p"
_CAPTURE_EVENT_MESSAGE = "m"

# The bounds the capture wrapper keeps on a call's messages: of one name the
# first three are emitted, as the kernel itself prints three of a name, and of a
# call the first 20; the rest are counted. An emitted message is cut at 500
# characters, and a message argument whose ``ByteCount`` passes 100,000 is
# written as its size. The sandbox's ``Catch`` handler keeps the last two on
# the paths a refusal names (:data:`_SANDBOX_CATCH_HANDLER`).
_MESSAGE_LIMIT = 20
_MESSAGE_NAME_LIMIT = 3
_MESSAGE_TEXT_LIMIT = 500
_ARGUMENT_BYTE_LIMIT = 100000

# What a call may write to either of its streams before it is stopped. The
# bound is on the stream as it is transferred, base64 and markers with it.
_OUTPUT_LIMIT_MIB = 16
_OUTPUT_LIMIT_BYTES = _OUTPUT_LIMIT_MIB * 1024 * 1024
# What a call stopped by that limit returns of its output: this many characters
# of its beginning and of its end (:func:`_excerpt`).
_OUTPUT_LIMIT_EXCERPT_CHARS = 2000

# What the note for the launcher's standard error, on a run that wrote its end
# payload and exited 0, shows of the launcher's lines taken together: this many
# characters of their beginning and of their end (:func:`_excerpt`).
_LAUNCHER_NOTE_EXCERPT_CHARS = 1000

# An ``Abort[]`` unwinds everything above it, the capture ``Module`` included,
# so without a catch the kernel prints ``$Aborted`` as the top-level value,
# exits 0, and never writes the end payload. ``CheckAbort`` in the wrapper keeps
# the Module alive and sets the ``aborted`` payload flag; the run is then
# reported as the failure it is, with what it printed before the abort (each
# print was written to the stream as it happened) in the result and the run
# record.
_ABORTED_MESSAGE = (
    "The evaluation called Abort[] and did not run to completion. The output "
    "printed before the abort is preserved above and in the run record; nothing "
    "after the abort ran."
)
# ``Get`` evaluates a script's expressions up to a syntax error and stops
# there. Its syntax messages go to the message stream, not ``$MessageList``,
# so the wrapper would see a clean run of the script's first half. ``SyntaxQ``
# on the script text, checked before the ``Get``, refuses the run instead and
# names the line.
_SYNTAX_ERROR_MESSAGE = (
    "Syntax error in {script} at line {line}: the script does not parse, so "
    "nothing was evaluated. Fix the script and run it again."
)

# ``wolframscript --version`` identifies the launcher (for example, 1.14), not
# the Wolfram kernel it will start.  This marker frames a JSON identity printed
# by a short-lived kernel so launcher diagnostics cannot be mistaken for the
# selected kernel's version.
_KERNEL_IDENTITY_MARKER = "__OPENPHYSICS_KERNEL_IDENTITY__"
_KERNEL_IDENTITY_TIMEOUT_S = 5.0
# Sentinel distinguishing "the hermetic harness is not injecting an identity"
# from "the harness asks the probe to behave as a failure" (``None``).
_NO_IDENTITY_STUB: Any = object()
# A machine can carry many historical Wolfram installations.  Individual
# identity probes are bounded, and this independent ceiling prevents an
# unpinned auto route from multiplying that wait across every candidate.
_KERNEL_ROUTE_SELECTION_TIMEOUT_S = 15.0
# The process's store of resolved routes holds this many signatures; the oldest
# completion leaves first (:func:`_resolve_substitution_route`).
_SUBSTITUTION_ROUTE_CACHE_MAX = 32
_KERNEL_IDENTITY_PROBE = (
    "With[{openphysicsKernelCommand = "
    'If[Length[$CommandLine] > 0, First[$CommandLine], ""]}, '
    'Print["__OPENPHYSICS_KERNEL_IDENTITY__" <> '
    "ExportString[<|"
    '"version" -> $Version, '
    '"version_number" -> $VersionNumber, '
    '"release_number" -> $ReleaseNumber, '
    '"system_id" -> $SystemID, '
    '"kernel_command_path" -> openphysicsKernelCommand'
    '|>, "RawJSON"]]'
    "]"
)

# Restricted symbols that name a filesystem read taking a path as first argument.
# These are not no-ops: the in-kernel guard permits them on a path under a
# trusted read root and blocks them otherwise, so a critic can reproduce a
# trusted-package load. The roots are the configured trusted-library dirs, the
# Wolfram installation directory, which `_trusted_read_root_literals` splices
# in implicitly, and the project working trees (`_working_tree_roots`), so a
# run can read back what an earlier run wrote. Membership in this set or in
# `_GUARDED_WRITE_SYMBOLS` selects the guarded in-kernel shape
# (`_sandbox_guarded_wrap`); every other restricted symbol is an unconditional
# block (`_sandbox_thrower_binding`). The pre-scan defers both guarded families
# to the guard where the guard runs and is verifiable (auto/binary mode) and
# hard-blocks them in script mode, where enforcement is delegated to the
# routing command. A third class is enforced at the pre-scan alone and is
# never rebound here, even where `restricted_symbols` lists one of its
# symbols — see `_PRESCAN_ONLY_SYMBOLS`.
#
# Safety note: the guard extracts a path from a bare string or a `File[str]` /
# `URL[str]` wrapper and denies an untrusted one; a non-path first arg (a real
# `InputStream`) passes through. That passthrough is safe only because a readable
# stream is opened through a guarded reader and process launches are restricted.
_GUARDED_READ_SYMBOLS = frozenset(
    {
        "OpenRead",
        "Import",
        "ReadString",
        "ReadList",
        "Read",
        "BinaryRead",
        "BinaryReadList",
        "FindList",
        "FilePrint",
    }
)

_JLINK_LAUNCHERS = ("JLink`InstallJava", "JLink`ReinstallJava")
_PROCESS_LAUNCHERS = (
    "Run", "RunProcess", "StartProcess", "SystemOpen", "RunThrough",
    "LinkLaunch", "Install", "ExternalEvaluate", "StartExternalSession",
    *_JLINK_LAUNCHERS,
)
_COMMAND_PATH_FIRST = _GUARDED_READ_SYMBOLS | {
    "Find", "ReadByteArray", "Skip", "DumpGet",
    "Get", "OpenWrite", "OpenAppend", "Write", "WriteString", "WriteLine", "BinaryWrite",
}

# Guarded writes reach the four working trees and this kernel's private
# temporary directory. The five path-less creators check the current
# temporary settings on each call. OpenTemporary remains an unconditional block.
# ZIP and XLSX exports stop at the guard on J/Link's InstallJava.
_TEMP_CREATORS = frozenset({"OpenWrite", "OpenAppend", "CreateFile", "CreateDirectory", "CreateTemporary"})
_PACLET_READ_ONLY = "PacletManager`Package`setPMReadOnly[True];\n"

# ArchiveTools resolves individual files with FindFile and traverses directory
# sources in native code. Inspect immediate children before entering a directory.
_ARCHIVE_SOURCE_ALLOWED = r'''Function[archiveInput, Module[{pending, path, real, children, tag},
    Catch[
      pending = If[ListQ[archiveInput], archiveInput, {archiveInput}];
      While[pending =!= {},
        pending = Flatten[Map[Function[item,
          path = Replace[item, Rule[_String, value_] :> value];
          path = Replace[path, File[s_String] :> s];
          If[!StringQ[path] || codexReadDeniedQ[path], Throw[False, tag]];
          real = AbsoluteFileName[path];
          If[DirectoryQ[real],
            If[ExpandFileName[path] =!= real, Throw[False, tag]];
            children = Quiet[Check[FileNames[{"*", ".*"}, real, 1], $Failed]];
            If[!MatchQ[children, {___String}], Throw[False, tag]];
            Select[DeleteDuplicates[children],
              !StringEndsQ[#, ($PathnameSeparator <> ".") | ($PathnameSeparator <> "..")] &],
            If[FileType[real] =!= File || Quiet[AbsoluteFileName[FindFile[path]]] =!= real,
              Throw[False, tag]];
            {}
          ]
        ], pending], 1]
      ]; True, tag]
  ]]'''

# Accept the kernel's fixed front-end launcher spellings, but execute only the
# native binary. An installation names its front end `Mathematica` or
# `WolframNB`, and the first of the two it holds is the one accepted. The
# installed Unix shell launcher also consults its environment when choosing a
# binary. WSTP appends its own link parameters after this step.
_FRONT_END_COMMANDS = r'''Module[{root, layouts, native, paths, spellings, executable, names},
    root = Quiet[AbsoluteFileName[$InstallationDirectory]];
    If[!StringQ[root], Return[<||>]];
    layouts = Map[Function[name, Switch[$OperatingSystem,
      "Unix", {{"SystemFiles","FrontEnd","Binaries",$SystemID,name},
               {{"Executables",name},{"Executables",ToLowerCase[name]}}},
      "MacOSX", {{"MacOS",name}, {}},
      "Windows", {{name <> ".exe"}, {}}, _, Nothing]], {"Mathematica", "WolframNB"}];
    layouts = Map[{FileNameJoin[Prepend[First[#],root]], Last[#]} &, layouts];
    layouts = Select[layouts,
      FileType[First[#]] === File && Quiet[AbsoluteFileName[First[#]]] === First[#] &];
    If[layouts === {}, Return[<||>]];
    {native, paths} = First[layouts];
    paths = Prepend[FileNameJoin[Prepend[#,root]] & /@ paths, native];
    paths = Select[paths, FileType[#] === File && Quiet[AbsoluteFileName[#]] === # &];
    spellings[p_] := Join[
      If[StringMatchQ[p, RegularExpression["[A-Za-z0-9_./:+@=,-]+"]], {p}, {}],
      If[$OperatingSystem =!= "Windows" && StringFreeQ[p,"'"], {"'" <> p <> "'"}, {}],
      If[StringMatchQ[p, RegularExpression["[ A-Za-z0-9_./:\\\\+@=,-]+"]], {"\"" <> p <> "\""}, {}]];
    If[spellings[native] === {} || spellings[root] === {}, Return[<||>]];
    executable = First[spellings[native]] <>
      If[$OperatingSystem === "Unix", " -topDirectory " <> First[spellings[root]], ""];
    names = Flatten[spellings /@ paths];
    Association[Flatten[Table[(name <> flags) -> (executable <> flags),
      {name, names}, {flags, {"", " -mathlink -server -noSplashScreen",
                             " -mathlink -server -noSplashScreen -platform offscreen"}}]]]
  ]'''

_GUARDED_WRITE_SYMBOLS = frozenset(
    {
        "OpenWrite",
        "OpenAppend",
        "Put",
        "PutAppend",
        "Export",
        "CreateFile",
        "CreateDirectory",
        "CreateTemporary",
        "CreateArchive",
        "CopyFile",
        "RenameFile",
        "DeleteFile",
        "WriteString",
        "Write",
        "WriteLine",
        "BinaryWrite",
        "Save",
        "DumpSave",
        "DeleteDirectory",
        "CopyDirectory",
        "Encode",
    }
)
# `sym[path, ...]`: the target is the first argument (a string, `File[str]`, or a
# list of them for the `Listable` `CreateFile`/`CreateDirectory` and `DeleteFile`).
# `WriteString`/`Write`/`WriteLine`/`BinaryWrite` usually take a stream here,
# which passes through; a filename string is the write the guard decides.
_WRITE_PATH_FIRST = frozenset(
    {
        "OpenWrite",
        "OpenAppend",
        "Export",
        "CreateFile",
        "CreateDirectory",
        "CreateTemporary",
        "DeleteFile",
        "WriteString",
        "Write",
        "WriteLine",
        "BinaryWrite",
        "Save",
        "DumpSave",
        "DeleteDirectory",
    }
)
# `sym[expr1, expr2, ..., path]`: the target is the last argument (`>>`, `>>>`).
_WRITE_PATH_LAST = frozenset({"Put", "PutAppend"})
# `sym[source, target, ...]`: the source is a read (checked against the read
# roots), the target a write.
_WRITE_SOURCE_TARGET = frozenset({"CopyFile", "CopyDirectory", "Encode"})
# These builtins expand a relative path from Directory[] on Wolfram 13.2.1.
_WRITES_EXPANDED_FROM_DIRECTORY = _WRITE_SOURCE_TARGET | {"CreateFile", "CreateDirectory", "Export"}

# Symbols refused in agent-authored source text but never rebound in-kernel —
# the sandbox's third enforcement shape, alongside the unconditional `Block`
# rebinding and the trusted-root read guard: the filesystem probes `FileNames`,
# `FileType`, `DirectoryQ` and `FileExistsQ`, and the metadata oracles
# `Environment`, `GetEnvironment`, `SystemInformation`, `FileByteCount` and
# `FileDate`.
#
# Wolfram's own code calls these, so a rebinding (either shape) breaks an
# operation the sandbox permits — live-kernel verified. `Import`, a guarded
# read permitted on a trusted root, calls the four probes internally on paths
# under no configured root; an `Export` of a plot to PNG, SVG or PDF reaches
# `Environment`; a paclet loader reaches `SystemInformation`. Refusing them at
# the pre-scan closes the enumeration, existence and host-information oracles
# for agent-written code while leaving Wolfram's internal calls untouched.
#
# The pre-scan refuses these in every mode, against the same text as the
# restricted tokens (`_prescan`). They are never rebound whatever
# `restricted_symbols` lists: `_sandbox_wrap` works on the list less this
# class. Unlike the guarded reads there is nothing in-kernel to defer to, so
# folding them into the guarded-read deferral would silently disable the
# control wherever that guard runs. A dynamically constructed call
# (`ToExpression`, `Symbol["Fi"<>"leNames"]`) passes this layer — accepted under
# the cooperative threat model, where deliberate evasion is out of scope.
_PRESCAN_ONLY_SYMBOLS = frozenset(
    {
        "FileNames",
        "FileType",
        "DirectoryQ",
        "FileExistsQ",
        "Environment",
        "GetEnvironment",
        "SystemInformation",
        "FileByteCount",
        "FileDate",
    }
)

_NOISY_WARNING_MESSAGES = {
    "FrontEndObject::notavail",
    "General::newsym",
    "General::stop",
    "General::shdw",
}

# A shadowing message is named for the symbol it shadows, so the set above can
# only ever hold one of them: the kernel emits ``$FEQ::shdw``,
# ``$ProgressOptions::shdw`` and whatever else a loaded context collides with.
# The tag is the stable part.
_SHADOWING_MESSAGE_RE = re.compile(r"^\S+::shdw(?::|$)")

# The message tag every shadowing message carries, for the in-kernel copy of
# the filter in :meth:`WolframScriptBackend._capture_wrapper`.
_SHADOWING_MESSAGE_SUFFIX = "::shdw"

# Fallback for ``capabilities.mathematica.max_concurrent`` — the ceiling on
# evaluations running a kernel at the same time.
_DEFAULT_MAX_CONCURRENT = 4

# Fallback for ``capabilities.mathematica.kernel_pool.count``.
_DEFAULT_POOL_COUNT = 4

# Fallback for ``capabilities.mathematica.kernel_pool.idle_timeout_seconds`` —
# how long the pool stays warm after the last evaluation.
_DEFAULT_POOL_IDLE_TIMEOUT_S = 900

# Fallback and ceiling for ``capabilities.mathematica.kernel_pool.poll_hz`` —
# how often a waiting kernel checks whether its payload has arrived. The tick
# (1/poll_hz) is the latency a claim adds.
_DEFAULT_POOL_POLL_HZ = 20.0
_MAX_POOL_POLL_HZ = 200.0

# How long a waiting kernel keeps checking past the warm window before it exits
# on its own. The pool stops handing a kernel out at the window's edge, so this
# margin is what a claim taken at that edge has to deliver its payload in.
_POOL_EXPIRY_GRACE_S = 5

# How many kernels of a standing pool are replaced after exiting before their
# warm window had run, between one call and the next. A kernel that exits that
# early did not start, and its replacement is launched the same way.
_POOL_EARLY_EXIT_LIMIT = 3

# The start of the name of the file under the runtime directory an
# evaluation hands a local kernel its program in.
_EVALUATE_PROGRAM_PREFIX = "_evaluate_program_"

# Time bound on reaping a stopped pooled kernel.
_POOL_REAP_TIMEOUT_S = 5.0

# The grace a discarded pooled kernel's process tree has between the
# termination and the kill, while an event loop runs.
_POOL_STOP_GRACE_S = 0.5

# Agent-facing text for a pooled kernel claimed after its
# wait had already expired.
_POOL_EXPIRED_MESSAGE = (
    "This Wolfram kernel was started before the call and exited after waiting "
    "{seconds} seconds without receiving any code, so nothing was evaluated. "
    "Running the call again starts another kernel."
)

# How long a license/activation verdict stays authoritative. It is what the
# dashboard's license row and the kernel pool's warm-start suppression read; a
# call is never refused on it. The shared constant: the daemon reads the
# persisted copy of this verdict under the same bound, so writer and readers
# cannot drift apart.
_LICENSE_VERDICT_TTL_S = LICENSE_VERDICT_TTL_S

# wolframscript's exit code when the kernel cannot be licensed. Verified against
# WolframScript 1.14.0 / Wolfram 15.0.1: every ordinary evaluation failure —
# syntax error, unbalanced bracket, undefined symbol, a message such as
# ``1/0``, ``Abort[]``, an uncaught ``Throw``, a missing ``-file``, an
# unrecognised flag — exits 0. The only other producer of a non-zero exit is an
# explicit ``Exit[n]``/``Quit[n]`` in the evaluated code, which is why the
# classifier also requires license vocabulary on stderr.
_LICENSE_EXIT_CODE = 255

# License/activation vocabulary, matched against stderr on a
# ``_LICENSE_EXIT_CODE`` exit. Rooted rather than phrase-exact so a rewording of
# "Your Wolfram product is not activated or is experiencing a license-related
# problem." still classifies, while an ``Exit[255]`` (whose stderr carries no
# license vocabulary) does not.
_LICENSE_STDERR_RE = re.compile(r"licen[sc]|activat", re.IGNORECASE)

# The launcher's own report of a dead kernel link, matched against stderr on an
# exit in the ``128 + signal`` range. Rooted rather than phrase-exact, like the
# licensing pattern beside it. The launcher words a dead link two ways —
# "Connection closed by WolframKernel." and the misleading "The product exited
# because of a license error." — and picks between them on nothing the caller
# controls: two kills of a loaded kernel, identical but for the memory watch,
# produced one each. So the two patterns are tested together, and an exit in
# that range reads as a killed kernel when either is on stderr.
_KERNEL_DEATH_STDERR_RE = re.compile(r"connection closed", re.IGNORECASE)

# A shell reports a child killed by a signal as ``128 + signal``, and Python
# reports one as a negative return code. The window is the standard signals, 1
# to 31, so 129 to 159 are the exit codes that mean "killed"; 255 and anything
# above 159 are ordinary exit codes, which keeps the number a kernel-death
# report names a real signal. Linux also defines real-time signals 34 to 64,
# which nothing kills a kernel with and which would stretch the window over
# exit codes an evaluation picks for itself.
_SIGNAL_EXIT_BASE = 128
_MAX_SIGNAL_NUMBER = 31

# The product name a result's kernel line carries, beside the version the run's
# own capture reported or, where it reported none, the version of the route's
# identity, which a probe or an evaluation through the route took.
_KERNEL_PRODUCT = "Wolfram"

# The config knob a timeout message names as the user's lever.
_TIMEOUT_CONFIG_PATH = "capabilities.mathematica.timeout_seconds"


# Agent-facing text for a freshly classified license failure.
_LICENSE_ERROR_MESSAGE = (
    "Wolfram is installed but not licensed on this machine: wolframscript exited "
    "without evaluating anything, reporting: {detail} "
    "Every Wolfram call fails this way until the installation is activated, so "
    "retrying does not help."
)

# Agent-facing text for the first, unconfirmed 255 exit
# with licensing vocabulary behind it. That signature is what an unlicensed
# install produces and also what a kernel killed before it finished loading
# produces, and one call's output cannot separate them; the second consecutive
# one is recorded as the licensing problem and gets _LICENSE_ERROR_MESSAGE.
_LICENSE_UNCONFIRMED_MESSAGE = (
    "Wolfram exited without evaluating anything, reporting: {detail} An "
    "unlicensed installation looks like this, and so does a kernel killed before "
    "it finished starting. Run the call again — a second failure of the same "
    "shape is recorded as a licensing problem."
)

# Agent-facing text for a launcher that exited on a
# signal, with a memory reading behind it. What killed it is not established
# here, so the message reports the signal, the reading and the launcher's own
# line, and draws no conclusion from them.
_KERNEL_DEATH_MEMORY_MESSAGE = (
    "The Wolfram kernel exited without completing (signal {signal}, "
    "{signal_name}). Peak memory {peak_mib:.1f} MiB against the {limit_mib} MiB "
    "limit.{launcher}"
)

# Agent-facing text for the same exit with no memory
# reading behind it.
_KERNEL_DEATH_NO_MEMORY_MESSAGE = (
    "The Wolfram kernel exited without completing (signal {signal}, "
    "{signal_name}). No memory reading was taken for this call.{launcher}"
)

# Agent-facing text for every other non-zero exit that
# captured no payload. A deliberate ``Exit[n]`` lands here, where a memory
# reading is not a live hypothesis and reporting one is noise.
_NON_ZERO_EXIT_MESSAGE = "wolframscript exited with code {returncode}.{launcher}"

# The label of the one note that holds the launcher's
# standard error on a run that wrote its end payload and exited 0; each line
# follows on a line of its own, behind ``_LAUNCHER_STDERR_NOTE_INDENT``.
_LAUNCHER_STDERR_NOTE = "Standard error of the kernel's launcher:"
_LAUNCHER_STDERR_NOTE_INDENT = "  "

_EARLY_EXIT_NOTE = "The Wolfram run ended before it returned a value."

# The last note of a call whose kernel counted messages
# it did not emit.
_UNLISTED_MESSAGES_NOTE = "Further kernel messages, not listed: {count}."

# The error of a call stopped by the output limit, and
# its log row's message.
_OUTPUT_LIMIT_MESSAGE = (
    "Output limit exceeded: the call wrote more than the {limit} MiB that are "
    "transferred, and was stopped. Write large data to a file under the "
    "working directory and print a summary."
)
_OUTPUT_LIMIT_LOG_MESSAGE = "wolframscript wrote more than the output limit."

# The line between the beginning and the end of an
# excerpt: an output-limit failure's output, the launcher's standard error.
_EXCERPT_ELISION = "[… {count} characters not shown …]"

# The error of a call the sandbox refused in the kernel:
# for one path, for two (a source and a target, or both of ``RenameFile``'s),
# for the zero-argument form of a guarded symbol, and for a symbol that takes
# no path. ``{symbol}`` is the symbol as the kernel wrote it, in quotes.
_SANDBOX_REFUSAL_ONE_PATH_MESSAGE = (
    'Blocked by OpenPhysics sandbox ({symbol} on "{path}")'
)
_SANDBOX_REFUSAL_TWO_PATHS_MESSAGE = (
    'Blocked by OpenPhysics sandbox ({symbol} from "{source}" to "{target}")'
)
_SANDBOX_REFUSAL_NO_ARGUMENT_MESSAGE = (
    "Blocked by OpenPhysics sandbox ({symbol} called with no argument)"
)
_SANDBOX_REFUSAL_MESSAGE = "Blocked by OpenPhysics sandbox ({symbol})"

# The clause each of the three carries when the launcher
# wrote something, attributing the line to Wolfram rather than adopting it as
# OpenPhysics's own diagnosis. Empty when the launcher wrote nothing, which is
# every deliberate ``Exit[n]`` and every kill of the launcher itself.
_LAUNCHER_REPORT_CLAUSE = " Wolfram reported: {line}"


@dataclass(frozen=True, slots=True)
class LicenseVerdict:
    """A classified license/activation observation, when it was taken, and the
    configuration it was taken under.

    ``recorded_monotonic`` drives the TTL (a clock the host cannot move);
    ``checked_at`` is the wall-clock stamp reported to callers. ``route_key``
    and ``config_key`` are the two facts that can change the licensing answer
    without any call running: the resolved route (which install would be
    launched) and the settings revision at record time. A verdict is
    authoritative only while both still match, so pointing the config at a
    licensed install — or activating one and toggling any setting — retires the
    verdict at once rather than at the end of its TTL."""

    status: str
    detail: str | None
    checked_at: str
    recorded_monotonic: float
    route_key: tuple[str, ...] | None = None
    config_key: Any = None

    def expired(self, *, now: float, ttl: float = _LICENSE_VERDICT_TTL_S) -> bool:
        return (now - self.recorded_monotonic) >= ttl

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "detail": self.detail,
            "checked_at": self.checked_at,
        }


#: The verdict shape reported when nothing has been observed (or the last
#: observation aged out of the TTL window).
UNKNOWN_LICENSE_HEALTH: dict[str, Any] = {
    "status": "unknown",
    "detail": None,
    "checked_at": None,
}


def _optional_positive_int(value: Any, *, default: int) -> int | None:
    """Coerce a config value to an ``int >= 1``, or ``None`` for "no bound".

    ``None`` is a meaningful setting here, not a missing one: a null
    ``timeout_seconds`` removes the bound entirely. Anything uncoercible falls
    back to ``default`` rather than silently removing a limit the user meant to
    keep.
    """
    if value is None:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, parsed)


def _positive_int(value: Any, *, default: int) -> int:
    """Coerce a config value to an ``int >= 1``; fall back to ``default``."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, parsed)


def _bounded_rate(value: Any, *, default: float, maximum: float) -> float:
    """Coerce a config value to a rate in ``[1, maximum]``, taking an int or a
    float; fall back to ``default`` for anything that is not a finite number."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed):
        return default
    return min(maximum, max(1.0, parsed))


#: The lines of a licensing block that identify the *installation* rather than
#: the fault: FlexNet's serial-number line (``SN=…``, always a line of its own)
#: and the license file's location (``License path:  /…/license.dat``). Anchored
#: at the start of a line and shaped to what the licensing subsystem prints, so
#: kernel output that merely mentions a serial or a path is left intact.
_LICENSE_IDENTIFIER_LINE_RES = (
    re.compile(r"^\s*SN=\S*\s*$", re.IGNORECASE),
    re.compile(r"^\s*License path\s*:", re.IGNORECASE),
)


def _redact_license_identifiers(text: str) -> str:
    """``text`` with the licensing block's serial-number and license-path lines
    dropped, and nothing else changed.

    Applied wherever kernel output becomes an error or a detail an agent reads,
    so a start-up failure still reports what failed while the install's serial
    number and license-file location stay inside this process."""
    if not text:
        return text
    kept = [
        line
        for line in text.splitlines()
        if not any(pattern.match(line) for pattern in _LICENSE_IDENTIFIER_LINE_RES)
    ]
    return "\n".join(kept).strip()


def _first_line(text: str) -> str:
    """The first non-blank line of ``text`` that carries no license identifier —
    the summary line of a multi-line kernel diagnostic, used as the short
    ``detail`` on a license verdict. Skipping the identifier lines keeps the
    license serial number and license-file path out of the verdict."""
    for line in _redact_license_identifiers(text).splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def _as_sentence(text: str) -> str:
    """``text`` ending in a full stop, for a message that ends on it.

    A line the kernel wrote carries its own punctuation; the launcher's
    exit-code fallback does not."""
    stripped = text.rstrip()
    if stripped and stripped[-1] not in ".!?":
        return f"{stripped}."
    return stripped


def _signal_from_returncode(returncode: int | None) -> int | None:
    """The signal that killed the launcher, or ``None`` for an ordinary exit.

    Both conventions count: Python reports a child it saw die of a signal as a
    negative return code, and a launcher that outlived its own child (or was
    wrapped by a shell) reports one as ``128 + signal``.

    A presentation helper: it words an exit that has already been classified,
    and decides no branch of its own."""
    if returncode is None:
        return None
    if returncode < 0:
        number = -returncode
    elif returncode > _SIGNAL_EXIT_BASE:
        number = returncode - _SIGNAL_EXIT_BASE
    else:
        return None
    return number if 1 <= number <= _MAX_SIGNAL_NUMBER else None


def _signal_name(number: int) -> str:
    """The POSIX mnemonic for ``number``, or the bare number outside the enum.

    Naming the signal is what lets a reader separate a crash (SIGSEGV) from a
    kill (SIGKILL), which no amount of memory context conveys."""
    try:
        return signal.Signals(number).name
    except ValueError:
        return str(number)


def _mathematica_defaults() -> dict[str, Any]:
    return dict(DEFAULT_CONFIG["capabilities"]["mathematica"])


def _wl_string(value: str) -> str:
    """Encode a WL literal. NUL is \\.00. A lone surrogate keeps its code unit."""
    if value.isascii() and value.isprintable():
        return '"' + value.replace("\\", "\\\\").replace('"', r'\"') + '"'
    escapes = {'"': r'\"', "\\": r"\\", "\n": r"\n", "\t": r"\t", "\r": r"\r"}
    parts = ['"']
    for char in value:
        point = ord(char)
        if char in escapes:
            parts.append(escapes[char])
        elif point < 32 or 127 <= point <= 159:
            parts.append(f"\\.{point:02x}")
        elif point < 128:
            parts.append(char)
        elif point <= 0xffff:
            parts.append(f"\\:{point:04x}")
        else:
            parts.append(f"\\|{point:06x}")
    parts.append('"')
    return "".join(parts)


def _inline_command_error(command: list[str]) -> str | None:
    """Measure the complete -code argument, including its capture wrapper."""
    if sys.platform == "win32":
        quoted = subprocess.list2cmdline(command)
        if len(quoted.encode("utf-16-le", errors="surrogatepass")) // 2 + 1 > 32767:
            return ("The Wolfram command requires more than the Windows limit of 32,767 UTF-16 code units. "
                    "Put the expression in a script and call run_wolfram_script.")
        return None

    sizes = [len(os.fsencode(arg)) + 1 for arg in command]
    if sys.platform.startswith("linux"):
        single_limit = 32 * os.sysconf("SC_PAGE_SIZE")
        if max(sizes) > single_limit:
            return (f"A Wolfram command argument requires more than the Linux limit of {single_limit:,} bytes "
                    "including its terminating NUL. Put the expression in a script and call run_wolfram_script.")
    environment = mathematica_child_environment()
    sizes.extend(len(os.fsencode(key)) + len(os.fsencode(value)) + 2 for key, value in environment.items())
    total_limit = os.sysconf("SC_ARG_MAX")
    if total_limit > 0 and sum(sizes) + (len(sizes) + 2) * struct.calcsize("P") > total_limit:
        return (f"The Wolfram command and its environment require more than the host limit of {total_limit:,} bytes. "
                "Put the expression in a script and call run_wolfram_script.")
    return None


def _write_path_limit() -> int:
    """The host path limit, including its terminating NUL."""
    # OS-TEST(windows): the extended-length limit counts UTF-16 code units.
    if sys.platform == "win32":
        return 32767

    # OS-TEST(macos): PC_PATH_MAX includes the trailing NUL.
    fallback = 1024 if sys.platform == "darwin" else 4096
    try:
        limit = os.pathconf(os.sep, "PC_PATH_MAX")
    except (OSError, ValueError):
        limit = fallback
    return limit if limit > 0 else fallback


# The capture wrapper. ``@c@`` is the capture context's prefix; the other
# ``@name@`` tokens are filled in by ``WolframScriptBackend._capture_wrapper``.
# Every symbol the wrapper owns is a local of the Module, in the capture
# context.
_CAPTURE_WRAPPER_TEMPLATE = r'''Module[{@c@codexResult = "", @c@codexAborted = False, @c@codexSyntaxLine = "", @c@codexEmitted = 0, @c@codexDropped = 0, @c@codexSeen = <||>, @c@codexBusy = False, @c@codexNames = {}, @c@codexResultOut = "", @c@codexIdentity = {"", "", "", "", ""}, @c@codexEmit, @c@codexCut, @c@codexAdmit, @c@codexAdmitHeld, @c@codexFormat, @c@codexHandler, @c@codexPending, @c@codexMessageMark@locals@},
  (* The kernel says what it is before anything of the caller's runs: its
     version, its version and release numbers, its system and its own command.
     The five texts are encoded where they are read, so that nothing the caller
     redefines afterwards (the encoder among it) changes them. *)
  @c@codexIdentity = Quiet[Map[BaseEncode[StringToByteArray[#, "UTF-8"], "Base64"] &, {ToString[$Version], ToString[$VersionNumber, InputForm], ToString[$ReleaseNumber, InputForm], ToString[$SystemID], If[Length[$CommandLine] > 0, ToString[First[$CommandLine]], ""]}]];
  (* One marked line for each event, written when it happens. *)
  @c@codexEmit = Function[{@c@codexKind, @c@codexText},
    WriteString["stdout", @event@ <> @c@codexKind <> ":" <> BaseEncode[StringToByteArray[@c@codexText, "UTF-8"], "Base64"] <> "\n"]];
  @c@codexCut = Function[@c@codexLine,
    If[StringLength[@c@codexLine] > @textlimit@, StringTake[@c@codexLine, @textlimit@] <> "\[Ellipsis]", @c@codexLine]];
  (* Whether a message is emitted, asked before any text is built. The key is
     the held name, or a subkernel's name string. What is remembered of a key:
     how many of it were emitted, or -1 for a noisy name, or -2 for a name
     first met when the call had its 20. The name string is made once for a
     key, and again only while the key is under its three. *)
  @c@codexAdmit = Function[{@c@codexKey, @c@codexName},
    With[{@c@codexCount = Lookup[@c@codexSeen, @c@codexKey, 0]},
      Which[
        @c@codexCount === -1, False,
        @c@codexCount === -2 || @c@codexCount >= @namelimit@, @c@codexDropped++; False,
        MemberQ[@noisy@, @c@codexName] || StringEndsQ[@c@codexName, @shadow@], @c@codexSeen[@c@codexKey] = -1; False,
        @c@codexEmitted >= @limit@, @c@codexSeen[@c@codexKey] = -2; @c@codexDropped++; False,
        True, @c@codexSeen[@c@codexKey] = @c@codexCount + 1; @c@codexEmitted++; True]], HoldRest];
  (* The kernel calls the handler for every message; the flag says whether it
     was issued. The handler asks, with a small rule, whether the message is
     emitted, and only then builds its text, under Quiet. *)
  @c@codexAdmitHeld = Function[@c@codexHeld,
    Replace[@c@codexHeld, {
      Hold[Message[@c@codexMessageName : MessageName[_, _String, ___], ___], True] :>
        @c@codexAdmit[Hold[@c@codexMessageName], ToString[Unevaluated[@c@codexMessageName], InputForm]],
      _ :> False}], HoldFirst];
  @c@codexFormat = Function[@c@codexHeld,
    Block[{@c@codexBusy = True},
      Quiet[Replace[@c@codexHeld, {
        Hold[Message[@c@codexMessageName : MessageName[_, @c@codexTag_String, ___], @c@codexArguments___], True] :>
          With[{@c@codexName = ToString[Unevaluated[@c@codexMessageName], InputForm],
                @c@codexTemplate = If[StringQ[@c@codexMessageName], @c@codexMessageName, MessageName[General, @c@codexTag]],
                @c@codexStrings = List @@ Map[
                  Function[@c@codexHeldArgument,
                    Replace[Hold[@c@codexHeldArgument], {
                      Hold[HoldForm[@c@codexInner_] | @c@codexInner_] :>
                        If[ByteCount[Unevaluated[@c@codexInner]] > @bytelimit@,
                          "<<" <> ToString[ByteCount[Unevaluated[@c@codexInner]]] <> " bytes>>",
                          ToString[Unevaluated[@c@codexInner], InputForm]]}], HoldAll],
                  Hold[@c@codexArguments]]},
            @c@codexEmit["m", @c@codexCut[@c@codexName <> ": " <>
              If[StringQ[@c@codexTemplate],
                ToString[StringForm[@c@codexTemplate, Sequence @@ @c@codexStrings]],
                StringJoin["-- Message text not found --", Map[Function[@c@codexString, " (" <> @c@codexString <> ")"], @c@codexStrings]]]]]]}]]], HoldFirst];
  @c@codexHandler = Function[@c@codexHeld,
    If[Last[@c@codexHeld] === True && !TrueQ[@c@codexBusy] && @c@codexAdmitHeld[@c@codexHeld],
      @c@codexFormat[@c@codexHeld]], HoldFirst];
  (* A parallel subkernel's message: a name packet, then the text packet. *)
  @c@codexPending[_] = None;
  Quiet[
    Parallel`Protected`ParallelPacketHandler[MessagePacket[@c@codexSymbol_Symbol, @c@codexTag_String], @c@codexKernel_] /;
      (@c@codexPending[@c@codexKernel] = SymbolName[Unevaluated[@c@codexSymbol]] <> "::" <> @c@codexTag; False) := Null;
    Parallel`Protected`ParallelPacketHandler[TextPacket[@c@codexText_String], @c@codexKernel_] /;
      (StringQ[@c@codexPending[@c@codexKernel]] && !StringContainsQ[@c@codexText, @c@codexPending[@c@codexKernel]] && (@c@codexPending[@c@codexKernel] = None; False)) := Null;
    Parallel`Protected`ParallelPacketHandler[TextPacket[@c@codexText_String], @c@codexKernel_] /;
      (StringQ[@c@codexPending[@c@codexKernel]] && StringContainsQ[@c@codexText, @c@codexPending[@c@codexKernel]]) :=
      With[{@c@codexName = @c@codexPending[@c@codexKernel], @c@codexBody = StringTrim[@c@codexText, ("\n" | "\r") ..]},
        @c@codexPending[@c@codexKernel] = None;
        If[@c@codexAdmit[@c@codexName, @c@codexName],
          @c@codexEmit["m", @c@codexCut[Parallel`Kernels`kernelString[@c@codexKernel] <> " " <>
            If[StringContainsQ[@c@codexBody, "\n"], @c@codexName <> ":\n" <> @c@codexBody, StringTrim[@c@codexBody]]]]]]
  ];
  @c@codexMessageMark = Length[$MessageList];
  Internal`AddHandler["Message", @c@codexHandler];
  Block[{
      Print = Function[Null, @c@codexEmit["p", StringJoin[Map[@printargument@, {##}]]]; Null, HoldAll],
      $Messages = {}
    },
@evaluation@  ];
  (* The result is rendered while the handler stands, so that a message its rendering issues is a message of the call. *)
  @c@codexResultOut = Block[{$Messages = {}}, @result@];
  (* Where the handler was called for no message, the names the kernel listed. *)
  If[@c@codexEmitted === 0 && @c@codexDropped === 0,
    @c@codexNames = Select[
      Cases[Drop[$MessageList, @c@codexMessageMark], HoldForm[@c@codexListed_] :> ToString[Unevaluated[@c@codexListed], InputForm]],
      !MemberQ[@noisy@, #] && !StringEndsQ[#, @shadow@] &]];
  Quiet[Internal`RemoveHandler["Message", @c@codexHandler]];
  Print[@start@];
  Print["result:" <> BaseEncode[StringToByteArray[@c@codexResultOut, "UTF-8"], "Base64"]];
  Print["aborted:" <> BaseEncode[StringToByteArray[If[TrueQ[@c@codexAborted], "true", "false"], "UTF-8"], "Base64"]];
  Print["syntax:" <> BaseEncode[StringToByteArray[@c@codexSyntaxLine, "UTF-8"], "Base64"]];
  Print["dropped:" <> BaseEncode[StringToByteArray[ToString[@c@codexDropped], "UTF-8"], "Base64"]];
  Print["names:" <> BaseEncode[StringToByteArray[StringRiffle[@c@codexNames, "\n"], "UTF-8"], "Base64"]];
  Print["kernelVersion:" <> @c@codexIdentity[[1]]];
  Print["kernelVersionNumber:" <> @c@codexIdentity[[2]]];
  Print["kernelReleaseNumber:" <> @c@codexIdentity[[3]]];
  Print["kernelSystemId:" <> @c@codexIdentity[[4]]];
  Print["kernelCommand:" <> @c@codexIdentity[[5]]];
@provenance@  Print[@end@];
]'''

_CAPTURE_WRAPPER_TOKEN_RE = re.compile(r"@([a-z]+)@")
# The text that is generated: the template less its comments and its
# indentation, which a kernel does not need and a command line pays for.
_CAPTURE_WRAPPER_TEXT = "\n".join(
    line.strip()
    for line in re.sub(
        r"\(\*.*?\*\)", "", _CAPTURE_WRAPPER_TEMPLATE, flags=re.DOTALL
    ).splitlines()
    if line.strip()
)


#: Context of every symbol the capture wrapper owns. The wrapper's state lives
#: outside ``Global``` so an evaluated script's ``ClearAll["Global`*"]`` (a
#: common opening line) cannot wipe the output collector mid-run — a cleared
#: collector left ``Append`` unevaluated and the run ended at
#: ``$RecursionLimit``. ``$OpenPhysicsSeed`` stays in ``Global``` by contract:
#: it is the name a script overrides.
_CAPTURE_CONTEXT = "OpenPhysicsCapture`"


# Mark only unquoted numeric boxes. Identical digits in a string box survive,
# and a tall ScientificForm box cannot change surrounding TeX delimiters.
_CAPTURE_TEX_FORMATTER = r'''Function[@c@Value,
  Module[{@c@Native, @c@Boxes, @c@Numbers, @c@Marker, @c@Rules, @c@Replacements, @c@NumberPattern},
    @c@Native = ToString[TeXForm[@c@Value], InputForm];
    If[!StringContainsQ[@c@Native, "$\\grave{ }$" ~~ (DigitCharacter | ".")... ~~ "*${}^{\\wedge}$-"], @c@Native,
      @c@Boxes = ToBoxes[@c@Value, TraditionalForm];
      @c@NumberPattern = RegularExpression["[0-9]+(?:\\.[0-9]*)?`(?:[0-9]+(?:\\.[0-9]*)?)?\\*\\^-[0-9]+"];
      @c@Numbers = DeleteDuplicates[Cases[@c@Boxes,
        @c@S_String /; StringMatchQ[@c@S, @c@NumberPattern], Infinity]];
      If[@c@Numbers === {}, @c@Native,
        @c@Marker = SymbolName[Unique["opSmallReal"]];
        While[StringContainsQ[@c@Native, @c@Marker], @c@Marker = SymbolName[Unique["opSmallReal"]]];
        @c@Rules = MapIndexed[(#1 -> @c@Marker <> "n" <> IntegerString[First[#2]]) &, @c@Numbers];
        @c@Replacements = MapThread[
          (ToString[TeXForm[RawBoxes[#2]], InputForm] ->
            ToString[TeXForm[ScientificForm[ToExpression[#1, InputForm]]], InputForm]) &,
          {@c@Numbers, Last /@ @c@Rules}];
        StringReplace[ToString[TeXForm[RawBoxes[@c@Boxes /. @c@Rules]], InputForm], @c@Replacements]]]]]'''.replace("@c@", _CAPTURE_CONTEXT + "codex")


def _capture_print_argument(output_form: str) -> str:
    """How the capture wrapper's ``Print`` renders one argument: a string as
    itself, any other in ``output_form`` (its ``InputForm``, or its ``TeXForm``
    as a string). A ``Null`` argument is rendered like any other (``Null`` in
    ``plain``), where the result formatter renders a ``Null`` result as
    nothing."""
    a = f"{_CAPTURE_CONTEXT}codexArgument"
    if output_form == "plain":
        rendered = f"ToString[{a}, InputForm]"
    elif output_form == "tex":
        rendered = f"{_CAPTURE_CONTEXT}codexTeX[{a}]"
    else:
        raise ValueError(f"Unknown output_form: {output_form!r}")
    return f"Function[{a}, If[StringQ[{a}], {a}, {rendered}]]"


# The sandbox's ``Catch`` handler. A guard throws a list, the symbol and what
# it refused; the handler writes the marker and the symbol, then for each
# refused argument a colon and the base64 of its text by itself: a string as
# itself, the string inside ``File[…]`` or ``URL[…]``, an argument whose
# ``ByteCount`` passes :data:`_ARGUMENT_BYTE_LIMIT` as its size, anything else
# in ``InputForm``, cut at :data:`_MESSAGE_TEXT_LIMIT` characters with an
# ellipsis after the cut. Base64 holds no colon and no line end, so no path can
# split another. An unconditional symbol throws its name alone, and the line
# holds the symbol alone.
_SANDBOX_CATCH_HANDLER_TEMPLATE = r'''Function[codexThrown, If[ListQ[codexThrown],
    Module[{paths = Rest[codexThrown], reason = "", targets, name = First[codexThrown]},
      If[paths =!= {} && MatchQ[Last[paths], OpenPhysicsCapture`setting[_String]],
        reason = "@" <> First[Last[paths]]; paths = Most[paths]];
      If[MemberQ[{@writes@}, name] && paths =!= {},
          targets = If[MemberQ[{@sourcetarget@}, name], Rest[paths], paths];
          If[AnyTrue[Flatten[targets] /. File[p_String] :> p,
                     StringQ[#] && MemberQ[FileNameSplit[#], ".."] &], reason = If[reason === "", "@parent", reason <> ".parent"]]];
      StringJoin["@marker@:", ToString[First[codexThrown], InputForm], reason,
      Map[
        Function[codexRefused,
          With[{codexPathText = Which[
              StringQ[codexRefused], codexRefused,
              MatchQ[codexRefused, (File | URL)[_String]], First[codexRefused],
              ByteCount[codexRefused] > @bytelimit@, "<<" <> ToString[ByteCount[codexRefused]] <> " bytes>>",
              True, ToString[codexRefused, InputForm]]},
            ":" <> BaseEncode[StringToByteArray[
              If[StringLength[codexPathText] > @textlimit@, StringTake[codexPathText, @textlimit@] <> "\[Ellipsis]", codexPathText],
              "UTF-8"], "Base64"]]],
        paths]]],
    StringJoin["@marker@:", ToString[codexThrown, InputForm]]]]'''

_SANDBOX_CATCH_HANDLER = _CAPTURE_WRAPPER_TOKEN_RE.sub(
    lambda match: {
        "writes": ", ".join(map(_wl_string, sorted(_GUARDED_WRITE_SYMBOLS))),
        "sourcetarget": ", ".join(map(_wl_string, sorted(_WRITE_SOURCE_TARGET | {"CreateArchive"}))),
        "marker": _SANDBOX_BLOCK_MARKER,
        "textlimit": str(_MESSAGE_TEXT_LIMIT),
        "bytelimit": str(_ARGUMENT_BYTE_LIMIT),
    }[match.group(1)],
    _SANDBOX_CATCH_HANDLER_TEMPLATE,
)


def _matches_wl_identifier(token: str, text: str) -> bool:
    """True when `token` appears in `text` as a whole Wolfram Language identifier.

    WL identifiers are letters/digits/``$`` (``_`` is ``Blank``, not part of a
    name), so the boundary excludes those: ``Run`` matches ``Run[...]`` and the
    context-qualified ``System`Run`` but not ``Runner``.
    """
    return bool(
        re.search(rf"(?<![A-Za-z0-9$]){re.escape(token)}(?![A-Za-z0-9$])", text)
    )


def _strip_wl_literals(text: str, *, strings: bool, command_paths: bool = False) -> str:
    """``text`` with every ``(* comment *)`` removed and, when ``strings`` is
    set, every string literal reduced to ``""``.

    Follows the tokenizer: comments nest, a comment never opens inside a string
    and a string never opens inside a comment, and a backslash escapes the next
    character inside a string. An unterminated comment or string runs to the end
    of the text — the kernel would refuse to parse it, so nothing behind it can
    execute. Identifier boundaries survive: each comment becomes one space.
    """
    out: list[str] = []
    i = 0
    n = len(text)
    depth = 0
    while i < n:
        if depth > 0:
            if text.startswith("(*", i):
                depth += 1
                i += 2
            elif text.startswith("*)", i):
                depth -= 1
                i += 2
            else:
                i += 1
            continue
        if text.startswith("(*", i):
            depth = 1
            out.append(" ")
            i += 2
            continue
        if text[i] == '"':
            j = i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == '"':
                    break
                j += 1
            if command_paths and text.startswith('"!', i):
                out.append('"!"')
            else:
                out.append('""' if strings else text[i : j + 1])
            i = j + 1
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _command_path_in_source(text: str) -> str | None:
    """Find literal process filenames in stream calls and file operators."""
    if '"!' not in text:
        return None
    masked = _strip_wl_literals(text, strings=True, command_paths=True)
    literal = r'(?:File\s*\[\s*)?"!"'
    head = r"(?<![A-Za-z0-9$])(" + "|".join(sorted(_COMMAND_PATH_FIRST)) + ")"
    first = re.search(head + r"\s*(?:\[|@)\s*" + literal, masked)
    if first:
        return first[1]
    operator = re.search(r"(>>>|>>|<<)\s*" + literal, masked)
    if operator:
        return {"<<": "Get", ">>": "Put", ">>>": "PutAppend"}[operator[1]]
    # Track nested calls so an exclamation mark in a value printed to a file
    # does not make that value the destination of Put or PutAppend.
    stack = []
    tokens = re.findall(r'"!"|""|[A-Za-z0-9$`]+|[^\s]', masked)
    for index, token in enumerate(tokens):
        if token in ("[", "{", "("):
            stack.append(tokens[index - 1].rsplit("`", 1)[-1] if index and token == "[" else "")
        elif token in ("]", "}", ")") and stack:
            stack.pop()
        elif token == '"!"' and stack:
            depth = 2 if stack[-1] == "File" else 1
            if len(stack) < depth or tokens[index + 1:index + 1 + depth] != ["]"] * depth:
                continue
            symbol = stack[-depth]
            if symbol in _WRITE_PATH_LAST:
                return symbol
            argument_start = index - (depth - 1) * 2
            if symbol == "Needs" and tokens[argument_start - 1] == ",":
                return symbol
    return None


def _safe_wrapper_stem(path: Path) -> str:
    sanitized = re.sub(r"[^A-Za-z0-9_-]+", "_", path.stem).strip("_")
    return sanitized or "script"


def _join_output_sections(*sections: str | None) -> str:
    return "\n".join(section for section in sections if section).strip()


def _is_noisy_warning(text: str) -> bool:
    """Whether a kernel message is one the agent gains nothing from."""
    return (
        text in _NOISY_WARNING_MESSAGES
        or bool(_SHADOWING_MESSAGE_RE.match(text))
        # J/Link tries to attach options and definitions to its rebound launchers.
        or (
            text.startswith(("Options::fnsym:", "SetDelayed::write:"))
            and any(f'Throw["{name}", "OpenPhysicsSandbox"]' in text for name in _JLINK_LAUNCHERS)
        )
    )


# The label a parallel subkernel's forwarded output carries. Wolfram 13.2
# builds it two ways out of the same kernel string
# (``AddOns/Applications/Parallel/Kernels.m:1408,1446``): the packet printer
# prefixes "From ", the subkernel template's cell label does not.
_SUBKERNEL_HEADER_RE = re.compile(r"(?:From )?\(kernel \d+\):")


def _normalize_wolfram_output(text: str) -> str:
    lines = text.splitlines()
    normalized_lines: list[str] = []
    seen_messages: set[str] = set()
    index = 0
    while index < len(lines):
        line = lines[index].rstrip()
        if _SUBKERNEL_HEADER_RE.fullmatch(line):
            if index + 1 < len(lines):
                next_line = lines[index + 1].rstrip()
                normalized = next_line.strip()
                if _is_noisy_warning(normalized):
                    index += 2
                    continue
                if normalized and normalized not in seen_messages:
                    if "::" in normalized:
                        seen_messages.add(normalized)
                    normalized_lines.append(next_line)
                index += 2
                continue
            index += 1
            continue

        normalized = line.strip()
        if _is_noisy_warning(normalized):
            index += 1
            continue
        if normalized and "::" in normalized:
            if normalized in seen_messages:
                index += 1
                continue
            seen_messages.add(normalized)
        normalized_lines.append(line)
        index += 1

    collapsed_lines: list[str] = []
    previous_blank = False
    for line in normalized_lines:
        is_blank = line == ""
        if is_blank and previous_blank:
            continue
        collapsed_lines.append(line)
        previous_blank = is_blank
    return "\n".join(collapsed_lines).strip()


def _dedupe_preserve_order(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for value in values:
        normalized = value.strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        deduped.append(normalized)
    return deduped


def _split_warning_text(text: str | None) -> list[str]:
    if not text:
        return []
    return [line.strip() for line in text.splitlines() if line.strip()]


@dataclass(frozen=True, slots=True)
class _CaptureReading:
    """What a kernel's standard output held: the output (what the evaluation
    printed and what was written beside it, in the order written), the
    messages, and the end payload, or ``None`` where the run did not reach it."""

    output: str
    messages: list[str]
    payload: dict[str, str] | None


#: The payload keys a caller reads; each is present, empty where the kernel
#: wrote none. A key the kernel wrote beyond these is kept as well.
_CAPTURE_PAYLOAD_KEYS = (
    "result",
    "aborted",
    "syntax",
    "dropped",
    "names",
    "version",
    "seedInitial",
    "seedFinal",
)

_CAPTURE_EVENT_BODY_RE = re.compile(
    f"([{_CAPTURE_EVENT_PRINT}{_CAPTURE_EVENT_MESSAGE}]):([A-Za-z0-9+/=]*)"
)


def _decode_capture_value(encoded: str) -> str | None:
    """The UTF-8 text of one base64 value, or ``None`` where it does not
    decode."""
    try:
        return base64.b64decode(encoded.encode("ascii"), validate=True).decode(
            "utf-8", errors="replace"
        )
    except (ValueError, UnicodeEncodeError):
        return None


def _marker_prefix_length(text: str, *markers: str) -> int:
    """The length of the longest proper prefix of one of ``markers`` that
    ``text`` ends in, or 0."""
    longest = 0
    for marker in markers:
        for length in range(min(len(marker) - 1, len(text)), longest, -1):
            if text.endswith(marker[:length]):
                longest = length
                break
    return longest


def _read_capture_stream(stdout: str, *, stopped: bool) -> _CaptureReading:
    """Read what the kernel wrote to its standard output, unstripped.

    ``stopped`` says whether the stream may have been cut: the call stopped
    the child (its timeout, the output limit), or the child did not exit 0.

    The end payload is the text between the two capture markers, read key by
    key; it is taken out with everything after the end marker, which is the
    launcher's echo of the program's own value. A start marker with no end
    marker after it gives no payload.

    What stands before the start marker, or the whole text where there is
    none, is read line by line. In a line that ends, the text from the first
    event marker to the line end is a marker's line: an event where what
    follows the marker is a kind, a colon and base64 that decodes, and nothing
    else. A print stands in the output as its text and a line end, in place; a
    message is taken out and joins the messages, in order. A marker's line
    that is no event is taken out; what stands before the marker stays.

    The text after the last line end stays as it is, unless the stream was
    stopped and holds no start marker: then it is dropped from its first event
    marker on, or, where it holds none, from a proper prefix of the event
    marker or of the start marker at its very end. Each marker and each line
    end is found once, so the reading is linear in the text. The output is the
    result, stripped.
    """
    payload: dict[str, str] | None = None
    start = stdout.find(_CAPTURE_START_MARKER)
    if start != -1:
        body = stdout[:start]
        end = stdout.find(_CAPTURE_END_MARKER, start)
        if end != -1:
            payload = dict.fromkeys(_CAPTURE_PAYLOAD_KEYS, "")
            framed = stdout[start + len(_CAPTURE_START_MARKER) : end]
            for line in framed.splitlines():
                key, separator, encoded = line.partition(":")
                if not separator:
                    continue
                value = _decode_capture_value(encoded)
                if value is not None:
                    payload[key] = value
    else:
        body = stdout
    cut_tail = stopped and start == -1

    messages: list[str] = []
    pieces: list[str] = []
    position = 0
    while True:
        marker = body.find(_CAPTURE_EVENT_MARKER, position)
        if marker == -1:
            tail = body[position:]
            if cut_tail:
                tail = tail[
                    : len(tail)
                    - _marker_prefix_length(
                        tail, _CAPTURE_EVENT_MARKER, _CAPTURE_START_MARKER
                    )
                ]
            pieces.append(tail)
            break
        line_end = body.find("\n", marker + len(_CAPTURE_EVENT_MARKER))
        if line_end == -1:
            # The marker stands after the last line end.
            pieces.append(body[position:marker] if cut_tail else body[position:])
            break
        pieces.append(body[position:marker])
        position = line_end + 1
        content = body[marker + len(_CAPTURE_EVENT_MARKER) : line_end]
        # A carriage return with no line feed after it ends nothing.
        # OS-TEST(windows): a Windows kernel ends each marked line in a
        # carriage return and a line feed, and the pair is taken as the line
        # end (os-compat checklist, "Wolfram capture stream").
        if content.endswith("\r"):
            content = content[:-1]
        event = _CAPTURE_EVENT_BODY_RE.fullmatch(content)
        if event is None:
            continue
        text = _decode_capture_value(event.group(2))
        if text is None:
            continue
        if event.group(1) == _CAPTURE_EVENT_PRINT:
            pieces.append(f"{text}\n")
        else:
            messages.append(text)
    return _CaptureReading(
        output="".join(pieces).strip(), messages=messages, payload=payload
    )


def _dropped_message_count(payload: Mapping[str, str] | None) -> int:
    """How many messages the kernel counted and did not emit."""
    try:
        return max(int((payload or {}).get("dropped") or 0), 0)
    except ValueError:
        return 0


def _capture_warnings(
    caller: Iterable[str],
    reading: _CaptureReading,
    *,
    launcher_lines: Iterable[str] = (),
) -> list[str]:
    """A call's warnings: the caller's, then the kernel's messages with a repeat
    of one text dropped, then ``launcher_lines``.

    Where the stream held no message, the names the end payload carries stand
    in: a kernel that never called the message handler listed them in
    ``$MessageList`` alone."""
    messages = [text for text in reading.messages if not _is_noisy_warning(text)]
    if not reading.messages and reading.payload is not None:
        messages = _split_warning_text(reading.payload.get("names"))
    return _dedupe_preserve_order([*caller, *messages, *launcher_lines])


def _unlisted_messages_notes(reading: _CaptureReading) -> list[str]:
    """The note that counts the messages the kernel counted and did not emit,
    where there were any."""
    dropped = _dropped_message_count(reading.payload)
    return [_UNLISTED_MESSAGES_NOTE.format(count=dropped)] if dropped else []


def _launcher_stderr_notes(normalized_stderr: str) -> list[str]:
    """The launcher's standard error on a run that wrote its end payload and
    exited 0, as one note, or none where it wrote nothing: the label on a line
    of its own, then the lines with licence identifiers taken out, each
    indented. The lines, joined by line ends, are bounded together before they
    are indented: the first and the last :data:`_LAUNCHER_NOTE_EXCERPT_CHARS`
    characters, or all of them where they are no longer than both."""
    lines = _split_warning_text(_redact_license_identifiers(normalized_stderr))
    if not lines:
        return []
    shown = _excerpt("\n".join(lines), _LAUNCHER_NOTE_EXCERPT_CHARS)
    return [
        "\n".join(
            [
                _LAUNCHER_STDERR_NOTE,
                *(f"{_LAUNCHER_STDERR_NOTE_INDENT}{line}" for line in shown.split("\n")),
            ]
        )
    ]


@dataclass(frozen=True, slots=True)
class _CompletedStreams:
    """What a call that was not stopped wrote, read: the capture stream, the
    launcher's standard error as written and normalized, the call's notes from
    them, and the launcher's lines that stay warnings."""

    reading: _CaptureReading
    stderr_text: str
    normalized_stderr: str
    notes: list[str]
    launcher_lines: list[str]


def _read_completed_streams(
    stdout: bytes, stderr: bytes, *, returncode: int | None
) -> _CompletedStreams:
    """Read both streams of a call that was not stopped. Either stream can
    hold up to the output limit, so the caller runs this off the event loop.

    On exit 0 with an end payload the launcher's standard error is no kernel
    message: the run reported, and its lines are one note. Without the payload
    they are what says the run did not reach its end (an uncaught ``Throw``),
    and stay warnings. Either way the licence identifiers are taken out. The
    count of the messages the kernel did not list is the last note."""
    reading = _read_capture_stream(
        stdout.decode("utf-8", errors="replace"), stopped=returncode != 0
    )
    stderr_text = stderr.decode("utf-8", errors="replace").strip()
    normalized_stderr = _normalize_wolfram_output(stderr_text)
    notes: list[str] = []
    launcher_lines: list[str] = []
    if returncode == 0:
        if reading.payload is not None:
            notes.extend(_launcher_stderr_notes(normalized_stderr))
        else:
            launcher_lines = _split_warning_text(
                _redact_license_identifiers(normalized_stderr)
            )
    notes.extend(_unlisted_messages_notes(reading))
    return _CompletedStreams(
        reading=reading,
        stderr_text=stderr_text,
        normalized_stderr=normalized_stderr,
        notes=notes,
        launcher_lines=launcher_lines,
    )


def _excerpt(text: str, edge: int) -> str:
    """The first and the last ``edge`` characters of ``text``, with a line
    between them that counts the rest, or the whole where it is no longer
    than both: what an output-limit failure returns of its output, and what
    the launcher's note shows of its lines."""
    if len(text) <= 2 * edge:
        return text
    return "\n".join(
        (
            text[:edge],
            _EXCERPT_ELISION.format(count=len(text) - 2 * edge),
            text[-edge:],
        )
    )


@dataclass(frozen=True, slots=True)
class _SandboxRefusal:
    """What a sandbox refusal names: the symbol as the kernel wrote it (in
    quotes; bare in a line with the symbol alone), and the paths it refused."""

    symbol: str
    paths: list[str]
    reason: str = ""

    @property
    def name(self) -> str:
        """The symbol without its quotes."""
        if (
            len(self.symbol) >= 2
            and self.symbol.startswith('"')
            and self.symbol.endswith('"')
        ):
            return self.symbol[1:-1]
        return self.symbol


_SANDBOX_REFUSAL_PREFIX = f"{_SANDBOX_BLOCK_MARKER}:"
#: The longest path the ``Catch`` handler writes: its cut and the ellipsis.
_SANDBOX_REFUSAL_PATH_CHARS = _MESSAGE_TEXT_LIMIT + 1
#: The most paths a guard throws: a source and a target.
_SANDBOX_REFUSAL_PATH_COUNT = 2


def _sandbox_refusal_line(text: str) -> tuple[str, int]:
    """The line ``text`` begins with, and where the text after it begins: a
    line ends at a line feed, and a carriage return before the line feed is
    no part of it."""
    end = text.find("\n")
    if end == -1:
        line, rest = text, len(text)
    else:
        line, rest = text[:end], end + 1
    return line.removesuffix("\r"), rest


def _sandbox_refusal_from_line(line: str) -> _SandboxRefusal:
    """The refusal a marker's line names: after the marker and a colon, the
    symbol, then, for each path, a colon and the base64 of its text
    (:data:`_SANDBOX_CATCH_HANDLER`).

    A path is what the handler can write: a base64 that decodes, to at most
    :data:`_SANDBOX_REFUSAL_PATH_CHARS` characters; anything else is no path.
    A line with more paths than :data:`_SANDBOX_REFUSAL_PATH_COUNT` is read as
    the symbol alone, as is a line with no path, the symbol in quotes or
    bare."""
    symbol, *encoded = line[len(_SANDBOX_REFUSAL_PREFIX) :].split(
        ":", _SANDBOX_REFUSAL_PATH_COUNT + 1
    )
    symbol, _, reason = symbol.partition("@")
    if len(encoded) > _SANDBOX_REFUSAL_PATH_COUNT:
        encoded = []
    paths = [
        path
        for path in (_decode_capture_value(value) for value in encoded)
        if path is not None and len(path) <= _SANDBOX_REFUSAL_PATH_CHARS
    ]
    return _SandboxRefusal(symbol=symbol or "unknown", paths=paths, reason=reason)


def _payload_sandbox_refusal(result: str) -> _SandboxRefusal | None:
    """The refusal an end payload's result is, or ``None``: a result that
    begins with the sandbox marker and a colon is a refusal, read from its
    first line."""
    if not result.startswith(_SANDBOX_REFUSAL_PREFIX):
        return None
    line, _ = _sandbox_refusal_line(result)
    return _sandbox_refusal_from_line(line)


def _read_sandbox_refusal(text: str) -> tuple[_SandboxRefusal | None, str]:
    """The refusal the output of a call with no end payload holds, and the
    output without its line.

    The refusal is the first line that begins with the sandbox marker and a
    colon (:func:`_sandbox_refusal_line`, :func:`_sandbox_refusal_from_line`).
    """
    if text.startswith(_SANDBOX_REFUSAL_PREFIX):
        start = 0
    else:
        start = text.find(f"\n{_SANDBOX_REFUSAL_PREFIX}")
        if start == -1:
            return None, text
        start += 1
    line, rest = _sandbox_refusal_line(text[start:])
    return _sandbox_refusal_from_line(line), text[:start] + text[start + rest :]


def _sandbox_refusal_error(refusal: _SandboxRefusal) -> str:
    """The error of a refused call: the symbol and the one path, or the two,
    it refused; a guarded symbol refused with no path is its zero-argument
    form; otherwise the symbol is named alone."""
    name = refusal.name
    write_paths = refusal.paths[1:] if name in _WRITE_SOURCE_TARGET | {"CreateArchive"} else refusal.paths
    reason = ""
    setting, _, point = refusal.reason.removesuffix(".parent").partition("+")
    if setting in {"directory", "prefix"} and name in _TEMP_CREATORS:
        parameter = "$TemporaryDirectory" if setting == "directory" else "$TemporaryPrefix"
        reason = f". The current {parameter} is outside the permitted temporary paths."
        if re.fullmatch(r"[0-9a-f]{1,6}", point):
            reason += (f" The project path contains U+{int(point, 16):04X}, "
                       "which prevents a private temporary directory on this launch.")
    if refusal.reason.endswith("parent") or (
        name in _GUARDED_WRITE_SYMBOLS and any(".." in Path(p).parts for p in write_paths)
    ):
        reason += (" " if reason else ". ") + "A write path cannot contain a '..' component."
    if len(refusal.paths) == 1:
        return _SANDBOX_REFUSAL_ONE_PATH_MESSAGE.format(
            symbol=refusal.symbol, path=refusal.paths[0]
        ) + reason
    if len(refusal.paths) == 2:
        return _SANDBOX_REFUSAL_TWO_PATHS_MESSAGE.format(
            symbol=refusal.symbol, source=refusal.paths[0], target=refusal.paths[1]
        ) + reason
    if not refusal.paths and (
        name in _GUARDED_READ_SYMBOLS or name in _GUARDED_WRITE_SYMBOLS
    ):
        return _SANDBOX_REFUSAL_NO_ARGUMENT_MESSAGE.format(symbol=refusal.symbol)
    return _SANDBOX_REFUSAL_MESSAGE.format(symbol=refusal.symbol)


@dataclass(slots=True)
class KernelPoolConfig:
    """``capabilities.mathematica.kernel_pool`` — kernels started ahead of demand.

    ``count`` is how many kernels are held waiting; it is not a concurrency
    ceiling (``max_concurrent`` remains that).

    With ``enabled`` alone the pool is demand-started: nothing runs until the
    first evaluation, which starts its own kernel and leaves the pool filling
    behind it, and ``idle_timeout_seconds`` after the last evaluation the pool
    is gone again. ``always_on`` instead keeps ``count`` kernels standing from
    the moment an evaluation-serving process starts, so the first call is warm
    too. ``poll_hz`` is how often a waiting kernel checks for its payload."""

    enabled: bool = False
    always_on: bool = False
    count: int = _DEFAULT_POOL_COUNT
    idle_timeout_seconds: int = _DEFAULT_POOL_IDLE_TIMEOUT_S
    poll_hz: float = _DEFAULT_POOL_POLL_HZ


def _kernel_pool_config(value: Any) -> KernelPoolConfig:
    """Coerce the ``kernel_pool`` config block, falling back to the defaults for
    a key the block does not carry and for a block that is absent or not a
    mapping."""
    raw = value if isinstance(value, dict) else {}
    return KernelPoolConfig(
        enabled=bool(raw.get("enabled", False)),
        always_on=bool(raw.get("always_on", False)),
        count=_positive_int(raw.get("count"), default=_DEFAULT_POOL_COUNT),
        idle_timeout_seconds=_positive_int(
            raw.get("idle_timeout_seconds"), default=_DEFAULT_POOL_IDLE_TIMEOUT_S
        ),
        poll_hz=_bounded_rate(
            raw.get("poll_hz"), default=_DEFAULT_POOL_POLL_HZ, maximum=_MAX_POOL_POLL_HZ
        ),
    )


@dataclass(slots=True)
class _WarmKernel:
    """A kernel started ahead of demand, waiting for its code to appear on disk.

    ``signature`` is the part of the invocation that identifies which calls the
    kernel can serve — the executable plus any routing-command tokens. The rest
    of the argv is the bootstrap naming this kernel's own ``payload_path``, which
    is why the payload path is not part of the signature.

    ``spawned_at`` is the monotonic reading the kernel started at: it is what the
    pool measures the warm window against, and it is the same clock the kernel's
    own bootstrap counts its ticks on. ``watcher`` is the pool task
    waiting for this kernel to exit.

    ``handle`` is the handle on the process taken when the kernel was spawned
    (:func:`_compute_children.child_handle`), so that a stop finds the process
    tree of that process and of no other; ``None`` where none could be had
    (a stand-in process), and the stop then kills the process itself."""

    process: Any
    command: list[str]
    signature: tuple[str, ...]
    payload_path: Path
    spawned_at: float = 0.0
    watcher: Any = None
    handle: Any = None
    temporary_directory: Path | None = None

    def alive(self) -> bool:
        return getattr(self.process, "returncode", None) is None

    def deliver(self, code: str) -> None:
        """Publish ``code`` at the path the bootstrap is waiting on.

        Staged under a sibling name and renamed into place, so the bootstrap's
        ``FileExistsQ`` becomes true only once the whole payload is on disk."""
        staged = self.payload_path.with_name(self.payload_path.name + ".part")
        staged.write_text(code, encoding="utf-8")
        os.replace(staged, self.payload_path)

    def cleanup(self, retry: bool = False) -> None:
        _wolfram_runtime.remove(self.payload_path, retry=retry)
        _wolfram_runtime.remove(self.payload_path.with_suffix(".wl.part"), retry=retry)
        _wolfram_runtime.remove(self.temporary_directory, retry=retry)

    def kill(self) -> None:
        """Stop this kernel's process tree with no grace, and remove its payload
        files. The stop of the exit hook and of a kernel parked on an event loop
        that is gone, where nothing can be awaited."""
        if self.alive():
            if self.handle is None:
                self.kill_process()
            else:
                try:
                    _compute_children.stop_trees([self.handle], 0.0)
                except Exception:  # noqa: BLE001 — the process itself is still stopped
                    self.kill_process()
        self.cleanup()

    def kill_process(self) -> None:
        """Kill the process the pool started, and nothing beneath it."""
        with suppress(ProcessLookupError, OSError):
            self.process.kill()

    async def kill_and_reap(self) -> None:
        """Stop this kernel's process tree and collect it while the loop is
        still running (:func:`_stop_warm_kernels`).

        A discarded kernel that is simply dropped is reaped by its own process
        finalizer instead, behind the event loop's child watcher — which then
        finds the child gone and reports a made-up exit status."""
        await _stop_warm_kernels([self])


async def _stop_warm_kernels(kernels: list[_WarmKernel]) -> None:
    """Stop the process trees of ``kernels`` together and reap each kernel.

    The trees are sent the termination, and what is still alive after
    ``_POOL_STOP_GRACE_S`` is killed: one grace for the whole batch, waited out
    in a worker thread. A kernel with no handle is killed by its process's own
    ``kill()`` at once, before anything is awaited; every kernel of the batch
    is, where the tree stop raises. Each kernel's payload files are removed."""
    stopping: list[_WarmKernel] = []
    for warm in kernels:
        if not warm.alive():
            continue
        if warm.handle is None:
            warm.kill_process()
        else:
            stopping.append(warm)
    if stopping:
        try:
            await asyncio.to_thread(
                _compute_children.stop_trees,
                [warm.handle for warm in stopping],
                _POOL_STOP_GRACE_S,
            )
        except Exception:  # noqa: BLE001 — the processes themselves are still stopped
            for warm in stopping:
                warm.kill_process()
    await asyncio.gather(
        *(
            reap_after_kill(warm.process, timeout=_POOL_REAP_TIMEOUT_S)
            for warm in kernels
        ),
        return_exceptions=True,
    )

    await asyncio.gather(*(asyncio.to_thread(warm.cleanup, True) for warm in kernels))


#: Every pool with kernels alive, so an interpreter exit kills them rather than
#: orphaning processes that are waiting for code nothing will write.
_LIVE_POOLS: "weakref.WeakSet[_KernelPool]" = weakref.WeakSet()


@atexit.register
def _kill_pooled_kernels_at_exit() -> None:
    for pool in list(_LIVE_POOLS):
        pool.discard_all()


class _KernelPool:
    """Kernels started ahead of demand and held waiting for their code.

    One kernel serves one evaluation: :meth:`claim` removes it for good and the
    pool spawns a replacement in the background, so an agent pays a start-up cost
    only once it burns kernels faster than the refills complete.

    Nothing is started until a call asks for it. The first :meth:`claim` finds
    the pool empty and returns ``None`` — that call starts its own kernel — and
    leaves the fill running behind it. A claim that arrives a whole
    ``idle_timeout`` after the previous one finds the pool cold again: the
    kernels held since then are stopped and the call is a first call once more.
    :meth:`prewarm` is the ``always_on`` exception, filling the pool with no call
    at all and holding it (see :meth:`_watch`).

    A spawn that fails leaves the pool short and the claim unserved; the caller
    starts a kernel itself, which is the unpooled path and reports its own
    failure. The pool therefore stays silent about its own spawns."""

    def __init__(self) -> None:
        self._idle: list[_WarmKernel] = []
        self._pending = 0
        self._refills: set[asyncio.Task[None]] = set()
        self._reaps: set[asyncio.Task[None]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._target: tuple[str, ...] | None = None
        self._count = 0
        self._closed = False
        #: Monotonic reading of the last claim, or ``None`` while no call has
        #: reached this pool. The warm window is measured from it.
        self._last_call: float | None = None
        self._idle_timeout: float = float(_DEFAULT_POOL_IDLE_TIMEOUT_S)
        self._standing = False
        self._spawn: Callable[[], Awaitable[_WarmKernel | None]] | None = None
        #: Parked kernels that exited before their warm window had run, since
        #: the last call or prewarm (:meth:`_may_replace`).
        self._early_exits = 0
        _LIVE_POOLS.add(self)

    def claim(
        self,
        signature: tuple[str, ...],
        *,
        count: int,
        idle_timeout: float,
        standing: bool,
        spawn: Callable[[], Awaitable[_WarmKernel | None]],
    ) -> _WarmKernel | None:
        """A live kernel started with ``signature``, or ``None``.

        Synchronous by construction: it runs to completion between awaits, so a
        concurrent :meth:`drain` cannot interleave with it and hand out a kernel
        that is about to be killed."""
        self._sync_loop()
        self._closed = False
        self._standing = standing
        self._idle_timeout = float(idle_timeout)
        self._spawn = spawn
        self._early_exits = 0
        now = time.monotonic()
        if not standing and self._window_closed(now):
            # A whole window with no call: the pool is cold, and this call is a
            # first call again — it starts its own kernel and refills behind it.
            self._reap_idle()
        self._last_call = now
        if self._target != signature:
            # Kernels started for a different executable cannot serve this call.
            self._reap_idle()
            self._target = signature
        claimed: _WarmKernel | None = None
        while self._idle:
            candidate = self._idle.pop(0)
            self._cancel_watch(candidate)
            if candidate.alive() and (now - candidate.spawned_at) < self._idle_timeout:
                claimed = candidate
                break
            # Exited while idle, or held past its own warm window (a kernel that
            # old is at the edge of expiring inside itself): nothing to hand a
            # call to.
            self._schedule_reap(candidate)
        self._top_up(count=count, spawn=spawn)
        self._watch_idle()
        return claimed

    def prewarm(
        self,
        signature: tuple[str, ...],
        *,
        count: int,
        idle_timeout: float,
        spawn: Callable[[], Awaitable[_WarmKernel | None]],
    ) -> None:
        """Fill the pool with no call to serve — the ``always_on`` path.

        Schedules the spawns and returns; the kernels appear on the caller's
        event loop, which is the loop that will serve the calls."""
        self._sync_loop()
        self._closed = False
        self._standing = True
        self._idle_timeout = float(idle_timeout)
        self._spawn = spawn
        self._early_exits = 0
        if self._target != signature:
            self._reap_idle()
            self._target = signature
        self._top_up(count=count, spawn=spawn)
        self._watch_idle()

    async def drain(self) -> None:
        """Stop every pooled kernel and let no in-flight refill outlive the call.

        The idle kernels' process trees are stopped together, under one grace.
        Awaits the refills already running rather than cancelling them: a
        cancelled spawn can still leave a started process behind with no handle
        to kill it. A standing pool stays drained until the next call, so a
        license failure is not answered with a fresh set of kernels that fail
        the same way."""
        self._closed = True
        self._target = None
        in_flight = list(self._refills)
        if in_flight:
            await asyncio.gather(*in_flight, return_exceptions=True)
        await _stop_warm_kernels(self._discard_idle())
        outstanding = list(self._reaps)
        if outstanding:
            await asyncio.gather(*outstanding, return_exceptions=True)

    def discard_all(self) -> None:
        """Stop every idle kernel's tree with no grace, without awaiting — the
        exit-hook path."""
        self._closed = True
        self._target = None
        for warm in self._discard_idle():
            warm.kill()

    @property
    def idle_count(self) -> int:
        return len(self._idle)

    # ------------------------------------------------------------- internals

    def _window_closed(self, now: float) -> bool:
        """Has a whole warm window passed since the last call reached the pool?"""
        return (
            self._last_call is not None
            and (now - self._last_call) >= self._idle_timeout
        )

    def _sync_loop(self) -> None:
        """Drop state belonging to a previous event loop. Kernels parked on a
        loop that is gone can never be awaited on this one, nor can that
        loop's refills and reaps."""
        loop = asyncio.get_running_loop()
        if self._loop is loop:
            return
        for warm in self._discard_idle():
            warm.kill()
        self._refills.clear()
        self._reaps.clear()
        self._pending = 0
        self._loop = loop

    def _discard_idle(self) -> list[_WarmKernel]:
        """Take every idle kernel out of the pool and hand it to the caller,
        which stops it, so that each kernel is stopped once."""
        discarded = list(self._idle)
        for warm in discarded:
            self._cancel_watch(warm)
        self._idle.clear()
        return discarded

    def _reap_idle(self) -> None:
        """Discard every idle kernel and stop each in a task of its own."""
        for warm in self._discard_idle():
            self._schedule_reap(warm)

    def _schedule_reap(self, warm: _WarmKernel) -> None:
        task = asyncio.create_task(warm.kill_and_reap())
        self._reaps.add(task)
        task.add_done_callback(self._reaps.discard)

    def _top_up(
        self, *, count: int, spawn: Callable[[], Awaitable[_WarmKernel | None]]
    ) -> None:
        self._count = count
        vacancies = count - len(self._idle) - self._pending
        for _ in range(max(0, vacancies)):
            self._pending += 1
            task = asyncio.create_task(self._refill(spawn))
            self._refills.add(task)
            task.add_done_callback(self._refills.discard)

    async def _refill(self, spawn: Callable[[], Awaitable[_WarmKernel | None]]) -> None:
        warm: _WarmKernel | None = None
        try:
            warm = await spawn()
        except Exception:  # noqa: BLE001 — a failed refill degrades to a cold start
            warm = None
        finally:
            self._pending -= 1
        if warm is None:
            return
        # A drain, a re-target, or a window that closed while this spawn was in
        # flight must not leave the fresh kernel behind, and the pool must not
        # overshoot `count`.
        if (
            self._closed
            or warm.signature != self._target
            or len(self._idle) >= self._count
            or (not self._standing and self._window_closed(time.monotonic()))
        ):
            await warm.kill_and_reap()
            return
        self._idle.append(warm)
        self._watch(warm)

    def _watch(self, warm: _WarmKernel) -> None:
        """Release an expired kernel and replace it in a standing pool.

        A waiting kernel expires inside itself at the edge of its window, and a
        standing pool is a promise that ``count`` kernels are ready — so the
        exit, not the next call, is what starts the replacement
        (:meth:`_may_replace` bounds the replacements of kernels that never
        started)."""
        warm.watcher = asyncio.create_task(self._replace_on_exit(warm))

    def _watch_idle(self) -> None:
        """Watch every parked kernel, including one parked before the pool
        became standing."""
        if not self._standing:
            return
        for warm in self._idle:
            if warm.watcher is None:
                self._watch(warm)

    async def _replace_on_exit(self, warm: _WarmKernel) -> None:
        # No license gate of its own, and none of the two below it either: the
        # ``spawn`` this hands ``_top_up`` is the one the pool stored, and that
        # callable refuses while a verdict stands. ``_closed`` would also stop
        # this path after a confirming failure's drain, but that is a property
        # of the drain rather than of this hook, so it is not what the invariant
        # rests on.
        with suppress(Exception):
            await warm.process.wait()
        warm.watcher = None
        if self._closed:
            return
        if not any(parked is warm for parked in self._idle):
            return  # claimed or drained while we waited; not ours to replace
        self._idle = [parked for parked in self._idle if parked is not warm]
        if self._standing and self._spawn is not None and self._may_replace(warm):
            self._top_up(count=self._count, spawn=self._spawn)
        self._schedule_reap(warm)

    def _may_replace(self, warm: _WarmKernel) -> bool:
        """Whether a standing pool starts a kernel in place of ``warm``, which
        exited while parked.

        A parked kernel exits by itself once its warm window has run, and that
        exit is always replaced. One that exits sooner did not start — the
        license server had no seat for it, the launcher failed — and a kernel
        started in its place meets the same refusal. The pool replaces the
        first ``_POOL_EARLY_EXIT_LIMIT`` of those and then leaves the vacancy
        open: the next call fills the pool again and the count starts over."""
        if (time.monotonic() - warm.spawned_at) >= self._idle_timeout:
            self._early_exits = 0
            return True
        self._early_exits += 1
        return self._early_exits <= _POOL_EARLY_EXIT_LIMIT

    def _cancel_watch(self, warm: _WarmKernel) -> None:
        watcher = warm.watcher
        warm.watcher = None
        if watcher is None:
            return
        # The exit hook reaches here as well, where the loop this watcher is
        # parked on may already be closed — and a kernel still has to be killed
        # after it.
        with suppress(RuntimeError):
            watcher.cancel()


@dataclass(slots=True)
class MathematicaConfig:
    enabled: bool = True
    operating_mode: str = "auto"
    wolframscript_path: str | None = None
    wolframscript_command: list[str] | None = None
    trusted_library_dirs: list[str] | None = None
    sandbox_enabled: bool = True
    restricted_symbols: list[str] | None = None
    #: Wall/CPU bound on one call, in seconds. ``None`` removes the bound.
    timeout_seconds: int | None = 60
    ram_limit_mb: int = 4096
    #: Ceiling on evaluations running a kernel at the same time.
    max_concurrent: int = _DEFAULT_MAX_CONCURRENT
    #: Kernels started ahead of demand. Off by default.
    kernel_pool: KernelPoolConfig = field(default_factory=KernelPoolConfig)
    _project_root: Path | None = field(default=None, repr=False, compare=False)

    @classmethod
    def from_project(cls, paths: ProjectPaths) -> "MathematicaConfig":
        return cls.from_capabilities(paths.load_config().get("capabilities", {}))

    @classmethod
    def from_capabilities(cls, capabilities: Any) -> "MathematicaConfig":
        """Build from a project ``capabilities`` settings block.

        The skill compositor supplies this block directly, so the
        ``{{mathematica:version}}`` substitution can inspect the same explicit
        binary or routing-command choice as the backend, rather than silently
        falling back to the machine default.
        """

        raw = _mathematica_defaults()
        section = (capabilities or {}).get("mathematica", {}) if capabilities else {}
        raw.update(section or {})
        return cls(
            enabled=bool(raw.get("enabled", True)),
            operating_mode=normalize_operating_mode(raw.get("operating_mode")),
            wolframscript_path=raw.get("wolframscript_path"),
            wolframscript_command=coerce_command(raw.get("wolframscript_command")),
            trusted_library_dirs=list(raw.get("trusted_library_dirs", [])),
            sandbox_enabled=bool(raw.get("sandbox_enabled", True)),
            restricted_symbols=list(raw.get("restricted_symbols", [])),
            timeout_seconds=_optional_positive_int(
                raw.get("timeout_seconds", 60), default=60
            ),
            ram_limit_mb=int(raw.get("ram_limit_mb", 4096)),
            max_concurrent=_positive_int(
                raw.get("max_concurrent"), default=_DEFAULT_MAX_CONCURRENT
            ),
            kernel_pool=_kernel_pool_config(raw.get("kernel_pool")),
        )

    def effective_mode(self) -> tuple[str, str | None]:
        """Return the operating mode in force, plus any degradation warning."""
        return effective_operating_mode(
            self.operating_mode,
            path=self.wolframscript_path,
            command=self.wolframscript_command,
        )

    def effective_library_dirs(self) -> list[Path]:
        """Return the list of library roots to scan, in priority order.

        Roots come from project config only
        (`capabilities.mathematica.trusted_library_dirs`). No path is
        auto-trusted. Duplicates and non-existent directories are
        dropped."""
        deduped: list[Path] = []
        seen: set[str] = set()
        for entry in self.trusted_library_dirs or []:
            try:
                resolved = Path(os.path.realpath(expand_user(entry)))
            except (OSError, ValueError):
                # ValueError: a path that holds a null character.
                continue
            key = str(resolved)
            if key in seen:
                continue
            seen.add(key)
            if os.path.exists(resolved) and os.path.isdir(resolved):
                deduped.append(resolved)
        return deduped


def _config_from_context(context: Any) -> MathematicaConfig:
    """Resolve the effective Mathematica settings for a compose context."""

    if context is None:
        return MathematicaConfig()
    capabilities = getattr(context, "capabilities", None)
    if capabilities:
        return MathematicaConfig.from_capabilities(capabilities)
    paths = getattr(context, "paths", None)
    if paths is not None:
        return MathematicaConfig.from_project(paths)
    return MathematicaConfig()


def _resolved_wolframscript_command(
    config: MathematicaConfig,
) -> tuple[str, ...] | None:
    """Resolve the configured WolframScript launcher before kernel selection.

    Script-mode routes keep every token after ``argv[0]`` (for example an SSH
    host and remote launcher command) ahead of the Wolfram arguments.  In
    auto mode this is deliberately only the generic launcher: an unpinned
    fallback may add ``-local <kernel>`` after its bounded identity probe.
    """

    mode, _ = config.effective_mode()
    root = config._project_root
    executable = resolve_with_override(
        mode=mode,
        command=config.wolframscript_command,
        binary_resolver=lambda: resolve_wolframscript_path(
            project_executable_path(config.wolframscript_path or "", root, explicit=True)
        ),
        auto_resolver=lambda: resolve_wolframscript_path(None),
        project_root=root,
    )
    if executable is None:
        return None
    tail = tuple(config.wolframscript_command[1:]) if mode == "script" else ()
    return (executable, *tail)


def _named_launcher(config: MathematicaConfig) -> NamedExecutable | None:
    """The value the launcher's lookup is handed in the operating mode in
    force, as it reads it: the configured path in ``binary`` mode, the routing
    command's first word in ``script`` mode, and in ``auto`` mode the first of
    the environment overrides that is set."""

    mode, _ = config.effective_mode()
    if mode == "binary":
        return NamedExecutable.from_project(
            str(config.wolframscript_path), config._project_root, explicit=True,
        )
    if mode == "script":
        command = config.wolframscript_command or []
        return NamedExecutable.from_project(command[0], config._project_root) if command else None
    for variable in WOLFRAMSCRIPT_ENV_VARS:
        value = os.environ.get(variable)
        if value:
            return NamedExecutable(value, expanded=True, variable=variable)
    return None


def _environment_value(environment: Mapping[str, str], name: str) -> str | None:
    """Read an environment name with Windows' case-insensitive semantics."""

    wanted = name.upper()
    for key, value in environment.items():
        if key.upper() == wanted and isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _wolframscript_configuration_path(environment: Mapping[str, str]) -> Path:
    """The one WolframScript config file whose kernel pin may affect routing."""

    configured = _environment_value(environment, "WOLFRAMSCRIPT_CONFIGURATIONPATH")
    if configured:
        return expand_user(configured)
    profile = detect_platform_profile(env=environment)
    return profile.config_root / "Wolfram" / "WolframScript" / "WolframScript.conf"


def _active_configured_kernel_path(lines: Iterable[str]) -> str | None:
    """Return only an active ``WOLFRAMSCRIPT_KERNELPATH=...`` assignment.

    WolframScript configuration files commonly retain old selections as
    ``//WOLFRAMSCRIPT_KERNELPATH=...`` comments.  Comments, blank lines, and
    any malformed or unrelated assignment are intentionally ignored.
    """

    selected: str | None = None
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith(("//", "#", ";")):
            continue
        match = re.fullmatch(r"WOLFRAMSCRIPT_KERNELPATH\s*=\s*(.+?)\s*", stripped)
        if match is None:
            continue
        value = match.group(1).strip()
        if value:
            # Treat repeated assignments like a normal configuration file: a
            # later active line supersedes an earlier stale selection.
            selected = value
    return selected


def _persistent_kernel_pin(
    environment: Mapping[str, str],
) -> tuple[str | None, tuple[str, int | None, int | None, bool]]:
    """Read the relevant persistent WolframScript setting and a safe fingerprint.

    The fingerprint carries only the config path and file metadata, plus the
    parsed active pin in the caller's signature.  It never records or exposes
    other WolframScript configuration values.
    """

    path = _wolframscript_configuration_path(environment)
    try:
        stat = path.stat()
        metadata = (str(path), stat.st_mtime_ns, stat.st_size, True)
    except OSError:
        return None, (str(path), None, None, False)

    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            return _active_configured_kernel_path(handle), metadata
    except OSError:
        return None, metadata


@dataclass(frozen=True, slots=True)
class _WolframRouteInputs:
    """Everything that may change the route selected by ``wolframscript``."""

    launcher_command: tuple[str, ...] | None
    signature: tuple[Any, ...]
    explicit: bool


#: The characters of a failed probe's output kept in its record.
_KERNEL_PROBE_HEAD_CHARS = 200

#: The kinds of failure the identity probe records.
_KERNEL_PROBE_FAILURE_KINDS = ("timeout", "exit", "output", "spawn")


def _seconds_text(value: float) -> str:
    """``5`` for 5.0, ``2.5`` for 2.5: a bound in seconds without a trailing
    ``.0``, to two decimals at most."""
    return f"{value:.2f}".rstrip("0").rstrip(".")


@dataclass(frozen=True, slots=True)
class _KernelProbeFailure:
    """What a failed kernel-identity probe observed.

    ``kind`` is ``timeout`` (``timeout_s`` is the bound it ran under), ``exit``
    (``exit_code``), ``output`` (it exited zero without a readable identity) or
    ``spawn`` (the launcher could not be started: ``error`` is the error's
    text, ``system_message`` the system's message, which names no path).
    ``head`` is the start of what the probe wrote, stderr or, where that is
    empty, stdout, with the licensing block's identifier lines taken out."""

    kind: str
    command: tuple[str, ...]
    timeout_s: float | None = None
    exit_code: int | None = None
    head: str | None = None
    error: str | None = None
    system_message: str | None = None

    def reason(self) -> str:
        """The clause the kernel readiness row names the failure with."""
        if self.kind == "timeout":
            bound = _seconds_text(self.timeout_s or 0.0)
            return f"the readiness probe did not finish within {bound} s"
        if self.kind == "exit":
            return f"the readiness probe exited with code {self.exit_code}"
        if self.kind == "spawn":
            return f"the readiness probe could not be started ({self.system_message})"
        return "the readiness probe's output could not be read"

    def to_context(self) -> dict[str, Any]:
        """The record as a log context entry, without its empty fields."""
        entry: dict[str, Any] = {"kind": self.kind, "command": list(self.command)}
        for name in ("timeout_s", "exit_code", "head", "error"):
            value = getattr(self, name)
            if value is not None:
                entry[name] = value
        return entry


def _probe_output_head(stdout: Any, stderr: Any) -> str | None:
    """The start of a probe's stderr, or of its stdout where stderr is empty,
    redacted and then cut; ``None`` where both are empty."""

    def text(value: Any) -> str:
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        return value if isinstance(value, str) else ""

    error_text = text(stderr)
    chosen = error_text if error_text.strip() else text(stdout)
    head = _redact_license_identifiers(chosen)[:_KERNEL_PROBE_HEAD_CHARS]
    return head or None


#: The failure the last identity probe on this thread recorded. The resolver
#: clears it before each probe and reads it directly after, on the same thread.
_KERNEL_PROBE_FAILURE = threading.local()


def _record_kernel_probe_failure(failure: _KernelProbeFailure) -> None:
    _KERNEL_PROBE_FAILURE.record = failure


def _take_kernel_probe_failure() -> _KernelProbeFailure | None:
    failure = getattr(_KERNEL_PROBE_FAILURE, "record", None)
    _KERNEL_PROBE_FAILURE.record = None
    return failure


@dataclass(frozen=True, slots=True)
class _ResolvedWolframRoute:
    """An invocation prefix and the identity observed through that exact route."""

    command: tuple[str, ...]
    identity: dict[str, Any] | None
    fallback_used: bool
    explicit: bool
    # ``None`` means the generic/explicit route worked and candidates have no
    # bearing on its cache validity.  A tuple (including empty) records that
    # auto selection had to inspect candidates, so their topology must be
    # rechecked before reusing this route.
    candidate_topology: tuple[tuple[Any, ...], ...] | None = None
    # What the probe of the launcher's own route recorded when it failed, and
    # what every probe the selection made recorded, in the order they ran. A
    # probe that failed without a record (the hermetic seam, a replacement in a
    # test, an exhausted selection budget) adds nothing.
    probe_failure: _KernelProbeFailure | None = None
    probe_failures: tuple[_KernelProbeFailure, ...] = ()
    # The :attr:`_WolframRouteInputs.signature` the route was resolved for, set
    # by :func:`_resolve_wolfram_route`; the key of its entry in the store.
    signature: tuple[Any, ...] | None = None


@dataclass(frozen=True, slots=True)
class _SubstitutionRouteCacheEntry:
    """One resolved route in the process's store.

    ``version`` is the version read from the route's identity, taken once when
    the entry is stored, and ``None`` where none can be read
    (:func:`_substitution_route_has_usable_version`). ``identified_at`` is
    when the route's identity was taken, as wall-clock UTC, and ``source`` how:
    ``probe`` where the route was resolved, ``evaluation`` where an evaluation
    through the route reported it, ``record`` where it was taken from the
    record an MCP server wrote (:func:`_replace_route_identity`).
    ``identify_again`` marks an entry an explicit rescan of the host asks to
    be identified again (:func:`identify_kernel_routes_again`): the next
    resolution of its signature resolves the route again, and every other read
    takes the entry as it is. An entry that is stored or replaced is not
    marked."""

    route: _ResolvedWolframRoute | None
    identified_at: str
    source: str
    version: str | None = None
    identify_again: bool = False

    @property
    def usable_version(self) -> bool:
        """Whether the entry holds a version."""
        return self.version is not None


@dataclass(slots=True)
class _SubstitutionRouteFlight:
    """Completion handed directly to callers waiting on the same signature.

    A flight is ``stale`` once :func:`forget_unidentified_kernel_routes` or
    :func:`identify_kernel_routes_again` has run while it was open and left
    the store no entry for its signature, or
    :func:`_replace_route_identity` has given the entry for its signature
    another identity. A stale flight still answers every caller that waits on
    it, those who join it afterwards among them; it stores its route only where
    a version can be read from it and the store's entry for the signature has
    none, and where it raises it takes nothing out of the store."""

    event: threading.Event = field(default_factory=threading.Event)
    completed: bool = False
    route: _ResolvedWolframRoute | None = None
    error: BaseException | None = None
    stale: bool = False


# The store of resolved routes, one entry per route signature, read by the
# readiness row, the evaluations and the skill's version token alike, and the
# resolutions in progress, one per signature. An entry stands while its
# signature stands, and one whose route carries a candidate topology while that
# topology stands; an evaluation whose kernel reports another version, and in
# the engine a later record of another version, replace its identity in place
# (:func:`_replace_route_identity`). A capability object that is built forgets
# the entries without a readable version; an explicit rescan of the host
# forgets them too and marks every other entry to be identified again, an
# entry that stands where that identification reads no version
# (:func:`identify_kernel_routes_again`). The completed mapping is
# insertion ordered and hits never move entries, making the size bound
# completion-FIFO rather than LRU. The lock protects only these small state
# transitions: discovery, topology snapshots, and kernel probes always happen
# after it has been released.
_SUBSTITUTION_ROUTE_CACHE_LOCK = threading.Lock()
_SUBSTITUTION_ROUTE_COMPLETED: OrderedDict[
    tuple[Any, ...], _SubstitutionRouteCacheEntry
] = OrderedDict()
_SUBSTITUTION_ROUTE_IN_FLIGHT: dict[tuple[Any, ...], _SubstitutionRouteFlight] = {}


def _route_inputs(config: MathematicaConfig) -> _WolframRouteInputs:
    """Collect an explicit-first route signature without starting a kernel."""

    environment = os.environ
    launcher_command = _resolved_wolframscript_command(config)
    inherited_pin = _environment_value(environment, "WOLFRAMSCRIPT_KERNELPATH")
    persistent_pin, persistent_state = _persistent_kernel_pin(environment)
    mode, _ = config.effective_mode()
    # A dormant ``wolframscript_path`` under auto is intentionally not a pin:
    # that is the operating-mode contract shared by every capability.
    explicit = mode in ("binary", "script") or bool(inherited_pin or persistent_pin)
    discovery_environment = tuple(
        (name, _environment_value(environment, name))
        for name in (
            "WOLFRAM_INSTALLATION_DIRECTORY",
            "MATHEMATICA_HOME",
            "WOLFRAM_HOME",
        )
    )
    return _WolframRouteInputs(
        launcher_command=launcher_command,
        # The record of the kernel's identity reads the route's settings from
        # the first four fields by their place (:func:`_route_settings`).
        signature=(
            config.operating_mode,
            mode,
            config.wolframscript_path,
            tuple(config.wolframscript_command or ()),
            launcher_command,
            inherited_pin,
            persistent_pin,
            persistent_state,
            discovery_environment,
        ),
        explicit=explicit,
    )


def _child_folders(
    directory: Path, passed_over: list[tuple[Path, OSError]] | None = None
) -> list[Path]:
    """The folders of ``directory``, sorted by lower-case name, and none where
    it cannot be listed; such a directory is added to ``passed_over`` where a
    list is given (:func:`directory_entries`)."""

    return sorted(
        (path for path in directory_entries(directory, passed_over) if os.path.isdir(path)),
        key=lambda path: path.name.lower(),
    )


def _file_fingerprint(path: Path) -> tuple[int | None, int | None, bool]:
    """A cheap availability fingerprint without reading kernel contents."""

    try:
        stat = path.stat()
    except OSError:
        return None, None, False
    return stat.st_mtime_ns, stat.st_size, os.path.isfile(path)


def _candidate_topology() -> tuple[tuple[Any, ...], tuple[tuple[Any, ...], ...]]:
    """Return the bounded local candidates and their cache-validity snapshot."""

    candidates = tuple(discover_wolfram_kernel_candidates(existing_only=True))
    topology = tuple(
        (
            str(candidate.path),
            getattr(candidate, "product", None),
            getattr(candidate, "version_text", None),
            getattr(candidate, "version", None),
            _file_fingerprint(candidate.path),
        )
        for candidate in candidates
    )
    return candidates, topology


def _resolve_wolfram_route(
    config: MathematicaConfig,
    *,
    inputs: _WolframRouteInputs | None = None,
) -> _ResolvedWolframRoute | None:
    """Resolve an explicit route, or recover an unpinned auto launcher once.

    Explicit binary/script routes, a process-level kernel pin, and an active
    persistent WolframScript pin are all user choices.  They are probed to
    identify the effective kernel but never replaced.  Only an unpinned auto
    route that fails the bounded probe tries known local kernel executables in
    newest-first order via WolframScript's supported ``-local`` switch.
    """

    resolved_inputs = inputs or _route_inputs(config)
    generic = resolved_inputs.launcher_command
    if generic is None:
        return None

    deadline = time.monotonic() + _KERNEL_ROUTE_SELECTION_TIMEOUT_S
    failures: list[_KernelProbeFailure] = []

    def probe(command: tuple[str, ...], *, another_route: bool) -> dict[str, Any] | None:
        _take_kernel_probe_failure()
        observed = _probe_kernel_identity_before_deadline(
            command, deadline=deadline, another_route=another_route
        )
        failure = _take_kernel_probe_failure()
        if observed is None and failure is not None:
            failures.append(failure)
        return observed

    identity = probe(generic, another_route=not resolved_inputs.explicit)
    launcher_failure = failures[0] if failures else None
    if identity is not None or resolved_inputs.explicit:
        return _ResolvedWolframRoute(
            command=generic,
            identity=identity,
            fallback_used=False,
            explicit=resolved_inputs.explicit,
            probe_failure=launcher_failure,
            probe_failures=tuple(failures),
            signature=resolved_inputs.signature,
        )

    # In auto mode ``generic`` contains only the launcher.  Keep the route
    # construction deliberately literal: ``wolframscript -local <kernel>`` is
    # WolframScript's documented way to select a particular local kernel.
    launcher = generic[0]
    candidates, candidate_topology = _candidate_topology()
    for index, candidate in enumerate(candidates):
        fallback = (launcher, "-local", str(candidate.path))
        candidate_identity = probe(fallback, another_route=index + 1 < len(candidates))
        if candidate_identity is not None:
            return _ResolvedWolframRoute(
                command=fallback,
                identity=candidate_identity,
                fallback_used=True,
                explicit=False,
                candidate_topology=candidate_topology,
                probe_failure=launcher_failure,
                probe_failures=tuple(failures),
                signature=resolved_inputs.signature,
            )

    # Preserve the generic route so real evaluations report their native error
    # rather than hiding it behind a discovery failure.
    return _ResolvedWolframRoute(
        command=generic,
        identity=None,
        fallback_used=False,
        explicit=False,
        candidate_topology=candidate_topology,
        probe_failure=launcher_failure,
        probe_failures=tuple(failures),
        signature=resolved_inputs.signature,
    )


def _probe_kernel_identity_before_deadline(
    command: tuple[str, ...], *, deadline: float, another_route: bool
) -> dict[str, Any] | None:
    """Probe one route without exceeding the selection operation's total budget."""

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    timeout_s = min(_KERNEL_IDENTITY_TIMEOUT_S, remaining)
    # Keep one probe window available to the next route where the budget
    # holds it. The current route's cleanup can use only its own remainder.
    if another_route:
        deadline -= min(timeout_s, remaining - timeout_s)
    return _probe_kernel_identity(
        command, timeout_s=timeout_s, deadline=deadline
    )


def _substitution_route_has_usable_version(
    route: _ResolvedWolframRoute | None,
) -> bool:
    """Whether a route can render the version substitution successfully."""

    return (
        route is not None
        and route.identity is not None
        and _kernel_version_from_identity(route.identity) is not None
    )


def _resolve_substitution_route(
    config: MathematicaConfig,
) -> _ResolvedWolframRoute | None:
    """The route for ``config`` from the process's store, resolved on first use.

    The store's key is exactly :attr:`_WolframRouteInputs.signature`, and an
    entry has no lifetime; an evaluation whose kernel reports another version,
    and in the engine a later record of another version, replace its identity
    in place (:func:`_replace_route_identity`), and the forgettings take it
    out (:func:`forget_unidentified_kernel_routes`,
    :func:`identify_kernel_routes_again`). An entry an explicit rescan marked
    is resolved again at the next read; where that resolution reads no
    version, the entry stands as it was and answers. The readiness row,
    the evaluations (:meth:`WolframScriptBackend._selected_route`) and the
    skill's version token (:func:`get_version`) read one entry per signature.
    Work for a given signature is single-flight, while unrelated configurations
    resolve in parallel.  Waiters consume the owner's result directly so a
    fallback route's topology is checked once for the concurrent group rather
    than once per waiter.
    """

    inputs = _route_inputs(config)
    signature = inputs.signature

    while True:
        with _SUBSTITUTION_ROUTE_CACHE_LOCK:
            cached = _SUBSTITUTION_ROUTE_COMPLETED.get(signature)

            # A generic/explicit route has no discovered-candidate dependency,
            # so a completed entry is an immediate hit, unless a rescan marked
            # it to be identified again.
            if (
                cached is not None
                and not cached.identify_again
                and (cached.route is None or cached.route.candidate_topology is None)
            ):
                return cached.route

            flight = _SUBSTITUTION_ROUTE_IN_FLIGHT.get(signature)
            if flight is None:
                flight = _SubstitutionRouteFlight()
                _SUBSTITUTION_ROUTE_IN_FLIGHT[signature] = flight
                owns_flight = True
            else:
                owns_flight = False

        if not owns_flight:
            flight.event.wait()
            if flight.error is not None:
                raise flight.error
            if flight.completed:
                return flight.route
            # Defensive against a non-standard Event implementation returning
            # before it was signalled. Production's threading.Event cannot take
            # this branch.
            continue

        try:
            if cached is not None and not cached.identify_again:
                # Candidate discovery is part of route validity, but it can
                # touch the filesystem and must never run under the global lock.
                _, current_topology = _candidate_topology()
                if current_topology == cached.route.candidate_topology:
                    route = cached.route
                    cache_new_completion = False
                else:
                    route = _resolve_wolfram_route(config, inputs=inputs)
                    cache_new_completion = True
            else:
                route = _resolve_wolfram_route(config, inputs=inputs)
                cache_new_completion = True
        except BaseException as exc:
            _fail_substitution_route_flight(signature, flight, exc)
            raise

        try:
            if cache_new_completion:
                usable_version = _substitution_route_has_usable_version(route)
                version = (
                    _kernel_version_from_identity(route.identity)
                    if usable_version
                    else None
                )
                identified_at = utc_now()
        except BaseException as exc:
            # Classification is deliberately outside the state lock too.  If
            # an unexpected identity shape or clock failure escapes, apply the
            # same exception broadcast rule as discovery/probe failures.
            _fail_substitution_route_flight(signature, flight, exc)
            raise

        with _SUBSTITUTION_ROUTE_CACHE_LOCK:
            current = _SUBSTITUTION_ROUTE_COMPLETED.get(signature)
            if cache_new_completion and flight.stale:
                # The routes without a version were forgotten, or the entry
                # for the signature took an evaluation's or a record's
                # identity, while this flight ran: what it found is kept only
                # where it is a version and the store has none for the
                # signature.
                cache_new_completion = usable_version and (
                    current is None or not current.usable_version
                )
            elif (
                cache_new_completion
                and not usable_version
                and current is not None
                and current.identify_again
            ):
                # A rescan asked for the entry to be identified again, and
                # this resolution read no version: the entry stands as it
                # was, no longer marked, and answers every caller.
                _SUBSTITUTION_ROUTE_COMPLETED[signature] = replace(
                    current, identify_again=False
                )
                route = current.route
                cache_new_completion = False
            if cache_new_completion:
                # A replaced entry leaves its place, so the size bound stays
                # completion-ordered.
                _SUBSTITUTION_ROUTE_COMPLETED.pop(signature, None)
                _SUBSTITUTION_ROUTE_COMPLETED[signature] = _SubstitutionRouteCacheEntry(
                    route=route,
                    identified_at=identified_at,
                    source="probe",
                    version=version,
                )
                while (
                    len(_SUBSTITUTION_ROUTE_COMPLETED) > _SUBSTITUTION_ROUTE_CACHE_MAX
                ):
                    _SUBSTITUTION_ROUTE_COMPLETED.popitem(last=False)

            flight.route = route
            flight.completed = True
            if _SUBSTITUTION_ROUTE_IN_FLIGHT.get(signature) is flight:
                del _SUBSTITUTION_ROUTE_IN_FLIGHT[signature]
            flight.event.set()
        return route


def _fail_substitution_route_flight(
    signature: tuple[Any, ...],
    flight: _SubstitutionRouteFlight,
    error: BaseException,
) -> None:
    """End ``flight`` with ``error`` for every caller waiting on it.

    A flight that is not stale takes the entry it began on out of the store,
    so the next read resolves the signature again, unless an explicit rescan
    marked the entry to be identified again: that entry stays, marked, and the
    next read resolves it again. A stale one takes nothing out, since what the
    store holds for the signature was stored after the flight began."""

    with _SUBSTITUTION_ROUTE_CACHE_LOCK:
        if _SUBSTITUTION_ROUTE_IN_FLIGHT.get(signature) is flight:
            del _SUBSTITUTION_ROUTE_IN_FLIGHT[signature]
        current = _SUBSTITUTION_ROUTE_COMPLETED.get(signature)
        if not flight.stale and (current is None or not current.identify_again):
            _SUBSTITUTION_ROUTE_COMPLETED.pop(signature, None)
        flight.error = error
        flight.event.set()


def forget_unidentified_kernel_routes() -> None:
    """Take every route from which no version was read out of the store.

    The next read of such a signature resolves it again; routes with a
    readable version stay. A resolution in progress for a signature the store
    then holds no entry for is marked stale (:class:`_SubstitutionRouteFlight`):
    it answers its callers, and a failure it finds is stored nowhere. Reads
    only what each entry kept when it was stored, so it never raises."""

    _forget_kernel_routes(mark=False)


def identify_kernel_routes_again() -> None:
    """Ask for every route to be identified again, as an explicit rescan of
    the host does.

    The routes from which no version was read are taken out of the store, as
    :func:`forget_unidentified_kernel_routes` takes them, and a resolution in
    progress for a signature the store then holds no entry for is marked
    stale. Every other entry is marked in place
    (:attr:`_SubstitutionRouteCacheEntry.identify_again`): the next read of
    its signature resolves the route again, a version it reads replaces the
    entry, and where it reads none the entry stands as it was. Until then
    every other read takes the entry as it is. Never raises."""

    _forget_kernel_routes(mark=True)


def _forget_kernel_routes(*, mark: bool) -> None:
    """Take the routes from which no version was read out of the store and,
    with ``mark``, mark every other entry to be identified again; mark stale
    each resolution in progress for a signature the store then holds no entry
    for."""

    with _SUBSTITUTION_ROUTE_CACHE_LOCK:
        for signature, entry in list(_SUBSTITUTION_ROUTE_COMPLETED.items()):
            if not entry.usable_version:
                del _SUBSTITUTION_ROUTE_COMPLETED[signature]
            elif mark and not entry.identify_again:
                # Assigned in place, the entry keeps its place in the store's order.
                _SUBSTITUTION_ROUTE_COMPLETED[signature] = replace(
                    entry, identify_again=True
                )
        for signature, flight in _SUBSTITUTION_ROUTE_IN_FLIGHT.items():
            if signature not in _SUBSTITUTION_ROUTE_COMPLETED:
                flight.stale = True


def _replace_route_identity(
    signature: tuple[Any, ...],
    identity: Mapping[str, str],
    version: str,
    *,
    source: str,
    identified_at: str,
    command: tuple[str, ...] | None = None,
    only_if_later: bool = False,
    on_taken: Callable[[], Any] | None = None,
) -> _ResolvedWolframRoute | None:
    """Give the store's entry for ``signature`` the kernel ``identity``, whose
    version is ``version``, as one step under the store's lock; the entry's
    route once the step is done, or ``None`` where the store holds no entry
    for the signature, or ``command`` is given and is not the entry's.

    The entry takes the identity where it holds no readable version, or holds
    another version and, with ``only_if_later``, was identified before
    ``identified_at``. It is then the same route with the identity and no
    record of a failed probe; a route kept with the kernels found because none
    of its probes succeeded stands from then on as the launcher's own route,
    whatever the kernels found. The entry holds ``identified_at`` and
    ``source`` from then on, and a resolution in progress for the signature is
    stale (:class:`_SubstitutionRouteFlight`); ``on_taken``, where given, is
    called once the entry has taken the identity, under the store's lock."""

    with _SUBSTITUTION_ROUTE_CACHE_LOCK:
        entry = _SUBSTITUTION_ROUTE_COMPLETED.get(signature)
        if entry is None or entry.route is None:
            return None
        route = entry.route
        if command is not None and tuple(route.command) != tuple(command):
            return None
        if entry.version is not None and (
            entry.version == version
            or (only_if_later and not identified_at > entry.identified_at)
        ):
            return route
        replaced = replace(
            route,
            identity=dict(identity),
            probe_failure=None,
            probe_failures=(),
            candidate_topology=route.candidate_topology if route.fallback_used else None,
        )
        # Assigned in place, the entry keeps its place in the store's order.
        _SUBSTITUTION_ROUTE_COMPLETED[signature] = _SubstitutionRouteCacheEntry(
            route=replaced,
            identified_at=identified_at,
            source=source,
            version=version,
        )
        flight = _SUBSTITUTION_ROUTE_IN_FLIGHT.get(signature)
        if flight is not None:
            flight.stale = True
        if on_taken is not None:
            on_taken()
        return replaced


def _route_identity_source(route: Any) -> str:
    """How ``route``'s identity was taken: the ``source`` of the store's entry
    whose route it is, and ``probe`` for a route the store holds no entry for
    (a resolution's answer it did not store, a route with no signature)."""

    signature = getattr(route, "signature", None)
    if signature is None:
        return "probe"
    with _SUBSTITUTION_ROUTE_CACHE_LOCK:
        entry = _SUBSTITUTION_ROUTE_COMPLETED.get(signature)
    if entry is None or entry.route is not route:
        return "probe"
    return entry.source


def _route_settings(signature: Any) -> dict[str, Any] | None:
    """The route's settings a signature (:func:`_route_inputs`) was taken
    under: the operating mode, the launcher's path and the routing command, as
    the record of a kernel's identity names them; ``None`` for a signature of
    another shape."""

    try:
        operating_mode, _mode, path, command = tuple(signature)[:4]
        return {
            "operating_mode": operating_mode,
            "wolframscript_path": path,
            "wolframscript_command": list(command) if command else None,
        }
    except Exception:  # noqa: BLE001 — a signature of another shape names none
        return None


def _reset_substitution_route_cache_for_tests() -> None:
    """Clear the store of resolved routes, but only from a quiescent test."""

    with _SUBSTITUTION_ROUTE_CACHE_LOCK:
        if _SUBSTITUTION_ROUTE_IN_FLIGHT:
            raise RuntimeError(
                "cannot reset the Mathematica substitution-route cache while "
                "route resolutions are in flight"
            )
        _SUBSTITUTION_ROUTE_COMPLETED.clear()


def _install_route_for_tests(
    backend: "WolframScriptBackend",
    route: _ResolvedWolframRoute,
    *,
    signature: tuple[Any, ...] | None = None,
) -> _ResolvedWolframRoute:
    """Store ``route`` as the entry for ``signature`` (the route's own where
    none is given) and as the signature ``backend`` resolved last, as a
    resolution would; the route stored, which carries that signature."""

    key = signature if signature is not None else route.signature
    if key is None:
        raise ValueError("a route installed in the store needs a signature")
    if route.signature != key:
        route = replace(route, signature=key)
    entry = _SubstitutionRouteCacheEntry(
        route=route,
        identified_at=utc_now(),
        source="probe",
        version=(
            _kernel_version_from_identity(route.identity)
            if _substitution_route_has_usable_version(route)
            else None
        ),
    )
    with _SUBSTITUTION_ROUTE_CACHE_LOCK:
        _SUBSTITUTION_ROUTE_COMPLETED.pop(key, None)
        _SUBSTITUTION_ROUTE_COMPLETED[key] = entry
    backend._last_route_signature = key
    return route


# Per-call memo for the live ``config`` property. A single evaluate reads it
# about a dozen times and every read re-parses the project config file. The memo
# is scoped to one call (a ContextVar, so concurrent calls each hold their own)
# and carries the ``ProjectPaths`` it was built from, so it is only reused by the
# backend that installed it. It never outlives the call, so a config edit still
# takes effect on the next one.
_CONFIG_MEMO: ContextVar[tuple[ProjectPaths, "MathematicaConfig"] | None] = ContextVar(
    "openphysics_mathematica_config_memo", default=None
)
# The route the current call resolved (:meth:`WolframScriptBackend._execution_route`),
# and, once the call's end payload has given its entry an identity, the entry's
# route (:meth:`WolframScriptBackend._adopt_kernel_identity`).
# The process's store is shared between readiness and calls, but a call must
# not assemble ``argv[0]`` from one resolution with a ``-local`` tail from
# another after a live configuration edit or concurrent readiness probe, and
# its result names the kernel of the route it ran. Read only inside a call,
# where ``_CONFIG_MEMO`` is set: a value set outside one is read by nothing.
_ROUTE_MEMO: ContextVar["_ResolvedWolframRoute | None"] = ContextVar(
    "openphysics_mathematica_route_memo", default=None
)
# Whether the call in progress gave the store's entry for its route the
# kernel's identity its end payload carries
# (:meth:`WolframScriptBackend._adopt_kernel_identity`); false as each call
# begins (:meth:`WolframScriptBackend._run_process`).
_CALL_TOOK_IDENTITY: ContextVar[bool] = ContextVar(
    "openphysics_mathematica_call_took_identity", default=False
)


class WolframScriptBackend(ComputeBackend):
    """Async compute backend that shells out to `wolframscript`."""

    name = "mathematica"

    def __init__(
        self,
        paths: ProjectPaths,
        config: MathematicaConfig | None = None,
        *,
        store: Any | None = None,
        logger: ProjectLogger | None = None,
        process_controller: ProcessTreeController | None = None,
    ) -> None:
        self.paths = paths
        # Config is read live per access (not frozen at construction) so a
        # config-value change (ram_limit_mb, timeout_seconds, trusted dirs, …)
        # takes effect on the next call without an MCP restart. An explicitly
        # injected config pins the value (for tests / callers that supply one).
        self._config_override = config
        # The license verdict is process memory, and compute runs in the MCP
        # process while the inbox and the dashboard's readiness rows are served
        # by the daemon — two processes sharing only SQLite. The store is how a
        # verdict recorded here reaches them; it also carries the settings
        # revision the verdict is keyed on. Absent for a bare backend built
        # outside the service (tests, embedding callers): the verdict then stays
        # in-process and keys on the configuration alone.
        self._store = store
        self._library_cache: list[TrustedLibrary] | None = None
        self._library_cache_dirs: list[Path] | None = None
        self._license_verdict: LicenseVerdict | None = None
        # One 255-plus-licensing-text failure is not a verdict: a kernel killed
        # before it finished loading produces the identical signature. The first
        # is remembered here — an attempt, not durable state — and only a second
        # consecutive one is stamped and persisted.
        self._license_failure_pending = False
        self._kernel_semaphore: asyncio.Semaphore | None = None
        self._kernel_semaphore_loop: asyncio.AbstractEventLoop | None = None
        self._kernel_semaphore_limit: int | None = None
        self._kernel_pool = _KernelPool()
        self._pool_prewarmed = False
        # The route lives in the process's store (:func:`_resolve_substitution_route`),
        # which every backend, the readiness row and the skill's version token
        # share. The backend remembers the signature it resolved last, the key
        # its reads that start no kernel look the route up by.
        self._last_route_signature: tuple[Any, ...] | None = None
        self.logger = logger
        self.process_controller = process_controller or ProcessTreeController()

    @property
    def config(self) -> MathematicaConfig:
        if self._config_override is not None:
            return self._config_override
        memo = _CONFIG_MEMO.get()
        if memo is not None and memo[0] is self.paths:
            return memo[1]
        return MathematicaConfig.from_project(self.paths)

    @contextmanager
    def _config_memo(self) -> Iterator[None]:
        """Pin one config read for the body of a single call."""
        config_token = _CONFIG_MEMO.set((self.paths, self.config))
        route_token = _ROUTE_MEMO.set(None)
        try:
            yield
        finally:
            _ROUTE_MEMO.reset(route_token)
            _CONFIG_MEMO.reset(config_token)

    # ------------------------------------------------------------------ license

    def license_health(self) -> dict[str, Any]:
        """The current license/activation verdict for this install.

        ``status`` is ``"ok"`` after a call the kernel actually ran,
        ``"license_error"`` while a classified license failure is still inside
        the TTL window, and ``"unknown"`` before the first call, once the last
        verdict aged out, or once the configuration it was taken under
        changed. ``detail`` carries the kernel's own summary line."""
        verdict = self._live_license_verdict()
        if verdict is None:
            return dict(UNKNOWN_LICENSE_HEALTH)
        return verdict.to_dict()

    def _settings_revision(self) -> int | None:
        """The project's ``settings`` revision counter, or ``None`` with no
        store wired. Every settings write bumps it — the project's own
        ``config.json`` and the user-global layer alike — so it is the one token
        that moves whenever the user changes anything the licensing answer could
        depend on."""
        store = self._store
        if store is None:
            return None
        try:
            return int(store.get_revision("settings"))
        except Exception:  # noqa: BLE001 — a verdict must never fail a call
            return None

    def _license_config_key(self) -> tuple[Any, ...]:
        """What the verdict is keyed on besides the route.

        The settings revision is the coarse half (the rule: any settings
        write retires the verdict, at the cost of at most one re-probe). The
        capability's own config block is the half that still works when no
        store is wired, and it is the only half a hand-edit of ``config.json``
        outside the daemon moves — such an edit bumps no revision.
        """
        return (self._settings_revision(), repr(asdict(self.config)))

    def _license_route_key(self) -> tuple[str, ...] | None:
        """The resolved argv the verdict was taken through, without probing.

        Inside a call, the route the call resolved; otherwise the store's entry
        for the signature this backend resolved last (:meth:`_peek_route`).
        Resolving here would launch a kernel probe on a path whose whole
        purpose is to avoid launching anything.
        """
        route = self._peek_route()
        return tuple(route.command) if route is not None else None

    def _live_license_verdict(self) -> LicenseVerdict | None:
        """The stored verdict if it is still authoritative, else ``None``.

        Authoritative means three things at once: inside the TTL window, taken
        under the configuration in force now, and taken through the route in
        force now. A verdict that fails any of them is dropped, so it is
        observed at most once past the moment it stopped applying."""
        verdict = self._license_verdict
        if verdict is None:
            return None
        if verdict.expired(now=time.monotonic()):
            self._license_verdict = None
            return None
        if verdict.config_key != self._license_config_key():
            self._license_verdict = None
            return None
        route_key = self._license_route_key()
        if route_key is not None and verdict.route_key != route_key:
            self._license_verdict = None
            return None
        return verdict

    def _cached_license_error(self) -> LicenseVerdict | None:
        """A live verdict, but only when it is a license failure."""
        verdict = self._live_license_verdict()
        if verdict is None or verdict.status != "license_error":
            return None
        return verdict

    def _license_failure_detail(
        self,
        *,
        returncode: int | None,
        stderr_text: str,
        has_capture_payload: bool,
    ) -> str | None:
        """The kernel's own summary line when this failure is a license/activation
        problem, else ``None``.

        Three conditions have to hold together, so an ordinary evaluation error
        is never re-labelled: the exit code is the licensing one, the run
        produced no capture payload (a payload means the kernel ran the wrapper,
        so it was licensed), and stderr carries license vocabulary (which
        separates a license failure from an ``Exit[255]`` in the evaluated
        code)."""
        if returncode != _LICENSE_EXIT_CODE or has_capture_payload:
            return None
        if not _LICENSE_STDERR_RE.search(stderr_text):
            return None
        return _first_line(stderr_text) or None

    def _no_payload_failure_report(
        self,
        *,
        returncode: int | None,
        stderr_text: str,
        memory: MemoryWatchState | None,
    ) -> str:
        """What a non-zero exit that captured no payload reports: three observed
        facts and no verdict — how the launcher exited, what a memory watch
        measured while it ran, and the line the launcher wrote, attributed to
        Wolfram rather than adopted as a diagnosis.

        Which template fires is decided by the exit code, with the launcher's
        own vocabulary as the corroboration the code alone cannot supply:

        * a negative return code is Python's own report of a signal, and an
          ``Exit[n]`` can never produce one, so it stands unaided;
        * an exit in the ``128 + signal`` range is indistinguishable by code
          alone from an ``Exit[n]`` in that range, so it reads as a killed
          kernel only when stderr carries the launcher's own dead-link line —
          either of the two wordings it picks between, a closed connection or
          the misleading licensing sentence;
        * anything else reports the code it exited with.

        Ordinary host chatter is not corroboration: wolframscript warns about a
        missing ``WolframScript.conf`` on every invocation of a host that has
        none, and an ``Exit[137]`` beside that warning is still the deliberate
        exit it looks like."""
        line = _as_sentence(_first_line(stderr_text))
        launcher = _LAUNCHER_REPORT_CLAUSE.format(line=line) if line else ""
        if returncode is not None and (
            returncode < 0
            or (
                _SIGNAL_EXIT_BASE < returncode <= _SIGNAL_EXIT_BASE + _MAX_SIGNAL_NUMBER
                and (
                    _LICENSE_STDERR_RE.search(stderr_text)
                    or _KERNEL_DEATH_STDERR_RE.search(stderr_text)
                )
            )
        ):
            # ``_signal_from_returncode`` bounds its answer at the standard
            # signals; a negative code whose magnitude exceeds that bound is
            # still Python reporting a signal, and the magnitude is the number
            # to name.
            number = _signal_from_returncode(returncode)
            if number is None:
                number = -returncode
            if memory is not None and memory.peak_bytes > 0:
                return _KERNEL_DEATH_MEMORY_MESSAGE.format(
                    signal=number,
                    signal_name=_signal_name(number),
                    peak_mib=self._bytes_to_mib(memory.peak_bytes),
                    limit_mib=self.config.ram_limit_mb,
                    launcher=launcher,
                )
            return _KERNEL_DEATH_NO_MEMORY_MESSAGE.format(
                signal=number,
                signal_name=_signal_name(number),
                launcher=launcher,
            )
        return _NON_ZERO_EXIT_MESSAGE.format(returncode=returncode, launcher=launcher)

    def _record_license_error(
        self, detail: str, *, command: list[str], duration_ms: int
    ) -> None:
        self._license_verdict = self._new_verdict(status="license_error", detail=detail)
        self._persist_license_verdict(self._license_verdict)
        self._logger().degraded(
            "error",
            "capability.mathematica",
            "capability_execution_failed",
            "wolframscript could not be licensed.",
            context={
                "backend": self.name,
                "command": command,
                "duration_ms": duration_ms,
                "failure_kind": "license",
                "detail": detail,
            },
            dedupe_key={"backend": self.name, "event": "license_error"},
        )

    def _new_verdict(self, *, status: str, detail: str | None) -> LicenseVerdict:
        """A verdict stamped with the configuration and route it was taken
        under, so a later read can tell whether it still applies."""
        return LicenseVerdict(
            status=status,
            detail=detail,
            checked_at=utc_now(),
            recorded_monotonic=time.monotonic(),
            route_key=self._license_route_key(),
            config_key=self._license_config_key(),
        )

    def _record_compute_timeout(self) -> None:
        """Leave the timeout where the daemon's poke producer can see it.

        Best-effort, like the license verdict: the call has already failed, and
        a store write that fails must not turn one failure into two. The failure
        text reaches the dispatched subagent; this row is what reaches the main
        thread, which is the only one that can raise the ceiling.
        """
        store = self._store
        if store is None:
            return
        try:
            store.record_compute_timeout(self.name)
        except Exception:  # noqa: BLE001 — visibility is never worth a failed call
            self._logger().degraded(
                "warning",
                "capability.mathematica",
                "capability_execution_failed",
                "Could not record the compute timeout for the dashboard.",
                context={"backend": self.name, "failure_kind": "timeout_visibility"},
                dedupe_key={"backend": self.name, "event": "timeout_record_failed"},
            )

    def _persist_license_verdict(self, verdict: LicenseVerdict) -> None:
        """Publish the verdict where the daemon can read it.

        Best-effort: a store write that fails must never turn into a failed
        compute call, and the in-process verdict already stands on its own."""
        store = self._store
        if store is None:
            return
        try:
            store.set_state_value(
                license_verdict_state_key(self.name),
                {
                    "status": verdict.status,
                    "detail": verdict.detail,
                    "checked_at": verdict.checked_at,
                    "route_signature": (
                        list(verdict.route_key) if verdict.route_key is not None else None
                    ),
                    # The revision the verdict's own key was taken at, not a
                    # fresh reading: the stored record and the in-process
                    # verdict have to describe the same moment, or a settings
                    # write landing between the two reads would leave the
                    # daemon honouring a record this process has already retired.
                    "config_revision": recorded_settings_revision(verdict.config_key),
                    "recorded_at": verdict.checked_at,
                },
                source="system",
            )
        except Exception:  # noqa: BLE001 — visibility is never worth a failed call
            self._logger().degraded(
                "warning",
                "capability.mathematica",
                "capability_execution_failed",
                "Could not publish the Wolfram license verdict for the dashboard.",
                context={"backend": self.name, "failure_kind": "license_visibility"},
                dedupe_key={"backend": self.name, "event": "license_persist_failed"},
            )

    def _clear_license_error(self) -> None:
        """Record that the kernel ran, which is proof the install is licensed."""
        previous = self._license_verdict
        self._license_failure_pending = False
        self._license_verdict = self._new_verdict(status="ok", detail=None)
        self._persist_license_verdict(self._license_verdict)
        if previous is not None and previous.status == "license_error":
            self._logger().recovered(
                "capability.mathematica",
                "capability_execution_failed",
                "wolframscript is licensed again.",
                context={"backend": self.name, "failure_kind": "license"},
                dedupe_key={"backend": self.name, "event": "license_error"},
            )

    def _adopt_kernel_identity(self, payload: Mapping[str, str]) -> None:
        """Take the kernel's identity a call's end payload carries
        (:func:`_kernel_identity_from_payload`) into the store's entry for the
        signature of the route the call resolved, where the entry's command is
        that route's (:func:`_replace_route_identity`, as an ``evaluation``).
        The call's route is then the entry's, so that its result names the
        kernel, and where the entry took the identity the call says so
        (``_CALL_TOOK_IDENTITY``). Nothing changes where the payload carries no
        identity, or the call has no route of the store's (a replaced
        resolver, a route with no signature)."""
        route = self._call_route()
        signature = getattr(route, "signature", None)
        command = getattr(route, "command", None)
        if signature is None or command is None:
            return
        shaped = _kernel_identity_from_payload(payload)
        if shaped is None:
            return
        identity, version = shaped
        stored = _replace_route_identity(
            signature,
            identity,
            version,
            source="evaluation",
            identified_at=utc_now(),
            command=tuple(command),
            on_taken=lambda: _CALL_TOOK_IDENTITY.set(True),
        )
        if stored is not None:
            _ROUTE_MEMO.set(stored)

    def _kernel_identity_to_record(
        self, signature: tuple[Any, ...] | None
    ) -> _SubstitutionRouteCacheEntry | None:
        """The store's entry for ``signature`` where its identity may be
        written as the record the engine reads: in an MCP process (the
        logger's), with a store and the capability enabled, for an entry that
        has a route and a readable version. ``None`` otherwise. Reads no
        database and never raises."""

        if signature is None or self._store is None:
            return None
        if getattr(self.logger, "process", None) != "mcp":
            return None
        try:
            if not self.config.enabled:
                return None
        except Exception:  # noqa: BLE001 — a record is never worth a failed call
            return None
        with _SUBSTITUTION_ROUTE_CACHE_LOCK:
            entry = _SUBSTITUTION_ROUTE_COMPLETED.get(signature)
        if entry is None or entry.route is None or entry.version is None:
            return None
        return entry

    def _record_kernel_identity(
        self, signature: tuple[Any, ...] | None, *, compare: bool = True
    ) -> None:
        """Write the kernel's identity the store's entry for ``signature``
        holds as ``cas_kernel_identity:mathematica``, for the engine, which
        never evaluates (:meth:`_kernel_identity_to_record` says for which
        entry).

        Only where the project's database exists and carries this build's
        schema stamp. With ``compare`` the record the database holds is read
        first, and written over only where it is not the entry's (other route
        settings, another identity, another time); a read that fails writes
        nothing. A write that fails leaves one deduplicated row and fails
        nothing. The record names the route's settings the entry belongs to,
        the launcher's command for a person who reads it, and when and how
        the entry's identity was taken."""

        entry = self._kernel_identity_to_record(signature)
        if entry is None or signature is None:
            return
        from openphysics.store.migration import SCHEMA_VERSION, stamped_schema_version

        db_path = self.paths.db_path
        try:
            project = self.paths.exists()
        except OSError:
            project = False
        if not project or stamped_schema_version(db_path) != SCHEMA_VERSION:
            return
        shaped = _shaped_kernel_identity(entry.route.identity)
        settings = _route_settings(signature)
        if shaped is None or settings is None:
            return
        identity, version = shaped
        record = {
            "identity": identity,
            "version": version,
            "route_settings": settings,
            "launcher": list(entry.route.command),
            "identified_at": entry.identified_at,
            "source": entry.source,
        }
        key = kernel_identity_state_key(self.name)
        if compare:
            try:
                held = self._store.get_state_value(key)
            except Exception:  # noqa: BLE001 — the next readiness computation reads again
                return
            if held == record:
                return
        try:
            self._store.set_state_value(key, record, source="system")
        except Exception:  # noqa: BLE001 — visibility is never worth a failed call
            self._logger().degraded(
                "warning",
                "capability.mathematica",
                "capability_execution_failed",
                "Could not publish the Wolfram kernel identity for the engine.",
                context={"backend": self.name, "failure_kind": "kernel_identity_visibility"},
                dedupe_key={"backend": self.name, "event": "kernel_identity_persist_failed"},
            )

    # -------------------------------------------------------------- concurrency

    def _kernel_slot(self) -> asyncio.Semaphore:
        """The gate on concurrent kernel launches, sized from
        ``capabilities.mathematica.max_concurrent``.

        Rebuilt when the running loop or the configured ceiling changes, so the
        semaphore never outlives the loop its waiters were parked on and the
        setting stays live like every other config knob."""
        loop = asyncio.get_running_loop()
        limit = self.config.max_concurrent
        if (
            self._kernel_semaphore is None
            or self._kernel_semaphore_loop is not loop
            or self._kernel_semaphore_limit != limit
        ):
            self._kernel_semaphore = asyncio.Semaphore(limit)
            self._kernel_semaphore_loop = loop
            self._kernel_semaphore_limit = limit
        return self._kernel_semaphore

    # ------------------------------------------------------------- kernel pool

    def _pool_signature(self, route: tuple[str, ...] | str) -> tuple[str, ...]:
        """The invocation prefix a pooled kernel must have been started with.

        ``str`` remains accepted for the narrow public/existing test seam that
        supplies only an executable; production paths always pass a coherent
        full route, including a possible ``-local <kernel>`` selection.
        """
        if isinstance(route, str):
            return (route, *self._command_tail(route))
        return route

    def _pool_bootstrap_code(self, payload_path: Path) -> str:
        """Wolfram Language that waits for the call's own code to appear at
        ``payload_path`` and then evaluates it.

        ``-code`` carries the code in argv and ``-file`` the path of a file
        written for one call, so a kernel started for one call cannot run
        another. This bootstrap moves the code to a file
        whose path is fixed when the kernel is spawned, which leaves argv
        identical for every call the kernel could serve. ``Get`` on that file is
        what ``-file`` already does, so what the kernel evaluates — and the
        output it frames — is unchanged.

        The wait is the warm window plus a small margin, checked ``poll_hz``
        times a second. That is what makes the window hold without a clock on
        this side: a kernel nothing calls again exits by itself at the window's
        edge, including one orphaned by a host that died without draining the
        pool. The pool stops handing a kernel out at the window's edge, so the
        margin is time a claim taken at that edge has to deliver its payload."""
        pool = self.config.kernel_pool
        tick = 1.0 / pool.poll_hz
        wait_seconds = pool.idle_timeout_seconds + _POOL_EXPIRY_GRACE_S
        ticks = max(1, int(wait_seconds * pool.poll_hz))
        payload = _wl_string(str(payload_path))
        expired = _POOL_EXPIRED_MESSAGE.format(seconds=wait_seconds)
        return (
            "Module[{codexPoolTicks = 0},\n"
            f"  While[codexPoolTicks < {ticks} && !FileExistsQ[{payload}],\n"
            f"    Pause[{tick:g}];\n"
            "    codexPoolTicks++\n"
            "  ];\n"
            f"  If[FileExistsQ[{payload}],\n"
            f"    Get[{payload}],\n"
            f"    Print[{_wl_string(expired)}]; Exit[1]\n"
            "  ]\n"
            "]"
        )

    def _pool_launch(
        self, route: tuple[str, ...], sandboxed: bool
    ) -> tuple[tuple[str, ...], Callable[[], Awaitable[_WarmKernel | None]]]:
        mode, _ = self.config.effective_mode()
        route = self._pool_signature(route)
        key = (*route, mode, str(sandboxed))
        return key, lambda: self._spawn_warm_kernel(
            route, pool_key=key, local=mode != "script", sandboxed=sandboxed
        )

    def _pool_payload_readable(self) -> bool:
        # FileExistsQ on 13.2.1 never finds such a payload, even after rename.
        return all(ord(c) <= 0xffff for c in str(self.paths.wolfram_runtime_dir))

    def _claim_warm_kernel(self, route: tuple[str, ...], sandboxed: bool) -> _WarmKernel | None:
        """A kernel already started for ``route``, or ``None`` when pooling
        is off or the pool has none ready. Claiming also triggers the fill: the
        first call of a warm window finds nothing and leaves the pool filling
        behind it."""
        pool = self.config.kernel_pool
        if not pool.enabled or not self._pool_payload_readable():
            return None
        signature, spawn = self._pool_launch(route, sandboxed)
        return self._kernel_pool.claim(
            signature,
            count=pool.count,
            idle_timeout=pool.idle_timeout_seconds,
            standing=pool.always_on,
            spawn=spawn,
        )

    def prewarm_kernel_pool(self) -> None:
        """Fill the pool before any call — ``kernel_pool.always_on``.

        Schedules the spawns on the running loop and returns; nothing is
        awaited, so the caller is not held for a kernel start-up. One attempt
        per backend: a pool switched to always-on later fills on its next call
        instead, and keeps standing from then on.

        Only a process that serves evaluations may call this — the kernels live
        on the calling loop and are claimed from it."""
        if self._pool_prewarmed or not self._pool_payload_readable():
            return
        if self._cached_license_error() is not None:
            # Not a second spawn gate — ``_spawn_warm_kernel`` is that, and it
            # would return nothing here anyway. This guards the latch below: one
            # attempt per backend, and spending it on a pool that cannot fill
            # would leave an always-on pool cold for the life of the process
            # after the verdict cleared. Left unset, so the next tool call
            # prewarms once the verdict is gone.
            return
        self._pool_prewarmed = True
        pool = self.config.kernel_pool
        if not (pool.enabled and pool.always_on):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # A warm pool belongs to the event loop that will serve it.  The
            # normal daemon path has one; outside it, the first evaluation
            # still fills the pool on demand.
            return
        loop.create_task(self._prewarm_kernel_pool_async())

    async def _prewarm_kernel_pool_async(self) -> None:
        route = await self._execution_route()
        if route is None:
            return
        pool = self.config.kernel_pool
        signature, spawn = self._pool_launch(route, self.config.sandbox_enabled)
        self._kernel_pool.prewarm(
            signature,
            count=pool.count,
            idle_timeout=pool.idle_timeout_seconds,
            spawn=spawn,
        )

    async def _spawn_warm_kernel(
        self,
        signature: tuple[str, ...],
        *,
        pool_key: tuple[str, ...] | None = None,
        local: bool | None = None,
        sandboxed: bool | None = None,
    ) -> _WarmKernel | None:
        """Start a kernel on the bootstrap and leave it waiting for a payload,
        or ``None`` while a license verdict stands.

        This is the one gate on speculative kernels, and it is here rather than
        at the call sites because every path that fills the pool funnels through
        the ``spawn`` callable that calls it: ``claim`` and ``prewarm`` build it,
        and ``_replace_on_exit`` re-uses the one the pool stored. Gating the
        three ``_top_up`` sites instead would spread one invariant over three
        places, and would leave the third resting on an unwritten property — that
        a confirmed verdict always drains, and a drain leaves ``_closed`` set.

        The distinction the verdict draws is speculative work against requested
        work: a call the user asked for still runs, on a kernel started the
        ordinary way, because a verdict is stamped from a signature a killed
        kernel also leaves and refusing on it would disable a licensed install.
        A kernel started against a pool nobody has asked for is a different
        thing, and while a verdict stands it would fail the same lookup."""
        if self._cached_license_error() is not None:
            return None
        runtime_dir = self.paths.wolfram_runtime_dir
        if not self._pool_payload_readable():
            return None
        runtime_dir.mkdir(parents=True, exist_ok=True)
        payload_path = _wolfram_runtime.program_path(runtime_dir, "_pool_payload_")
        local = self.config.effective_mode()[0] != "script" if local is None else local
        sandboxed = self.config.sandbox_enabled if sandboxed is None else sandboxed
        directory = None
        try:
            code = self._pool_bootstrap_code(payload_path)
            if local and sandboxed:
                code = _PACLET_READ_ONLY + code
            command = [*signature, "-code", code]
            started = time.monotonic()
            directory = _wolfram_runtime.kernel_directory(runtime_dir) if local else None
            process = await self._spawn_kernel(command, directory)
        except BaseException:
            await asyncio.to_thread(_wolfram_runtime.remove, directory, retry=True)
            _wolfram_runtime.remove(payload_path)
            raise
        return _WarmKernel(
            process=process, command=command, signature=pool_key or signature,
            payload_path=payload_path, spawned_at=started, temporary_directory=directory,
            handle=_compute_children.child_handle(process),
        )

    @staticmethod
    async def _spawn_kernel(command: list[str], directory: Path | None) -> Any:
        return await _compute_children.spawn(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=mathematica_child_environment(temporary_directory=directory),
        )

    async def drain_kernel_pool(self) -> None:
        """Stop every pooled kernel. Called when a license failure makes further
        kernels pointless, and available to a host shutting the backend down."""
        await self._kernel_pool.drain()

    def _selected_route(self) -> _ResolvedWolframRoute | None:
        """The effective WolframScript route for the live configuration.

        Read from the process's store (:func:`_resolve_substitution_route`),
        which resolves a signature once: a readiness check, simultaneous
        evaluations and the skill's version token share one outcome rather than
        each launching their own cascade. The route's signature is remembered
        as the one this backend resolved last."""

        route = _resolve_substitution_route(replace(self.config, _project_root=self.paths.root))
        self._last_route_signature = route.signature if route is not None else None
        return route

    def _stored_route(self) -> _ResolvedWolframRoute | None:
        """The store's entry for the signature this backend resolved last.

        Starts no probe, waits for no resolution in progress and computes no
        signature; ``None`` where the backend has resolved nothing or the store
        holds no entry for it."""

        signature = self._last_route_signature
        if signature is None:
            return None
        with _SUBSTITUTION_ROUTE_CACHE_LOCK:
            entry = _SUBSTITUTION_ROUTE_COMPLETED.get(signature)
        return entry.route if entry is not None else None

    def _call_route(self) -> _ResolvedWolframRoute | None:
        """The route the call in progress resolved, inside a call of this
        backend's (where :meth:`_config_memo` is set); ``None`` outside one."""

        memo = _CONFIG_MEMO.get()
        if memo is None or memo[0] is not self.paths:
            return None
        return _ROUTE_MEMO.get()

    def _peek_route(self) -> _ResolvedWolframRoute | None:
        """The route a read that starts no kernel names: the call's own, and
        otherwise the store's entry for this backend's last signature. Starts
        no probe, waits for no resolution and never raises."""

        route = self._call_route()
        return route if route is not None else self._stored_route()

    async def _selected_route_async(self) -> _ResolvedWolframRoute | None:
        """Resolve a cold route without blocking the daemon's event loop."""

        return await asyncio.to_thread(self._selected_route)

    def _has_default_executable_resolver(self) -> bool:
        """Whether execution can use the full internal route rather than a test hook."""

        resolver = getattr(self.resolve_executable, "__func__", None)
        return resolver is WolframScriptBackend.resolve_executable

    async def _execution_route(self) -> tuple[str, ...] | None:
        """Return one coherent argv prefix without synchronously probing in async code.

        The public ``resolve_executable`` method remains synchronous for host
        readiness.  Evaluations take the normal route through a worker thread
        and retain its complete prefix atomically, and the route itself is the
        call's (``_ROUTE_MEMO``), which the call's reads that start no kernel
        name.  The override branch keeps the established narrow injection seam
        for tests and embedding callers that replace that public resolver with
        a known executable.
        """

        if self._has_default_executable_resolver():
            route = await self._selected_route_async()
            _ROUTE_MEMO.set(route)
            return route.command if route is not None else None
        executable = await asyncio.to_thread(self.resolve_executable)
        if executable is None:
            return None
        return (executable, *self._command_tail(executable))

    def resolve_executable(self) -> str | None:
        """The selected launcher executable, resolving/probing only once per route."""

        route = self._selected_route()
        _ROUTE_MEMO.set(route)
        return route.command[0] if route is not None else None

    def _command_tail(self, executable: str | None = None) -> list[str]:
        """Tokens after argv[0] for the selected route.

        This includes either a script route's own arguments or the selected
        ``-local <kernel>`` fallback.  The legacy branch preserves the narrow
        test seam where callers replace :meth:`resolve_executable` directly;
        normal execution always resolves the route first and takes the stored
        full argv above.
        """

        for route in (self._call_route(), self._stored_route()):
            if route is not None and (
                executable is None or route.command[0] == executable
            ):
                return list(route.command[1:])
        mode, _ = self.config.effective_mode()
        if mode == "script":
            return list(self.config.wolframscript_command or [])[1:]
        return []

    async def evaluate(
        self,
        expression: str,
        *,
        output_form: str = "plain",
        sandbox: bool | None = None,
        libraries: list[str] | None = None,
        timeout: float | None = None,
    ) -> ComputeResult:
        with self._config_memo():
            refusal = invalid_timeout_message(timeout)
            if refusal is not None:
                return self._failure_result(
                    original_input=expression,
                    output_form=output_form,
                    source_kind="expression",
                    error=refusal,
                    sandboxed=self.config.sandbox_enabled if sandbox is None else sandbox,
                )
            return await self._evaluate(
                expression,
                output_form=output_form,
                sandbox=sandbox,
                libraries=libraries,
                bounds=self._call_timeout(timeout),
            )

    def _call_timeout(self, requested: float | None) -> CallTimeout:
        """The bound this call runs under, resolved inside the config memo so
        the ceiling is the one value the whole call sees."""
        return resolve_call_timeout(
            requested,
            ceiling=self.config.timeout_seconds,
            config_path=_TIMEOUT_CONFIG_PATH,
        )

    async def _evaluate(
        self,
        expression: str,
        *,
        output_form: str,
        sandbox: bool | None,
        libraries: list[str] | None,
        bounds: CallTimeout,
    ) -> ComputeResult:
        sandboxed = self.config.sandbox_enabled if sandbox is None else sandbox
        prescan_hit = self._prescan(expression, sandboxed)
        if prescan_hit is not None:
            self._log_prescan_block(
                prescan_hit, source_kind="expression", source_path=None
            )
            return self._failure_result(
                original_input=expression,
                output_form=output_form,
                source_kind="expression",
                error=f"Blocked by OpenPhysics sandbox pre-scan ({prescan_hit})",
                sandboxed=sandboxed,
            )
        available = await self.list_libraries()
        selected, error = self._resolve_requested_libraries(libraries, available)
        if error is not None:
            return self._failure_result(
                original_input=expression,
                output_form=output_form,
                source_kind="expression",
                error=error,
                sandboxed=sandboxed,
            )
        code, build_error = self._build_inline_capture_code(
            expression=expression,
            output_form=output_form,
            sandboxed=sandboxed,
            libraries=selected,
        )
        if build_error is not None:
            return self._failure_result(
                original_input=expression,
                output_form=output_form,
                source_kind="expression",
                error=build_error,
                sandboxed=sandboxed,
                libraries=selected,
            )
        # A local kernel gets the program as a file of the call's own, which no
        # command line bounds. Under a command override the kernel may be on
        # another machine, so the program travels in argv as ``-code``; it does
        # too where the file cannot be written.
        args = ["-code", code]
        program_path: Path | None = None
        mode, _ = self.config.effective_mode()
        if mode != "script":
            runtime_dir = self.paths.wolfram_runtime_dir
            program_path = _wolfram_runtime.program_path(runtime_dir, _EVALUATE_PROGRAM_PREFIX)
            try:
                runtime_dir.mkdir(parents=True, exist_ok=True)
                program_path.write_text(code, encoding="utf-8")
            except OSError:
                _wolfram_runtime.remove(program_path)
                program_path = None
            else:
                args = ["-file", str(program_path)]
        try:
            return await self._run_process(
                args,
                source_kind="expression",
                original_input=expression,
                output_form=output_form,
                sandboxed=sandboxed,
                libraries=selected,
                use_capture=True,
                include_result=True,
                bounds=bounds,
                # The same program, offered to the pool: a pooled kernel reads it
                # from the payload file its bootstrap waits on instead. A script
                # run keeps ``-file`` and starts its own kernel.
                pool_code=code,
            )
        finally:
            if program_path is not None:
                _wolfram_runtime.remove(program_path)

    async def run_script(
        self,
        script_path: str | Path,
        *,
        output_form: str = "plain",
        sandbox: bool | None = None,
        timeout: float | None = None,
    ) -> ComputeResult:
        with self._config_memo():
            refusal = invalid_timeout_message(timeout)
            if refusal is not None:
                return self._failure_result(
                    original_input=str(script_path),
                    output_form=output_form,
                    source_kind="script",
                    error=refusal,
                    sandboxed=self.config.sandbox_enabled if sandbox is None else sandbox,
                    source_path=str(script_path),
                )
            return await self._run_script(
                script_path,
                output_form=output_form,
                sandbox=sandbox,
                bounds=self._call_timeout(timeout),
            )

    async def _run_script(
        self,
        script_path: str | Path,
        *,
        output_form: str,
        sandbox: bool | None,
        bounds: CallTimeout,
    ) -> ComputeResult:
        resolved = self._resolve_script_path(script_path)
        sandboxed = self.config.sandbox_enabled if sandbox is None else sandbox
        if isinstance(resolved, str):
            return self._failure_result(
                original_input=str(script_path),
                output_form=output_form,
                source_kind="script",
                error=resolved,
                sandboxed=sandboxed,
                source_path=str(script_path),
            )

        try:
            script_text = resolved.read_text(encoding="utf-8")
        except OSError as exc:
            return self._failure_result(
                original_input=str(script_path),
                output_form=output_form,
                source_kind="script",
                error=f"Script {script_path} could not be accessed ({inspection_reason(exc)}).",
                sandboxed=sandboxed,
                source_path=str(script_path),
            )
        prescan_hit = self._prescan(script_text, sandboxed)
        if prescan_hit is not None:
            self._log_prescan_block(
                prescan_hit, source_kind="script", source_path=str(resolved)
            )
            return self._failure_result(
                original_input=script_text,
                output_form=output_form,
                source_kind="script",
                error=f"Blocked by OpenPhysics sandbox pre-scan ({prescan_hit})",
                sandboxed=sandboxed,
                source_path=str(resolved),
            )
        self.paths.ensure_dirs()
        wrapper_code, build_error = self._build_script_capture_code(
            resolved,
            sandboxed=sandboxed,
            output_form=output_form,
            script_text=script_text,
        )
        if build_error is not None:
            return self._failure_result(
                original_input=script_text,
                output_form=output_form,
                source_kind="script",
                error=build_error,
                sandboxed=sandboxed,
                source_path=str(resolved),
            )
        scratch_path = _wolfram_runtime.program_path(
            self.paths.wolfram_runtime_dir, f"_capture_wrapper_{_safe_wrapper_stem(resolved)[:48]}_"
        )
        try:
            scratch_path.write_text(wrapper_code, encoding="utf-8")
            result = await self._run_process(
                ["-file", str(scratch_path)],
                source_kind="script",
                original_input=script_text,
                output_form=output_form,
                warnings=[],
                source_path=str(resolved),
                sandboxed=sandboxed,
                libraries=[],
                use_capture=True,
                include_result=True,
                bounds=bounds,
            )
        finally:
            _wolfram_runtime.remove(scratch_path)
        if write_run_sidecar(result, script_path=resolved, tool="Mathematica") is None:
            result.warnings.append(
                f"Could not write the run record under {resolved.parent / 'outputs'} "
                "(directory not writable)."
            )
        return result

    async def list_libraries(
        self, *, force_refresh: bool = False
    ) -> list[TrustedLibrary]:
        # Config is now read live, so the trusted-library dirs can change between
        # calls; invalidate the discovery cache when they do (a config-value change
        # must not be masked by a cache built under the old dirs).
        dirs = self.config.effective_library_dirs()
        if (
            self._library_cache is not None
            and not force_refresh
            and self._library_cache_dirs == dirs
        ):
            return list(self._library_cache)

        discovered: list[TrustedLibrary] = []
        # This call's own: a discovery that passed over a directory it could
        # not list is returned and not kept, so the next call lists again.
        passed_over: list[tuple[Path, OSError]] = []
        for root in dirs:
            discovered.extend(self._discover_from_trusted_root(root, passed_over))
        if not passed_over:
            self._library_cache = discovered
            self._library_cache_dirs = dirs
        return list(discovered)

    def _resolve_script_path(self, script_path: str | Path) -> Path | str:
        path = expand_user(script_path)
        if not path.is_absolute():
            path = self.paths.root / path
        try:
            path = Path(os.path.realpath(path))
        except ValueError:
            # A path that holds a null character names no file.
            return f"Script not found: {script_path}"
        found = path_kind(path)
        if found.error is not None:
            return (
                f"Script {script_path} could not be accessed "
                f"({inspection_reason(found.error)})."
            )
        if not found.is_file:
            return f"Script not found: {script_path}"
        if path.suffix.lower() not in {".wl", ".m"}:
            return f"Script must have .wl or .m extension, got: {path.suffix!r}"
        return path

    def _route_display(self, route: _ResolvedWolframRoute | None) -> str | None:
        """How the kernel was reached: launcher plus operating mode.

        ``wolframscript -local, auto mode`` is the shape that distinguishes a
        raced local-kernel fallback from a direct launch — the difference two
        runs of byte-identical input can turn on.
        """
        if route is None or not route.command:
            return None
        mode, _ = self.config.effective_mode()
        launcher = Path(route.command[0]).name or route.command[0]
        if route.fallback_used:
            launcher = f"{launcher} -local"
        return f"{launcher}, {mode} mode"

    def _kernel_identity(self, *, version: str | None = None) -> tuple[str | None, str | None]:
        """``(kernel, route)`` for a result: which kernel ran, reached how.

        ``version`` is the kernel's own report where the run captured one (the
        ground truth for that call); otherwise the route's identity stands in,
        which a probe, an evaluation through the route or an MCP server's
        record supplied. Reads the
        call's route or the stored one (:meth:`_peek_route`) — resolving here
        would launch a probe on paths that deliberately launch nothing.
        """
        route = self._peek_route()
        resolved = version
        if not resolved and route is not None and route.identity is not None:
            resolved = _kernel_version_from_identity(route.identity)
        if resolved:
            kernel: str | None = f"{_KERNEL_PRODUCT} {resolved}"
        elif route is not None:
            kernel = _KERNEL_PRODUCT
        else:
            kernel = None
        return kernel, self._route_display(route)

    def _failure_result(
        self,
        *,
        original_input: str,
        output_form: str,
        source_kind: str,
        error: str,
        sandboxed: bool,
        output: str = "",
        notes: list[str] | None = None,
        warnings: list[str] | None = None,
        libraries: list[TrustedLibrary] | None = None,
        source_path: str | None = None,
        duration_ms: int | None = None,
        command: list[str] | None = None,
        provenance: dict[str, str] | None = None,
    ) -> ComputeResult:
        """A failed :class:`ComputeResult`.

        ``output`` carries whatever the run had already produced. A sandbox
        block, a RAM stop, and a timeout all kill a kernel that had been
        printing, and discarding that buffer turns each occurrence into a manual
        bisection — the caller passes what it decoded rather than an empty
        string.
        """
        kernel, kernel_route = self._kernel_identity(
            version=(provenance or {}).get("version")
        )
        return ComputeResult(
            output=output,
            output_form=output_form,
            backend=self.name,
            input=original_input,
            success=False,
            warnings=list(warnings or []),
            error=error,
            duration_ms=duration_ms,
            command=tuple(command or ()),
            libraries=list(libraries or []),
            sandboxed=sandboxed,
            source_kind=source_kind,  # type: ignore[arg-type]
            source_path=source_path,
            notes=list(notes or []),
            kernel=kernel,
            kernel_route=kernel_route,
            provenance=provenance,
        )

    async def _run_process(
        self,
        args: list[str],
        *,
        source_kind: str,
        original_input: str,
        output_form: str,
        warnings: list[str] | None = None,
        source_path: str | None = None,
        sandboxed: bool = False,
        libraries: list[TrustedLibrary] | None = None,
        use_capture: bool = False,
        include_result: bool = True,
        pool_code: str | None = None,
        bounds: CallTimeout | None = None,
    ) -> ComputeResult:
        """Gate a kernel launch on the concurrency ceiling, then run it.

        A standing license verdict does not refuse the call. It cannot: the
        signature it is stamped from is also what a kernel killed during
        start-up leaves, so a refusal would disable a licensed install for the
        whole verdict window — and an install the user has just activated would
        stay refused until the window ran out. Every requested call runs, which
        is what lets a wrong verdict clear itself on the next successful one.
        What the verdict still does is suppress speculative work: the kernel
        pool does not warm-start while one stands.

        Once the call has left the slot, where its end payload gave the
        store's entry for its route the kernel's identity, that identity is
        written for the engine, on a worker thread
        (:meth:`_record_kernel_identity`)."""
        call_bounds = bounds if bounds is not None else self._call_timeout(None)
        took_identity = _CALL_TOOK_IDENTITY.set(False)
        try:
            async with self._kernel_slot():
                result = await self._spawn_and_collect(
                    args,
                    source_kind=source_kind,
                    original_input=original_input,
                    output_form=output_form,
                    warnings=warnings,
                    source_path=source_path,
                    sandboxed=sandboxed,
                    libraries=libraries,
                    use_capture=use_capture,
                    include_result=include_result,
                    pool_code=pool_code,
                    bounds=call_bounds,
                )
            took = _CALL_TOOK_IDENTITY.get()
        finally:
            _CALL_TOOK_IDENTITY.reset(took_identity)
        if took:
            signature = getattr(self._call_route(), "signature", None)
            if self._kernel_identity_to_record(signature) is not None:
                await asyncio.to_thread(
                    self._record_kernel_identity, signature, compare=False
                )
        return result

    async def _stop_child(
        self, process: Any, process_pid: int | None, memory_task: Any
    ) -> None:
        """Stop the child's process tree and reap it.

        Shared by the timeout path and by any other failure of the drain: either
        way the caller has stopped reading a process that is still running, and
        the cleanup is not specific to the bound firing.

        Where the child has a process id the tree stop is the whole stop: the
        process's own ``kill()`` would first poll the child and so collect it
        ahead of the event loop, which then reports a made-up exit status. A
        process with no id is killed by its own ``kill()``.
        """
        await self._cancel_memory_watch(memory_task)
        if process_pid is not None:
            await asyncio.to_thread(
                self.process_controller.terminate_tree, process_pid, 0.5
            )
        elif getattr(process, "returncode", None) is None:
            with suppress(ProcessLookupError):
                process.kill()
        await reap_after_kill(process)

    async def _spawn_and_collect(
        self,
        args: list[str],
        *,
        source_kind: str,
        original_input: str,
        output_form: str,
        warnings: list[str] | None = None,
        source_path: str | None = None,
        sandboxed: bool = False,
        libraries: list[TrustedLibrary] | None = None,
        use_capture: bool = False,
        include_result: bool = True,
        pool_code: str | None = None,
        bounds: CallTimeout | None = None,
    ) -> ComputeResult:
        call_bounds = bounds if bounds is not None else self._call_timeout(None)
        timeout_s = call_bounds.seconds
        timeout_source = call_bounds.source
        notes = list(call_bounds.notes)
        route = await self._execution_route()
        started = time.perf_counter()
        if route is None:
            self._logger().degraded(
                "error",
                "capability.mathematica",
                "capability_executable_missing",
                "wolframscript executable is not available.",
                context={
                    "backend": self.name,
                    "command": args,
                    "source_kind": source_kind,
                },
                dedupe_key={"backend": self.name, "event": "executable_missing"},
            )
            return self._failure_result(
                original_input=original_input,
                output_form=output_form,
                source_kind=source_kind,
                error="wolframscript executable not found",
                sandboxed=sandboxed,
                notes=notes,
                warnings=warnings,
                libraries=libraries,
                source_path=source_path,
                duration_ms=0,
                command=args,
            )
        # The selected full route can be a script prefix or
        # ``wolframscript -local <kernel>``; append the call's program only
        # after that coherent selection.
        command = [*route, *args]
        if args[:1] == ["-code"]:
            size_error = _inline_command_error(command)
            if size_error:
                return self._failure_result(
                    original_input=original_input, output_form=output_form,
                    source_kind=source_kind, source_path=source_path, sandboxed=sandboxed,
                    libraries=libraries, notes=notes, warnings=warnings, error=size_error,
                )

        # A pooled kernel was started on the bootstrap and is already polling for
        # its payload, so delivering the code is all that is left. It is used once
        # and never returned to the pool. A delivery that cannot be written falls
        # through to starting a kernel the ordinary way.
        #
        # No license gate here: ``claim`` ends in an unconditional top-up, and
        # what that top-up schedules is gated inside ``_spawn_warm_kernel``. So
        # while a verdict stands this claim finds the pool the confirming failure
        # drained, refills nothing, and falls through to ``warm is None`` — the
        # request honoured, nothing speculated.
        directory = None
        warm = self._claim_warm_kernel(route, sandboxed) if pool_code is not None else None
        if warm is not None:
            try:
                warm.deliver(pool_code)
            except BaseException as exc:
                await warm.kill_and_reap()
                if not isinstance(exc, OSError):
                    raise
                warm = None
        if warm is not None:
            process: Any = warm.process
            command = warm.command
        else:
            try:
                if self.config.effective_mode()[0] != "script":
                    directory = _wolfram_runtime.kernel_directory(self.paths.wolfram_runtime_dir)
                process = await self._spawn_kernel(command, directory)
            except BaseException as exc:
                await asyncio.to_thread(_wolfram_runtime.remove, directory, retry=True)
                if not isinstance(exc, Exception):
                    raise
                duration_ms = int((time.perf_counter() - started) * 1000)
                self._logger().error(
                    "capability.mathematica",
                    "capability_execution_failed",
                    "Failed to launch wolframscript subprocess.",
                    context={
                        "backend": self.name,
                        "command": command,
                        "duration_ms": duration_ms,
                        "exception_type": type(exc).__name__,
                        "exception": str(exc),
                    },
                )
                return self._failure_result(
                    original_input=original_input,
                    output_form=output_form,
                    source_kind=source_kind,
                    error=str(exc),
                    sandboxed=sandboxed,
                    notes=notes,
                    warnings=warnings,
                    libraries=libraries,
                    source_path=source_path,
                    duration_ms=duration_ms,
                    command=command,
                )

        memory_task: asyncio.Task[MemoryWatchResult] | None = None
        memory_state: MemoryWatchState | None = None
        ram_limit_bytes = self._ram_limit_bytes()
        process_pid = getattr(process, "pid", None)
        if ram_limit_bytes > 0 and process_pid is not None:
            memory_state = MemoryWatchState()
            memory_task = asyncio.create_task(
                self.process_controller.watch_rss_limit(
                    process_pid, ram_limit_bytes, state=memory_state
                )
            )

        async def partial_output_and_warnings() -> tuple[str, list[str], list[str]]:
            """What a stopped call returns: the stream as it had arrived, read
            whole, its messages after the caller's warnings, and the call's
            notes, the count of the messages the kernel did not list last.
            The end payload's result joins the output unless it is a refusal,
            which is no value."""
            if not use_capture:
                return collector.partial_stdout(), list(warnings or []), list(notes)
            reading = await asyncio.to_thread(
                lambda: _read_capture_stream(
                    collector.partial_stdout_unstripped(), stopped=True
                )
            )
            output = reading.output
            if (
                reading.payload is not None
                and include_result
                and _payload_sandbox_refusal(reading.payload["result"]) is None
            ):
                output = _join_output_sections(output, reading.payload["result"])
            return (
                output,
                _capture_warnings(warnings or [], reading),
                [*notes, *_unlisted_messages_notes(reading)],
            )

        collector = StreamCollector(process, limit_bytes=_OUTPUT_LIMIT_BYTES)
        try:
            stdout, stderr = await collector.collect(timeout=timeout_s)
        except StreamLimitExceeded as exceeded:
            # A call that writes past the limit is stopped as a timed-out one
            # is, and fails with the beginning and the end of what it had
            # printed, which keeps the reply one an agent can read. It is no
            # timeout: nothing asks the user to raise the Timeout setting for it.
            await self._stop_child(process, process_pid, memory_task)
            duration_ms = int((time.perf_counter() - started) * 1000)
            (
                partial_output,
                limited_warnings,
                limited_notes,
            ) = await partial_output_and_warnings()
            self._logger().error(
                "capability.mathematica",
                "capability_execution_failed",
                _OUTPUT_LIMIT_LOG_MESSAGE,
                context={
                    "backend": self.name,
                    "command": command,
                    "duration_ms": duration_ms,
                    "failure_kind": "output_limit",
                    "output_limit_mib": _OUTPUT_LIMIT_MIB,
                    "stream": exceeded.stream,
                },
            )
            return self._failure_result(
                original_input=original_input,
                output_form=output_form,
                source_kind=source_kind,
                error=_OUTPUT_LIMIT_MESSAGE.format(limit=_OUTPUT_LIMIT_MIB),
                sandboxed=sandboxed,
                output=_excerpt(partial_output, _OUTPUT_LIMIT_EXCERPT_CHARS),
                notes=limited_notes,
                warnings=limited_warnings,
                libraries=libraries,
                source_path=source_path,
                duration_ms=duration_ms,
                command=command,
            )
        except asyncio.TimeoutError:
            await self._stop_child(process, process_pid, memory_task)
            duration_ms = int((time.perf_counter() - started) * 1000)
            (
                partial_output,
                timed_out_warnings,
                timed_out_notes,
            ) = await partial_output_and_warnings()
            timed_out_warnings.append(timeout_warning(timeout_s, timeout_source))
            self._logger().error(
                "capability.mathematica",
                "capability_execution_timed_out",
                "wolframscript execution timed out.",
                context={
                    "backend": self.name,
                    "command": command,
                    "duration_ms": duration_ms,
                    "timeout_seconds": timeout_s,
                },
            )
            self._record_compute_timeout()
            # The reads were incremental, and the wrapper writes each print and
            # message as it happens, so whatever the kernel emitted before the
            # kill is in hand rather than discarded with a cancelled
            # ``communicate()``.
            return self._failure_result(
                original_input=original_input,
                output_form=output_form,
                source_kind=source_kind,
                error="wolframscript timed out",
                sandboxed=sandboxed,
                output=partial_output,
                notes=timed_out_notes,
                warnings=timed_out_warnings,
                libraries=libraries,
                source_path=source_path,
                duration_ms=duration_ms,
                command=command,
            )
        except BaseException:
            # Any other failure of the drain — a broken pipe, a cancelled call —
            # leaves a live child nobody is reading. The kill is the timeout
            # branch's, not the timeout's.
            await self._stop_child(process, process_pid, memory_task)
            raise
        finally:
            # The payload has been read (or never will be); either way this
            # kernel is finished with it.
            if warm is not None:
                await asyncio.to_thread(warm.cleanup, True)
            elif directory is not None:
                await asyncio.to_thread(_wolfram_runtime.remove, directory, retry=True)

        duration_ms = int((time.perf_counter() - started) * 1000)
        # A watch that is still running is cancelled: on an exit of the child's
        # own it would return only at its next poll, and one that stopped the
        # tree only after the tree's grace. What it decided is in its state,
        # stored before it stopped anything.
        await self._cancel_memory_watch(memory_task)
        memory_verdict = memory_state.verdict if memory_state is not None else None
        capture_payload: dict[str, str] | None = None
        if use_capture:
            # Read whole, before anything strips it: a line end at the end is
            # the end of the last event. Either stream near the output limit
            # takes about a second to read, so both are read, and the notes
            # built, off the event loop.
            completed = await asyncio.to_thread(
                _read_completed_streams,
                stdout,
                stderr,
                returncode=process.returncode,
            )
            reading = completed.reading
            stderr_text = completed.stderr_text
            normalized_stderr = completed.normalized_stderr
            capture_payload = reading.payload
            notes.extend(completed.notes)
            result_warnings = _capture_warnings(
                warnings or [], reading, launcher_lines=completed.launcher_lines
            )
            result_output = reading.output
            if capture_payload is not None and include_result:
                result_output = _join_output_sections(
                    reading.output, capture_payload["result"]
                )
        else:
            stderr_text = stderr.decode("utf-8", errors="replace").strip()
            normalized_stderr = _normalize_wolfram_output(stderr_text)
            stderr_warnings = (
                _split_warning_text(normalized_stderr) if process.returncode == 0 else []
            )
            result_warnings = _dedupe_preserve_order([*(warnings or []), *stderr_warnings])
            result_output = stdout.decode("utf-8", errors="replace").strip()

        # A clean exit or a capture payload both mean the kernel started and ran
        # our code, so the install is licensed — record that even on the failure
        # paths below (a RAM stop or a sandbox block is not a license fault).
        if process.returncode == 0 or capture_payload is not None:
            self._clear_license_error()
        # A payload is the kernel's own word on what it is, on every exit that
        # read one: a result, a refusal, an abort, a script that does not
        # parse, a non-zero exit, a run the RAM watch claims.
        if capture_payload is not None:
            self._adopt_kernel_identity(capture_payload)

        # Provenance is present only on script runs (seed injected → version key
        # set); evaluate runs leave these payload keys empty and get None.
        provenance: dict[str, str] | None = None
        if capture_payload is not None and capture_payload.get("version"):
            provenance = {
                "version": capture_payload["version"],
                "seed_initial": capture_payload.get("seedInitial", ""),
                "seed_final": capture_payload.get("seedFinal", ""),
            }

        # The RAM watch's verdict claims a run that failed: one that wrote no
        # end payload, or exited with a non-zero code. A run that wrote its
        # result and exited 0 has succeeded whatever the watch saw. The branch
        # stands before the refusal, the exit code and the license classifier:
        # a kernel the watch kills inside its load window makes the launcher
        # exit 255 with the activation text, the classifier's own signature,
        # and reading that first would file OpenPhysics's own kill as a
        # licensing failure and bank a strike towards a verdict.
        if (
            memory_verdict is not None
            and memory_verdict.exceeded
            and (capture_payload is None or process.returncode != 0)
        ):
            warning = self._ram_limit_warning(memory_verdict)
            result_warnings = _dedupe_preserve_order([*result_warnings, warning])
            # What a stopped call returns: a refusal in the end payload is no
            # value, and its line leaves the output.
            ram_output = result_output
            if (
                capture_payload is not None
                and _payload_sandbox_refusal(capture_payload["result"]) is not None
            ):
                ram_output = reading.output
            self._logger().error(
                "capability.mathematica",
                "capability_ram_limit_exceeded",
                "wolframscript exceeded the configured process-tree RSS limit.",
                context={
                    "backend": self.name,
                    "command": command,
                    "duration_ms": duration_ms,
                    "configured_mib": self.config.ram_limit_mb,
                    "observed_mib": self._bytes_to_mib(memory_verdict.observed_bytes),
                    "source_kind": source_kind,
                    "source_path": source_path,
                },
            )
            return self._failure_result(
                original_input=original_input,
                output_form=output_form,
                source_kind=source_kind,
                error=warning,
                sandboxed=sandboxed,
                # The kernel had been printing before the RSS watch stopped it;
                # that buffer is the record the run is diagnosed from, with the
                # licensing block's identifiers taken out.
                output=_redact_license_identifiers(ram_output),
                notes=notes,
                warnings=result_warnings,
                libraries=libraries,
                source_path=source_path,
                duration_ms=duration_ms,
                command=command,
                provenance=provenance,
            )

        if capture_payload is not None:
            refusal = _payload_sandbox_refusal(capture_payload["result"])
            unrefused_text = reading.output
        else:
            refusal, unrefused_text = _read_sandbox_refusal(result_output)
        if refusal is not None:
            self._logger().warning(
                "capability.mathematica",
                "capability_sandbox_blocked",
                "Wolfram evaluation was blocked by the OpenPhysics sandbox.",
                context={
                    "backend": self.name,
                    "command": command,
                    "duration_ms": duration_ms,
                    "restricted_symbol": refusal.name,
                    "paths": list(refusal.paths),
                    "source_kind": source_kind,
                    "source_path": source_path,
                },
            )
            return self._failure_result(
                original_input=original_input,
                output_form=output_form,
                source_kind=source_kind,
                error=_sandbox_refusal_error(refusal),
                sandboxed=sandboxed,
                # Everything printed before the block was written to the stream
                # as it happened, and the capture wrapper's Catch sits inside
                # the Module, so the end payload follows it. Discarding that
                # output is what turned each block into a bisection. The
                # marker's line is the refusal, which the error and the log
                # row carry, and no value: with the end payload it is the
                # payload's result, and the output is the stream's output
                # alone; without one it is a line of the output, taken out.
                output=unrefused_text.strip(),
                notes=notes,
                warnings=result_warnings,
                libraries=libraries,
                source_path=source_path,
                duration_ms=duration_ms,
                command=command,
                provenance=provenance,
            )

        if process.returncode != 0:
            # Redacted before it is used anywhere: an install that cannot be
            # licensed prints its serial number and license-file path here, and
            # this is the branch that hands the kernel's own output to the caller.
            error_text = (
                _redact_license_identifiers(normalized_stderr)
                or _redact_license_identifiers(result_output)
                or f"wolframscript exited with code {process.returncode}"
            )
            license_detail = self._license_failure_detail(
                returncode=process.returncode,
                stderr_text=stderr_text,
                has_capture_payload=capture_payload is not None,
            )
            # Two strikes before a verdict. Exit 255 with the activation text is
            # what an unlicensed install produces and also what a kernel killed
            # before it finished loading produces, so one occurrence is reported
            # and remembered; the second consecutive one is stamped, and so is
            # every one after it. The marker is deliberately sticky through
            # confirmation: it is cleared by a call that runs and by nothing
            # else, so a broken install keeps getting the confirming message
            # rather than alternating back into "run the call again".
            confirms_license_failure = (
                license_detail is not None and self._license_failure_pending
            )
            if license_detail is not None:
                self._license_failure_pending = True
            if confirms_license_failure:
                self._record_license_error(
                    license_detail, command=command, duration_ms=duration_ms
                )
                # Every pooled kernel fails the same license lookup, or already
                # has; none of them can serve a call.
                await self.drain_kernel_pool()
                error_text = _LICENSE_ERROR_MESSAGE.format(detail=license_detail)
            else:
                if license_detail is not None:
                    error_text = _LICENSE_UNCONFIRMED_MESSAGE.format(
                        detail=license_detail
                    )
                elif capture_payload is None:
                    error_text = self._no_payload_failure_report(
                        returncode=process.returncode,
                        stderr_text=stderr_text,
                        memory=memory_state,
                    )
                self._logger().error(
                    "capability.mathematica",
                    "capability_execution_failed",
                    "wolframscript returned a non-zero exit code.",
                    context={
                        "backend": self.name,
                        "command": command,
                        "duration_ms": duration_ms,
                        "returncode": process.returncode,
                        "error": error_text,
                        # The agent's message keeps at most the launcher's first
                        # line; every line of it stays recoverable here.
                        "stderr": _redact_license_identifiers(stderr_text),
                    },
                )
            return self._failure_result(
                original_input=original_input,
                output_form=output_form,
                source_kind=source_kind,
                error=error_text,
                sandboxed=sandboxed,
                output=result_output,
                notes=notes,
                warnings=result_warnings,
                libraries=libraries,
                source_path=source_path,
                duration_ms=duration_ms,
                command=command,
                provenance=provenance,
            )

        # The kernel ran our code and said the evaluation did not complete: the
        # script never parsed, or something called ``Abort[]``. Either is a
        # failure that keeps everything printed before it — the sidecar writes
        # the same result, so the run record agrees.
        if capture_payload is not None and capture_payload.get("syntax"):
            script_name = Path(source_path).name if source_path else "the script"
            return self._failure_result(
                original_input=original_input,
                output_form=output_form,
                source_kind=source_kind,
                error=_SYNTAX_ERROR_MESSAGE.format(
                    script=script_name, line=capture_payload["syntax"]
                ),
                sandboxed=sandboxed,
                output=result_output,
                notes=notes,
                warnings=result_warnings,
                libraries=libraries,
                source_path=source_path,
                duration_ms=duration_ms,
                command=command,
                provenance=provenance,
            )
        if capture_payload is not None and capture_payload.get("aborted") == "true":
            return self._failure_result(
                original_input=original_input,
                output_form=output_form,
                source_kind=source_kind,
                error=_ABORTED_MESSAGE,
                sandboxed=sandboxed,
                output=result_output,
                notes=notes,
                warnings=result_warnings,
                libraries=libraries,
                source_path=source_path,
                duration_ms=duration_ms,
                command=command,
                provenance=provenance,
            )

        if use_capture and capture_payload is None:
            notes.append(_EARLY_EXIT_NOTE)
        kernel, kernel_route = self._kernel_identity(
            version=(provenance or {}).get("version")
        )
        return ComputeResult(
            output=result_output,
            output_form=output_form,
            backend=self.name,
            input=original_input,
            success=True,
            warnings=result_warnings,
            error=None,
            duration_ms=duration_ms,
            command=tuple(command),
            libraries=list(libraries or []),
            sandboxed=sandboxed,
            source_kind=source_kind,  # type: ignore[arg-type]
            source_path=source_path,
            notes=notes,
            kernel=kernel,
            kernel_route=kernel_route,
            provenance=provenance,
        )

    def _build_inline_capture_code(
        self,
        *,
        expression: str,
        output_form: str,
        sandboxed: bool,
        libraries: list[TrustedLibrary],
    ) -> tuple[str, str | None]:
        result_expression, error = self._build_deferred_inline_result_expression(
            expression, output_form
        )
        if error is not None:
            return "", error
        result_formatter, error = self._capture_result_formatter(output_form)
        if error is not None:
            return "", error
        evaluation = result_expression
        if sandboxed:
            evaluation = self._sandbox_wrap(evaluation, enabled=True)
        preload_statements = self._build_preload_statements(libraries)
        if preload_statements:
            preload_block = "\n  ".join(
                f"{statement};" for statement in preload_statements
            )
            evaluation = f"Module[{{}},\n  {preload_block}\n  {evaluation}\n]"
        code = self._capture_wrapper(
            evaluation, result_formatter=result_formatter, output_form=output_form
        )
        code = self._wrap_with_library_path(code, libraries)
        if sandboxed and self.config.effective_mode()[0] != "script":
            code = _PACLET_READ_ONLY + code
        return code, None

    def _build_script_capture_code(
        self,
        script_path: Path,
        *,
        sandboxed: bool,
        output_form: str,
        script_text: str | None = None,
    ) -> tuple[str, str | None]:
        result_formatter, error = self._capture_result_formatter(output_form)
        if error is not None:
            return "", error
        evaluation = f"Get[{_wl_string(str(script_path))}]"
        if sandboxed:
            evaluation = self._sandbox_wrap(evaluation, enabled=True)
        seed = random.randint(1, 2**63 - 1)
        if script_text is None:
            script_text = script_path.read_text(encoding="utf-8", errors="replace")
        code = self._capture_wrapper(
            evaluation,
            result_formatter=result_formatter,
            output_form=output_form,
            seed=seed,
            script_text=script_text,
        )
        code = self._wrap_with_library_path(code, [])
        if sandboxed and self.config.effective_mode()[0] != "script":
            code = _PACLET_READ_ONLY + code
        return code, None

    def _build_deferred_inline_result_expression(
        self,
        expression: str,
        output_form: str,
    ) -> tuple[str, str | None]:
        c = _CAPTURE_CONTEXT
        if output_form == "tex":
            single = f"{c}codexTeX[First[{c}codexValues]]"
            part = f"{c}codexTeX"
        elif output_form == "plain":
            single = f"ToString[First[{c}codexValues], InputForm]"
            part = "Function[ToString[#, InputForm]]"
        else:
            return "", f"Unknown output_form: {output_form!r}. Use 'tex' or 'plain'."

        # ``ToExpression[…, HoldComplete]`` holds one element per top-level
        # expression of the text: a multi-line input whose lines end in ``;``
        # comes back as ``HoldComplete[a = 1;, b = 2;, {a, b}]``, not as one
        # ``CompoundExpression``. Releasing that whole holds a ``Sequence`` into
        # ``ToString`` — ``ToString[Null, Null, {1, 2}, InputForm]`` with a
        # ``ToString::nonopt`` message. So each element is released in turn and
        # only the last value is kept — inside a list, because the value itself
        # may be a raw ``Sequence`` (``y = Sequence[1, 2];\ny``), which a bare
        # binding would splice into whatever consumed it next. One element
        # formats as the value; zero or several mean the value WAS a
        # ``Sequence`` and it is rendered as one. A parse failure is
        # ``$Failed`` (not a ``HoldComplete``) and passes through as before.
        return (
            f"Module[{{{c}codexExpression = {_wl_string(expression)}, {c}codexHeld, {c}codexValues}},\n"
            f"  {c}codexHeld = ToExpression[{c}codexExpression, InputForm, HoldComplete];\n"
            f"  {c}codexValues = If[Head[{c}codexHeld] === HoldComplete,\n"
            f"    {{Fold[Function[ReleaseHold[#2]], Null, List @@ Map[HoldComplete, {c}codexHeld]]}},\n"
            f"    {{{c}codexHeld}}];\n"
            f"  If[Length[{c}codexValues] === 1,\n"
            f"    {single},\n"
            f'    "Sequence[" <> StringRiffle[Map[{part}, {c}codexValues], ", "] <> "]"]\n'
            "]"
        ), None

    def _capture_result_formatter(self, output_form: str) -> tuple[str, str | None]:
        r = f"{_CAPTURE_CONTEXT}codexResult"
        if output_form == "plain":
            return (
                f'Which[{r} === Null, "", StringQ[{r}], {r}, True, ToString[{r}, InputForm]]',
                None,
            )
        if output_form == "tex":
            return (
                f'Which[{r} === Null, "", StringQ[{r}], {r}, True, {_CAPTURE_CONTEXT}codexTeX[{r}]]',
                None,
            )
        return "", f"Unknown output_form: {output_form!r}. Use 'tex' or 'plain'."

    def _capture_wrapper(
        self,
        evaluation: str,
        *,
        result_formatter: str,
        output_form: str = "plain",
        seed: int | None = None,
        script_text: str | None = None,
    ) -> str:
        """The capture wrapper around ``evaluation``.

        Each print and each message of the evaluation leaves the kernel when it
        happens, as one marked line on standard output (``p`` and ``m`` events,
        read back by :func:`_read_capture_stream`), so a call that is stopped
        has returned them already. ``Print`` writes its arguments joined, a
        string as itself and any other in ``output_form``, as the result is
        rendered. Messages come through the kernel's message handler with their
        text. In an unsandboxed call, the Parallel package's packet handler
        also captures subkernel messages. Rebinding ``Message`` keeps optimizers
        that call it during option handling from evaluating. Where the handler
        is never called the end payload carries the names ``$MessageList``
        gained instead. The result is rendered while the handler stands, so a
        message its rendering issues is one of the call's. The end payload
        follows, between the two capture markers; beside the call's own values
        it carries the kernel's identity (``kernelVersion``,
        ``kernelVersionNumber``, ``kernelReleaseNumber``, ``kernelSystemId``,
        ``kernelCommand``), read and encoded in the wrapper's first statement,
        before anything of the caller's runs.

        The template is filled in one pass, so nothing the caller supplies (the
        evaluation, the result formatter, a script's text) is searched for a
        token."""
        c = _CAPTURE_CONTEXT
        noisy = (
            "{"
            + ", ".join(_wl_string(item) for item in sorted(_NOISY_WARNING_MESSAGES))
            + "}"
        )

        def encoded_value(expression: str) -> str:
            return (
                f'BaseEncode[StringToByteArray[ToString[{expression}], "UTF-8"], "Base64"]'
            )

        locals_ = (
            f", {c}codexTeX = {_CAPTURE_TEX_FORMATTER}"
            if output_form == "tex"
            else ""
        )
        statements = ""
        provenance = ""
        # ``CheckAbort`` keeps an ``Abort[]`` inside the evaluation from
        # unwinding the Module, and the ``aborted`` payload flag tells the
        # reader the run did not complete.
        guarded = f"CheckAbort[{evaluation}, ({c}codexAborted = True; $Aborted)]"
        # A script run injects a random ``$OpenPhysicsSeed`` (the agent may
        # override it in the script) and captures it plus ``$Version`` for the
        # provenance sidecar; evaluate runs pass seed=None and add nothing.
        if seed is not None:
            locals_ += f", {c}codexSeedInitial, {c}codexSeedFinal, {c}codexVersion"
            statements += (
                f"    $OpenPhysicsSeed = {seed};\n    {c}codexSeedInitial = $OpenPhysicsSeed;\n"
            )
        if script_text is None:
            statements += f"    {c}codexResult = {guarded};\n"
        else:
            # The script text rides in as base64 so no character of it needs a
            # Wolfram string escape. ``SyntaxQ`` is the kernel's own parser and
            # answers for the whole file at once; ``SyntaxLength`` locates the
            # first token it could not parse, and the prefix's newline count is
            # that token's line. An empty script parses to nothing, which
            # ``SyntaxQ`` calls False, so it is let through to ``Get`` as-is.
            encoded = base64.b64encode(script_text.encode("utf-8")).decode("ascii")
            locals_ += f", {c}codexScriptText"
            statements += (
                f'    {c}codexScriptText = ByteArrayToString[BaseDecode["{encoded}"], "UTF-8"];\n'
                f'    If[StringTrim[{c}codexScriptText] === "" || TrueQ[SyntaxQ[{c}codexScriptText]],\n'
                f"      {c}codexResult = {guarded},\n"
                f'      {c}codexSyntaxLine = ToString[Min[StringCount[StringTake[{c}codexScriptText, Min[SyntaxLength[{c}codexScriptText], StringLength[{c}codexScriptText]]], "\\n"] + 1, StringCount[{c}codexScriptText, "\\n"] + 1]]\n'
                "    ];\n"
            )
        if seed is not None:
            # ``$OpenPhysicsSeed`` stays in ``Global``` by contract (it is the
            # name a script overrides), so a script's ``ClearAll["Global`*"]``
            # can wipe it; a cleared seed is recorded as such, and the run is
            # honestly marked non-reproducible rather than plausibly stamped.
            statements += (
                f'    {c}codexSeedFinal = If[ValueQ[$OpenPhysicsSeed], $OpenPhysicsSeed, "cleared"];\n'
                f"    {c}codexVersion = $Version;\n"
            )
            provenance = (
                f'  Print["version:" <> {encoded_value(f"{c}codexVersion")}];\n'
                f'  Print["seedInitial:" <> {encoded_value(f"{c}codexSeedInitial")}];\n'
                f'  Print["seedFinal:" <> {encoded_value(f"{c}codexSeedFinal")}];\n'
            )
        values = {
            "locals": locals_,
            "evaluation": statements,
            "provenance": provenance,
            "printargument": _capture_print_argument(output_form),
            "result": result_formatter,
            "noisy": noisy,
            "shadow": _wl_string(_SHADOWING_MESSAGE_SUFFIX),
            "event": _wl_string(_CAPTURE_EVENT_MARKER),
            "start": _wl_string(_CAPTURE_START_MARKER),
            "end": _wl_string(_CAPTURE_END_MARKER),
            "limit": str(_MESSAGE_LIMIT),
            "namelimit": str(_MESSAGE_NAME_LIMIT),
            "textlimit": str(_MESSAGE_TEXT_LIMIT),
            "bytelimit": str(_ARGUMENT_BYTE_LIMIT),
            "c": c,
        }
        return _CAPTURE_WRAPPER_TOKEN_RE.sub(
            lambda match: values[match.group(1)], _CAPTURE_WRAPPER_TEXT
        )

    def _log_prescan_block(
        self, token: str, *, source_kind: str, source_path: str | None
    ) -> None:
        """Record a pre-scan denial so the sandbox-block contract holds on this path
        too: the pre-scan short-circuits before the kernel, so the in-kernel
        ``capability_sandbox_blocked`` log would otherwise never fire and the deny
        would be silent. Same event as the in-kernel block, tagged with the layer."""
        self._logger().warning(
            "capability.mathematica",
            "capability_sandbox_blocked",
            "Wolfram input was blocked by the OpenPhysics sandbox pre-scan.",
            context={
                "backend": self.name,
                "restricted_symbol": token,
                "sandbox_layer": "prescan",
                "source_kind": source_kind,
                "source_path": source_path,
            },
        )

    def _restricted_symbols(self) -> list[str]:
        # Preserve the configured order for the first reported pre-scan hit.
        configured = (s.strip().removeprefix("System`") for s in self.config.restricted_symbols or [])
        mandatory = _GUARDED_READ_SYMBOLS | _GUARDED_WRITE_SYMBOLS | {"ExtractArchive"} | set(_PROCESS_LAUNCHERS)
        return list(dict.fromkeys([*configured, *sorted(mandatory)]))

    def _prescan(self, text: str, sandboxed: bool) -> str | None:
        """Static deny-scan of the source before launch. For a symbol the
        in-kernel rebinding of :meth:`_sandbox_wrap` blocks, it is local
        defense-in-depth and fast feedback; for a pre-scan-only symbol it is
        the one layer. The in-kernel wrapper is emitted in every mode,
        but in ``script`` mode its *enforcement* is delegated to the routing
        command, which this host cannot verify — so there the pre-scan is the one
        sandbox layer enforced-and-verifiable on this host before code is sent.

        A guarded-read symbol (:data:`_GUARDED_READ_SYMBOLS`) or guarded-write
        symbol (:data:`_GUARDED_WRITE_SYMBOLS`) is deferred to the in-kernel
        guard where that guard runs and is verifiable (auto/binary mode); the
        pre-scan would otherwise reject the very trusted-root read or
        working-tree write the guard exists to permit. In ``script`` mode the
        guard is not verifiable, so the pre-scan hard-blocks both guarded
        families too, like every other restricted symbol.

        The pre-scan-only symbols (:data:`_PRESCAN_ONLY_SYMBOLS`) are refused in
        every mode, whatever ``restricted_symbols`` lists. They have no in-kernel
        counterpart to defer to: they are deliberately never rebound, because
        Wolfram's own code calls them (`Import` calls the filesystem probes, an
        `Export` of a plot calls `Environment`) and a rebinding would break the
        operation the sandbox permits.

        When sandboxed, flag the first configured ``restricted_symbols`` token that
        appears as a whole Wolfram Language identifier, then the first pre-scan-only
        symbol that does.

        Comments never execute, so the scan ignores them in every mode. A string
        literal executes only through ``ToExpression`` and its kin, where a
        rebound symbol still meets its in-kernel block and a pre-scan-only symbol
        passes, as any dynamically constructed call does: where the in-kernel
        guard runs (auto/binary mode) the scan ignores strings for every token,
        so neither ``Print["Run the check"]`` nor ``Print["FileNames"]`` is a
        hit. In ``script`` mode every token counts, inside a string or not.
        """
        if not sandboxed:
            return None
        mode, _ = self.config.effective_mode()
        guard_active = mode != "script"
        scanned_code = _strip_wl_literals(text, strings=guard_active)
        restricted = self._restricted_symbols()
        path_hit = _command_path_in_source(text)
        if path_hit:
            return path_hit
        for symbol in _PROCESS_LAUNCHERS:
            if _matches_wl_identifier(symbol.rsplit("`", 1)[-1], scanned_code):
                return symbol
        for token in restricted:
            if not token:
                continue
            if guard_active and (
                token in _GUARDED_READ_SYMBOLS or token in _GUARDED_WRITE_SYMBOLS
            ):
                continue  # defer to the in-kernel guard
            if _matches_wl_identifier(token, scanned_code):
                return token
        for token in sorted(_PRESCAN_ONLY_SYMBOLS):
            if _matches_wl_identifier(token, scanned_code):
                return token
        return None

    def _sandbox_wrap(self, expression: str, *, enabled: bool | None = None) -> str:
        # A pre-scan-only symbol is never rebound, whatever the list names: an
        # entry is one by its name, without its context (``System`Environment``
        # is ``Environment``).
        restricted = sorted(
            symbol
            for symbol in self._restricted_symbols()
            if symbol.strip().rpartition("`")[2] not in _PRESCAN_ONLY_SYMBOLS
        )
        if enabled is None:
            enabled = self.config.sandbox_enabled
        if not enabled:
            return expression
        guarded_reads = [s for s in restricted if s in _GUARDED_READ_SYMBOLS]
        guarded_writes = [s for s in restricted if s in _GUARDED_WRITE_SYMBOLS]
        throwers = [
            s
            for s in restricted
            if s not in _GUARDED_READ_SYMBOLS and s not in _GUARDED_WRITE_SYMBOLS and s != "LinkLaunch"
        ]
        # The user expression, wrapped inner-to-outer: an inner Block[] rebinds the
        # unconditional-block symbols to Throw; an outer Internal`InheritedBlock[]
        # installs the trusted-root read guard on the guarded-read symbols and the
        # working-tree write guard on the guarded-write symbols. Both layers Throw
        # the same "OpenPhysicsSandbox" tag, caught once at the top: a guard
        # throws the symbol and what it refused, an unconditional block the
        # symbol alone, and the `Catch` writes either as the marker's line
        # (`_SANDBOX_CATCH_HANDLER`).
        body = expression
        if throwers:
            thrower_bindings = ",\n      ".join(
                self._sandbox_thrower_binding(symbol) for symbol in throwers
            )
            body = f"Block[{{\n      {thrower_bindings}\n    }},\n    {body}\n  ]"
        body = self._sandbox_guarded_wrap(guarded_reads, guarded_writes, body)
        return (
            "(\n"
            f"Catch[\n"
            f"  {body},\n"
            '  "OpenPhysicsSandbox",\n'
            f"  {_SANDBOX_CATCH_HANDLER}\n"
            "]\n"
            ")"
        )

    def _sandbox_guarded_wrap(
        self, reads: list[str], writes: list[str], body: str
    ) -> str:
        """Wrap `body` in an `Internal`InheritedBlock` that installs the
        trusted-root read guard on each guarded-read symbol in `reads` and the
        write-root guard on each guarded-write symbol in `writes`.

        `InheritedBlock` gives a local copy of each symbol's definitions (the real
        builtin included), so a prepended guard DownValue that does not match falls
        through to the builtin — no `System`sym[##]` self-call, hence no recursion.
        A guard Throws when the path argument names a path outside its roots; a
        stream argument names no path and passes through to the real builtin.

        The deny checks are inlined into each DownValue's condition via a `With[]`
        that captures the roots and the private deny predicates at parse time — no
        globally-nameable helper symbol exists for `body` (the agent's own code) to
        redefine and neutralize. The guards defend a cooperative agent against an
        *accidental* read or write outside the roots; they are not a boundary
        against WL that deliberately `Unprotect`s and mutates a guarded symbol or
        any builtin the inlined predicates depend on (`AbsoluteFileName`,
        `AnyTrue`, … — `Unprotect` is not restricted). This is an accepted
        limitation: WL has no privilege boundary between guard code and sandboxed
        code, so hardening against a determined WL-fluent adversary would require
        moving enforcement out of the agent's kernel entirely."""
        path_only = sorted((_COMMAND_PATH_FIRST | _WRITE_PATH_LAST | {"Needs"}).difference(reads, writes))
        symbols = sorted(set(reads) | set(writes) | set(path_only))
        symbol_list = ", ".join([*symbols, "LinkLaunch"])
        # The read predicate is always bound: the read rules need it, and so does
        # the `CopyFile` write rule for its source argument.
        runtime = _wl_string(os.path.realpath(self.paths.wolfram_runtime_dir))
        temp_roots = "{}"
        if self.config.effective_mode()[0] != "script":
            # Ignore an ambient TMPDIR, even one pointing to a sibling kernel.
            temp_roots = (
                "Quiet[Check[With[{t = AbsoluteFileName[$TemporaryDirectory]}, "
                'If[StringQ[t] && t === Environment["OPENPHYSICS_WOLFRAM_TEMP"] && '
                f"StringStartsQ[t, {runtime} <> $PathnameSeparator], {{t}}, {{}}]], {{}}]]"
            )
        # The user's paclets, read by the kernel's own exporters. Captured here,
        # before the guards are installed: the symbol is the paclet manager's.
        paclet_roots = (
            "Quiet[Check[With[{p = AbsoluteFileName[$UserBasePacletsDirectory]}, "
            "If[StringQ[p], {p}, {}]], {}]]"
        )
        outer = (
            f"With[{{codexTempRoots = {temp_roots}, codexPacletRoots = {paclet_roots}}},\n"
        )
        bindings = [f"codexReadDeniedQ = {self._sandbox_read_deny_predicate()}",
                    f"codexFrontEndCommands = {_FRONT_END_COMMANDS}"]
        if writes:
            outer += f"With[{{codexDeny = {self._sandbox_write_deny_predicate()}}},\n"
            roots = ", ".join(self._write_root_literals())
            bindings.append(
                f"codexWriteDeniedQ = Function[a, codexDeny[a, Join[{{{roots}}}, codexTempRoots]]]"
            )
            # A drive-relative or rooted path on Windows can still depend on the cwd.
            absolute = r'StringMatchQ[p, RegularExpression["^(?:[A-Za-z]:|[/\\\\])[/\\\\].*"]]'
            if sys.platform != "win32":
                absolute = 'StringStartsQ[p, "/" | "~"]'
            bindings.append(
                'codexStaleDirectoryQ = Function[a, Directory[] =!= Quiet[AbsoluteFileName["."]] && '
                'AnyTrue[If[ListQ[a], a, {a}], Function[item, '
                f'With[{{p = If[MatchQ[item, File[_String]], First[item], item]}}, StringQ[p] && !({absolute})]]]]'
            )
            if _TEMP_CREATORS.intersection(writes):
                # Require a directory or prefix with an absolute name under our
                # captured root. This also excludes the stream channel strings.
                bindings.append(
                    "codexTempDeniedQ = Function[{a, allowRoot}, !StringQ[a] || "
                    "!AnyTrue[codexTempRoots, Function[r, (allowRoot && a === r) || "
                    "(StringStartsQ[a, r <> $PathnameSeparator] && "
                    "(allowRoot || Quiet[AbsoluteFileName[a]] =!= r))]] || codexDeny[a, codexTempRoots]]"
                )
        if path_only:
            bindings.append(
                'codexCommandQ = Function[a, MatchQ[a, _String | File[_String]] && '
                'StringStartsQ[If[StringQ[a], a, First[a]], "!"]]'
            )
        binding_list = ",\n  ".join(bindings)
        guard_rules = "\n    ".join(
            [self._sandbox_read_guard_rule(symbol) for symbol in reads]
            + [
                rule
                for symbol in writes
                for rule in self._sandbox_write_guard_rules(symbol)
            ]
        )
        guard_rules += (
            "\n    PrependTo[DownValues[LinkLaunch], HoldPattern[LinkLaunch[args___]] :> "
            'With[{cmd = If[MatchQ[{args}, {_String}], '
            'Lookup[codexFrontEndCommands, StringTrim[First[{args}], " "], $Failed], $Failed]}, '
            'If[StringQ[cmd], LinkLaunch[cmd], Throw["LinkLaunch", "OpenPhysicsSandbox"]]] /; '
            '!MatchQ[{args}, {s_String /; MemberQ[Values[codexFrontEndCommands], s]}]];'
        )
        for symbol in path_only:
            args = "codexPath_, codexRest___"
            if symbol == "Needs":
                args = "codexContext_, codexPath_"
            guard_rules += (
                f"\n    PrependTo[DownValues[{symbol}], HoldPattern[{symbol}[{args}]] :> "
                f'Throw[{{"{symbol}", codexPath}}, "OpenPhysicsSandbox"] /; codexCommandQ[codexPath]];'
            )
        return (
            outer + f"With[{{{binding_list}}},\n"
            + f"With[{{codexArchiveSourceAllowedQ = {_ARCHIVE_SOURCE_ALLOWED}}},\n"
            # On 13.2 the first options lookup loads the catch-all archive
            # definition. Install the guard after that definition exists.
            + ("  Options[CreateArchive];\n" if "CreateArchive" in writes else "")
            + f"  Internal`InheritedBlock[{{{symbol_list}}},\n"
            f"    Unprotect[{symbol_list}];\n"
            f"    {guard_rules}\n"
            f"    Protect[{symbol_list}];\n"
            f"    {body}\n"
            "  ]\n"
            + ("]]]]" if writes else "]]]")
        )

    def _sandbox_read_deny_predicate(self) -> str:
        """The `codexReadDeniedQ` Function source: True for a path outside the
        trusted read roots.

        The outer With captures the temporary root and the user's paclet
        directory before user code runs. AbsoluteFileName resolves symlinks (a
        symlink inside a trusted root pointing outside cannot escape). A name
        it does not resolve is one the working directory does not hold, and the
        kernel's readers then look along `$Path`: FindFile gives the file they
        would read, and that file is the one checked. A name neither resolves
        denies (fail closed). A File[str]/URL[str] wrapper is unwrapped to its
        path; any other head (a real InputStream) names no path and passes
        through."""
        trusted_roots = ", ".join(self._trusted_read_root_literals())
        return (
            "Function[codexArg,\n"
            "      Module[{codexSpec, codexResolved},\n"
            "        codexSpec = Which[\n"
            "          StringQ[codexArg], codexArg,\n"
            "          MatchQ[codexArg, (File | URL)[_String]], First[codexArg],\n"
            "          True, $Failed\n"
            "        ];\n"
            "        If[codexSpec === $Failed, Return[False]];\n"
            '        If[StringStartsQ[codexSpec, "!"], Return[True]];\n'
            '        If[StringMatchQ[codexSpec, RegularExpression["^[A-Za-z][A-Za-z0-9+.-]*://"]], Return[True]];\n'
            "        codexResolved = Quiet[Check[AbsoluteFileName[codexSpec], $Failed]];\n"
            "        If[codexResolved === $Failed,\n"
            "          codexResolved = Quiet[Check[AbsoluteFileName[FindFile[codexSpec]], $Failed]]];\n"
            "        If[!StringQ[codexResolved], Return[True]];\n"
            f"        !AnyTrue[Join[{{{trusted_roots}}}, codexPacletRoots, codexTempRoots],\n"
            "          Function[codexRoot, codexResolved === codexRoot || StringStartsQ[codexResolved, codexRoot <> $PathnameSeparator]]]\n"
            "      ]\n"
            "    ]"
        )

    def _sandbox_write_deny_predicate(self) -> str:
        """Check each target against the supplied physical roots. Reject a raw
        parent component before expansion. Resolve the deepest existing
        ancestor and check its first missing child for a dangling link. Relative
        POSIX paths start at the physical current directory.
        Only output streams and the two named channels pass without a path.

        The condition must use kernel builtins throughout. Autoloading inside
        a DownValue condition can let the original builtin run before a refusal
        surfaces. The hermetic symbol pin and fresh-kernel tests cover this.
        """
        limit = _write_path_limit()

        def too_long(path: str) -> str:
            length = f"StringLength[{path}] >= {limit}"
            if sys.platform == "win32":
                return length + f' || Total[Map[If[# > 65535, 2, 1] &, ToCharacterCode[{path}, "Unicode"]]] >= {limit}'
            return f'{length} || Length[ToCharacterCode[{path}, "UTF-8"]] >= {limit}'

        relative = '!(StringStartsQ[codexSpec, "/"] || StringStartsQ[codexSpec, "~"])'
        if sys.platform == "win32":
            # Windows also has drive-relative and UNC paths. Let the kernel expand them.
            relative = "False"
        return (
            "Function[{codexArg, codexRoots},\n"
            "      AnyTrue[If[ListQ[codexArg], codexArg, {codexArg}],\n"
            "        Function[codexItem,\n"
            "          Module[{codexSpec, codexRelative, codexExpanded, codexParts, codexDepth, codexResolved, codexCwd, codexName},\n"
            "            codexSpec = Which[\n"
            "              StringQ[codexItem], codexItem,\n"
            "              MatchQ[codexItem, File[_String]], First[codexItem],\n"
            "              True, $Failed\n"
            "            ];\n"
            "            Which[\n"
            "              MatchQ[codexItem, _URL], True,\n"
            "              MatchQ[codexItem, OutputStream[__]], False,\n"
            "              codexSpec === $Failed, True,\n"
            '              codexItem === "stdout" || codexItem === "stderr", False,\n'
            f"              {too_long('codexSpec')}, True,\n"
            '              StringStartsQ[codexSpec, "!"], True,\n'
            '              StringMatchQ[codexSpec, RegularExpression["^[A-Za-z][A-Za-z0-9+.-]*://"]], True,\n'
            '              MemberQ[FileNameSplit[codexSpec], ".."], True,\n'
            "              True,\n"
            f"              codexRelative = {relative};\n"
            '              codexCwd = Quiet[Check[AbsoluteFileName["."], $Failed]];\n'
            "              codexParts = If[codexRelative,\n"
            '                Join[{codexCwd}, DeleteCases[FileNameSplit[codexSpec], "."]],\n'
            "                codexExpanded = Quiet[ExpandFileName[codexSpec]];\n"
            "                If[\n"
            f"                StringQ[codexExpanded] && !({too_long('codexExpanded')}),\n"
            "                FileNameSplit[codexExpanded], {}]];\n"
            '              If[codexSpec === "" || codexParts === {} || MemberQ[codexParts, $Failed | "." | ".."],\n'
            "                True,\n"
            "                codexDepth = Length[codexParts];\n"
            "                codexResolved = $Failed;\n"
            "                While[codexDepth > 0 && codexResolved === $Failed,\n"
            "                  codexResolved = If[codexRelative && codexDepth === 1, First[codexParts],\n"
            "                    Quiet[Check[AbsoluteFileName[FileNameJoin[Take[codexParts, codexDepth]]], $Failed]]];\n"
            "                  If[codexResolved === $Failed, codexDepth--]\n"
            "                ];\n"
            "                Which[\n"
            "                  codexResolved === $Failed, True,\n"
            "                  codexDepth < Length[codexParts] && (\n"
            "                    codexName = codexParts[[codexDepth + 1]];\n"
            # FileNames[name, dir] changes cwd and restores Directory[], which
            # can be stale in a deep directory. FileNames[name] stays in place.
            "                    Quiet[Check[Which[codexCwd === codexResolved, FileNames[codexName],\n"
            "                      codexCwd === Directory[], FileNames[codexName, codexResolved], True, $Failed], $Failed]] =!= {}), True,\n"
            "                  True,\n"
            "                  codexResolved = FileNameJoin[Join[{codexResolved}, Drop[codexParts, codexDepth]]];\n"
            "                  !AnyTrue[codexRoots,\n"
            "                    Function[codexRoot, codexResolved === codexRoot || StringStartsQ[codexResolved, codexRoot <> $PathnameSeparator]]]\n"
            "                ]\n"
            "              ]\n"
            "            ]\n"
            "          ]\n"
            "        ]\n"
            "      ]\n"
            "    ]"
        )

    def _sandbox_read_guard_rule(self, symbol: str) -> str:
        """A prepended DownValue that Throws when `symbol` is called on an untrusted
        path, and otherwise falls through to the inherited builtin. The pattern
        requires ≥1 argument (`codexFirst_`), so a zero-arg call falls through to the
        builtin's own argument error rather than the guard. `codexReadDeniedQ` is the
        `With`-captured predicate from `_sandbox_guarded_wrap` — inlined at parse
        time, not a runtime-redefinable global. The guard throws the symbol and
        the argument it refused, which the sandbox's `Catch` writes out."""
        return (
            f"PrependTo[DownValues[{symbol}],\n"
            f"      HoldPattern[{symbol}[codexFirst_, codexRest___]] :>\n"
            f'        Throw[{{"{symbol}", codexFirst}}, "OpenPhysicsSandbox"] /; codexReadDeniedQ[codexFirst]\n'
            "    ];"
        )

    def _sandbox_write_guard_rules(self, symbol: str) -> list[str]:
        """Guard the path arguments in their builtin positions. A path-less
        creator checks both current temporary settings against the captured root.
        """
        def throw(*refused: str) -> str:
            thrown = ", ".join([f'"{symbol}"', *refused])
            return f'Throw[{{{thrown}}}, "OpenPhysicsSandbox"]'

        if symbol == "CreateArchive":
            # ArchiveTools writes to a staging directory beside its output,
            # then commits the final (possibly generated) name with RenameFile.
            return [r'''PrependTo[DownValues[CreateArchive],
      HoldPattern[CreateArchive[source_, args___]] :>
        With[{rest = {args}},
          Throw[{"CreateArchive", source,
            If[rest === {} || MatchQ[First[rest], _Rule | {___Rule}], Directory[], First[rest]]},
            "OpenPhysicsSandbox"]] /; !TrueQ[Quiet[Check[
          Module[{rest = {args}, dest = Directory[]},
            If[rest =!= {} && !MatchQ[First[rest], _Rule | {___Rule}],
              dest = Replace[First[rest], File[p_String] :> p]; rest = Rest[rest]];
            AbsoluteFileName["."] === Directory[] && StringQ[dest] && dest =!= "" &&
              !codexWriteDeniedQ[dest] && !codexWriteDeniedQ[ExpandFileName[dest]] &&
              AllTrue[Flatten[rest], MatchQ[#,
                (CreateIntermediateDirectories | OverwriteTarget | CompressionLevel | "FollowSymlinks") -> _] &] &&
              codexArchiveSourceAllowedQ[source]
          ], False]]]
    ];''']
        if symbol in _WRITE_PATH_FIRST:
            condition = "codexWriteDeniedQ[codexFirst]"
            if symbol in _WRITES_EXPANDED_FROM_DIRECTORY:
                condition = "codexStaleDirectoryQ[codexFirst] || " + condition
            no_path = f"HoldPattern[{symbol}[]] :> {throw()}"
            if symbol in _TEMP_CREATORS:
                option = "(_Rule | _RuleDelayed | {(_Rule | _RuleDelayed) ...})"
                condition = (
                    f"!MatchQ[{{codexFirst, codexRest}}, {{{option} ...}}] && "
                    f"(MatchQ[codexFirst, {option}] || {condition})"
                )
                directory_bad = "codexTempDeniedQ[$TemporaryDirectory, True]"
                prefix_bad = "codexTempDeniedQ[$TemporaryPrefix, False]"
                refused = f"If[{directory_bad}, $TemporaryDirectory, $TemporaryPrefix]"
                bad = _wolfram_runtime.unsupported_character(self.paths.wolfram_runtime_dir)
                suffix = f"+{ord(bad):x}" if bad and self.config.effective_mode()[0] != "script" else ""
                setting = (f'OpenPhysicsCapture`setting[If[{directory_bad}, "directory{suffix}", '
                           f'"prefix{suffix}"]]')
                no_path = (
                    f"HoldPattern[{symbol}[{option} ...]] :> {throw(refused, setting)} /; "
                    f"({directory_bad} || {prefix_bad})"
                )
            rules = []
            if symbol == "Export" and self.config.effective_mode()[0] == "script":
                # TeX opens the destination before it requests temporary output.
                rules.append(
                    'PrependTo[DownValues[Export], HoldPattern[Export[p_, _, fmt___]] :> '
                    'Throw[{"Export", p}, "OpenPhysicsSandbox"] /; '
                    'With[{f = Replace[p, File[s_String] :> s]}, '
                    '(StringQ[f] && MatchQ[{fmt}, {} | {(_Rule | _RuleDelayed), ___}] && StringEndsQ[ToLowerCase[f], ".tex" | ".ltx"]) || '
                    '!FreeQ[{fmt}, "TeX" | "LaTeX" | "TeXFragment"]]];'
                )
            return rules + [
                f"PrependTo[DownValues[{symbol}],\n"
                f"      HoldPattern[{symbol}[codexFirst_, codexRest___]] :>\n"
                f"        {throw('codexFirst')} /; {condition}\n    ];",
                f"PrependTo[DownValues[{symbol}],\n      {no_path}\n    ];",
            ]
        if symbol in _WRITE_PATH_LAST:
            return [
                (
                    f"PrependTo[DownValues[{symbol}],\n"
                    f"      HoldPattern[{symbol}[codexInit___, codexLast_]] :>\n"
                    f"        {throw('codexLast')} /; codexWriteDeniedQ[codexLast]\n"
                    "    ];"
                )
            ]
        if symbol in _WRITE_SOURCE_TARGET:
            return [
                (
                    f"PrependTo[DownValues[{symbol}],\n"
                    f"      HoldPattern[{symbol}[codexSource_, codexTarget_, codexRest___]] :>\n"
                    f"        {throw('codexSource', 'codexTarget')} /; "
                    "(codexStaleDirectoryQ[{codexSource, codexTarget}] || "
                    "codexReadDeniedQ[codexSource] || codexWriteDeniedQ[codexTarget])\n"
                    "    ];"
                )
            ]
        if symbol == "RenameFile":
            return [
                (
                    "PrependTo[DownValues[RenameFile],\n"
                    "      HoldPattern[RenameFile[codexOld_, codexNew_, codexRest___]] :>\n"
                    f"        {throw('codexOld', 'codexNew')} /; (codexWriteDeniedQ[codexOld] || codexWriteDeniedQ[codexNew])\n"
                    "    ];"
                )
            ]
        raise ValueError(f"{symbol} has no write-guard rule shape")

    def _sandbox_thrower_binding(self, symbol: str) -> str:
        """A `Block` binding that rebinds `symbol` to an unconditional sandbox Throw."""
        return f'{symbol} = Function[Null, Throw["{symbol}", "OpenPhysicsSandbox"], HoldAllComplete]'

    def _trusted_read_roots(self) -> list[str]:
        return [str(root) for root in self.config.effective_library_dirs()]

    def _working_tree_roots(self) -> list[str]:
        """The project working trees: the write roots, and read roots too.

        The Calculator and Coder shared working directories live under
        `calculations/` and `code/`, their per-round record directories under
        `.openphysics/record/{calculations,code}/`. A `Stage` writes its object of
        record under one of these and a later run reads it back. The trees are
        project-relative paths, resolved here so the comparison matches what
        `AbsoluteFileName` returns in the kernel; a tree that does not exist yet
        is still listed, since a pooled kernel's guard is built before the run it
        serves and the trees are created by the brief that starts the work."""
        paths = self.paths
        return _dedupe_preserve_order(
            str(Path(os.path.realpath(tree)))
            for tree in (
                paths.calculations_dir,
                paths.code_dir,
                paths.record_calculations_dir,
                paths.record_code_dir,
            )
        )

    def _trusted_read_root_literals(self) -> list[str]:
        """The read guard's roots as WL source terms, the kernel's own trees first.

        The configured roots and the working trees are Python-side strings and go
        in as string literals. The Wolfram installation directory and the
        machine-wide base directory are spliced as the bare symbols
        `$InstallationDirectory` and `$BaseDirectory`, evaluated kernel-side when
        the guard is installed: the paths are properties of the kernel actually
        running the code, so resolving them here would pin a second source of
        truth and add a kernel round-trip to discover them. Reads under those two
        trees — the bundled packages, data files, and documentation an agent
        legitimately loads — are allowed without the user configuring anything.
        `$BaseDirectory` (`/usr/share/Wolfram` on Linux, `/Library/Wolfram` on
        macOS) is where a Linux install keeps `Documentation/`, which package
        loaders read (`Usage.m`, via `ReadList`) — FeynCalc does not load without
        it. `$UserBaseDirectory` is deliberately not a root: user-installed
        packages are what `trusted_library_dirs` names. Its paclet directory
        alone is readable (`codexPacletRoots` in `_sandbox_guarded_wrap`): the
        kernel's own exporters read the data files of paclets installed there.
        """
        return ["$InstallationDirectory", "$BaseDirectory"] + [
            _wl_string(root)
            for root in _dedupe_preserve_order(
                [*self._trusted_read_roots(), *self._working_tree_roots()]
            )
        ]

    def _write_root_literals(self) -> list[str]:
        """The fixed write roots. The kernel adds its own temporary directory."""
        return [_wl_string(root) for root in self._working_tree_roots()]

    def _wrap_with_library_path(
        self, code: str, libraries: list[TrustedLibrary]
    ) -> str:
        roots: list[str] = [str(root) for root in self.config.effective_library_dirs()]
        for library in libraries:
            library_root = Path(os.path.realpath(Path(library.path)))
            roots.append(str(library_root.parent))
        normalized = _dedupe_preserve_order(roots)
        if not normalized:
            return code
        literals = ", ".join(_wl_string(root) for root in normalized)
        return (
            f"Block[{{$Path = DeleteDuplicates[Join[{{{literals}}}, $Path]]}},\n"
            f"{code}\n"
            "]"
        )

    def _detect_entrypoint(self, library_root: Path) -> Path | None:
        kernel_init = library_root / "Kernel" / "init.m"
        if os.path.isfile(kernel_init):
            return kernel_init
        top_level_m = library_root / f"{library_root.name}.m"
        if os.path.isfile(top_level_m):
            return top_level_m
        top_level_wl = library_root / f"{library_root.name}.wl"
        if os.path.isfile(top_level_wl):
            return top_level_wl
        return None

    def _read_library_source(self, library_root: Path, entrypoint: Path | None) -> str:
        candidates: list[Path] = []
        if entrypoint is not None:
            candidates.append(entrypoint)
        candidates.extend(sorted(library_root.glob("*.m")))
        candidates.extend(sorted(library_root.glob("*.wl")))
        candidates.extend(sorted((library_root / "Kernel").glob("*.m")))
        chunks: list[str] = []
        seen: set[str] = set()
        for candidate in candidates:
            candidate = Path(os.path.realpath(candidate))
            candidate_str = str(candidate)
            if candidate_str in seen or not os.path.isfile(candidate):
                continue
            seen.add(candidate_str)
            try:
                chunks.append(candidate.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                continue
        return "\n".join(chunks)

    def _detect_bootstrap_var(
        self, library_root: Path, library_source: str
    ) -> str | None:
        if not library_source:
            return None
        candidate = f"${library_root.name}Path"
        return candidate if candidate in library_source else None

    def _build_library_record(
        self, library_root: Path, *, context: str | None = None
    ) -> TrustedLibrary:
        entrypoint = self._detect_entrypoint(library_root)
        library_source = self._read_library_source(library_root, entrypoint)
        bootstrap_var = self._detect_bootstrap_var(library_root, library_source)
        context_name = context or f"{library_root.name}`"
        library_root = Path(os.path.realpath(library_root))
        load_hint = (
            f"If[!ValueQ[{bootstrap_var}] || !StringQ[{bootstrap_var}], {bootstrap_var} = {_wl_string(str(library_root))}]; Needs[{_wl_string(context_name)}]"
            if bootstrap_var
            else f"Needs[{_wl_string(context_name)}]"
        )
        entrypoint_display = None
        if entrypoint is not None:
            entrypoint_display = str(
                Path(os.path.realpath(entrypoint)).relative_to(library_root)
            )
        return TrustedLibrary(
            kind="library",
            name=library_root.name,
            context=context_name,
            path=str(library_root),
            entrypoint=entrypoint_display,
            load_hint=load_hint,
            bootstrap_var=bootstrap_var,
            children=[],
        )

    def _discover_collection_children(
        self, collection_root: Path, passed_over: list[tuple[Path, OSError]] | None = None
    ) -> list[TrustedLibrary]:
        children: list[TrustedLibrary] = []
        for child_root in _child_folders(collection_root, passed_over):
            if self._detect_entrypoint(child_root) is None:
                continue
            children.append(
                self._build_library_record(
                    child_root,
                    context=f"{collection_root.name}`{child_root.name}`",
                )
            )
        return children

    def _discover_from_trusted_root(
        self, root: Path, passed_over: list[tuple[Path, OSError]] | None = None
    ) -> list[TrustedLibrary]:
        discovered: list[TrustedLibrary] = []
        if self._detect_entrypoint(root) is not None:
            return [self._build_library_record(root)]
        for entry in _child_folders(root, passed_over):
            if self._detect_entrypoint(entry) is not None:
                discovered.append(self._build_library_record(entry))
                continue
            children = self._discover_collection_children(entry, passed_over)
            if children:
                discovered.append(
                    TrustedLibrary(
                        kind="collection",
                        name=entry.name,
                        context=f"{entry.name}`",
                        path=str(Path(os.path.realpath(entry))),
                        entrypoint=None,
                        load_hint=None,
                        bootstrap_var=None,
                        children=children,
                    )
                )
        return discovered

    def _resolve_requested_libraries(
        self,
        requested: list[str] | None,
        discovered: list[TrustedLibrary],
    ) -> tuple[list[TrustedLibrary], str | None]:
        if requested is None:
            return [], None
        if not isinstance(requested, list):
            return [], "libraries must be a list of exact loadable contexts."

        registry: dict[str, TrustedLibrary] = {}
        collection_contexts: set[str] = set()
        for library in discovered:
            if library.kind == "collection" and library.context:
                collection_contexts.add(library.context)
                for child in library.children:
                    if child.context:
                        registry[child.context] = child
                continue
            if library.context:
                registry[library.context] = library

        selected: list[TrustedLibrary] = []
        seen: set[str] = set()
        for item in requested:
            if not isinstance(item, str) or not item.strip():
                return [], "libraries must be a list of exact loadable contexts."
            context = item.strip()
            if context in seen:
                continue
            if context in collection_contexts:
                return [], (
                    f"Library context {context!r} is a collection, not a loadable context. "
                    "Choose a child context from list_wolfram_libraries()."
                )
            library = registry.get(context)
            if library is None:
                return [], (
                    f"Unknown library context: {context!r}. "
                    "Use an exact loadable context from list_wolfram_libraries()."
                )
            seen.add(context)
            selected.append(library)
        return selected, None

    def _build_preload_statements(self, libraries: list[TrustedLibrary]) -> list[str]:
        statements: list[str] = []
        for library in libraries:
            if library.load_hint:
                statements.append(library.load_hint)
        return statements

    def _ram_limit_bytes(self) -> int:
        return max(int(self.config.ram_limit_mb or 0), 0) * 1024 * 1024

    async def _cancel_memory_watch(
        self, task: asyncio.Task[MemoryWatchResult] | None
    ) -> None:
        """Cancel a watch that is still running. A watch that has ended with an
        exception is read here and its failure logged once; the call goes on
        as it does."""
        if task is None:
            return
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            return
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            self._logger().degraded(
                "warning",
                "capability.mathematica",
                "capability_execution_failed",
                "The memory watch of a compute call failed; the call ran without its RAM limit.",
                context={
                    "backend": self.name,
                    "failure_kind": "memory_watch",
                    "exception_type": type(error).__name__,
                    "exception": str(error),
                },
                dedupe_key={"backend": self.name, "event": "memory_watch_failed"},
            )

    def _ram_limit_warning(self, result: MemoryWatchResult) -> str:
        return (
            "RAM limit exceeded: "
            f"configured {self.config.ram_limit_mb} MiB, "
            f"observed {self._bytes_to_mib(result.observed_bytes):.1f} MiB "
            "RSS across process tree."
        )

    def _bytes_to_mib(self, value: int) -> float:
        return value / (1024 * 1024)

    def _logger(self) -> ProjectLogger:
        if self.logger is None:
            self.logger = ProjectLogger(self.paths, process="daemon")
        return self.logger


class MathematicaCapability(CapabilityPlugin):
    """Built-in Mathematica capability wrapper."""

    definition = CapabilityDefinition(
        capability_id="mathematica",
        display_name="Mathematica",
        description="Evaluate Wolfram Language expressions and scripts via your local WolframScript.",
        tool_surface=(
            CapabilityTool(
                name="evaluate_wolfram",
                description="Evaluate a Wolfram Language expression.",
                surface="mcp",
            ),
            CapabilityTool(
                name="run_wolfram_script",
                description="Execute a Wolfram Language script.",
                surface="mcp",
            ),
            CapabilityTool(
                name="list_wolfram_libraries",
                description="List trusted Wolfram Language libraries.",
                surface="mcp",
            ),
        ),
        instruction_blocks=(
            CapabilityInstructionBlock(
                block_id="capability.mathematica.compute_guidance",
                title="Mathematica Compute Guidance",
                summary="Use small targeted Wolfram calls and keep stored results provenance-rich.",
            ),
        ),
        provider_constraints=(
            "Requires local wolframscript availability on the machine running OpenPhysics.",
        ),
        override=CapabilityOverrideDescriptor(
            path_key="wolframscript_path",
            command_key="wolframscript_command",
            binary_label="wolframscript binary",
        ),
    )

    def __init__(
        self,
        paths: ProjectPaths,
        config: MathematicaConfig | None = None,
        *,
        store: Any | None = None,
        logger: ProjectLogger | None = None,
    ) -> None:
        # A capability object is built at a process's start and again after a
        # settings write the process sees: an identification that failed, and
        # that neither an evaluation through the route nor, in the engine, an
        # MCP server's record has supplied since, is tried again from here on.
        forget_unidentified_kernel_routes()
        self.paths = paths
        # Live config (read per access), matching WolframScriptBackend. Pass the
        # override (not a snapshot) to the backend so both read the same live value.
        self._config_override = config
        self.logger = logger or ProjectLogger(paths, process="daemon")
        self.store = store
        self.backend = WolframScriptBackend(paths, config, store=store, logger=self.logger)
        self._persisted_license = PersistedLicenseVerdict(
            store, self.definition.capability_id
        )

    @property
    def config(self) -> MathematicaConfig:
        return self._config_override or MathematicaConfig.from_project(self.paths)

    def enabled(self) -> bool:
        return self.config.enabled

    def disabled_readiness_checks(self) -> list[ReadyCheck]:
        return [
            ReadyCheck(
                id="capability_mathematica_disabled",
                label="Mathematica",
                status="ready",
                message="Mathematica capability is disabled for this project.",
            )
        ]

    @staticmethod
    def _executable_check(
        resolved_executable: str | None, named: NamedExecutable | None = None
    ) -> ReadyCheck:
        """The ``capability_mathematica_executable`` row for a resolved launcher,
        and ``named``, the value the launcher's lookup was handed."""
        return host_executable_check(
            check_id="capability_mathematica_executable",
            label="Mathematica executable",
            name="wolframscript",
            resolved=resolved_executable,
            install_hint=(
                "Set a binary path or routing command in "
                "Settings → Capabilities, or install WolframScript."
            ),
            named=named,
        )

    def host_screening_checks(self) -> list[ReadyCheck]:
        """The executable row alone, from the configured launcher.

        Every other row is ``warning`` at worst, and the kernel row starts a
        kernel to identify it; the launcher the route selection starts from
        resolves without one, and a route exists exactly where it does."""
        config = replace(self.config, _project_root=self.paths.root)
        launcher = _route_inputs(config).launcher_command
        return [
            self._executable_check(
                launcher[0] if launcher is not None else None, _named_launcher(config)
            )
        ]

    def host_readiness_checks(self) -> list[ReadyCheck]:
        mode, mode_warning = self.config.effective_mode()

        route = self.backend._selected_route()
        if route is not None and route.identity is None:
            self._log_probe_failures(getattr(route, "probe_failures", ()) or ())
        # After the probe's failures are logged, so that a process that takes
        # the identity from the record has logged what its own probe met.
        route = self._kernel_identity_record(route)
        resolved_executable = route.command[0] if route is not None else None
        checks: list[ReadyCheck] = []
        config = replace(self.config, _project_root=self.paths.root)
        checks.append(self._executable_check(resolved_executable, _named_launcher(config)))
        if route is not None:
            identity = route.identity
            if identity is None:
                # The executable check above is the confident host-absence
                # gate; this is a degraded observation, not proof that no
                # kernel exists. Where the probe recorded what failed, the row
                # names it; a failure without a record keeps the general text.
                failure = getattr(route, "probe_failure", None)
                if failure is not None:
                    message = (
                        "WolframScript is available, but OpenPhysics could not "
                        f"identify its active kernel: {failure.reason()}. The "
                        "selected route remains available; calls will report "
                        "their native result."
                    )
                else:
                    message = (
                        "WolframScript is available, but OpenPhysics could not "
                        "identify its active kernel during the bounded readiness "
                        "probe. The selected route remains available; calls will "
                        "report their native result."
                    )
                checks.append(
                    ReadyCheck(
                        id="capability_mathematica_kernel",
                        label="Mathematica kernel",
                        status="warning",
                        message=message,
                    )
                )
            else:
                self._log_probe_recovered(_route_identity_source(route))
                version = (
                    _kernel_version_from_identity(identity) or "an unknown version"
                )
                fallback_note = (
                    " through automatic local-kernel fallback"
                    if route.fallback_used
                    else ""
                )
                checks.append(
                    ReadyCheck(
                        id="capability_mathematica_kernel",
                        label="Mathematica kernel",
                        status="ready",
                        message=f"Using Wolfram kernel {version}{fallback_note}.",
                    )
                )
        # The install resolves but the last call could not be licensed. Reported
        # ``warning``, which leaves the capability available and degraded: the
        # host dependency is present, and the verdict expires on its own so the
        # first call past the TTL window re-checks it. ``license_health`` reads
        # the persisted record where this process ran no kernel itself, so the
        # row reaches the user's dashboard and not only the agent.
        license_health = self.license_health()
        if license_health.get("status") == "license_error":
            detail = str(license_health.get("detail") or "").strip()
            checks.append(
                ReadyCheck(
                    id="capability_mathematica_license",
                    label="Mathematica license",
                    status="warning",
                    # User- and agent-facing readiness
                    # message. Mathematica-only, so it may name the behaviour a
                    # standing verdict now has: calls are still attempted.
                    message=(
                        "Wolfram is installed but not licensed on this machine: "
                        f"{detail} Activate the installation; calls keep being "
                        "attempted, so this clears on the first one that succeeds."
                    ),
                )
            )

        if mode_warning:
            checks.append(
                ReadyCheck(
                    id="capability_mathematica_operating_mode",
                    label="Mathematica operating mode",
                    status="warning",
                    message=mode_warning,
                )
            )

        missing_dirs: list[str] = []
        not_inspected: dict[str, str] = {}
        for entry in self.config.trusted_library_dirs or []:
            path = expand_user(entry)
            found = path_kind(path)
            if found.error is not None:
                not_inspected[entry] = inspection_reason(found.error)
            elif not found.is_dir:
                missing_dirs.append(entry)
            else:
                reason = self._unlisted_reason(path)
                if reason is not None:
                    not_inspected[entry] = reason
        if missing_dirs or not_inspected:
            checks.append(
                ReadyCheck(
                    id="capability_mathematica_libraries",
                    label="Mathematica libraries",
                    status="warning",
                    message=trusted_library_dirs_message(missing_dirs, not_inspected),
                )
            )
        else:
            checks.append(
                ReadyCheck(
                    id="capability_mathematica_libraries",
                    label="Mathematica libraries",
                    status="ready",
                    message="Trusted library directories are available.",
                )
            )

        if not self.config.sandbox_enabled:
            checks.append(
                ReadyCheck(
                    id="capability_mathematica_sandbox",
                    label="Mathematica sandbox",
                    status="warning",
                    message="Sandbox mode is disabled; Wolfram evaluations may reach filesystem, process, or network functions.",
                )
            )
        elif mode == "script":
            checks.append(
                ReadyCheck(
                    id="capability_mathematica_sandbox",
                    label="Mathematica sandbox",
                    status="warning",
                    message="Sandbox wrapping is applied to the code, but enforcement is delegated to the custom command.",
                )
            )
        else:
            checks.append(
                ReadyCheck(
                    id="capability_mathematica_sandbox",
                    label="Mathematica sandbox",
                    status="ready",
                    message="Sandbox mode is enabled.",
                )
            )
        return checks

    def _unlisted_reason(self, directory: Path) -> str | None:
        """Why the trusted ``directory`` could not be listed, or ``None`` where
        it was, or is itself a library, which its entry file names without a
        listing."""
        root = Path(os.path.realpath(directory))
        if self.backend._detect_entrypoint(root) is not None:
            return None
        passed_over: list[tuple[Path, OSError]] = []
        directory_entries(root, passed_over)
        return inspection_reason(passed_over[0][1]) if passed_over else None

    async def evaluate(
        self,
        expression: str,
        *,
        output_form: str = "plain",
        sandbox: bool | None = None,
        libraries: list[str] | None = None,
        timeout: float | None = None,
    ) -> ComputeResult:
        return await self.backend.evaluate(
            expression,
            output_form=output_form,
            sandbox=sandbox,
            libraries=libraries,
            timeout=timeout,
        )

    async def run_script(
        self,
        script_path: str | Path,
        *,
        output_form: str = "plain",
        sandbox: bool | None = None,
        timeout: float | None = None,
    ) -> ComputeResult:
        return await self.backend.run_script(
            script_path, output_form=output_form, sandbox=sandbox, timeout=timeout
        )

    async def list_libraries(
        self, *, force_refresh: bool = False
    ) -> list[TrustedLibrary]:
        return await self.backend.list_libraries(force_refresh=force_refresh)

    def license_health(self) -> dict[str, Any]:
        """``{"status", "detail", "checked_at"}`` for this install's Wolfram
        license, where ``status`` is ``"ok"``, ``"license_error"`` or
        ``"unknown"``. Read-only: the verdict is a by-product of calls that ran,
        so reading it never launches a kernel.

        This process's own verdict answers where there is one. Where there is
        not — the daemon, which serves the inbox and the readiness rows but
        never runs a kernel — the answer is the record the compute process
        persisted, under the same TTL."""
        health = self.backend.license_health()
        if health.get("status") != "unknown":
            return health
        return self._persisted_license.health() or health

    async def drain_kernel_pool(self) -> None:
        """Kill the kernels held waiting by
        ``capabilities.mathematica.kernel_pool``. For a host shutting the
        capability down; the pool also drains itself when a license failure makes
        further kernels pointless."""
        await self.backend.drain_kernel_pool()

    def prewarm_kernel_pool(self) -> None:
        """Start the kernels ``capabilities.mathematica.kernel_pool.always_on``
        asks to have standing before the first call. No-op unless the pool is
        both enabled and always-on. Called from the process that serves
        evaluations, on the loop that will serve them."""
        self.backend.prewarm_kernel_pool()

    def _kernel_identity_record(self, route: Any) -> Any:
        """The kernel's identity across the two processes, at a readiness
        computation: an MCP process writes the identity its store holds for
        the route as the record the engine reads, where the record the
        database holds is not that entry's
        (:meth:`WolframScriptBackend._record_kernel_identity`); every other
        process reads that record. The route the row is built from is
        answered: after a read, the store's entry's for the route's signature,
        where the store holds one.

        A record whose route settings are the route's own gives the store's
        entry its identity where the entry holds no readable version, or where
        the record was identified later than the entry and reads another
        version (:func:`_replace_route_identity`, as a ``record``). A record
        that cannot be read, is misshapen or belongs to other route settings
        is left alone. Never raises."""
        signature = getattr(route, "signature", None)
        if getattr(self.logger, "process", None) == "mcp":
            self.backend._record_kernel_identity(signature)
            return route
        store = self.store
        if signature is None or store is None:
            return route
        try:
            record = store.get_state_value(kernel_identity_state_key(self.backend.name))
        except Exception:  # noqa: BLE001 — a missing record is not an error
            return route
        taken = _kernel_identity_from_record(record, _route_settings(signature))
        if taken is None:
            return route
        identity, version, identified_at = taken
        replaced = _replace_route_identity(
            signature,
            identity,
            version,
            source="record",
            identified_at=identified_at,
            only_if_later=True,
        )
        return replaced if replaced is not None else route

    @staticmethod
    def _probe_dedupe_key(kind: str) -> dict[str, str]:
        return {
            "event": "capability_probe_failed",
            "capability_id": "mathematica",
            "kind": kind,
        }

    def _log_probe_failures(self, failures: Iterable[Any]) -> None:
        """One ``capability_probe_failed`` warning per kind of failure, held
        until an identity is read, with every recorded probe in its context.

        Only for an enabled capability, in a project that exists: the host
        snapshot probes a disabled capability as well, and a folder not yet set
        up is screened too, where a log line would create ``.openphysics/``."""
        failures = list(failures)
        if not failures or not self.paths.exists() or not self.enabled():
            return
        records = [failure.to_context() for failure in failures]
        for kind in dict.fromkeys(failure.kind for failure in failures):
            self._logger().degraded(
                "warning",
                "capability.mathematica",
                "capability_probe_failed",
                "The Mathematica kernel identity probe failed.",
                context={
                    "capability_id": "mathematica",
                    "backend": self.backend.name,
                    "kind": kind,
                    "records": records,
                },
                dedupe_key=self._probe_dedupe_key(kind),
            )

    def _log_probe_recovered(self, source: str) -> None:
        """``capability_probe_recovered`` for each kind of failure logged
        before, now that the route has an identity, with ``source``, how it
        was taken (:class:`_SubstitutionRouteCacheEntry`); for an enabled
        capability, in a project that exists, as the failures are."""
        if not self.paths.exists() or not self.enabled():
            return
        for kind in _KERNEL_PROBE_FAILURE_KINDS:
            self._logger().recovered(
                "capability.mathematica",
                "capability_probe_recovered",
                "The Mathematica kernel is identified again.",
                context={
                    "capability_id": "mathematica",
                    "backend": self.backend.name,
                    "kind": kind,
                    "source": source,
                },
                dedupe_key=self._probe_dedupe_key(kind),
            )

    def _logger(self) -> ProjectLogger:
        if self.logger is None:
            self.logger = ProjectLogger(self.paths, process="daemon")
        return self.logger


# ----------------------------------- substitution-source surface (skill compose)


def list_libraries() -> list[dict[str, Any]]:
    """Return a structured listing of Mathematica trusted libraries.

    Synchronous entry point used by the skill compositor's substitution
    machinery. Returns the libraries discoverable from the bare-default
    ``MathematicaConfig`` (i.e. an empty ``trusted_library_dirs``)
    using the same scan logic the runtime backend uses. Compose
    runs without an attached project so project-config-supplied roots
    are not consulted here; once the user configures explicit roots, the
    backend-bound ``list_libraries`` method on ``WolframScriptBackend``
    surfaces them. Returns a flat list of dicts so downstream formatters
    do not need to know about the nested ``TrustedLibrary`` shape.
    """
    config = MathematicaConfig()
    config.trusted_library_dirs = []
    backend = WolframScriptBackend(
        paths=ProjectPaths(root=detect_platform_profile().home),
        config=config,
    )
    rows: list[dict[str, Any]] = []
    for root in config.effective_library_dirs():
        for record in backend._discover_from_trusted_root(root):
            rows.extend(_flatten_library(record))
    rows.sort(key=lambda row: row["id"])
    return rows


def _flatten_library(record: TrustedLibrary) -> list[dict[str, Any]]:
    if record.kind == "collection":
        rows: list[dict[str, Any]] = []
        for child in record.children:
            rows.extend(_flatten_library(child))
        return rows
    return [
        {
            "id": (record.context or record.name).rstrip("`"),
            "display_name": record.name,
            "context": record.context or "",
            "path": record.path,
            "entrypoint": record.entrypoint,
        }
    ]


def format_libraries_for_skill(rows: list[dict[str, Any]]) -> str:
    """Deterministic markdown bullet list for the ``{{mathematica:libraries}}`` token."""
    if not rows:
        return "_No trusted Mathematica libraries discovered on this machine._"
    lines: list[str] = []
    for row in sorted(rows, key=lambda r: r["id"]):
        context = row.get("context") or ""
        suffix = f" — context `{context}`" if context else ""
        lines.append(f"- **{row['display_name']}**{suffix}")
    return "\n".join(lines)


_VERSION_NUMBER_RE = re.compile(r"\d+(?:\.\d+)+", re.ASCII)


def _parse_wolfram_version(raw: str) -> str | None:
    """Extract a dotted-numeric version (e.g. ``14.0.0``) from the banner."""
    match = _VERSION_NUMBER_RE.search(raw)
    return match.group(0) if match else None


def _kernel_identity_from_output(output: str) -> dict[str, Any] | None:
    """Read the marker-framed kernel identity without trusting launcher chatter.

    WolframScript can print notices before or after the kernel's output.  A
    bare version-like token from that text might be the launcher's own 1.x
    version, so only the JSON emitted by ``_KERNEL_IDENTITY_PROBE`` is trusted.
    """

    decoder = json.JSONDecoder()
    search_from = 0
    while True:
        marker_index = output.find(_KERNEL_IDENTITY_MARKER, search_from)
        if marker_index == -1:
            return None
        search_from = marker_index + len(_KERNEL_IDENTITY_MARKER)
        encoded = output[search_from:].lstrip()
        try:
            payload, _ = decoder.raw_decode(encoded)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue

        version = payload.get("version")
        version_number = payload.get("version_number")
        release_number = payload.get("release_number")
        system_id = payload.get("system_id")
        kernel_command_path = payload.get("kernel_command_path")
        if not all(
            isinstance(value, str) and value
            for value in (version, system_id, kernel_command_path)
        ):
            continue
        if isinstance(version_number, bool) or not isinstance(
            version_number, (int, float, str)
        ):
            continue
        if isinstance(release_number, bool) or not isinstance(
            release_number, (int, float, str)
        ):
            continue
        return {
            "raw": version,
            "version_number": version_number,
            "release_number": release_number,
            "system_id": system_id,
            "kernel_command_path": kernel_command_path,
        }


def _release_component(value: int | float | str) -> str | None:
    """Return a non-negative integral Wolfram release number as text."""

    if isinstance(value, int):
        return str(value) if value >= 0 else None
    if isinstance(value, float):
        if not value.is_integer() or value < 0:
            return None
        return str(int(value))
    if re.fullmatch(r"\d+", value, re.ASCII):
        return value
    return None


def _version_number_text(value: int | float | str) -> str | None:
    """Normalize ``$VersionNumber`` without accidentally consuming chatter."""

    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(value)
    if re.fullmatch(r"\d+(?:\.\d+)*", value, re.ASCII):
        return value
    return None


def _kernel_version_from_identity(identity: dict[str, Any]) -> str | None:
    """Prefer ``$Version`` and complete it from the numeric/release fields."""

    version = _parse_wolfram_version(identity["raw"])
    if version is None:
        version = _version_number_text(identity["version_number"])
    if version is None:
        return None
    release = _release_component(identity["release_number"])
    if release is not None and len(version.split(".")) < 3:
        return f"{version}.{release}"
    return version


#: The keys of the kernel's identity, as the identity probe reads it
#: (:func:`_kernel_identity_from_output`).
_KERNEL_IDENTITY_KEYS = (
    "raw",
    "version_number",
    "release_number",
    "system_id",
    "kernel_command_path",
)
#: Each key of the end payload that carries one of the identity's values, with
#: the identity's key for it.
_PAYLOAD_IDENTITY_KEYS = (
    ("kernelVersion", "raw"),
    ("kernelVersionNumber", "version_number"),
    ("kernelReleaseNumber", "release_number"),
    ("kernelSystemId", "system_id"),
    ("kernelCommand", "kernel_command_path"),
)
#: The characters of one identity value that are kept.
_KERNEL_IDENTITY_VALUE_CHARS = 512
#: The longest version an identity may read as.
_KERNEL_VERSION_CHARS = 32


def _shaped_kernel_identity(
    values: Any,
) -> tuple[dict[str, str], str] | None:
    """An identity, and the version read from it, from the five values under
    the identity's keys (:data:`_KERNEL_IDENTITY_KEYS`); ``None`` where they
    are no identity. Never raises.

    Each value is text, a number written as text, or empty where it is
    missing or of any other kind. A number's text that ends in a dot is
    completed with ``0`` (``14.`` reads ``14.0``), and every value is cut at
    :data:`_KERNEL_IDENTITY_VALUE_CHARS` characters. The values are an
    identity where :func:`_kernel_version_from_identity` reads a version of at
    most :data:`_KERNEL_VERSION_CHARS` characters from them."""

    if not isinstance(values, Mapping):
        return None
    identity: dict[str, str] = {}
    for key in _KERNEL_IDENTITY_KEYS:
        try:
            value = values.get(key)
        except Exception:  # noqa: BLE001 — a mapping that cannot be read is no identity
            return None
        text = ""
        if isinstance(value, str):
            text = value[:_KERNEL_IDENTITY_VALUE_CHARS]
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            # An integer of more digits than the interpreter writes as text
            # raises; it reads as empty.
            with suppress(ValueError):
                text = str(value)[:_KERNEL_IDENTITY_VALUE_CHARS]
        if key in ("version_number", "release_number") and text.endswith("."):
            text = f"{text}0"[:_KERNEL_IDENTITY_VALUE_CHARS]
        identity[key] = text
    version = _kernel_version_from_identity(identity)
    if version is None or len(version) > _KERNEL_VERSION_CHARS:
        return None
    return identity, version


def _kernel_identity_from_payload(
    payload: Mapping[str, str],
) -> tuple[dict[str, str], str] | None:
    """The kernel's identity an end payload carries, and its version
    (:func:`_shaped_kernel_identity`); ``None`` where it carries none."""

    return _shaped_kernel_identity(
        {key: payload.get(payload_key) for payload_key, key in _PAYLOAD_IDENTITY_KEYS}
    )


#: A time as :func:`openphysics.common.utc_now` writes one.
_UTC_TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", re.ASCII)


def _utc_time_text(value: Any) -> str | None:
    """``value`` where it is a time as :func:`openphysics.common.utc_now`
    writes one, ``None`` otherwise. Never raises."""

    if not isinstance(value, str) or _UTC_TIME_RE.fullmatch(value) is None:
        return None
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    return value


def _kernel_identity_from_record(
    record: Any, route_settings: Mapping[str, Any] | None
) -> tuple[dict[str, str], str, str] | None:
    """The identity, its version and when it was identified, from the record
    of a kernel's identity an MCP server wrote
    (:meth:`WolframScriptBackend._record_kernel_identity`), where the record
    belongs to ``route_settings`` (:func:`_route_settings`). The identity is
    shaped as a payload's is (:func:`_shaped_kernel_identity`); a record of
    other route settings, one whose time is no time as ``utc_now`` writes one,
    and one of any other shape are no identity. Never raises."""

    try:
        if not isinstance(record, Mapping) or route_settings is None:
            return None
        if record.get("route_settings") != dict(route_settings):
            return None
        identified_at = _utc_time_text(record.get("identified_at"))
        if identified_at is None:
            return None
        shaped = _shaped_kernel_identity(record.get("identity"))
    except Exception:  # noqa: BLE001 — a record that cannot be read is none
        return None
    if shaped is None:
        return None
    identity, version = shaped
    return identity, version, identified_at


def _hermetic_identity_stub() -> Any:
    """The kernel identity the hermetic test harness injects, if it is active.

    Returns :data:`_NO_IDENTITY_STUB` when no injection applies, so the caller
    runs its ordinary probe; ``None`` when the harness asks for a failing probe;
    otherwise the parsed identity.

    Two variables, because a payload alone must never fabricate data:
    ``OPENPHYSICS_TEST_HERMETIC=1`` declares that this process tree runs under
    the test harness, and only then is
    ``OPENPHYSICS_TEST_MATHEMATICA_IDENTITY`` read. Its value is either the
    literal ``fail`` or the probe's own JSON identity payload, which is fed
    through the production parser so an injected identity is exactly as
    well-formed as a real one. The seam exists because the CLI-driven install
    tests spawn a real ``openphysics`` process: the in-process compute probe
    stub cannot cross that boundary, and a marginal real probe makes two runs
    compose different bytes.
    """
    if os.environ.get("OPENPHYSICS_TEST_HERMETIC") != "1":
        return _NO_IDENTITY_STUB
    payload = os.environ.get("OPENPHYSICS_TEST_MATHEMATICA_IDENTITY")
    if payload is None:
        return _NO_IDENTITY_STUB
    if payload.strip() == "fail":
        return None
    identity = _kernel_identity_from_output(_KERNEL_IDENTITY_MARKER + payload)
    if identity is None:
        warnings.warn(
            "OPENPHYSICS_TEST_MATHEMATICA_IDENTITY is neither 'fail' nor a "
            "well-formed kernel identity payload; treating the probe as failed.",
            RuntimeWarning,
            stacklevel=2,
        )
    return identity


def _probe_kernel_identity(
    command: tuple[str, ...],
    *,
    timeout_s: float = _KERNEL_IDENTITY_TIMEOUT_S,
    deadline: float | None = None,
) -> dict[str, Any] | None:
    """Run the bounded identity probe: the identity, or ``None`` where it fails.

    A failure of the probe itself also leaves a :class:`_KernelProbeFailure`
    for the resolver on this thread (:func:`_take_kernel_probe_failure`); the
    hermetic seam's failure leaves none. Neither the launcher's output nor an
    error reaches the caller in any other form."""

    stub = _hermetic_identity_stub()
    if stub is not _NO_IDENTITY_STUB:
        return stub
    try:
        completed = _compute_children.run(
            [*command, "-code", _KERNEL_IDENTITY_PROBE],
            timeout=timeout_s,
            grace_seconds=_POOL_STOP_GRACE_S,
            env=mathematica_child_environment(),
            deadline=deadline,
        )
    except subprocess.TimeoutExpired as exc:
        _record_kernel_probe_failure(
            _KernelProbeFailure(
                kind="timeout",
                command=tuple(command),
                timeout_s=float(timeout_s),
                head=_probe_output_head(exc.stdout, exc.stderr),
            )
        )
        return None
    except _compute_children.ComputeChildrenClosing:
        return None
    except OSError as exc:
        _record_kernel_probe_failure(
            _KernelProbeFailure(
                kind="spawn",
                command=tuple(command),
                error=str(exc),
                system_message=exc.strerror or type(exc).__name__,
            )
        )
        return None
    if completed.returncode != 0:
        _record_kernel_probe_failure(
            _KernelProbeFailure(
                kind="exit",
                command=tuple(command),
                exit_code=completed.returncode,
                head=_probe_output_head(completed.stdout, completed.stderr),
            )
        )
        return None
    stdout = completed.stdout
    identity = (
        _kernel_identity_from_output(stdout) if isinstance(stdout, str) else None
    )
    if identity is None:
        _record_kernel_probe_failure(
            _KernelProbeFailure(
                kind="output",
                command=tuple(command),
                head=_probe_output_head(stdout, completed.stderr),
            )
        )
    return identity


def get_version(
    context: Any = None, *, config: MathematicaConfig | None = None
) -> dict[str, Any] | None:
    """Substitution source callable for ``{{mathematica:version}}``.

    Resolves the compose context's project settings (unless an explicit
    ``config`` is injected), then reads the identity of the route evaluations
    use from the process's store, which starts one short-lived kernel where
    the route's signature has no entry yet; the identity is that probe's, an
    evaluation's through the route, or, in a process that does not evaluate,
    the one an MCP server recorded.  This deliberately does *not* use
    ``wolframscript --version``: that reports the launcher version rather than
    the selected kernel.  ``None`` is returned for a disabled capability or an
    unavailable launcher, and where the probe timed out, exited with an
    activation or other failure, or wrote malformed identity output, until an
    evaluation through the route reports its kernel or, in a process that does
    not evaluate, a readiness computation takes an MCP server's record.

    ``config`` remains keyword-only so tests and internal callers can exercise
    a particular route without manufacturing a compose context.
    """
    resolved_config = config or _config_from_context(context)
    if not resolved_config.enabled:
        return None
    project_root = getattr(getattr(context, "paths", None), "root", None)
    route = _resolve_substitution_route(replace(resolved_config, _project_root=project_root))
    if route is None or route.identity is None:
        return None
    identity = route.identity
    version = _kernel_version_from_identity(identity)
    if version is None:
        return None
    return {
        "version": version,
        **identity,
        "fallback_used": route.fallback_used,
    }


def held_kernel_version(capabilities: Any, *, project_root: Path | None = None) -> str | None:
    """The kernel's version the process's store holds for the Mathematica
    configuration of a project's ``capabilities`` settings block: the version
    of the completed entry for its signature, which :func:`get_version` reads
    for the same block.

    ``None`` for a capability that is not enabled, a block the configuration
    cannot be built from, a signature that cannot be computed, a signature with
    no completed entry, and an entry with no readable version. Starts no probe,
    waits for no resolution in progress and never raises."""

    try:
        config = MathematicaConfig.from_capabilities(capabilities)
        if not config.enabled:
            return None
        signature = _route_inputs(replace(config, _project_root=project_root)).signature
        with _SUBSTITUTION_ROUTE_CACHE_LOCK:
            entry = _SUBSTITUTION_ROUTE_COMPLETED.get(signature)
    except Exception:  # noqa: BLE001 — an input of a digest, which never fails
        return None
    return entry.version if entry is not None else None


def format_version_for_skill(payload: dict[str, Any] | None) -> str:
    """Formatter for ``{{mathematica:version}}`` — the bare version string, or
    ``(version unknown)`` where none was read."""
    if not payload:
        return "(version unknown)"
    version = payload.get("version")
    if not isinstance(version, str) or not version:
        return "(version unknown)"
    return version

def get_timeout_seconds(context: Any = None) -> int | None:
    """Substitution source for ``{{mathematica:timeout}}``.

    The per-call bound (``capabilities.mathematica.timeout_seconds``) for the
    compose context's project settings; ``None`` when the bound is removed.
    """
    return _config_from_context(context).timeout_seconds


def format_timeout_for_skill(value: Any) -> str:
    """Formatter for ``{{mathematica:timeout}}`` — ``"60 s"``, or ``"none"``."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return "none"
    return f"{value} s"

