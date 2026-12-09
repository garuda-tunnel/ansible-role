"""Real SSH transport of public vars, delegation, and collection cache behavior.

Run with pytest; all source repositories and outputs are disposable local paths.
"""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
from typing import TYPE_CHECKING

import pytest
from conftest import Root, apply

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.integration


def test_vars_arrive_unchanged(root: Root) -> None:
    """Preserve structured data and shell metacharacters literally over SSH.

    Validates: environment/file transport, Code: scripts/run.sh.
    Assertion: decoded host data equals the original nested JSON and string.
    Method: apply mixed public values and decode the remote fixture output.
    """
    probe = {
        "list": [1, "two", None, True, {"k": "v"}],
        "map": {"a": {"b": [False]}},
        "quote": 'it\'s "q"',
        "newline": "l1\nl2",
        "unicode": "Grüße",
        "null": None,
        "shell": "$HOME `id`; true",
    }
    host_var = "it's\nhost $USER"
    root.tfvars["vars"]["probe_vars"] = probe
    root.tfvars["hosts"]["node"]["vars"] = {"probe_host_var": host_var}
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    received = json.loads((root.out_dir / "node.json").read_text())
    assert received["vars"] == probe
    assert received["host_var"] == host_var
    assert received["user"] == root.tfvars["hosts"]["node"]["user"]


def test_delegate_to_head_reaches_the_head_address(root: Root) -> None:
    """Retain delegation-only inventory hosts while limiting play targets.

    Validates: inventory/limit separation, Code: locals.tf and scripts/run.sh.
    Assertion: delegation uses the head address without playing on the head.
    Method: limit to target, delegate printenv, inspect its SSH server address.
    """
    target = copy.deepcopy(root.tfvars["hosts"]["node"])
    head = copy.deepcopy(target)
    head["address"] = "127.0.0.2"
    root.tfvars["hosts"] = {"target": target, "head": head}
    root.tfvars["limit"] = ["target"]
    root.tfvars["vars"]["head"] = "head"
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (root.out_dir / "delegated.txt").read_text().split()[2] == "127.0.0.2"
    assert not (root.out_dir / "head.json").exists()


def test_cached_collection_survives_source_loss(
    root: Root,
    git_collection: Path,
) -> None:
    """Reuse a completed immutable git install without reading its source.

    Validates: cache reuse, Code: scripts/run.sh::git collection cache.
    Assertion: a new playbook run succeeds after deleting the source repo.
    Method: install a tag, delete its repo, change vars, and apply again.
    """
    root.tfvars["collection"] = {
        "source": f"git+{git_collection.as_uri()}",
        "ref": "v0.1.0",
    }
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    shutil.rmtree(git_collection)
    root.tfvars["vars"]["probe_vars"] = "after source loss"
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads((root.out_dir / "node.json").read_text())["vars"] == (
        "after source loss"
    )


def test_parallel_runs_share_one_cache_entry(root: Root, git_collection: Path) -> None:
    """Publish one complete cache entry under concurrent first installs.

    Validates: atomic cache publication, Code: scripts/run.sh::mv -T.
    Assertion: both runs succeed with one entry and no losing staging trees.
    Method: apply two for_each instances of the same uncached git revision.
    """
    main = root.path / "main.tf"
    main.write_text(
        main.read_text()
        .replace('module "run" {', 'module "run" {\nfor_each = toset(["one", "two"])')
        .replace(
            "vars = var.vars",
            'vars = merge(var.vars, {out_dir = "${var.vars.out_dir}/${each.key}"})',
        ),
    )
    for name in ("one", "two"):
        (root.out_dir / name).mkdir()
    root.tfvars["collection"] = {
        "source": f"git+{git_collection.as_uri()}",
        "ref": "v0.1.0",
    }
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    cache = root.path.parent / "cache/ansible-role/collections"
    entries = list(cache.iterdir())
    assert len(entries) == 1
    assert not list(cache.rglob("*.tmp.*"))
    assert [path.name for path in entries[0].iterdir()] == ["ansible_collections"]
    for name in ("one", "two"):
        assert (
            json.loads((root.out_dir / name / "node.json").read_text())["user"]
            == (root.tfvars["hosts"]["node"]["user"])
        )


def test_collection_install_failure_stops_before_playbook(root: Root) -> None:
    """Do not execute a stale or unrelated playbook after installation fails.

    Validates: fail-fast install, Code: scripts/run.sh.
    Assertion: apply fails without running a playbook or publishing cache data.
    Method: apply an immutable tag from a nonexistent local git repository.
    """
    root.tfvars["collection"] = {
        "source": "git+file:///nonexistent.git",
        "ref": "v0.1.0",
    }
    result = apply(root, root.tfvars)
    assert result.returncode != 0
    assert not (root.out_dir / "runs.log").exists()
    cache = root.path.parent / "cache/ansible-role/collections"
    key = hashlib.sha256(b"git+file:///nonexistent.git\nv0.1.0").hexdigest()
    assert not (cache / key).exists()
    assert not list(cache.rglob("*.tmp.*"))


@pytest.mark.parametrize("stage_kind", ["missing", "empty"])
def test_successful_install_without_content_is_not_cached(
    root: Root,
    stage_kind: str,
) -> None:
    """Refuse incomplete cache artifacts even if the installer reports success.

    Validates: publication guard, Code: scripts/run.sh::git collection install.
    Assertion: no successful apply, completed cache key, or staging leftovers.
    Method: stub only install-side effects to omit collection content.
    """
    directory = root.path / "uv-bin"
    directory.mkdir()
    wrapper = directory / "uv"
    wrapper.write_text(
        '#!/bin/sh\nwhile [ "$#" -gt 0 ]; do\n'
        '  if [ "$1" = "-p" ] && [ "$UV_STAGE_KIND" = empty ]; then\n'
        '    mkdir -p "$2/ansible_collections"\n'
        "  fi\n  shift\ndone\nexit 0\n",
    )
    wrapper.chmod(0o700)
    root.env.update(
        PATH=f"{directory}:{root.env['PATH']}",
        UV_STAGE_KIND=stage_kind,
    )
    root.tfvars["collection"] = {
        "source": "git+file:///nonexistent.git",
        "ref": "v0.1.0",
    }
    result = apply(root, root.tfvars)
    assert result.returncode != 0
    cache = root.path.parent / "cache/ansible-role/collections"
    assert list(cache.iterdir()) == []
