"""Strict paper integration tests. All market and approval fixtures are offline."""
from contextlib import closing
from decimal import Decimal as D
from pathlib import Path
import json
import sqlite3
import time
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import database, paper, paper_runtime as runtime, market_context, decision, boss, notifications, telegram_control, dashboard, readiness
from test_core import W,W2,W3,candidate,policy


class StrictPaperTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/"strict.sqlite"
        for m in (database,paper,boss):
            p=patch.object(m,"DB_NAME",self.db)
            p.start()
            self.addCleanup(p.stop)
        database.initialize_database()
        boss.main()
        self.now=int(time.time())

    def query(self,sql,args=()):
        with closing(sqlite3.connect(self.db)) as conn:
            return conn.execute(sql,args).fetchall()

    def market(self):
        return {"status":"OBSERVED","observed_at":self.now,"sol_1h_change":"0","mode":"STAND_DOWN"}

    def pair(self,price="1",mint=W,pair=W2):
        return {"baseToken":{"address":mint},"quoteToken":{"address":market_context.SOL},
                "pairAddress":pair,"chainId":"solana","dexId":"pumpswap",
                "priceUsd":price,"liquidity":{"usd":50000}}

    def candidate(self,mint=W,pair=W2):
        database.save_token(candidate(mint,pair))
        with closing(sqlite3.connect(self.db)) as c,c:
            row=c.execute("SELECT MAX(id) FROM token_snapshots").fetchone()[0]
            c.execute("UPDATE core_candidates SET state='KILLED' WHERE snapshot_id=?",(row,))
        return row

    def tick(self,price="1",*,quotes=None,approved=False):
        def fetch(_):
            return [self.pair(price)] if quotes is None else quotes
        with patch.object(market_context,"observe",return_value=self.market()):
            if approved:
                # ONLY offline test fixture: never a CLI or DB approval override.
                with patch.object(runtime,"strict_policy",return_value=(policy(),[])):
                    return runtime.tick(fetch,lambda:self.now,lambda:0)
            return runtime.tick(fetch,lambda:self.now,lambda:0)

    def test_readonly_report_does_not_seed(self):
        self.assertEqual(runtime.report()["status"],"NOT_ENABLED")
        self.assertEqual(self.query("SELECT COUNT(*) FROM sqlite_master WHERE name='paper_accounts'"),[(0,)])

    def test_one_virtual_account_persistent(self):
        self.assertTrue(runtime.initialize(self.now))
        self.assertFalse(runtime.initialize(self.now+1))
        self.assertEqual(runtime.report(now=self.now)["cash"],"100")
        self.assertEqual(runtime.report(now=self.now)["fee_bps"],"100")

    def test_legacy_simulator_fixture_cannot_be_adopted(self):
        paper.seed(1000)
        with self.assertRaises(RuntimeError):
            runtime.initialize(self.now)

    def test_no_fake_approval_and_quote_saved(self):
        ident=self.candidate()
        r=self.tick()
        self.assertEqual(r["fills"],0)
        self.assertEqual(r["blocked"],1)
        self.assertEqual(self.query("SELECT verdict,quote_price FROM paper_decisions"),[("BLOCKED","1")])
        reasons=json.loads(self.query("SELECT blockers FROM paper_decisions WHERE snapshot_id=?",(ident,))[0][0])
        self.assertIn("GUARD unknown: sell_simulation",reasons)
        self.assertTrue(any("WHALE" in r for r in reasons))
        self.assertEqual(runtime.report(now=self.now)["cash"],"100")

    def test_candidate_only_assessed_once(self):
        self.candidate()
        self.tick()
        self.now+=1
        self.assertEqual(self.tick()["blocked"],0)
        self.assertEqual(self.query("SELECT COUNT(*) FROM paper_decisions"),[(1,)])

    def test_exact_pool_no_substitution(self):
        self.candidate()
        self.tick(quotes=[self.pair("1",W,W3)])
        self.assertEqual(self.query("SELECT quote_price FROM paper_decisions"),[(None,)])
        self.assertIn("No current exact-pair",self.query("SELECT blockers FROM paper_decisions")[0][0])

    def test_malformed_zero_unsupported_and_duplicate_quotes(self):
        self.assertEqual(runtime.parse_quotes([self.pair("NaN"),self.pair("0")],{(W,W2)},self.now),{})
        self.assertEqual(runtime.parse_quotes([self.pair(),self.pair()],{(W,W2)},self.now),{})
        wrong=self.pair();wrong["quoteToken"]["address"]=W3
        self.assertEqual(runtime.parse_quotes([wrong],{(W,W2)},self.now),{})
        wrong=self.pair();wrong["chainId"]="ethereum"
        self.assertEqual(runtime.parse_quotes([wrong],{(W,W2)},self.now),{})

    def test_provider_failure_fails_closed(self):
        self.candidate()
        with patch.object(market_context,"observe",return_value=self.market()):
            def fetch(_):
                raise RuntimeError("network unavailable")
            self.assertEqual(runtime.tick(fetch,lambda:self.now,lambda:0)["fills"],0)
        self.assertIn("No current exact-pair",self.query("SELECT blockers FROM paper_decisions")[0][0])

    def test_stale_guard_evidence(self):
        ident=self.candidate()
        with closing(runtime._connect()) as conn,conn:
            conn.execute("UPDATE core_candidates SET state='REVIEW' WHERE snapshot_id=?",(ident,))
            r=conn.execute("INSERT INTO guard_results(address,symbol,pair_address,passed) VALUES(?,?,?,1)",(W,"T",W2))
            conn.executemany("INSERT INTO guard_evidence VALUES(?, ?, ?, 'PASS','fixture','fixture',?)",
                             [(r.lastrowid,ident,key,self.now-61) for key in decision.GUARD_CHECKS])
            row=conn.execute("SELECT t.*,c.state FROM token_snapshots t JOIN core_candidates c ON t.id=c.snapshot_id WHERE t.id=?",(ident,)).fetchone()
            self.assertFalse(runtime._guard_evidence(conn,row,self.now)[2])
        self.assertEqual(self.tick()["fills"],0)

    def test_all_fixture_evidence_still_needs_real_signal_providers(self):
        ident=self.candidate()
        with closing(runtime._connect()) as conn,conn:
            conn.execute("UPDATE core_candidates SET state='REVIEW' WHERE snapshot_id=?",(ident,))
            r=conn.execute("INSERT INTO guard_results(address,symbol,pair_address,passed) VALUES(?,?,?,1)",(W,"T",W2))
            conn.executemany("INSERT INTO guard_evidence VALUES(?, ?, ?, 'PASS','fixture','fixture',?)",
                             [(r.lastrowid,ident,key,self.now) for key in decision.GUARD_CHECKS])
            row=conn.execute("SELECT t.*,c.state FROM token_snapshots t JOIN core_candidates c ON t.id=c.snapshot_id WHERE t.id=?",(ident,)).fetchone()
            self.assertTrue(runtime._guard_evidence(conn,row,self.now)[2])
        self.assertEqual(self.tick()["fills"],0)

    def test_fixture_fill_charges_adverse_price_and_fee(self):
        self.candidate()
        self.assertEqual(self.tick(approved=True)["fills"],1)
        r=runtime.report(now=self.now)
        self.assertEqual(r["open_positions"][0]["pair"],W2)
        self.assertEqual(D(r["open_positions"][0]["entry"]),D("1.005"))
        self.assertGreater(D(r["modeled_fees"]),0)
        self.assertLess(D(r["marked_total_equity"]),100)
        self.assertEqual(self.query("SELECT verdict FROM paper_decisions"),[("FILLED",)])
        self.assertEqual(r["completed_positions"],0)

    def test_fixture_fill_exit_net_performance(self):
        self.candidate()
        self.tick(approved=True)
        self.now+=1
        self.tick(price="0.8")
        r=runtime.report(now=self.now)
        self.assertEqual(r["completed_positions"],1)
        self.assertEqual(r["wins"],0)
        self.assertEqual(r["win_rate"],"0")
        self.assertEqual(r["open_positions"],[])
        self.assertLess(D(r["realized_simulated_pnl"]),0)
        self.assertGreater(D(r["max_observed_drawdown"]),0)
        self.assertEqual(self.query("SELECT COUNT(*) FROM paper_events WHERE event='PAPER_EXIT'"),[(1,)])
        self.assertGreater(D(r["modeled_fees"]),D(".34"))

    def test_missing_market_mark_is_unknown_not_flat(self):
        self.candidate()
        self.tick(approved=True)
        self.now+=1
        self.tick(quotes=[])
        r=runtime.report(now=self.now)
        self.assertEqual(len(r["open_positions"]),1)
        self.assertIsNone(r["marked_total_equity"])
        self.assertIsNone(r["net_simulated_pnl"])

    def test_stale_report_does_not_show_equity(self):
        self.tick()
        self.assertIsNone(runtime.report(now=self.now+46)["net_simulated_pnl"])

    def test_kill_restores_no_entry_and_exits_at_next_quote(self):
        self.candidate()
        self.tick(approved=True)
        boss.set_veto(True,"Operator kill")
        self.assertTrue(self.query("SELECT stopped FROM paper_runtime")[0][0])
        self.now+=1
        self.tick(quotes=[])
        self.assertEqual(len(runtime.report(now=self.now)["open_positions"]),1)
        self.now+=1
        self.tick(price=".93")
        self.assertEqual(runtime.report(now=self.now)["open_positions"],[])
        self.assertEqual(runtime.report(now=self.now)["status"],"STOPPED")
        self.assertFalse(runtime.initialize(self.now))
        self.assertEqual(self.query("SELECT stopped FROM paper_runtime"),[(1,)])

    def test_owner_paper_command_and_kill(self):
        self.tick()
        def msg(uid,command,owner=42):
            return {"update_id":uid,"message":{"date":int(time.time()),"text":command,
                    "from":{"id":owner,"is_bot":False},"chat":{"id":owner,"type":"private"}}}
        action,reply=telegram_control.apply_update(msg(1,"/paper"),42)
        self.assertEqual(action,"paper")
        self.assertIn("Virtual cash: $100.00",reply)
        action,reply=telegram_control.apply_update(msg(2,"/kill",43),42)
        self.assertIsNone(action)
        self.assertEqual(self.query("SELECT stopped FROM paper_runtime"),[(0,)])
        action,reply=telegram_control.apply_update(msg(3,"/kill"),42)
        self.assertEqual(action,"kill")
        self.assertEqual(self.query("SELECT stopped FROM paper_runtime"),[(1,)])

    def test_paper_alert_deduplicated(self):
        self.candidate()
        self.tick(approved=True)
        notifications.collect(self.now)
        first=self.query("SELECT event_key,message FROM boss_outbox WHERE event_key LIKE 'paper-event:%'")
        notifications.collect(self.now)
        self.assertEqual(self.query("SELECT event_key,message FROM boss_outbox WHERE event_key LIKE 'paper-event:%'"),first)
        fills=[msg for _,msg in first if "PAPER_FILL" in msg]
        self.assertEqual(len(fills),1)
        self.assertIn("STRICT PAPER ONLY",fills[0])

    def test_dashboard_shows_virtual_metrics(self):
        self.candidate()
        self.tick()
        html=dashboard.render(readiness.snapshot())
        self.assertIn("Strict paper trading",html)
        self.assertIn("Blocked or skipped",html)
        self.assertIn("Virtual USD only",html)

    def test_day_gap_cannot_generate_green_day(self):
        self.tick()
        self.now+=86400*2
        self.tick()
        self.assertEqual(self.query("SELECT quality FROM paper_observed_days"),[("GAP",)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM paper_days"),[(0,)])
        self.assertEqual(runtime.report(now=self.now)["market_mode"],"STAND_DOWN")

    def test_slow_observation_cannot_fill_even_fixture_approval(self):
        self.candidate()
        with patch.object(market_context,"observe",return_value=self.market()),patch.object(runtime,"strict_policy",return_value=(policy(),[])):
            times=iter((0,0,5,5))
            result=runtime.tick(lambda _:[self.pair()],lambda:self.now,lambda:next(times))
        self.assertEqual(result["fills"],0)
        self.assertIn("window exceeded",self.query("SELECT blockers FROM paper_decisions")[0][0])


if __name__=="__main__":
    unittest.main()
