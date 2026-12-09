"""Live database isolation and init idempotency (backlog F1-12, SAD 8.1, ADR-03; I1-04 review).

Against the real PostgreSQL of the Compose stack:

* each of the seven service roles connects to its own database (7 succeed) and is refused by
  the other six, by `postgres` and by `template1` (`CONNECT` revoked from `PUBLIC`);
* the roles are plain login roles (no superuser, createdb, createrole);
* running `01-create-service-databases.sh` twice more changes nothing: roles (including the
  password hashes), databases, owners, ACLs and extensions are identical before and after.
"""

import pytest
from e2e_stack import Stack, read_env_value

SERVICES = (
    "identity",
    "restaurant",
    "catalog",
    "conversation",
    "order",
    "notification",
    "analytics",
)
FOREIGN = ("postgres", "template1")
INIT = "/docker-entrypoint-initdb.d/01-create-service-databases.sh"


def connect_as(stack: Stack, role: str, database: str):
    """`select current_database()` as `role` over TCP with its password, inside the container."""
    password = read_env_value(f"{role.upper()}_DB_PASSWORD")
    return stack.compose(
        "exec", "-T", "-e", f"PGPASSWORD={password}", "postgres",
        "psql", "-h", "127.0.0.1", "-U", role, "-d", database, "-At", "-c",
        "select current_database()",
    )  # fmt: skip


def snapshot(stack: Stack) -> dict[str, list[list[str]]]:
    return {
        "roles": stack.psql(
            "postgres",
            "select rolname, rolsuper, rolcreatedb, rolcreaterole, rolcanlogin, rolinherit, "
            "rolreplication, rolbypassrls, rolconnlimit, rolpassword from pg_authid "
            "where rolname = any(string_to_array('" + ",".join(SERVICES) + "', ',')) "
            "order by rolname",
        ),
        "databases": stack.psql(
            "postgres",
            "select datname, pg_get_userbyid(datdba), datacl::text from pg_database "
            "order by datname",
        ),
        "extensions": stack.psql(
            "conversation_db", "select extname, extversion from pg_extension order by extname"
        ),
    }


def run_init(stack: Stack) -> None:
    result = stack.compose("exec", "-T", "postgres", "bash", INIT)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "service databases and roles are in place" in result.stdout + result.stderr


@pytest.mark.parametrize("role", SERVICES)
def test_role_connects_only_to_its_own_database(stack: Stack, role: str) -> None:
    own = connect_as(stack, role, f"{role}_db")
    assert own.returncode == 0, own.stderr
    assert own.stdout.strip() == f"{role}_db"

    for database in (*(f"{s}_db" for s in SERVICES if s != role), *FOREIGN):
        refused = connect_as(stack, role, database)
        assert refused.returncode != 0, f"{role} must not connect to {database}"
        assert "permission denied" in refused.stderr.lower(), refused.stderr
        assert refused.stdout.strip() == ""


def test_roles_are_not_privileged_and_own_their_database(stack: Stack) -> None:
    rows = snapshot(stack)
    roles = {row[0]: row[1:5] for row in rows["roles"]}
    assert set(roles) == set(SERVICES)
    assert all(flags == ["f", "f", "f", "t"] for flags in roles.values()), roles  # login only
    owners = {row[0]: row[1] for row in rows["databases"]}
    assert all(owners[f"{role}_db"] == role for role in SERVICES), owners


def test_init_script_run_twice_changes_nothing(stack: Stack) -> None:
    before = snapshot(stack)
    assert len(before["roles"]) == 7
    assert {name for name, _ in before["extensions"]} >= {"vector", "pg_trgm"}

    run_init(stack)
    assert snapshot(stack) == before
    run_init(stack)
    assert snapshot(stack) == before

    # The roles still work with their original passwords after the re-runs.
    assert connect_as(stack, "order", "order_db").returncode == 0
