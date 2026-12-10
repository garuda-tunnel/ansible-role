# Module rules

- This is a generic OpenTofu module: no consumer-specific names, host logic,
  credentials, private infrastructure identifiers or deployment assumptions.
  Use example domains and documentation/loopback addresses in examples.
- Write code comments, public documentation and commit messages in English.
- The only shell is `scripts/run.sh`, controller launch glue. Host behavior
  belongs in the caller's Ansible collection, not this module.
- Keep state hash-only; pass public inputs through the environment and private
  temporary files. Secret values belong in controller files read by playbooks,
  never in module inputs or state.
- Preserve immutable git refs, atomic cache publication, and whole-tree cleanup
  on timeout/interrupt. Do not weaken safety tests to accommodate a missing tool.
- Run the gates documented in [tests/README.md](tests/README.md) before committing.
- Semver: a change to the generated inventory or to how `run_hash` is built
  re-runs every consumer's apply, so it is breaking (major).
