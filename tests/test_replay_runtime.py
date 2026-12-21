"""End-to-end paper, new data adapter and notification tests using fixtures only."""
from datetime import datetime,timezone
from decimal import Decimal as D
from pathlib import Path
import json
import os
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import boss,database,decision,market_context,notifications,paper,pool_sample,pulse,replay,scout,solana_codec,whale
from test_core import W,W2,W3,policy,sig


class ReplayRuntime(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db=Path(self.tmp.name)/"isolated.sqlite"
        for m in (paper,boss,database,whale):
            p=patch.object(m,"DB_NAME",self.db)
            p.start()
            self.addCleanup(p.stop)
        database.initialize_database()
    def q(self,sql,args=()):
        with sqlite3.connect(self.db) as c:
            return c.execute(sql,args).fetchall()
    def enter(self,now=1,token="x",**overrides):
        values=dict(reference_price=1,fill_price=1,delay_seconds=0,
                    liquidity=D(40000),marks={},now=now,policy=policy())
        values.update(overrides)
        return paper.enter(token,**values)
    def account(self):
        return paper.report({})["account"]
    def test_fee_model_includes_both_sides(self):
        paper.seed(1000,fee_bps=100)
        self.assertTrue(self.enter())
        paper.kill({"x":1},2)
        actual=D(self.account()["cash"])
        expected=D("650")+D("350")/D("1.01")*D(".99")
        self.assertAlmostEqual(actual,expected)
        self.assertLess(D(self.account()["realized_today"]),0)
    def test_day_close_and_simulated_vault_once(self):
        paper.seed(1000)
        self.assertTrue(self.enter())
        paper.mark("x","2.5",2)
        self.assertTrue(paper.close_day({},86400))
        self.assertFalse(paper.close_day({},86400))
        self.assertEqual(D(self.account()["realized_today"]),0)
        realized=D(self.q("SELECT realized_pnl FROM paper_days")[0][0])
        self.assertEqual(paper.reserve_vault(86400+6*3600,{}),0)
        reserved=paper.reserve_vault(86400+7*3600,{})
        self.assertEqual(reserved,realized*D(".2"))
        self.assertEqual(paper.reserve_vault(86400+7*3600,{}),0)
        self.assertEqual(D(self.account()["vault_reserved"]),reserved)
    def test_next_day_without_boundary_refused(self):
        paper.seed(100)
        self.assertTrue(self.enter())
        with self.assertRaises(ValueError):paper.mark("x",2,86401)
        with self.assertRaises(ValueError):paper.close_day({},86400)
        self.assertEqual(self.q("SELECT COUNT(*) FROM paper_days"),[(0,)])
    def test_clock_backwards_is_rejected(self):
        paper.seed(100)
        self.enter(now=10)
        with self.assertRaises(ValueError):paper.mark("x",1,9)
    def test_daily_marked_loss_liquidates_all_priced(self):
        paper.seed(1000)
        self.enter(token="x")
        self.enter(token="y",now=2,marks={"x":1})
        paper.mark_all({"x":".7","y":".9"},3)
        self.assertTrue(self.account()["killed"])
        self.assertEqual(paper.report({"x":".7","y":".9"})["open_positions"],[])
        self.assertFalse(self.enter(now=4,token="z"))
    def test_unknown_exit_remains_open_after_kill(self):
        paper.seed(1000)
        self.enter()
        self.assertEqual(paper.kill({},2),["x"])
        self.assertEqual(paper.report()["marked_equity"],None)
        paper.mark("x",".9",3)
        self.assertEqual(paper.report()["open_positions"],[])
    def test_explicit_trailing_distance(self):
        paper.seed(1000,trailing_pct=".1")
        self.enter()
        paper.mark("x","1.5",2)
        stop=D(self.q("SELECT stop FROM paper_positions")[0][0])
        self.assertEqual(stop,D("1.35"))
        paper.mark("x","1.34",3)
        self.assertEqual(paper.report()["open_positions"],[])
    def test_three_sequential_green_days_promote_stage(self):
        paper.seed(1000)
        for day in range(3):
            self.assertTrue(self.enter(now=day*86400+1,token=str(day)))
            paper.mark(str(day),"2.5",day*86400+2)
            paper.close_day({},(day+1)*86400)
            self.assertEqual(self.account()["stage"],1 if day<2 else 2)
    def test_fee_configuration_invalid(self):
        with self.assertRaises(ValueError):paper.seed(100,fee_bps=-1)
        with self.assertRaises(ValueError):paper.seed(100,trailing_pct=1)
    def test_fixture_replay_isolated_and_deterministic(self):
        scenario=json.loads((Path(__file__).parents[1]/"examples/hypothetical_replay.json").read_text())
        r=replay.run(scenario)
        self.assertEqual(r,replay.run(scenario))
        self.assertEqual(r["account"]["killed"],1)
        self.assertFalse(r["live_trading"])
        self.assertGreater(D(r["account"]["vault_reserved"]),0)
        self.assertEqual(self.q("SELECT COUNT(*) FROM sqlite_master WHERE name='paper_accounts'"),[(0,)])
    def test_missing_hypothetical_approval_blocks_entry(self):
        scenario={"mode":"HYPOTHETICAL_PAPER_ONLY","starting_balance":100,
                  "fee_bps":0,"events":[{"kind":"enter","token":"x","at":1,"marks":{},
                  "reference_price":1,"fill_price":1,"delay_seconds":0,"liquidity":40000,"sol_1h_change":0}]}
        r=replay.run(scenario)
        self.assertFalse(r["processed_events"][0]["outcome"])
    def pool_tx(self):
        accounts=[W,W2,W3,W2,market_context.SOL]+[W]*7
        i={"programId":pool_sample.PROGRAM,"data":solana_codec.b58encode(pool_sample.DISCRIMINATOR+bytes(18)).decode(),"accounts":accounts}
        return {"slot":1,"blockTime":1000,"transaction":{"signatures":["s"],"message":{"instructions":[i]}},"meta":{"err":None}}
    def test_pool_create_parser_and_failure(self):
        t=self.pool_tx()
        self.assertEqual(pool_sample.extract_pool_creations(t)[0]["pool"],W)
        self.assertEqual(pool_sample.extract_pool_creations(t)[0]["base"],W2)
        t["meta"]["err"]="failed"
        self.assertEqual(pool_sample.extract_pool_creations(t),[])
    def test_pool_sample_cursor_and_dedup(self):
        t=self.pool_tx()
        with patch.object(whale,"fetch_wallet_signatures",return_value=[sig("s",1)]),patch.object(whale,"fetch_wallet_transaction",return_value=t) as fetch:
            self.assertEqual(pool_sample.scan(now=1001)["new_pool_observations"],1)
            self.assertEqual(pool_sample.scan(now=1002)["new_pool_observations"],0)
            self.assertEqual(fetch.call_count,1)
        self.assertEqual(pool_sample.recent(now=1002),{W:(W2,market_context.SOL)})
    def test_market_chooses_sol_usdc_and_fails_stale(self):
        pair={"chainId":"solana","baseToken":{"address":market_context.SOL},"quoteToken":{"address":market_context.USDC},
              "pairAddress":W,"liquidity":{"usd":100000},"priceUsd":"100","priceChange":{"h1":-3}}
        self.assertEqual(market_context.parse([pair])["sol_1h_change"],"-0.03")
        with patch.object(market_context.time,"time",return_value=1000):
            self.assertEqual(market_context.observe(lambda _: [pair])["mode"],"STAND_DOWN")
        self.assertEqual(market_context.status(now=1121)["status"],"UNKNOWN")
        bad=dict(pair,priceChange={"h1":"NaN"})
        self.assertIsNone(market_context.parse([bad]))
    def test_x_recent_exact_address_and_age_filter(self):
        body={"data":[{"author_id":"a","created_at":"2026-12-21T12:00:00Z","text":W},
                      {"author_id":"a","created_at":"2026-12-21T12:00:00Z","text":W+"A"},
                      {"author_id":"b","created_at":"2026-12-21T12:00:00Z","text":"hi "+W}],
              "includes":{"users":[{"id":"a","created_at":"2026-10-01T00:00:00Z"},{"id":"b","created_at":"2026-12-20T00:00:00Z"}]},
              "meta":{"next_token":"sample"}}
        now=datetime(2026,12,21,12,0,30,tzinfo=timezone.utc).timestamp()
        result=pulse.parse_x_response(body,W,now)
        self.assertEqual(result["mentions_1m"],1)
        self.assertTrue(result["truncated"])
        self.assertIsNone(result["score"])
    def test_x_no_credentials_does_not_contact_api(self):
        with patch.dict(os.environ,{},clear=True),patch.object(pulse,"fetch_x") as fetch:
            self.assertEqual(pulse.x_observe()["status"],"NOT_CONFIGURED")
            fetch.assert_not_called()
    def test_daily_monitoring_ledger_dedup(self):
        now=int(datetime(2026,12,21,7,30,tzinfo=timezone.utc).timestamp())
        self.assertEqual(notifications.collect(now),1)
        self.assertEqual(notifications.collect(now+1),0)
        sent=[]
        self.assertEqual(notifications.flush(sent.append,now),1)
        self.assertEqual(notifications.flush(sent.append,now+61),0)
        self.assertIn("No live orders",sent[0])
    def test_alert_retries_redact_errors(self):
        now=int(datetime(2026,12,21,7,30,tzinfo=timezone.utc).timestamp())
        notifications.collect(now)
        def fail(_):raise RuntimeError("TOKEN SECRET")
        self.assertEqual(notifications.flush(fail,now),0)
        self.assertEqual(self.q("SELECT last_error,attempts FROM boss_outbox"),[("RuntimeError",1)])
        self.assertEqual(notifications.flush(lambda _:None,now+1),0)
        self.assertEqual(notifications.flush(lambda _:None,now+60),1)

if __name__=="__main__":
    unittest.main()

class DeploymentAndAudit(unittest.TestCase):
    def test_database_location_default_and_override(self):
        import configuration
        with patch.dict(os.environ,{},clear=True):
            self.assertEqual(configuration.db_path().name,"core.sqlite")
        with TemporaryDirectory() as d:
            override=str(Path(d)/"state.sqlite")
            with patch.dict(os.environ,{"GROK_CORE_DB":override},clear=True):
                self.assertEqual(configuration.db_path(),Path(override))
        with patch.dict(os.environ,{"GROK_CORE_DB":"relative.sqlite"},clear=True):
            with self.assertRaises(ValueError):
                configuration.db_path()
    def test_candidate_report_missing(self):
        with TemporaryDirectory() as d,patch.object(database,"DB_NAME",Path(d)/"audit.sqlite"):
            database.initialize_database()
            self.assertEqual(database.candidate_report(W)["status"],"NO_SNAPSHOT")
