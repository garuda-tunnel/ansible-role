# Controller integration tests

Run on Linux with `/proc`, OpenTofu >= 1.9, uv, Python, OpenSSH client/server,
procps-ng `ps`/`pgrep`, git and shellcheck. `env --block-signal` is required
(GNU coreutils >= 8.31 or uutils >= 0.10; BusyBox is insufficient).
The parametrized timeout/interrupt tests need both the default `timeout` and
a GNU coreutils timeout binary named `gnutimeout` on PATH. On a GNU-only system,
provide a `gnutimeout` symlink to the installed GNU `timeout`; both parameters
then exercise GNU. The CI job installs GNU coreutils (including `env`) and
procps-ng explicitly and provides this symlink.

The server runs as the current user on a free loopback port with ephemeral
client and host keys; no remote stand or existing SSH credentials are needed.
The user account must permit key authentication. In the disposable Alpine CI
container only, the job removes the job user's locked password and creates
`/run/sshd`; the fixture still disables password authentication and binds only
loopback. Do not change a developer machine's account for these tests.
Keep `TMPDIR` short enough for Unix sockets; see the module prerequisites.

```sh
uv venv
uv pip install -r tests/requirements.txt   # linters only: tests/requirements-tools.txt
.venv/bin/pytest -v
tofu init
tofu test
.venv/bin/ruff check tests
.venv/bin/ruff format --check tests
.venv/bin/mypy --strict tests
.venv/bin/vulture tests
shellcheck scripts/run.sh
```

`interface.tftest.hcl` is plan-only input/inventory validation. The `integration`
marker identifies real `tofu apply` and SSH probes in `run/`: lifecycle and
individual triggers, structured/literal transport, delegation, immutable git
cache reuse/races, failed installs, secret-file isolation, timeout cleanup,
launcher-loss cleanup, git-install timeout without a leftover cache stage, a
private emptied `TMPDIR` and 0600 extra-vars file (via a transparent `uv`
wrapper), refusal of group/other-writable cache directories, refusal of the
`#jinja2:` override header, and inherited SSH arguments with both host-key
policies without writing unverified keys to the caller's known_hosts, and the
git no-prompt settings reaching only the collection install (never the playbook,
never overriding `GIT_SSH`, `GIT_SSH_COMMAND` or `core.sshCommand`). Not
covered: refusal of a cache directory owned by another user (needs a second
account).

Each test owns its state, local collection tree, output, and collection cache.
The Ansible package cache may be shared to avoid downloading pins per test.
`ANSIBLE_ROLE_MODULE_SOURCE` can select another module source for the same suite.
Failures to start the real server are reported as `NEEDS_CONTEXT`, never mocked.

No pytest-cov, mutmut or Python branch-deduplication gate: production logic is
HCL and shell, so those tools would measure Python test scaffolding, not this
module. Safety tests are also checked with temporary mutations: removing the
timeout wrapper, removing the launcher watcher, and disabling shell errexit.
Each mutation must fail its covering regression test.
