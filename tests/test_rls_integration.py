"""Integration: real Postgres, real RLS. Skipped when CRM_TEST_DATABASE_URL unset.

Verifies the security core: cross-tenant isolation under the non-owner app
role, fail-closed missing context, admin visibility, agent audit trail.
"""
import os
import uuid

import psycopg
import pytest

OWNER_URL = os.environ.get("CRM_TEST_DATABASE_URL", "")
APP_URL = os.environ.get("CRM_TEST_APP_DATABASE_URL", "")

pytestmark = pytest.mark.skipif(not OWNER_URL or not APP_URL, reason="set CRM_TEST_DATABASE_URL + CRM_TEST_APP_DATABASE_URL")


@pytest.fixture(scope="session", autouse=True)
def migrated(monkeypatch_session):
    # Same ledger-aware path production uses (Dockerfile re-runs migrate on boot).
    import os

    from fin_crm.migrate import main as run_migrations

    monkeypatch_session.setitem(os.environ, "CRM_DATABASE_URL", OWNER_URL)
    run_migrations()
    yield


@pytest.fixture(scope="session")
def monkeypatch_session():
    from _pytest.monkeypatch import MonkeyPatch

    mp = MonkeyPatch()
    yield mp
    mp.undo()


@pytest.fixture()
def owner_conn():
    with psycopg.connect(OWNER_URL, autocommit=True) as conn:
        yield conn


def make_user(conn, role="agent") -> uuid.UUID:
    uid = uuid.uuid4()
    conn.execute(
        "INSERT INTO users (id, email, password_hash, role) VALUES (%s, %s, 'x', %s)",
        (str(uid), f"{uid}@test.local", role),
    )
    return uid


def app_conn_as(uid, role="agent"):
    conn = psycopg.connect(APP_URL)
    conn.execute(
        "SELECT set_config('app.user_id', %s, false), set_config('app.role', %s, false)",
        (str(uid), role),
    )
    return conn


class TestRLSIsolation:
    def test_agents_cannot_see_each_others_customers(self, owner_conn):
        alice, bob = make_user(owner_conn), make_user(owner_conn)
        owner_conn.execute(
            "INSERT INTO customers (owner_id, name, email) VALUES (%s, 'Alice Client', 'a@x.com')",
            (str(alice),),
        )
        with app_conn_as(bob) as bob_conn:
            rows = bob_conn.execute("SELECT count(*) FROM customers").fetchone()[0]
            assert rows == 0  # bob sees none of alice's rows
        with app_conn_as(alice) as alice_conn:
            rows = alice_conn.execute("SELECT count(*) FROM customers").fetchone()[0]
            assert rows == 1

    def test_no_context_fails_closed(self, owner_conn):
        make_user(owner_conn)
        owner_conn.execute(
            "INSERT INTO customers (owner_id, name, email) SELECT id, 'C', 'c@x.com' FROM users LIMIT 1"
        )
        with psycopg.connect(APP_URL) as conn:  # no set_config at all
            assert conn.execute("SELECT count(*) FROM customers").fetchone()[0] == 0

    def test_cannot_write_foreign_owner(self, owner_conn):
        alice, bob = make_user(owner_conn), make_user(owner_conn)
        with app_conn_as(bob) as conn:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(
                    "INSERT INTO customers (owner_id, name, email) VALUES (%s, 'Forged', 'f@x.com')",
                    (str(alice),),
                )
            conn.rollback()

    def test_admin_sees_all(self, owner_conn):
        alice = make_user(owner_conn)
        admin = make_user(owner_conn, role="admin")
        owner_conn.execute(
            "INSERT INTO customers (owner_id, name, email) VALUES (%s, 'AC', 'ac@x.com')", (str(alice),)
        )
        with app_conn_as(admin, role="admin") as conn:
            assert conn.execute("SELECT count(*) FROM customers").fetchone()[0] >= 1

    def test_interactions_hidden_via_customer_rls(self, owner_conn):
        alice, bob = make_user(owner_conn), make_user(owner_conn)
        cid = owner_conn.execute(
            "INSERT INTO customers (owner_id, name, email) VALUES (%s, 'AC', 'ac@x.com') RETURNING id",
            (str(alice),),
        ).fetchone()[0]
        owner_conn.execute(
            "INSERT INTO interactions (customer_id, author_id, kind, body) VALUES (%s, %s, 'note', 'secret')",
            (cid, str(alice)),
        )
        with app_conn_as(bob) as conn:
            assert conn.execute("SELECT count(*) FROM interactions").fetchone()[0] == 0

    def test_audit_rows_scoped_to_self(self, owner_conn):
        alice, bob = make_user(owner_conn), make_user(owner_conn)
        owner_conn.execute(
            "INSERT INTO audit_log (user_id, action) VALUES (%s, 'agent.draft')", (str(alice),)
        )
        with app_conn_as(bob) as conn:
            assert conn.execute("SELECT count(*) FROM audit_log").fetchone()[0] == 0
        with app_conn_as(alice) as conn:
            assert conn.execute("SELECT count(*) FROM audit_log").fetchone()[0] == 1