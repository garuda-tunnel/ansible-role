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
from conftest import Root, Sshd, apply, command, git_source, install_wrapper, runs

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
    install_wrapper(
        root,
        "ssh",
        '#!/bin/sh\nprintf "%s\\0" "$@" >> "$SSH_ARGV_LOG"\n'
        'exec "$SSH_REAL" -F /dev/null -o BatchMode=yes -o IdentitiesOnly=yes "$@"\n',
    )
    recorded = root.path / "ssh-argv"
    root.env.update(SSH_REAL=binary, SSH_ARGV_LOG=str(recorded))
    root.env.pop("ANSIBLE_SSH_ARGS", None)
    root.tfvars["host_key_check"] = False
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    args = recorded.read_bytes().split(b"\0")
    assert b"ServerAliveInterval=15" in args
    assert b"ServerAliveCountMax=4" in args
    assert b"UserKnownHostsFile=/dev/null" in args
    assert not any(arg.startswith(b"ControlPersist=") for arg in args)


def _real_uv(root: Root) -> None:
    """Export the real uv path for wrappers that shadow it."""
    binary = shutil.which("uv")
    assert binary is not None
    root.env["UV_REAL"] = binary


def test_extra_vars_file_is_private_and_tmpdir_is_emptied(root: Root) -> None:
    """Keep the extra-vars file 0600 in a 0700 directory and leave no temp data.

    Validates: private transport files, Code: scripts/run.sh::work directory.
    Assertion: ansible receives a 0600 file in a 0700 directory, and a fresh
    TMPDIR is empty after both a successful and a failed apply.
    Method: record the modes through a transparent uv wrapper, then apply twice.
    """
    _real_uv(root)
    recorded = root.path / "vars-modes"
    install_wrapper(
        root,
        "uv",
        '#!/bin/sh\nprev=\nfor arg in "$@"; do\n'
        '  if [ "$prev" = -e ]; then\n'
        "    file=${arg#@}\n"
        '    printf "%s %s\\n" "$(stat -c %a "$file")" '
        '"$(stat -c %a "$(dirname "$file")")" >> "$VARS_MODES"\n'
        '  fi\n  prev=$arg\ndone\nexec "$UV_REAL" "$@"\n',
    )
    root.env["VARS_MODES"] = str(recorded)
    with TemporaryDirectory(prefix="ar-") as directory:
        root.env["TMPDIR"] = directory
        result = apply(root, root.tfvars)
        assert result.returncode == 0, result.stdout + result.stderr
        assert recorded.read_text().split("\n")[0] == "600 700"
        assert list(Path(directory).iterdir()) == []
        (root.out_dir / "fail").touch()
        root.tfvars["playbook"] = "fixture.probe.fail"
        assert apply(root, root.tfvars).returncode != 0
        assert list(Path(directory).iterdir()) == []


def test_jinja_override_header_is_refused_but_a_prefixed_value_travels(
    root: Root,
) -> None:
    """Refuse a value ansible-core would render as a template without braces.

    Regression: a string starting with the override header is a template, so
    custom delimiters could execute controller-side lookups from public vars.
    Code: main.tf::terraform_data.run precondition.
    Assertion: the header value never reaches a run; one space before it is literal.
    """
    template = (
        "#jinja2:variable_start_string:'[%',variable_end_string:'%]'\n[% 6 * 7 %]"
    )
    root.tfvars["vars"]["probe_vars"] = template
    result = apply(root, root.tfvars)
    assert result.returncode != 0
    assert runs(root.out_dir) == 0
    root.tfvars["vars"]["probe_vars"] = f" {template}"
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    received = json.loads((root.out_dir / "node.json").read_text())
    assert received["vars"] == f" {template}"


@pytest.mark.parametrize(("target", "mode"), [("root", 0o770), ("entry", 0o707)])
def test_cache_writable_by_others_is_refused(
    root: Root,
    git_collection: Path,
    target: str,
    mode: int,
) -> None:
    """Never run collection code from a cache another user could have altered.

    Validates: cache trust, Code: scripts/run.sh::require_private.
    Assertion: a group- or other-writable cache root or entry stops the run
    before any playbook starts; the module's own 0700 cache is accepted.
    Method: widen the mode of the cache root, or of a published entry, and apply.
    """
    root.tfvars["collection"] = git_source(git_collection, "v0.1.0")
    if target == "root":
        root.cache.mkdir(parents=True)
        root.cache.chmod(mode)
    else:
        result = apply(root, root.tfvars)
        assert result.returncode == 0, result.stdout + result.stderr
        next(root.cache.iterdir()).chmod(mode)
        root.tfvars["vars"]["probe_vars"] = "second run"
    before = runs(root.out_dir)
    result = apply(root, root.tfvars)
    assert result.returncode != 0
    assert runs(root.out_dir) == before
    assert not list(root.cache.rglob("*.tmp.*"))


@pytest.mark.usefixtures("timeout_implementation")
def test_timeout_during_git_install_leaves_no_stage(
    root: Root,
    git_collection: Path,
) -> None:
    """Remove the cache staging directory when the install outlives its budget.

    Validates: whole-tree cleanup, Code: scripts/run.sh::stop_tree and stage.
    Assertion: after exit 124 no *.tmp.* stage, entry, sleep or work dir remains.
    Method: stall the ansible-galaxy call through a transparent uv wrapper.
    """
    _real_uv(root)
    seconds = int(f"7359{os.getpid()}")
    install_wrapper(
        root,
        "uv",
        '#!/bin/sh\ncase " $* " in *" ansible-galaxy "*) exec sleep "$UV_HANG" ;;'
        ' esac\nexec "$UV_REAL" "$@"\n',
    )
    root.env["UV_HANG"] = str(seconds)
    root.tfvars["collection"] = git_source(git_collection, "v0.1.0")
    root.tfvars["timeout"] = "5s"
    with TemporaryDirectory(prefix="ar-") as directory:
        root.env["TMPDIR"] = directory
        result = apply(root, root.tfvars)
        assert "exit status 124" in result.stdout + result.stderr
        _assert_run_gone(root, seconds, Path(directory))
    assert list(root.cache.iterdir()) == []


def _record_env_by_tool(root: Root) -> Path:
    """Shadow uv so each galaxy install and playbook run dumps its environment.

    Returns the prefix of the dump files: ``<prefix>.galaxy`` and ``<prefix>.play``.
    """
    _real_uv(root)
    install_wrapper(
        root,
        "uv",
        "#!/bin/sh\n"
        'case " $* " in *" ansible-galaxy "*) tool=galaxy ;; *) tool=play ;; esac\n'
        'env -0 > "$ENV_DUMP.$tool"\nexec "$UV_REAL" "$@"\n',
    )
    prefix = root.path / "env-dump"
    root.env["ENV_DUMP"] = str(prefix)
    for name in ("GIT_SSH", "GIT_SSH_COMMAND", "GIT_TERMINAL_PROMPT"):
        root.env.pop(name, None)
    return prefix


def _dumped_env(prefix: Path, tool: str) -> dict[str, str]:
    """Parse a ``env -0`` dump written by the recording uv wrapper."""
    raw = prefix.with_suffix(f".{tool}").read_bytes().decode()
    return dict(entry.split("=", 1) for entry in raw.split("\0") if "=" in entry)


@pytest.mark.parametrize(
    "caller",
    ["default", "git_ssh", "core_ssh_command", "git_ssh_command"],
)
def test_git_prompt_settings_reach_only_the_collection_install(
    root: Root,
    git_collection: Path,
    caller: str,
) -> None:
    """Scope the git no-prompt settings to the install without overriding the caller.

    Regression: exporting GIT_SSH_COMMAND for the whole run overrode the caller's
    GIT_SSH and core.sshCommand for git+ssh sources and leaked into the playbook.
    Code: scripts/run.sh::run_uv, run_prompt and run_ssh.
    Assertion: the galaxy install always sees GIT_TERMINAL_PROMPT=0; it sees an
    injected BatchMode GIT_SSH_COMMAND only when the caller configured no git ssh
    command; the playbook sees none of it.
    """
    prefix = _record_env_by_tool(root)
    gitconfig = root.path / "gitconfig"
    gitconfig.write_text("[core]\n\tsshCommand = ssh -o ConnectTimeout=5\n")
    if caller == "git_ssh":
        root.env["GIT_SSH"] = "/bin/false"
    elif caller == "core_ssh_command":
        root.env["GIT_CONFIG_GLOBAL"] = str(gitconfig)
    elif caller == "git_ssh_command":
        root.env["GIT_SSH_COMMAND"] = "ssh -o ConnectTimeout=7"
    root.tfvars["collection"] = git_source(git_collection, "v0.1.0")
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    galaxy = _dumped_env(prefix, "galaxy")
    assert galaxy["GIT_TERMINAL_PROMPT"] == "0"
    if caller == "default":
        assert "BatchMode=yes" in galaxy["GIT_SSH_COMMAND"]
    elif caller == "git_ssh_command":
        assert galaxy["GIT_SSH_COMMAND"] == "ssh -o ConnectTimeout=7"
    else:
        assert "GIT_SSH_COMMAND" not in galaxy
    playbook = _dumped_env(prefix, "play")
    assert "GIT_TERMINAL_PROMPT" not in playbook
    assert playbook.get("GIT_SSH_COMMAND") == root.env.get("GIT_SSH_COMMAND")
