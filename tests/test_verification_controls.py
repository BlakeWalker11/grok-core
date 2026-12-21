"""Offline regression tests: no network or credentials."""
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import threading
import time
import unittest
from unittest.mock import patch
import os

import boss, database, decision, guard, telegram_control as tg, whale, whale_monitor
from test_core import W, W2, candidate, buy_transaction, sig


class VerificationControls(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.db=Path(self.tmp.name)/"isolated.sqlite"
        self.patches=[patch.object(m,"DB_NAME",self.db) for m in (database,guard,whale,boss)]
        for p in self.patches: p.start()
        self.addCleanup(self.tmp.cleanup)
        for p in self.patches: self.addCleanup(p.stop)
        database.initialize_database()
        whale_monitor.initialize()

    def q(self,sql,args=()):
        with sqlite3.connect(self.db) as c:
            return c.execute(sql,args).fetchall()

    def approval(self):
        database.save_token(candidate())
        with sqlite3.connect(self.db) as c:
            c.execute("UPDATE core_candidates SET state='REVIEW'")
            return c.execute("INSERT INTO guard_results(address,pair_address,passed) VALUES('mint','pool',1)").lastrowid

    def test_legacy_guard_approval_rejected(self):
        self.approval()
        self.assertFalse(database.is_guard_approved("mint","pool"))

    def test_guard_evidence_exact_fresh_complete(self):
        ident=self.approval()
        self.assertFalse(database.is_guard_approved("mint","pool"))
        with sqlite3.connect(self.db) as c:
            c.executemany("INSERT INTO guard_evidence VALUES(?,1,?,'PASS','fixture','fixture',?)",
                          [(ident,k,int(time.time())) for k in decision.GUARD_CHECKS])
        self.assertTrue(database.is_guard_approved("mint","pool"))
        self.assertFalse(database.is_guard_approved("mint","different"))
        with sqlite3.connect(self.db) as c:
            c.execute("UPDATE guard_evidence SET started_at=started_at-61 WHERE check_name='sell_simulation'")
        self.assertFalse(database.is_guard_approved("mint","pool"))

    def test_newer_snapshot_invalidates_guard(self):
        ident=self.approval()
        with sqlite3.connect(self.db) as c:
            c.executemany("INSERT INTO guard_evidence VALUES(?,1,?,'PASS','fixture','fixture',?)",
                          [(ident,k,int(time.time())) for k in decision.GUARD_CHECKS])
        database.save_token(candidate())
        self.assertFalse(database.is_guard_approved("mint","pool"))

    def test_guard_stores_all_fourteen_checks(self):
        database.save_token(candidate())
        with patch.object(guard,"check_authorities",return_value=[]),patch.object(guard,"check_holders",return_value=[]),patch.object(guard,"check_pool",return_value=[]),patch.object(guard.time,"sleep"):
            guard.main()
        rows=dict(self.q("SELECT check_name,outcome FROM guard_evidence"))
        self.assertEqual(set(rows),set(decision.GUARD_CHECKS))
        self.assertEqual(rows["mint_revoked"],"PASS")
        self.assertEqual(rows["top10_lt_25pct"],"UNKNOWN")
        self.assertEqual(rows["lp_locked_30d"],"UNKNOWN")
        self.assertFalse(database.is_guard_approved("mint","pool"))

    def test_guard_concentration_lower_bound(self):
        checks,_=guard.build_evidence([],["High top 10 concentration"],[],1000,50000,time.time())
        self.assertIs(checks["top10_lt_25pct"],False)
        checks,_=guard.build_evidence([],[],["missing pool"],1000,50000,time.time())
        self.assertIsNone(checks["stage_liquidity"])

    def test_fee_evidence_on_saved_trade(self):
        t=buy_transaction()
        whale.enqueue_wallet_signatures(W,[sig("buy",100)])
        self.assertTrue(whale.store_queued_trade(t,whale.load_pending_transactions(W)[0],whale.extract_trade_amounts(t,W)))
        self.assertEqual(self.q("SELECT wallet_fee_lamports,verified_block_time FROM whale_transaction_queue"),[(5000,1700000000)])

    def test_failed_tx_fees_reconciled(self):
        t=buy_transaction()
        t["meta"]["err"]="failed"
        t["blockTime"]=int(time.time())
        whale.enqueue_wallet_signatures(W,[sig("buy",100)])
        with patch.object(whale,"fetch_wallet_transaction",return_value=t):
            self.assertEqual(whale.process_wallet_queue(W)["results"],{"FAILED":1})
        report=whale_monitor.wallet_report(W)
        self.assertEqual(report["known_nontrade_network_fees_30d_lamports"],5000)
        self.assertEqual(report["fee_evidence_gaps"],0)
        self.assertFalse(report["qualified"])

    def test_legacy_fee_unknown(self):
        whale.enqueue_wallet_signatures(W,[sig("old",100)])
        whale.update_transaction_status(W,"old","NO_TRADE")
        report=whale_monitor.wallet_report(W)
        self.assertEqual(report["fee_evidence_gaps"],1)
        self.assertFalse(report["qualified"])
        self.assertIn("Missing verified transaction fees or timestamps",report["qualification_blockers"])

    def test_orphan_trade_is_not_qualified(self):
        self.assertTrue(whale.save_whale_trade(buy_transaction(),W,"buy"))
        r=whale_monitor.wallet_report(W)
        self.assertEqual(r["orphaned_trades"],1)
        self.assertIsNone(r["partial_sol_pnl"])

    def test_watchlist_sync_freshness(self):
        whale_monitor.watch(W)
        with patch.object(whale,"fetch_wallet_signatures",return_value=[sig("a",1)]):
            whale_monitor.sync_recent(W)
        report=whale_monitor.wallet_report(W)
        self.assertLessEqual(report["last_head_sync_age_seconds"],2)
        self.assertIn("1 PENDING transactions",report["qualification_blockers"])
        self.assertFalse(report["qualified"])

    def update(self,uid=1,text="/kill",owner=42,chat=42,kind="private",age=0,forward=False):
        m={"from":{"id":owner,"is_bot":False},"chat":{"id":chat,"type":kind},
           "text":text,"date":int(time.time())-age}
        if forward: m["forward_origin"]={"type":"user"}
        return {"update_id":uid,"message":m}

    def test_owner_kill_persistent_and_idempotent(self):
        boss.set_veto(False,"fixture only")
        action,reply=tg.apply_update(self.update(),42)
        self.assertEqual(action,"kill")
        self.assertIn("veto enabled",reply)
        self.assertTrue(boss.main()["veto"])
        self.assertEqual(tg.apply_update(self.update(),42),(None,None))
        self.assertEqual(self.q("SELECT action FROM telegram_commands"),[("kill",)])
        self.assertEqual(tg.next_offset(),2)

    def test_unauthorized_or_group_ignored(self):
        boss.set_veto(False,"fixture only")
        for i,kw in enumerate(({"owner":43},{"chat":43},{"kind":"group"},{"forward":True},{"age":301},{"text":"go live"}),1):
            self.assertEqual(tg.apply_update(self.update(i,**kw),42),(None,None))
        self.assertFalse(boss.main()["veto"])
        self.assertEqual(self.q("SELECT COUNT(*) FROM telegram_commands"),[(0,)])

    def test_restart_retains_veto(self):
        boss.set_veto(False,"fixture only")
        event=threading.Event()
        settings=tg.Settings("1:fake",42)
        with patch.object(tg,"api",side_effect=[[self.update(text="restart")],True]) as api:
            self.assertEqual(tg.poll_once(settings,event),1)
            self.assertEqual(api.call_args_list[1].args[2]["chat_id"],42)
        self.assertTrue(event.is_set())
        self.assertTrue(boss.main()["veto"])
        self.assertFalse(boss.main()["live_enabled"])

    def test_reply_failure_does_not_undo_kill(self):
        event=threading.Event()
        with patch.object(tg,"api",side_effect=[[self.update()],RuntimeError("secret fake")]):
            tg.poll_once(tg.Settings("1:fake",42),event)
        self.assertTrue(boss.main()["veto"])
        self.assertEqual(tg.next_offset(),2)

    def test_config_never_represents_token(self):
        settings=tg.Settings("1:FAKE_TOKEN",42)
        self.assertNotIn("FAKE_TOKEN",repr(settings))
        with patch.dict(os.environ,{"TELEGRAM_OWNER_ID":"42","TELEGRAM_BOT_TOKEN":"invalid"},clear=True):
            with self.assertRaises(ValueError):
                tg.load_settings()

if __name__=="__main__":
    unittest.main()
