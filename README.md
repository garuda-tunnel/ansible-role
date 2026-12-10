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
  hosts      = { head = local.hosts.head }
}

module "worker" {
  source = "git::https://example.net/acme/ansible-role.git?ref=v1.0.0"

  collection = local.collection
  playbook   = "acme.k3s.join"
  hosts      = { head = local.hosts.head, worker = local.hosts.worker }
  limit      = ["worker"]
  vars       = { head = "head" }

  depends_on = [module.head]
}
```

Every host in `hosts` (address, port, user, key path and host vars) is part of
each call's hash, so pass a call only its execution hosts plus the hosts it
delegates to. With the whole map in every call, changing one node re-runs every
step. For per-node calls:
`hosts = { head = local.hosts.head, (each.key) = local.hosts[each.key] }` with
`limit = [each.key]`. Always set `limit` when delegation-only hosts are present,
or the play runs on them too.

`depends_on` only orders applies; it does not re-run downstream calls when an
upstream one re-runs. Share one `generation` across a chain when a rebuild must
re-run every step.

## Inputs

All inputs are public data. Exact validation rules live in
[variables.tf](variables.tf).

| Name | Type | Default | Contract |
|------|------|---------|----------|
| `collection` | `object({ source = string, ref = optional(string) })` | Required | A `git+https://`, `git+ssh://` or `git+file://` URL, with an immutable semver tag or lowercase 40-hex commit `ref`; branches are refused. `source` may not contain commas or whitespace; a collection inside a repository is addressed as `git+https://host/org/repo.git#/subdir/`. Alternatively, an absolute development directory containing `galaxy.yml`, with `ref` omitted. |
| `playbook` | `string` | Required | Lowercase `namespace.collection.playbook` FQCN. |
| `hosts` | `map(object(...))` | Required | Nonempty map of execution and delegation hosts, described below. |
| `limit` | `list(string)` | `null` | All hosts by default; otherwise a nonempty list of names from `hosts`. Set it whenever delegation-only hosts are present. |
| `vars` | `any` | `{}` | Object/map of public extra variables, including nested JSON values. Top-level `ansible_*` keys are refused. |
| `host_key_check` | `bool` | `true` | Verify SSH host keys using the caller's trust configuration; see [Host keys](#host-keys). |
| `generation` | `string` | `""` | Opaque re-run token, for example after a rebuild or secret rotation. |
| `timeout` | `string` | `"30m"` | Installation plus playbook budget: a positive integer followed by `s`, `m` or `h`. |
| `ansible_requirements` | `string` | `null` | Absolute path to an existing controller requirements file; null uses the module's pin file. Its contents are hashed. |

Each `hosts` entry has required `address`, `user` and `ssh_private_key_file`
strings, optional `port` (integer 1–65535, default 22), and optional `vars`
(`map(string)`, default `{}`). Key paths must be absolute controller paths.
Inventory names start with a letter or digit and otherwise contain only letters,
digits, `_`, `.` or `-`; `all`, `ungrouped`, `localhost` and `127.0.0.1` are
reserved. Addresses cannot start with `-` or contain whitespace; users must be
nonblank without whitespace. Host `vars` cannot contain `ansible_*` keys:
connection settings belong in the explicit host fields. Use top-level `vars` for
structured values.

No input, including nested values, may contain Jinja opening delimiters
`{{`, `{%` or `{#`, or a string starting with `#jinja2:` (Ansible's override
header makes such a string a template even without delimiters): Ansible would
treat these as controller-side template source. A space before `#jinja2:` makes
it literal text, which is accepted.

## What re-runs it

The replacement hash covers:

- Collection source and ref, playbook FQCN, and the generated inventory: every
  host passed in `hosts`, including per-host vars, and the host-key policy.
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

Marking any input `sensitive` replaces the streamed provisioner output (OpenTofu
behaviour), but a failed run's error still includes the tail (about 8 KiB) of
the output, so this is not redaction. `generation` is not part of the
provisioner configuration. Leave inputs unmarked to keep the logs.

Git installs never prompt: `GIT_TERMINAL_PROMPT=0` and, unless the caller set
`GIT_SSH_COMMAND`, `GIT_SSH` or `core.sshCommand`, `ssh -o BatchMode=yes`, both
for the collection install only. Provide keys through ssh-agent, `~/.ssh/config`
or those settings.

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
not trigger an apply. A hard kill can leave a stale `*.tmp.<pid>` staging
directory beside the entries; it is safe to `rm -rf`.

The cache is controller-local trust: collection code from it runs with your
privileges. `XDG_CACHE_HOME` (or `~/.cache`) must be private to the controller
user. A run refuses to use `ansible-role`, its `collections` directory or an
entry that is not owned by the current user or is writable by group or others.

Local collections install afresh in each run's temporary directory and never use
this cache.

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

The watcher notices the loss of the launching shell, not of OpenTofu itself: if
OpenTofu is SIGKILLed or OOM-killed in a way that leaves that shell alive, the
run continues until the timeout.

## Prerequisites

On the controller:

- OpenTofu >= 1.9 and Linux with `/proc`.
- procps-ng `ps` (BusyBox `ps` is insufficient).
- `env` with `--block-signal`: GNU coreutils >= 8.31 or uutils >= 0.10.
  BusyBox `env` is insufficient.
- A compatible `timeout`; uutils 0.10 and GNU coreutils 9.7 were verified with
  the real timeout/interrupt safety tests.
- `uv`, `git` and the OpenSSH client (`ssh`), plus access to the collection and
  pinned Python packages. Python >= 3.12 must be discoverable by uv, or uv must
  be allowed to download a managed interpreter. Git installs never prompt; see
  [Secrets](#secrets) for supplying SSH keys.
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
- Each JSON document handed to the run (inventory, vars) is limited to about
  128 KiB (Linux `MAX_ARG_STRLEN` for one environment string).
- Secret file paths in `vars` must be absolute controller paths: the run's
  working directory is the module directory, not yours.
- The default pin fixes versions, not hashes: `uv run --with-requirements` does
  not verify `--hash` lines (checked with uv 0.9), so a hash-locked file would be
  a false assurance.

## For collection authors

What the module guarantees to the playbook it runs:

- Target `hosts: all`. The inventory has only the implicit `all` and
  `ungrouped` groups; a play targeting any other group matches nothing and still
  exits 0.
- Top-level `vars` are extra vars: they override same-named host vars and
  `set_fact` cannot change them.
- Ansible and its dependencies come from the pinned package; collection
  dependencies are not installed (`--no-deps`).
- Controller-local tasks run with SIGINT and SIGTERM blocked: bound them with
  `timeout -k` or a SIGKILL-able design. They run with umask 077 and a private
  `TMPDIR` that is deleted when the run ends.
- Inherited `ANSIBLE_*` environment variables override the module's
  `ansible.cfg` (for example `ANSIBLE_LOG_PATH` can write task output to a file).

