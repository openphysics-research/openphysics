"""Start decisions against test-owned records and children.

Guards from the first round: healthy attach and deliberate replacement, upgrade's
compose suppression, missing records, unrelated/foreign owners, non-serving
modes, accepted module spellings, and zombies. The generation and deadline
tests guard against regressing the first round while the shutdown wait changes.
"""

import json
import os
import shlex
import signal
import subprocess
import sys
import time
from contextlib import ExitStack
from types import SimpleNamespace

import psutil
import pytest

from openphysics import cli, cli_client, daemon_runtime as runtime
from openphysics.common import utc_now
from openphysics.mcp import _schema_migration as migration
from openphysics.project import ProjectPaths
from tests.unit.daemon.engine_stand_ins import (
    closed_port, engine, listening, respond, stand_in_engine, stand_in_process,
)


@pytest.fixture
def paths(tmp_path):
    project = ProjectPaths(tmp_path / "project with spaces")
    project.daemon_path.parent.mkdir(parents=True)
    return project


def publish(paths, child, port, **fields):
    record = dict(pid=child.pid, port=port, host="127.0.0.1",
                  project_root=str(paths.root), started_at=utc_now(), token="test-token")
    record.update(fields)
    paths.daemon_path.write_text(json.dumps(record))
    return record


class Started(Exception):
    """The next operation would have started an engine."""


@pytest.fixture
def starts(monkeypatch):
    def record(*args, **kwargs):
        raise Started(kwargs.get("env") or {})

    monkeypatch.setattr(cli_client, "_spawn_transient_daemon", record)
    monkeypatch.setattr(cli, "run_daemon", record)
    # The explicit commands use subprocess.Popen. Install that double only
    # after the owned process has started.
    monkeypatch.setattr(cli_client, "LOOKUP_TIMEOUT_SECONDS", 0.12)
    return record


def command(name, paths):
    root = str(paths.root)
    if name == "init":
        return cli.main(["init", root])
    if name == "call":
        return cli.main(["call", "GET", "/check", "--project-root", root])
    return cli.main([name, "--project-root", root])


@pytest.mark.parametrize("name", ["call", "init", "upgrade", "daemon"])
@pytest.mark.parametrize("case", [
    "absent", "answers", "unrelated", "refused", "unclear", "foreign", "port-zero",
    "off-loopback", "process-denied", "record-denied", "foreign-owner",
    "unclear-absent", "off-loopback-absent", "port-zero-absent", "stale",
])
def test_command_start_decision(name, case, paths, starts, monkeypatch, capsys):
    with ExitStack() as stack:
        child = stack.enter_context(stand_in_engine(paths.root))
        port = stack.enter_context(closed_port())
        fields = {}
        if case in {"answers", "unclear", "foreign", "foreign-owner", "unclear-absent"}:
            reply = engine(paths.root if case == "answers" else paths.root.parent)
            if case.startswith("unclear"):
                reply = respond("201 Created", b"{}")
            port = stack.enter_context(listening(reply)).port
        if case == "unrelated":
            child = stack.enter_context(stand_in_process("openphysics.daemon"))
        if case == "foreign-owner":
            fields["project_root"] = str(paths.root.parent / "another")
            child = stack.enter_context(stand_in_engine(paths.root, "--project-root=another"))
        if case.endswith("-absent"):
            child.terminate()
            child.wait(timeout=3)
        if case == "stale":
            fields["started_at"] = "2001-01-01T00:00:00Z"
        if case.startswith("port-zero"):
            port = 0
        if case.startswith("off-loopback"):
            fields["host"] = "192.0.2.1"
            monkeypatch.setattr(runtime, "request_engine_before_deadline",
                                lambda *a, **k: pytest.fail("off-loopback request"))
        if case == "process-denied":
            def denied(process):
                raise psutil.AccessDenied(process.pid)

            monkeypatch.setattr(psutil.Process, "cmdline", denied)
        if case != "absent":
            publish(paths, child, port, **fields)
        if case == "record-denied":
            if os.name != "posix" or os.geteuid() == 0:
                pytest.skip("mode 000 requires unprivileged POSIX")
            paths.daemon_path.chmod(0)
            stack.callback(paths.daemon_path.chmod, 0o600)
        old = None if case in {"absent", "record-denied"} else paths.daemon_path.read_bytes()
        monkeypatch.setattr(subprocess, "Popen", starts)
        old_handler = signal.getsignal(signal.SIGTERM)
        stack.callback(signal.signal, signal.SIGTERM, old_handler)
        if name == "call" and case == "answers":
            assert command(name, paths) == 0
        elif case.endswith("absent") or case in {"answers", "unrelated", "foreign-owner"}:
            with pytest.raises(Started) as started:
                command(name, paths)
            if name == "upgrade":
                assert started.value.args[0]["OPENPHYSICS_SUPPRESS_AUTONOMOUS_COMPOSE"] == "1"
        else:
            assert command(name, paths) == 1
            message = capsys.readouterr().err
            if case == "record-denied":
                assert str(paths.daemon_path) in message and "could not read" in message
            else:
                assert f"PID {child.pid}" in message and f"port {port}" in message
                if case == "refused":
                    assert "may be shutting down" in message and "daemon stop" in message
                elif case in {"foreign", "port-zero"}:
                    fault = "Another project answered" if case == "foreign" else "no usable port"
                    assert fault in message and "before ending it" in message
                    assert "daemon stop" not in message
                elif case == "stale":
                    assert "recorded start time" in message and "daemon stop" not in message
                elif case == "off-loopback":
                    assert "192.0.2.1" in message and "sent no request" in message
                elif case == "process-denied":
                    assert "command line" in message and "before stopping" in message
                else:
                    assert "openphysics daemon stop --project-root" in message
        if case == "absent":
            assert not paths.daemon_path.exists()
        elif case == "record-denied":
            paths.daemon_path.chmod(0o600)
            assert json.loads(paths.daemon_path.read_text())["pid"] == child.pid
        else:
            assert paths.daemon_path.read_bytes() == old


@pytest.mark.parametrize(("console", "args", "expected"), [
    (False, ["--project-r", "{relative}"], True),
    (True, ["--project-root={relative}"], True),
    (True, ["--project-r", "{absolute}"], True),
    (False, ["--project-root={absolute}", "--migr"], False),
    (False, ["--project-root", "{absolute}", "--selfch"], False),
    (False, ["--project-root", "{absolute}", "--authoring-c"], False),
    (False, ["--project-root", "{absolute}", "--authoring-b=tmp"], False),
    (False, ["--project-root", "{absolute}", "--authoring-r=tmp"], False),
    (True, ["stop", "--project-root={absolute}"], False),
    (False, ["--project-root=another"], False),
])
def test_migration_identifies_serving_invocations(paths, console, args, expected):
    argv = [arg.format(relative=paths.root.name, absolute=paths.root) for arg in args]
    with stand_in_engine(paths.root, *argv, console=console) as child, closed_port() as port:
        fields = {"project_root": str(paths.root.parent / "another")} if args == ["--project-root=another"] else {}
        record = publish(paths, child, port, **fields)
        assert migration.running_engine(paths) == (record if expected else None)


def test_a_clock_conflict_with_a_serving_process_withholds_migration(paths):
    with closed_port() as port, stand_in_engine(paths.root) as child:
        record = publish(paths, child, port, started_at="2001-01-01T00:00:00Z")
        assert runtime.recorded_engine_process(record, paths.root).status == "indeterminate"
        assert migration.running_engine(paths) == record


def test_an_unrelated_argv_permits_migration_guard(paths):
    with stand_in_process("openphysics.daemon") as child, closed_port() as port:
        publish(paths, child, port)
        assert migration.running_engine(paths) is None


@pytest.mark.parametrize("during", ["lookup", "wait", "replacement"])
def test_a_publication_requires_a_new_decision(paths, during, starts, monkeypatch):
    with stand_in_engine(paths.root) as child, closed_port() as port:
        def update():
            publish(paths, child, replacement.port)

        def reply(conn, request):
            update()
            if during == "replacement":
                engine(paths.root)(conn, request)
            else:
                respond("503 Busy")(conn, request)

        with listening(engine(paths.root)) as replacement, listening(reply) as original:
            record = publish(paths, child, port if during == "wait" else original.port)
            if during == "wait":
                monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=time.monotonic, sleep=lambda _: update()))
            if during == "lookup":
                # Once the failed lookup ends there is evidence of absence.
                child.terminate()
                child.wait(timeout=3)
            if during == "replacement":
                monkeypatch.setattr(subprocess, "Popen", starts)
                with pytest.raises(Started):
                    command("init", paths)
            else:
                assert command("call", paths) == 0
            assert replacement.requests[0].path == "/health"
            assert record["port"] != json.loads(paths.daemon_path.read_text())["port"]


def test_a_refused_port_waits_for_the_recorded_process(paths, starts, monkeypatch):
    with stand_in_engine(paths.root) as child, closed_port() as port:
        record = publish(paths, child, port)
        waits = []

        def end(seconds):
            waits.append(seconds)
            child.terminate()
            child.wait(timeout=3)

        monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=time.monotonic, sleep=end))
        with pytest.raises(Started):
            command("call", paths)
        assert waits and child.returncode is not None
        assert record == json.loads(paths.daemon_path.read_text())


def test_check_entry_one_line(paths):
    def check(outcome, record):
        args = [sys.executable, "-m", "openphysics.daemon_runtime", str(paths.root),
                str(paths.daemon_path), outcome, str(int(time.time() * 1000))]
        previous = {k: v for k, v in record.items() if k != "token"}
        result = subprocess.run(args, input=json.dumps(previous), capture_output=True,
                                text=True, timeout=10, check=True)
        assert result.stderr == ""
        assert len(result.stdout.splitlines()) == 1
        return json.loads(result.stdout)

    with stand_in_engine(paths.root) as child, closed_port() as port:
        record = publish(paths, child, port)
        line = check("refused", record)
        assert line == {"version": 1, "decision": "stopping", "pid": child.pid,
                        "host": "127.0.0.1", "port": port, "started_at": record["started_at"]}
        paths.daemon_path.unlink()
        assert check("refused", record)["decision"] == "stopping_changed"
        child.terminate()
        child.wait(timeout=3)
        assert check("refused", record)["decision"] == "changed"


def test_an_attach_only_command_names_the_silent_engine(paths):
    with stand_in_engine(paths.root) as child, listening(respond("503 Busy")) as listener:
        publish(paths, child, listener.port)
        with pytest.raises(cli_client.DaemonUnavailableError, match=f"PID {child.pid}, port {listener.port}"):
            with cli_client.daemon_endpoint(paths.root, allow_spawn=False):
                pytest.fail("attached to a silent engine")


def test_the_wait_uses_only_the_lookup_budget_left(paths, starts, monkeypatch):
    with stand_in_engine(paths.root) as child, closed_port() as port:
        publish(paths, child, port)
        now = 0.0
        waits = []

        def refused(*args, **kwargs):
            nonlocal now
            import urllib.error
            now += 0.1
            raise urllib.error.URLError(ConnectionRefusedError())

        def sleep(seconds):
            nonlocal now
            waits.append(seconds)
            now += seconds

        monkeypatch.setattr(runtime, "request_engine_before_deadline", refused)
        monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))
        with pytest.raises(cli_client.DaemonUnavailableError, match="may be shutting down"):
            with cli_client.daemon_endpoint(paths.root):
                pytest.fail("started before the process ended")
        assert sum(waits) == pytest.approx(0.02)


@pytest.mark.parametrize("attribute", ["cwd", "create_time", "exe"])
def test_a_process_that_cannot_be_inspected_prevents_start(paths, starts, monkeypatch, attribute):
    with stand_in_engine(paths.root, "--project-root", paths.root.name) as child, closed_port() as port:
        publish(paths, child, port)

        def denied(process):
            raise psutil.AccessDenied(process.pid)

        monkeypatch.setattr(psutil.Process, attribute, denied)
        with pytest.raises(cli_client.DaemonUnavailableError, match="before stopping"):
            with cli_client.daemon_endpoint(paths.root):
                pytest.fail("started beside an uninspectable process")


@pytest.mark.skipif(not hasattr(os, "WNOWAIT"), reason="requires waitid without reaping")
def test_a_zombie_no_longer_withholds_migration(paths):
    with stand_in_engine(paths.root) as child, closed_port() as port:
        publish(paths, child, port)
        child.terminate()
        os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
        assert migration.running_engine(paths) is None


def test_a_changed_absent_record_prevents_a_start(paths, starts, monkeypatch):
    read = runtime.read_daemon_lock_or_raise
    first = True
    with stand_in_engine(paths.root) as child, listening(engine(paths.root)) as listener:
        def publish_after_first_read(path):
            nonlocal first
            if first:
                first = False
                try:
                    return read(path)
                finally:
                    publish(paths, child, listener.port)
            return read(path)

        monkeypatch.setattr(runtime, "read_daemon_lock_or_raise", publish_after_first_read)
        assert command("call", paths) == 0
        assert [req.path for req in listener.requests] == ["/health", "/check"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX interpreter alias and PATH lookup")
@pytest.mark.parametrize("alias", ["./backend-python", "backend-python"])
def test_interpreter_alias_is_identified_by_its_executable(paths, alias, monkeypatch):
    (paths.root.parent / "backend-python").symlink_to(sys.executable)
    monkeypatch.setenv("PATH", str(paths.root.parent) + os.pathsep + os.environ["PATH"])
    with stand_in_engine(paths.root, interpreter=alias) as child, closed_port() as port:
        record = publish(paths, child, port)
        assert runtime.recorded_engine_process(record, paths.root).status == "verified"
        assert migration.running_engine(paths) == record


@pytest.mark.parametrize("relative", [True, False])
def test_root_link_retargeted_after_launch_is_inconclusive(paths, relative):
    link = paths.root.parent / "launch-root"
    try:
        link.symlink_to(paths.root, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("directory symlinks require Windows symlink permission")
        raise
    arg = link.name if relative else str(link)
    with stand_in_engine(paths.root, "--project-r=" + arg) as child, closed_port() as port:
        record = publish(paths, child, port)
        assert runtime.recorded_engine_process(record, paths.root).status == "verified"
        other = paths.root.parent / "other"
        other.mkdir()
        link.unlink()
        link.symlink_to(other, target_is_directory=True)
        assert runtime.recorded_engine_process(record, paths.root).status == "indeterminate"
        assert migration.running_engine(paths) == record


def test_absolute_root_needs_no_process_cwd(paths, monkeypatch):
    with stand_in_engine(paths.root) as child, closed_port() as port:
        record = publish(paths, child, port)
        def denied(proc):
            raise psutil.AccessDenied(proc.pid)
        monkeypatch.setattr(psutil.Process, "cwd", denied)
        assert runtime.recorded_engine_process(record, paths.root).status == "verified"


@pytest.mark.parametrize("change", ["unlink", "replaced", "exit-after-unlink"])
def test_shutdown_wait_keeps_the_verified_process(paths, starts, monkeypatch, change):
    monkeypatch.setattr(cli_client, "LOOKUP_TIMEOUT_SECONDS", 0.4)
    with stand_in_engine(paths.root) as child, closed_port() as port:
        publish(paths, child, port)
        now = 0.
        def sleep(seconds):
            nonlocal now
            now += seconds
            if change == "replaced":
                publish(paths, child, port, pid=0)
            elif paths.daemon_path.exists():
                paths.daemon_path.unlink()
            elif change == "exit-after-unlink":
                child.terminate()
                child.wait(timeout=3)

        monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))
        if change == "exit-after-unlink":
            with pytest.raises(Started):
                command("call", paths)
            assert child.returncode is not None
        else:
            with pytest.raises(cli_client.DaemonUnavailableError, match="still running after its record changed") as exc:
                with cli_client.daemon_endpoint(paths.root):
                    pytest.fail("attached without a matching health reply")
            assert "daemon stop" not in str(exc.value) and child.poll() is None


def test_attach_only_refusal_skips_exit_polling(paths, monkeypatch):
    with stand_in_engine(paths.root) as child, closed_port() as port:
        publish(paths, child, port)
        monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=time.monotonic,
                            sleep=lambda _: pytest.fail("attach-only waited for exit")))
        with pytest.raises(cli_client.DaemonUnavailableError, match=f"PID {child.pid}, port {port}"):
            with cli_client.daemon_endpoint(paths.root, allow_spawn=False):
                pytest.fail("unexpected attach")


def test_attach_only_quotes_the_start_command(tmp_path):
    root = tmp_path / "a project's folder"
    quoted = "'" + str(root).replace("'", "''") + "'" if os.name == "nt" else shlex.quote(str(root))
    with pytest.raises(cli_client.DaemonUnavailableError) as exc:
        with cli_client.daemon_endpoint(root, allow_spawn=False):
            pytest.fail("unexpected attach")
    assert f"`openphysics daemon --project-root {quoted}`" in str(exc.value)


@pytest.mark.parametrize("host", [["bad"], "not a host", "192.0.2.999"])
def test_invalid_host_names_a_record_fault(paths, host):
    with stand_in_engine(paths.root) as child, closed_port() as port:
        publish(paths, child, port, host=host)
        with pytest.raises(cli_client.DaemonUnavailableError, match="invalid host") as exc:
            with cli_client.daemon_endpoint(paths.root):
                pytest.fail("unexpected attach")
        assert f"PID {child.pid}" in str(exc.value)
        assert "before ending it" in str(exc.value) and "daemon stop" not in str(exc.value)


@pytest.mark.parametrize(("salt", "digest"), [("salt", "é"), ("\ud800", "00")])
def test_any_nonmatching_two_strings_are_another_projects_health(paths, salt, digest):
    body = json.dumps({"fingerprint_salt": salt, "project_fingerprint": digest}).encode()
    with listening(respond("200 OK", body)) as listener:
        publish(paths, SimpleNamespace(pid=0), listener.port)
        assert runtime.look_up_engine(paths, timeout=1, deadline=1).outcome == "other"
        assert migration.running_engine(paths) is None


def test_checker_eof_deadline_stdout_and_diagnostics_guard(paths):
    """The expiry bounds polling. An absent record can authorize a start after EOF."""
    args = [sys.executable, "-m", "openphysics.daemon_runtime", str(paths.root),
            str(paths.daemon_path), "none", "0"]
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True) as child:
        try:
            child.stdin.write("null")
            child.stdin.flush()
            with pytest.raises(subprocess.TimeoutExpired):
                child.wait(timeout=0.15)
            out, err = child.communicate(timeout=5)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=3)
    line = '{"version":1,"decision":"start","pid":null,"port":null,"host":null,"started_at":null}\n'
    assert (child.returncode, out, err) == (0, line, "")
    paths.daemon_path.write_text("{bad")
    warning = subprocess.run(args, input="null", capture_output=True, text=True, timeout=5)
    assert (warning.returncode, warning.stdout) == (0, line)
    assert "Cannot decode engine record" in warning.stderr
    invalid = subprocess.run(args, input="null null", capture_output=True, text=True, timeout=5)
    assert (invalid.returncode, invalid.stdout) == (2, "")


@pytest.mark.parametrize(("offset", "status"), [(0.999, "verified"), (1.0, "indeterminate")])
def test_recorded_second_is_checked_at_its_precision(paths, monkeypatch, offset, status):
    with stand_in_engine(paths.root) as child, closed_port() as port:
        record = publish(paths, child, port, started_at="2023-11-14T22:13:20Z")
        monkeypatch.setattr(psutil.Process, "create_time", lambda proc: 1700000000 + offset)
        assert runtime.recorded_engine_process(record, paths.root).status == status


@pytest.mark.parametrize(("outcome", "fields", "decision"), [
    ("other", {}, "other"),
    ("no_port", {"port": 0}, "no_port"),
    ("unclear", {"host": ["invalid"]}, "invalid_host"),
])
def test_checker_names_the_unusable_shutdown_endpoint(paths, outcome, fields, decision):
    with stand_in_engine(paths.root) as child, closed_port() as port:
        record = publish(paths, child, fields.get("port", port),
                         host=fields.get("host", "127.0.0.1"))
        previous = {key: value for key, value in record.items() if key != "token"}
        args = [sys.executable, "-m", "openphysics.daemon_runtime", str(paths.root),
                str(paths.daemon_path), outcome, "0"]
        check = subprocess.run(args, input=json.dumps(previous), capture_output=True,
                               text=True, timeout=5, check=True)
        line, = check.stdout.splitlines()
        assert json.loads(line) == {
            "version": 1, "decision": decision, "pid": child.pid, "port": record["port"],
            "host": None if decision == "invalid_host" else record["host"],
            "started_at": record["started_at"],
        }


@pytest.mark.parametrize("name", ["call", "init", "upgrade", "daemon"])
def test_failed_health_withdrawn_before_inspection_keeps_the_serving_pid(name, paths, starts, monkeypatch, capsys):
    def withdraw(conn, request):
        paths.daemon_path.unlink()
        respond("503 Busy")(conn, request)

    with stand_in_engine(paths.root) as child, listening(withdraw) as listener:
        publish(paths, child, listener.port)
        monkeypatch.setattr(subprocess, "Popen", starts)
        assert command(name, paths) == 1
        assert "still running after its record changed" in capsys.readouterr().err
        assert child.poll() is None


def test_checker_reports_a_withdrawn_record_before_the_polling_deadline(paths):
    with stand_in_engine(paths.root) as child, closed_port() as port:
        record = publish(paths, child, port)
        paths.daemon_path.unlink()
        result = subprocess.run(
            [sys.executable, "-m", "openphysics.daemon_runtime", str(paths.root),
             str(paths.daemon_path), "refused", str(int((time.time() + 10) * 1000))],
            input=json.dumps(record), text=True, capture_output=True, timeout=4, check=True,
        )
        answer = json.loads(result.stdout)
        assert (answer["decision"], answer["pid"]) == ("stopping_changed", child.pid)


def test_checker_decodes_utf8_even_with_ansi_standard_streams(tmp_path):
    paths = ProjectPaths(tmp_path / "théorie")
    paths.daemon_path.parent.mkdir(parents=True)
    record = dict(project_root=str(paths.root), pid=0, port=42, host="127.0.0.1", started_at=utc_now())
    paths.daemon_path.write_text(json.dumps(record), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "openphysics.daemon_runtime", str(paths.root),
         str(paths.daemon_path), "unclear", "0"],
        input=json.dumps(record, ensure_ascii=False).encode(), capture_output=True,
        env={**os.environ, "PYTHONIOENCODING": "cp1252"}, timeout=5, check=True,
    )
    assert json.loads(result.stdout)["decision"] == "start"
