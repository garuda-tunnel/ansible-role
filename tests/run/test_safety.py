"""Controller safety: secret paths, bounded process lifetime, and SSH host keys.

Run with pytest against the disposable loopback server. Never uses live hosts.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from conftest import Root, Sshd, apply, command

pytestmark = pytest.mark.integration

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Iterator
    from concurrent.futures import Future


@pytest.fixture(params=["default", "gnu"])
def timeout_implementation(
    root: Root,
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> None:
    """Run the real safety scenarios with each installed timeout implementation."""
    if request.param == "gnu":
        binary = shutil.which("gnutimeout")
        if binary is None:
            pytest.fail("NEEDS_CONTEXT: GNU gnutimeout binary not found")
        assert "GNU coreutils" in command([binary, "--version"], root.path).stdout
        directory = tmp_path / "gnu-bin"
        directory.mkdir()
        (directory / "timeout").symlink_to(binary)
        root.env["PATH"] = f"{directory}:{root.env['PATH']}"


@contextmanager
def _hanging_apply(
    root: Root,
    seconds: int,
    timeout: str,
) -> Iterator[tuple[Future[subprocess.CompletedProcess[str]], Path, int]]:
    """Own a real hanging apply and clean its captured groups if a check fails."""
    root.tfvars["playbook"] = "fixture.probe.hang"
    root.tfvars["timeout"] = timeout
    root.tfvars["vars"]["sleep_seconds"] = seconds
    # Ansible's controller RPC socket needs a short temporary path.
    with (
        TemporaryDirectory(prefix="ar-") as directory,
        ThreadPoolExecutor(
            max_workers=1,
        ) as executor,
    ):
        root.env["TMPDIR"] = directory
        pending = executor.submit(apply, root, root.tfvars)
        timeout_pid = None
        launcher = None
        run_group = None
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                children = command(
                    ["pgrep", "-f", f"^sleep {seconds}$"],
                    root.path,
                    check=False,
                )
                if children.returncode == 0:
                    break
                if pending.done():
                    result = pending.result()
                    pytest.fail(result.stdout + result.stderr)
                time.sleep(0.05)
            assert children.returncode == 0, "The fixture sleep never started."
            cursor = int(children.stdout.strip())
            run_group = os.getpgid(cursor)
            while cursor > 1:
                args = (
                    (Path("/proc") / str(cursor) / "cmdline").read_bytes().split(b"\0")
                )
                if b"./scripts/run.sh" in args:
                    launcher = int(args[args.index(b"./scripts/run.sh") + 1])
                parent, name = command(
                    ["ps", "-o", "ppid=,comm=", "-p", str(cursor)],
                    root.path,
                ).stdout.split()
                if name == "timeout":
                    timeout_pid = cursor
                    break
                cursor = int(parent)
            assert timeout_pid is not None, "No timeout ancestor for the fixture."
            assert launcher in (timeout_pid, int(parent))
            assert launcher is not None
            yield pending, Path(directory), launcher
        finally:
            if timeout_pid is not None:
                with suppress(ProcessLookupError):
                    os.killpg(timeout_pid, signal.SIGTERM)
            if run_group is not None:
                with suppress(ProcessLookupError):
                    os.killpg(run_group, signal.SIGKILL)


def _assert_run_gone(root: Root, seconds: int, temporary: Path) -> None:
    """Check all sessions and the real work directory before fixture cleanup."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        children = command(
            ["pgrep", "-f", f"^sleep {seconds}$"],
            root.path,
            check=False,
        )
        if children.returncode == 1 and not list(temporary.iterdir()):
            break
        time.sleep(0.05)
    assert children.returncode == 1, children.stdout + children.stderr
    assert list(temporary.iterdir()) == []


def test_secret_file_content_never_reaches_tofu(root: Root) -> None:
    """Keep controller file secrets out of plans, state, and apply output.

    Validates: path-only secret boundary, Code: main.tf and scripts/run.sh.
    Assertion: only the playbook's 0600 destination contains the sentinel.
    Method: apply the secret playbook and inspect plan, logs, state and output.
    """
    sentinel = f"ARSENTINEL-{uuid4()}"
    secret = root.path / "secret"
    secret.write_text(sentinel)
    secret.chmod(0o600)
    root.tfvars["playbook"] = "fixture.probe.secret"
    root.tfvars["vars"]["secret_file"] = str(secret)
    (root.path / "terraform.tfvars.json").write_text(json.dumps(root.tfvars))
    plan = command(["tofu", "plan", "-no-color", "-input=false"], root.path, root.env)
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    assert sentinel not in plan.stdout + plan.stderr + result.stdout + result.stderr
    assert sentinel not in (root.path / "terraform.tfstate").read_text()
    destination = root.out_dir / "secret.out"
    assert destination.read_text() == sentinel
    assert destination.stat().st_mode & 0o777 == 0o600


@pytest.mark.usefixtures("timeout_implementation")
def test_timeout_kills_the_process_tree(root: Root) -> None:
    """Bound a hanging run and remove all controller children and temp data.

    Validates: hard timeout and cleanup, Code: main.tf and scripts/run.sh.
    Assertion: five fresh runs exit 124, leaving no sleep or work within 10s.
    Method: observe each unique live sleep before its 5s timeout, across sessions.
    """
    for iteration in range(5):
        seconds = int(f"7357{os.getpid()}{iteration}")
        started = time.monotonic()
        with _hanging_apply(root, seconds, "5s") as (pending, temporary, _):
            result = pending.result(timeout=65)
            assert result.returncode != 0
            assert time.monotonic() - started < 90
            assert "exit status 124" in result.stdout + result.stderr
            _assert_run_gone(root, seconds, temporary)


def test_host_key_check_with_inherited_ssh_args(root: Root, sshd: Sshd) -> None:
    """Honor verification despite inherited SSH arguments and allow opt-out.

    Validates: host-key policy precedence, Code: locals.tf::inventory.
    Assertion: unknown keys fail with true; false never writes inherited trust.
    Method: apply with empty known_hosts, disable checking, then trust the key.
    """
    empty = root.path / "empty_known_hosts"
    empty.touch()
    ssh_args = "-F /dev/null -o BatchMode=yes -o IdentitiesOnly=yes"
    root.env["ANSIBLE_SSH_ARGS"] = f"{ssh_args} -o UserKnownHostsFile={empty}"
    assert apply(root, root.tfvars).returncode != 0
    root.tfvars["host_key_check"] = False
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    assert empty.read_text() == ""
    root.tfvars["host_key_check"] = True
    root.env["ANSIBLE_SSH_ARGS"] = (
        f"{ssh_args} -o UserKnownHostsFile={sshd.known_hosts}"
    )
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.usefixtures("timeout_implementation")
def test_interrupt_stops_the_run_and_cleans_up(root: Root) -> None:
    """Stop an orphaned run when apply loses its local-exec launching shell.

    Validates: launcher-loss cleanup, Code: main.tf and scripts/run.sh.
    Assertion: five fresh runs leave no sleep or work within 10s of launcher loss.
    Method: observe unique live sleeps, kill timeout's parent sh, scan all sessions.
    """
    for iteration in range(5):
        seconds = int(f"7358{os.getpid()}{iteration}")
        with _hanging_apply(root, seconds, "30m") as (pending, temporary, launcher):
            os.kill(launcher, signal.SIGKILL)
            _assert_run_gone(root, seconds, temporary)
            assert pending.result(timeout=15).returncode != 0


def test_unset_ssh_args_preserve_module_keepalives(root: Root) -> None:
    """Keep configured SSH defaults when disabling host verification without env.

    Validates: unset-environment behavior, Code: scripts/run.sh and ansible.cfg.
    Assertion: actual SSH argv retains both keepalives and the null trust file.
    Method: transparently record real SSH calls with ANSIBLE_SSH_ARGS unset.
    """
    binary = shutil.which("ssh")
    assert binary is not None
    directory = root.path / "ssh-bin"
    directory.mkdir()
    wrapper = directory / "ssh"
    wrapper.write_text(
        '#!/bin/sh\nprintf "%s\\0" "$@" >> "$SSH_ARGV_LOG"\n'
        'exec "$SSH_REAL" -F /dev/null -o BatchMode=yes -o IdentitiesOnly=yes "$@"\n',
    )
    wrapper.chmod(0o700)
    recorded = root.path / "ssh-argv"
    root.env.update(
        PATH=f"{directory}:{root.env['PATH']}",
        SSH_REAL=binary,
        SSH_ARGV_LOG=str(recorded),
    )
    root.env.pop("ANSIBLE_SSH_ARGS", None)
    root.tfvars["host_key_check"] = False
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    args = recorded.read_bytes().split(b"\0")
    assert b"ServerAliveInterval=15" in args
    assert b"ServerAliveCountMax=4" in args
    assert b"UserKnownHostsFile=/dev/null" in args
    assert not any(arg.startswith(b"ControlPersist=") for arg in args)
