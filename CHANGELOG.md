# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
iteration numbers from the SAD (section 17.1) until the first tagged release.

## [Unreleased]

### Added (Iteration 0: bootstrap)

- Software Architecture Document moved to `docs/architecture/SAD.md`.
- `CLAUDE.md` with project rules, architecture invariants, team roles and human checkpoints.
- `docs/decisions.md`: ADR log seeded with ADR-01 to ADR-12 and a template.
- `docs/backlog.md`: iterations 0 to 4, Iteration 1 broken into tasks.
- Claude Code agent definitions (`implementer`, `reviewer`, `docs-writer`), project settings and a ruff formatting hook.
- `.gitignore`, `.env.example`, `.python-version` (3.12), MIT `LICENSE`, `README.md`.

### Changed (Iteration 1)

- ADR-15 (per-member CI pipelines with isolated environments) added to `docs/decisions.md` and SAD section 14; SAD 12.5 closing sentence refined.
- ADR-16 (I1-02 contract decisions) added to `docs/decisions.md` and SAD section 14; SAD 4.2 now lists `RestaurantRegistered` among Order's consumed events.
- ADR-15 and ADR-16 updated: isolated CI environments use per-member `dev` groups (F1-14); retry semantics of `max_attempts`, access token claims and gateway problem types recorded (F1-20).
