# ansible-role

An OpenTofu module for running one playbook from a versioned Ansible collection
against SSH hosts. Like `helm_release`, one module call represents one operation:
unchanged inputs do nothing on the next apply. Use separate calls and
`depends_on` to chain operations. The module has no knowledge of the collection's
content and installs nothing on targets beyond what the playbook itself does.

Ansible runs on the controller through isolated `uv run` environments using
[requirements.txt](requirements.txt). One `terraform_data.run` stores only a
replacement hash; there are no outputs or secret contents in state.

## Usage

This illustrative chain uses a fictional collection; its playbooks and variables
are defined by the collection, not this module.

```hcl
locals {
  collection = {
    source = "git+https://example.net/acme/k3s.git"
    ref    = "v1.0.0"
  }
  hosts = {
    head = {
      address              = "192.0.2.10"
      user                 = "operator"
      ssh_private_key_file = "/home/operator/.ssh/id_ed25519"
    }
    worker = {
      address              = "192.0.2.11"
      user                 = "operator"
      ssh_private_key_file = "/home/operator/.ssh/id_ed25519"
    }
  }
}

module "head" {
  source = "git::https://example.net/acme/ansible-role.git?ref=v1.0.0"

  collection = local.collection
  playbook   = "acme.k3s.bootstrap"
  hosts      = local.hosts
  limit      = ["head"]
}

module "worker" {
  source = "git::https://example.net/acme/ansible-role.git?ref=v1.0.0"

  collection = local.collection
  playbook   = "acme.k3s.join"
  hosts      = local.hosts
  limit      = ["worker"]
  vars       = { head = "head" }

  depends_on = [module.head]
}
```

Keep delegation hosts in `hosts` even when `limit` selects only workers. The
full inventory is available to the playbook; the limit selects execution hosts.

## Inputs

All inputs are public data. Exact validation rules live in
[variables.tf](variables.tf).

| Name | Type | Default | Contract |
|------|------|---------|----------|
| `collection` | `object({ source = string, ref = optional(string) })` | Required | A `git+https://`, `git+ssh://` or `git+file://` URL, with an immutable semver tag or lowercase 40-hex commit `ref`; branches are refused. `source` may not contain commas or whitespace; a collection inside a repository is addressed as `git+https://host/org/repo.git#/subdir/`. Alternatively, an absolute development directory containing `galaxy.yml`, with `ref` omitted. |
| `playbook` | `string` | Required | Lowercase `namespace.collection.playbook` FQCN. |
| `hosts` | `map(object(...))` | Required | Nonempty complete SSH inventory, described below. |
| `limit` | `list(string)` | `null` | All hosts by default; otherwise a nonempty list of names from `hosts`. |
| `vars` | `any` | `{}` | Object/map of public extra variables, including nested JSON values. Top-level `ansible_*` keys are refused. |
| `host_key_check` | `bool` | `true` | Verify SSH host keys using the caller's trust configuration; see [Host keys](#host-keys). |
| `generation` | `string` | `""` | Opaque re-run token, for example after a rebuild or secret rotation. |
| `timeout` | `string` | `"30m"` | Installation plus playbook budget: a positive integer followed by `s`, `m` or `h`. |
| `ansible_requirements` | `string` | `null` | Absolute path to an existing controller requirements file; null uses the module's pin file. Its contents are hashed. |

Each `hosts` entry has required `address`, `user` and `ssh_private_key_file`
strings, optional `port` (integer 1–65535, default 22), and optional `vars`
(`map(string)`, default `{}`). Key paths must be absolute controller paths.
Inventory names start with a letter or digit and otherwise contain only letters,
digits, `_`, `.` or `-`. Addresses cannot start with `-` or contain whitespace;
users must be nonblank without whitespace. Host `vars` cannot contain
`ansible_*` keys: connection settings belong in the explicit host fields.
Use top-level `vars` for structured values.

No input, including nested values, may contain Jinja opening delimiters
`{{`, `{%` or `{#`: Ansible would treat these as controller-side template source.

## What re-runs it

The replacement hash covers:

- Collection source and ref, playbook FQCN, and the complete generated inventory
  (including per-host vars and host-key policy).
- `limit`, `vars`, `timeout` and `generation`.
- The contents of the selected Ansible requirements file.
- For local collections, sorted filenames and contents under `galaxy.yml`,
  `meta/`, `playbooks/`, `roles/` and `plugins/`.

Local README, `.git` and `.venv` edits do not trigger a run. Git refs are assumed
immutable; moving a tag does not invalidate a cached collection. Rebuilds and
changes to files merely referenced by path require a changed `generation`.

## Secrets

Pass only controller paths to secret files. The playbook must read those files;
the module never reads a private key or secret file's contents. Rotating contents
without changing paths does not alter the hash: change `generation` explicitly.
Do not put credentials in collection URLs or secret values in `vars`.

Inventory and variables travel through environment variables into per-run 0600
files inside a private temporary directory. Cleanup removes them on success,
failure, timeout and interrupt. This is not log redaction: the collection owns
what its tasks print and must protect secret-bearing task output.

## Cache

Git collections are cached at
`${XDG_CACHE_HOME:-$HOME/.cache}/ansible-role/collections/<sha256(source + "\n" + ref)>`.
Installations publish atomically so concurrent first runs can share one entry.
The cache is never pruned. Removing the module's collection cache with `rm -rf`
is safe between runs; the next required run reinstalls it. Deletion alone does
not trigger an apply. Local collections install afresh in each run's temporary
directory and never use this cache.

## Host keys

The caller owns `known_hosts` and SSH trust setup; the module never enrolls a
host key. Inherited `ANSIBLE_SSH_ARGS` works, for example to select a caller-owned
`UserKnownHostsFile`. With `host_key_check = true`, those arguments are preserved:
an inherited `StrictHostKeyChecking=no` or `ControlPersist` can defeat checking
(including by reusing an existing connection). Supply compatible SSH arguments
and do not treat this input as an override of unsafe inherited configuration.
With `ANSIBLE_SSH_ARGS` unset, `host_key_check = true` verifies against the SSH default `known_hosts` of the controller user.

With `host_key_check = false`, strict checking is disabled and unverified keys
are not written to the caller's trust file. If `ANSIBLE_SSH_ARGS` is set,
`-o UserKnownHostsFile=/dev/null` is prepended to it. Without that environment
variable, the module's SSH keepalive defaults remain in effect.

## Failure

A failed create/replacement leaves the resource tainted; the next apply retries.
Collection-install failures stop before running the playbook and do not publish
an incomplete cache entry. There is no rollback of work already done on targets.

Timeout and interrupt stop the whole run tree through the launcher's
`stop_tree` supervisor, including Ansible workers in detached process groups,
and clean temporary files and this run's cache staging directory. Child INT/TERM
signals are blocked so the supervisor can freeze and kill the attached tree
before workers are reparented. Timeout reports exit 124; `timeout --kill-after=30s`
is the outer escalation guard, not the tree-cleanup mechanism.

## Prerequisites

On the controller:

- OpenTofu >= 1.9 and Linux with `/proc`.
- procps-ng `ps` (BusyBox `ps` is insufficient).
- `env` with `--block-signal`: GNU coreutils >= 8.31 or uutils >= 0.10.
  BusyBox `env` is insufficient.
- A compatible `timeout`; uutils 0.10 and GNU coreutils 9.7 were verified with
  the real timeout/interrupt safety tests.
- `uv`, `git` and the OpenSSH client (`ssh`), plus access to the collection and
  pinned Python packages.
- A short `TMPDIR` (or the default short system temporary path). SSH control
  sockets and Ansible controller sockets must fit the Unix-socket path limit;
  deeply nested workspace paths can exceed it.

The target must satisfy the chosen playbook's requirements. Test prerequisites
and controller-only checks are in [tests/README.md](tests/README.md).

## Limits

- `vars` is not validated against a collection-specific schema at plan time.
  Playbooks own their variables' semantics and validation.
- There is no destroy-time run, target cleanup or live drift detection.
- Collection dependencies are not installed (`--no-deps`); provide a
  self-contained collection or arrange its requirements separately.
- Cache storage is unbounded, and git tags must stay immutable.
