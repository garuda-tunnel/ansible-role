"""Integration contracts for create, no-op, replacement and failed-run retry.

All runs use an isolated root and current-user loopback SSH; run with pytest.
No live infrastructure or destroy-time host rollback is exercised.
"""

from __future__ import annotations

import json
import shutil
from typing import TYPE_CHECKING

import pytest
from conftest import MODULE, Root, apply, command, plan_actions, runs

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.integration


def test_reapply_without_changes_runs_nothing(root: Root) -> None:
    """Keep a successful run stable without input changes.

    Validates: idempotent Terraform lifecycle, Code: main.tf::run.
    Assertion: the plan is empty and the second apply has no host effects.
    Method: apply, plan with detailed exit code, reapply and count markers.
    """
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    assert runs(root.out_dir) == 1
    plan = command(
        ["tofu", "plan", "-detailed-exitcode", "-input=false", "-no-color"],
        root.path,
        root.env,
        check=False,
    )
    assert plan.returncode == 0, plan.stdout + plan.stderr
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    assert runs(root.out_dir) == 1


@pytest.mark.parametrize(
    "trigger",
    [
        "collection_ref",
        "playbook",
        "host_address",
        "host_vars",
        "limit",
        "vars",
        "timeout",
        "generation",
        "requirements_content",
        "local_tree",
    ],
)
# Enumerate independent public triggers explicitly so each failure names its input.
def test_each_trigger_reruns(  # noqa: C901, PLR0912
    root: Root,
    git_collection: Path,
    trigger: str,
) -> None:
    """Replace a successful run when exactly one trigger changes.

    Validates: the complete run hash, Code: locals.tf::run_hash.
    Assertion: each change plans delete/create and adds exactly one marker.
    Method: apply the baseline, edit one input/content item, plan and apply.
    """
    pin = root.path / "requirements.txt"
    if trigger == "collection_ref":
        root.tfvars["collection"] = {
            "source": f"git+{git_collection.as_uri()}",
            "ref": "v0.1.0",
        }
    if trigger == "requirements_content":
        shutil.copyfile(MODULE / "requirements.txt", pin)
        root.tfvars["ansible_requirements"] = str(pin)
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    assert runs(root.out_dir) == 1

    if trigger == "collection_ref":
        root.tfvars["collection"]["ref"] = "v0.2.0"
    elif trigger == "playbook":
        root.tfvars["playbook"] = "fixture.probe.fail"
    elif trigger == "host_address":
        root.tfvars["hosts"]["node"]["address"] = "127.0.0.2"
    elif trigger == "host_vars":
        root.tfvars["hosts"]["node"]["vars"] = {"probe_host_var": "changed"}
    elif trigger == "limit":
        root.tfvars["limit"] = ["node"]
    elif trigger == "vars":
        root.tfvars["vars"]["probe_vars"] = {"changed": True}
    elif trigger == "timeout":
        root.tfvars["timeout"] = "31m"
    elif trigger == "generation":
        root.tfvars["generation"] = "rebuilt"
    elif trigger == "requirements_content":
        pin.write_text(pin.read_text() + "# Changed pin content\n")
    else:
        echo = root.collection / "playbooks/echo.yml"
        echo.write_text(echo.read_text() + "\n# Changed content\n")

    assert plan_actions(root, root.tfvars) == ["delete", "create"]
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    assert runs(root.out_dir) == 2
    if trigger == "collection_ref":
        assert json.loads((root.out_dir / "node.json").read_text())["version"] == 2


def test_local_tree_edit_outside_content_keeps_the_hash(root: Root) -> None:
    """Ignore development files that are outside installed collection content.

    Validates: content-only hashing, Code: locals.tf::collection_tree_hash.
    Assertion: README, .git and .venv edits do not replace the run.
    Method: apply, edit excluded files, then inspect a real saved plan.
    """
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    (root.collection / "README.md").write_text("Edited development notes\n")
    for directory in (".git", ".venv"):
        (root.collection / directory).mkdir()
        (root.collection / directory / "metadata").write_text("Development only\n")
    assert plan_actions(root, root.tfvars) == ["no-op"]


def test_failed_create_is_retried(root: Root) -> None:
    """Retry a failed initial run instead of treating it as converged.

    Validates: failure lifecycle, Code: main.tf::terraform_data.run.
    Assertion: failure taints state and the same inputs later run successfully.
    Method: create with a failure marker, inspect state, remove it and apply.
    """
    root.tfvars["playbook"] = "fixture.probe.fail"
    marker = root.out_dir / "fail"
    marker.touch()
    result = apply(root, root.tfvars)
    assert result.returncode != 0
    state = json.loads(command(["tofu", "show", "-json"], root.path, root.env).stdout)
    resource = state["values"]["root_module"]["child_modules"][0]["resources"][0]
    assert resource["tainted"] is True
    marker.unlink()
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    assert runs(root.out_dir) == 1


def test_failed_rerun_is_retried(root: Root) -> None:
    """Do not lose a retry after replacing an already successful run.

    Validates: retry after replacement, Code: main.tf::terraform_data.run.
    Assertion: the failed replacement retries, then becomes a stable no-op.
    Method: succeed, change vars while failing, remove the marker and retry.
    """
    root.tfvars["playbook"] = "fixture.probe.fail"
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    marker = root.out_dir / "fail"
    marker.touch()
    root.tfvars["vars"]["probe_vars"] = "changed"
    assert apply(root, root.tfvars).returncode != 0
    marker.unlink()
    result = apply(root, root.tfvars)
    assert result.returncode == 0, result.stdout + result.stderr
    assert runs(root.out_dir) == 2
    assert plan_actions(root, root.tfvars) == ["no-op"]
