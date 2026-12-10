"""Real controller fixtures; no remote infrastructure or mocked Ansible.

Run with pytest. Every test owns its root, collection checkout, and cache.
The session SSH daemon accepts only an ephemeral current-user key on loopback.
"""

from __future__ import annotations

import getpass
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator

MODULE = Path(__file__).resolve().parents[2]
COLLECTION = MODULE / "tests/fixtures/collection"


@dataclass(frozen=True)
class Sshd:
    """Connection data for a disposable, current-user SSH server."""

    port: int
    user: str
    key: Path
    known_hosts: Path


@dataclass
class Root:
    """One isolated OpenTofu root and its public module inputs."""

    path: Path
    env: dict[str, str] = field(repr=False)
    tfvars: dict[str, Any]
    out_dir: Path
    collection: Path

    @property
    def cache(self) -> Path:
        """Return this root's collection cache, set up by the ``root`` fixture."""
        return self.path.parent / "cache/ansible-role/collections"


def git_source(bare: Path, ref: str) -> dict[str, str]:
    """Return the ``collection`` input selecting ``ref`` of a local bare repo."""
    return {"source": f"git+{bare.as_uri()}", "ref": ref}


def install_wrapper(root: Root, name: str, script: str) -> None:
    """Shadow a controller tool for this root's runs with a shell script.

    The script may call the real tool by path: resolve it before calling this.
    """
    directory = root.path / f"{name}-bin"
    directory.mkdir()
    wrapper = directory / name
    wrapper.write_text(script)
    wrapper.chmod(0o700)
    root.env["PATH"] = f"{directory}:{root.env['PATH']}"


def command(
    args: list[str],
    cwd: Path,
    env: dict[str, str] | None = None,
    *,
    check: bool = True,
    timeout: float = 60,
) -> subprocess.CompletedProcess[str]:
    """Run a bounded controller command, preserving diagnostics on failure."""
    with subprocess.Popen(
        args,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # OpenTofu gives local-exec its own group: collect the whole subtree.
            listing = subprocess.run(
                ["ps", "-eo", "pid=,ppid="],
                capture_output=True,
                text=True,
                timeout=5,
                check=True,
            )
            parents = [
                tuple(map(int, line.split())) for line in listing.stdout.splitlines()
            ]
            descendants = {process.pid}
            while children := {
                pid
                for pid, parent in parents
                if parent in descendants and pid not in descendants
            }:
                descendants.update(children)
            for pid in descendants - {process.pid}:
                with suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)
            process.kill()
            process.communicate()
            raise
        result = subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
    if check:
        assert result.returncode == 0, result.stdout + result.stderr
    return result


@pytest.fixture(scope="session")
def sshd(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Sshd]:
    """Serve both loopback addresses with a throwaway key, or fail explicitly.

    Validates: real SSH is available without privileged host changes.
    Code: scripts/run.sh::ansible-playbook boundary.
    Assertion: the current user can authenticate using only the generated key.
    Method: generate keys, start sshd, probe authentication, and always stop it.
    """
    binary = shutil.which("sshd")
    if binary is None:
        pytest.fail("NEEDS_CONTEXT: sshd binary not found")
    directory = tmp_path_factory.mktemp("sshd")
    key = directory / "id_ed25519"
    host_key = directory / "host_key"
    for path in (key, host_key):
        command(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)],
            directory,
        )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    user = getpass.getuser()
    config = directory / "sshd_config"
    config.write_text(
        f"Port {port}\nListenAddress 127.0.0.1\nListenAddress 127.0.0.2\n"
        f"HostKey {host_key}\nAuthorizedKeysFile {key}.pub\n"
        "StrictModes no\nUsePAM no\nPidFile none\n"
        "PasswordAuthentication no\nKbdInteractiveAuthentication no\n"
        "Subsystem sftp internal-sftp\n"
        f"PermitRootLogin prohibit-password\nAllowUsers {user}\n",
    )
    known_hosts = directory / "known_hosts"
    public = host_key.with_suffix(".pub").read_text().split()
    known_hosts.write_text(
        "".join(
            f"[{address}]:{port} {public[0]} {public[1]}\n"
            for address in ("127.0.0.1", "127.0.0.2")
        ),
    )
    with (directory / "sshd.log").open("w") as log:
        process = subprocess.Popen(
            [binary, "-D", "-e", "-f", str(config)],
            stdout=log,
            stderr=log,
        )
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    pytest.fail(
                        "NEEDS_CONTEXT: sshd exited: "
                        + (directory / "sshd.log").read_text(),
                    )
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        break
                except OSError:
                    time.sleep(0.05)
            else:
                pytest.fail(
                    "NEEDS_CONTEXT: sshd did not listen within 10s: "
                    + (directory / "sshd.log").read_text(),
                )
            for address in ("127.0.0.1", "127.0.0.2"):
                command(
                    [
                        "ssh",
                        "-F",
                        "/dev/null",
                        "-i",
                        str(key),
                        "-p",
                        str(port),
                        "-o",
                        "BatchMode=yes",
                        "-o",
                        "IdentitiesOnly=yes",
                        "-o",
                        f"UserKnownHostsFile={known_hosts}",
                        f"{user}@{address}",
                        "true",
                    ],
                    directory,
                )
            yield Sshd(port, user, key, known_hosts)
        finally:
            process.terminate()
            process.wait(timeout=10)


@pytest.fixture
def git_collection(tmp_path: Path) -> Path:
    """Provide two immutable revisions without depending on a network server.

    Validates: collection refs select versioned playbook content.
    Code: scripts/run.sh::git collection install.
    Assertion: v0.2.0 adds a version field independently of the first tag.
    Method: commit the fixture twice and clone it into a disposable bare repo.
    """
    checkout = tmp_path / "git-checkout"
    shutil.copytree(COLLECTION, checkout)
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null"}
    command(["git", "init", "-q"], checkout, env)
    command(["git", "config", "user.name", "Example Maintainer"], checkout, env)
    command(["git", "config", "user.email", "maintainer@example.net"], checkout, env)
    command(["git", "add", "."], checkout, env)
    command(["git", "commit", "-qm", "Initial probe"], checkout, env)
    command(["git", "tag", "v0.1.0"], checkout, env)
    echo = checkout / "playbooks/echo.yml"
    echo.write_text(
        echo.read_text().replace(
            "'user': ansible_user",
            "'user': ansible_user, 'version': 2",
        ),
    )
    command(["git", "commit", "-qam", "Add version probe"], checkout, env)
    command(["git", "tag", "v0.2.0"], checkout, env)
    bare = tmp_path / "collection.git"
    command(["git", "clone", "-q", "--bare", str(checkout), str(bare)], tmp_path, env)
    return bare


@pytest.fixture
def root(tmp_path: Path, sshd: Sshd) -> Root:
    """Create an isolated real module caller with all nine inputs wired.

    Validates: public inputs can be applied by an independent root.
    Code: main.tf::terraform_data.run.
    Assertion: tests never share state, collection trees or collection caches.
    Method: copy the fixture and initialize a fresh root and environment.
    """
    directory = tmp_path / "root"
    directory.mkdir()
    collection = tmp_path / "local-collection"
    shutil.copytree(COLLECTION, collection)
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    source = os.environ.get("ANSIBLE_ROLE_MODULE_SOURCE", str(MODULE))
    (directory / "main.tf").write_text(
        'variable "collection" { type = any }\n'
        'variable "playbook" { type = string }\n'
        'variable "hosts" { type = any }\n'
        'variable "limit" { default = null }\n'
        'variable "vars" { type = any }\n'
        'variable "host_key_check" { default = true }\n'
        'variable "generation" { default = "" }\n'
        'variable "timeout" { default = "30m" }\n'
        'variable "ansible_requirements" { default = null }\n'
        'module "run" {\n'
        f"  source = {json.dumps(source)}\n"
        + "".join(
            f"  {name} = var.{name}\n"
            for name in (
                "collection",
                "playbook",
                "hosts",
                "limit",
                "vars",
                "host_key_check",
                "generation",
                "timeout",
                "ansible_requirements",
            )
        )
        + "}\n",
    )
    env = dict(os.environ)
    env.update(
        XDG_CACHE_HOME=str(tmp_path / "cache"),
        UV_CACHE_DIR=os.environ.get("UV_CACHE_DIR", str(Path.home() / ".cache/uv")),
        ANSIBLE_SSH_ARGS=(
            "-F /dev/null -o BatchMode=yes -o IdentitiesOnly=yes "
            f"-o UserKnownHostsFile={sshd.known_hosts}"
        ),
        ANSIBLE_PYTHON_INTERPRETER=sys.executable,
        TF_IN_AUTOMATION="1",
        CHECKPOINT_DISABLE="1",
        GIT_CONFIG_GLOBAL="/dev/null",
    )
    command(["tofu", "init", "-input=false", "-no-color"], directory, env)
    return Root(
        directory,
        env,
        {
            "collection": {"source": str(collection)},
            "playbook": "fixture.probe.echo",
            "hosts": {
                "node": {
                    "address": "127.0.0.1",
                    "port": sshd.port,
                    "user": sshd.user,
                    "ssh_private_key_file": str(sshd.key),
                },
            },
            "vars": {"out_dir": str(out_dir)},
        },
        out_dir,
        collection,
    )


def apply(root: Root, tfvars: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    """Apply public inputs, returning failures for the test to inspect."""
    (root.path / "terraform.tfvars.json").write_text(json.dumps(tfvars))
    return command(
        ["tofu", "apply", "-auto-approve", "-input=false", "-no-color"],
        root.path,
        root.env,
        check=False,
    )


def plan_actions(root: Root, tfvars: dict[str, Any]) -> list[str]:
    """Read resource replacement actions from a saved plan, not output text."""
    (root.path / "terraform.tfvars.json").write_text(json.dumps(tfvars))
    command(
        ["tofu", "plan", "-input=false", "-no-color", "-out=plan"],
        root.path,
        root.env,
    )
    result = command(["tofu", "show", "-json", "plan"], root.path, root.env)
    changes = json.loads(result.stdout)["resource_changes"]
    actions: list[str] = [
        action
        for change in changes
        if change["type"] == "terraform_data" and change["name"] == "run"
        for action in change["change"]["actions"]
    ]
    return actions


def runs(out_dir: Path) -> int:
    """Count successful fixture invocations from their append-only log."""
    path = out_dir / "runs.log"
    return len(path.read_text().splitlines()) if path.exists() else 0
