#!/usr/bin/env bash
# Build an isolated CI environment for one uv workspace member (backlog F1-06, F1-14, ADR-12).
#
# Usage: .github/scripts/sync-member.sh <package-name>     e.g. order-service
#
# `uv sync --package <member>` installs exactly:
#   1. the member under test and its declared dependencies, and
#   2. the member's own `dev` dependency group: ruff, pytest and test-only packages, never a
#      workspace member (enforced by libs/platform/tests/test_import_boundaries.py),
# at the versions pinned in uv.lock.
#
# Why not `uv sync --group dev` at the root: the root `dev` group lists every workspace member,
# so it would install all services and hide undeclared dependencies or cross-service imports.
#
# Run the tools afterwards with `uv run --no-sync ...`, so nothing re-syncs the environment
# against the root project.
#
# Honors UV_PROJECT_ENVIRONMENT (default .venv in CI). Outside CI (CI not "true") it refuses
# to run without UV_PROJECT_ENVIRONMENT, so it never rewrites the developer's shared .venv.
set -euo pipefail

package="${1:?usage: sync-member.sh <package-name>}"
if [ "${CI:-}" != "true" ] && [ -z "${UV_PROJECT_ENVIRONMENT:-}" ]; then
  echo "error: outside CI this script would rewrite the shared .venv." >&2
  echo "Set a scratch environment first, e.g. UV_PROJECT_ENVIRONMENT=.venv-$package" >&2
  exit 2
fi
env_dir="${UV_PROJECT_ENVIRONMENT:-.venv}"

# Member, its declared dependencies and its tools-only dev group; --locked fails if uv.lock is
# stale.
uv sync --locked --package "$package"

echo "Environment for $package:"
uv pip list --python "$env_dir"
