"""db-setup's seed (src/seed.py): runs as the seed job (SEED_USER), idempotent, fails loud."""
import pytest
from ajna_cloud.data_errors import DataAccessDenied, DataCallFailed, DataUnavailable

from src import seed
from tests.data_fakes import data_error


class _Db:
    def __init__(self, rows=None, read_ok=True, upsert_ok=True, tenant_id="acme"):
        self.rows = list(rows or [])
        self.read_ok = read_ok
        self.upsert_ok = upsert_ok
        self.tenant_id = tenant_id
        self.upserts = []

    def query(self, table, filters=None, limit=50, use_cache=True, **kw):
        assert use_cache is False, "a read that gates a write must not use the cache"
        if not self.read_ok:
            raise data_error(DataUnavailable, "QUERY", table, "METADATA_ERROR")
        return {"success": True, "data": {"records": self.rows}}

    def upsert(self, table, records, filters=None, **kw):
        if not self.upsert_ok:
            raise data_error(DataAccessDenied, "UPSERT", table)
        self.upserts.append((table, records, filters))
        return {"success": True}


def test_seeds_the_tenant_config_row_when_missing():
    db = _Db()
    seed.seed_defaults(db, {})
    [(table, records, filters)] = db.upserts
    assert table == "app_tenant_config"
    row = records[0]
    assert row["id"] == "tenant-config-acme"          # stable id: a re-run cannot double it
    assert row["tenant_id"] == "acme" and row["company_name"] == "acme"
    assert row["status"] == "active" and row["created_at"]
    assert filters == [{"field": "id", "operator": "in", "value": ["tenant-config-acme"]}]


def test_an_existing_row_is_left_alone():
    db = _Db(rows=[{"tenant_id": "acme", "company_name": "Acme Ltd"}])
    seed.seed_defaults(db, {})
    assert db.upserts == []


@pytest.mark.parametrize("db", [
    _Db(read_ok=False),      # unreadable is not empty: never write blind
    _Db(upsert_ok=False),    # a refused write is a failed seed
])
def test_a_failed_data_call_fails_the_seed_job(db):
    """The data error is raised, so the one-shot seed job is reported failed and fires again."""
    with pytest.raises(DataCallFailed):
        seed.seed_defaults(db, {})
    assert db.upserts == []


def test_a_seed_job_without_a_tenant_fails():
    """The job client always acts for one tenant."""
    with pytest.raises(seed.SeedFailed):
        seed.seed_defaults(_Db(tenant_id=""), {})


def test_the_seed_never_reads_a_person():
    """The seed job has no context['auth']; seed_fn must not need one."""
    db = _Db()
    seed.seed_defaults(db, {"auth": None})
    assert db.upserts
