"""Recovery and privacy tests using only disposable databases and synthetic calls."""
from contextlib import closing
import sqlite3

import pytest

from app.db.connection import connect
from app.db.device_b_receipt_migration import migrate_device_b_receipts
from app.services.device_b_recovery_draft import recover_abandoned
from app.services.device_ask_execution_draft import admit_simulation, finish_simulated_ask
from app.services.device_auth import DeviceAuthError
from app.services.cleanup import delete_session_rows
from test_device_a2_a3_integration import database, client
from test_device_ask_draft import authorized, args, CONFIG, SETTINGS


@pytest.fixture
def final_db(authorized):
    with closing(connect()) as db:
        migrate_device_b_receipts(db)
    return authorized


def start(final_db,**changes):
    with closing(connect()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        return admit_simulation(db,CONFIG,SETTINGS,**args(final_db,**changes))


def recover(now):
    with closing(connect()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        return recover_abandoned(db,now)


def test_recovery_preserves_cost_and_blocks_late_worker(final_db):
    marker=start(final_db)
    with closing(connect()) as db:
        lease,ceiling=db.execute("SELECT lease_until,ceiling_micros FROM yaya_agent_calls").fetchone()
    assert recover(lease-1)=={"failedBeforeDispatch":0,"unknown":0}
    assert recover(lease)=={"failedBeforeDispatch":0,"unknown":1}
    assert recover(lease+1)=={"failedBeforeDispatch":0,"unknown":0}
    with closing(connect()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        assert not finish_simulated_ask(db,marker,CONFIG,SETTINGS,outcome="SUCCEEDED",
                                       actual_micros=0,**args(final_db))
        assert tuple(db.execute("SELECT ceiling_micros,settled_micros,lease_until FROM yaya_agent_calls").fetchone())==(ceiling,None,0)
    with pytest.raises(DeviceAuthError) as exc:
        start(final_db)
    assert exc.value.code=="REQUEST_OUTCOME_UNKNOWN"
    with pytest.raises(DeviceAuthError) as exc:
        start(final_db,body=args(final_db)["body"]|{"clientEventId":"different"})
    assert exc.value.code=="PAID_SOURCE_UNRESOLVED"


def test_receipts_outlive_pairing_and_privacy_delete(final_db):
    marker=start(final_db)
    with closing(connect()) as db:
        migrate_device_b_receipts(db)
        before=tuple(db.execute("SELECT guardian_tag,session_tag,ceiling_micros FROM yaya_agent_calls").fetchone())
        with db:
            db.execute("DELETE FROM device_pairings WHERE session_id=1")
            assert db.execute("SELECT count(*) FROM draft_device_paid_receipts").fetchone()[0]==1
            delete_session_rows(db,1)
        assert db.execute("SELECT count(*) FROM draft_device_paid_receipts").fetchone()[0]==0
        assert db.execute("SELECT count(*) FROM draft_ask_ledger_links").fetchone()[0]==0
        assert db.execute("SELECT count(*) FROM draft_device_execution_capabilities").fetchone()[0]==0
        after=tuple(db.execute("SELECT guardian_tag,session_tag,ceiling_micros FROM yaya_agent_calls").fetchone())
        assert after[:2]!=before[:2] and after[2]==before[2]
        assert db.execute("PRAGMA foreign_key_check").fetchall()==[]


def test_refuse_legacy_receipt_schema(authorized):
    from app.services.device_paid_draft import DDL
    with closing(connect()) as db:
        db.executescript(DDL)
        with pytest.raises(sqlite3.Error):
            migrate_device_b_receipts(db)
        assert db.execute("SELECT 1 FROM sqlite_schema WHERE name='draft_ask_ledger_links'").fetchone() is None
