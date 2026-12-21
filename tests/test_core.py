import copy
from datetime import datetime, timezone, timedelta
from decimal import Decimal as D
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import banker, boss, database, decision, guard, main, paper, pulse, scout, skeptic
import solana_codec as codec
import stages, whale, whale_monitor

SOL="So11111111111111111111111111111111111111112"
PUMP="pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
TOKEN="TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
W=codec.b58encode(bytes(range(32))).decode()
W2=codec.b58encode(bytes(range(1,33))).decode()
W3=codec.b58encode(bytes(range(2,34))).decode()

def sig(name,slot,index=None):
    return {"signature":name,"slot":slot,"transactionIndex":index}

def policy(**overrides):
    value=dict(checks=dict.fromkeys(decision.GUARD_CHECKS,True),guard_age=0,
               components=dict.fromkeys(("flow","whale","depth","pulse","age"),1),
               qualified_cluster=True,objections=[],mode="ARMED",boss_block=False,
               killed=False,paused=False)
    value.update(overrides)
    return value

def candidate(address="mint",pair="pool"):
    return {"baseToken":{"address":address,"name":"Research","symbol":"R"},
            "pairAddress":pair,"dexId":"pumpswap","priceUsd":"0.1",
            "liquidity":{"usd":50000},"volume":{"m5":40,"h1":100,"h24":400},
            "marketCap":20000,"txns":{"m5":{"buys":10,"sells":2}},
            "pairCreatedAt":1000}

def transfer(source,dest,mint,amount,authority):
    return {"programId":TOKEN,"parsed":{"type":"transferChecked","info":{
        "source":source,"destination":dest,"mint":mint,"authority":authority,
        "tokenAmount":{"amount":str(amount),"decimals":9 if mint==SOL else 6}}}}

def buy_transaction():
    import hashlib
    mint="mint"
    accounts=["pool",W,"global",mint,SOL,"token-account","payment-account",
              "pool-token","pool-payment"]
    trade={"programId":PUMP,"accounts":accounts,
           "data":codec.b58encode(hashlib.sha256(b"global:buy").digest()[:8]).decode()}
    return {"slot":100,"blockTime":1700000000,"transaction":{"signatures":["buy"],
            "message":{"accountKeys":[{"pubkey":W}],"instructions":[trade]}},
            "meta":{"err":None,"fee":5000,"preTokenBalances":[],
                   "postTokenBalances":[{"owner":W,"mint":mint,"uiTokenAmount":{"amount":"5000","decimals":6}}],
                   "innerInstructions":[{"index":0,"instructions":[
                       transfer("pool-token","token-account",mint,5000,"pool"),
                       transfer("payment-account","pool-payment",SOL,10000,W)
                   ]}]}}

class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=Path(self.tmp.name)/"test.sqlite"
        self.patches=[patch.object(m,"DB_NAME",self.db) for m in (database,guard,whale,paper,boss)]
        for x in self.patches:x.start()
        database.initialize_database()
        whale_monitor.initialize()
    def tearDown(self):
        for x in reversed(self.patches):x.stop()
        self.tmp.cleanup()
    def query(self,sql,params=()):
        with sqlite3.connect(self.db) as c:
            return c.execute(sql,params).fetchall()
    def test_base58_round_trip(self):
        for b in (b"",b"\0",b"\0\0hello",bytes(range(32))):
            self.assertEqual(codec.b58decode(codec.b58encode(b)),b)
        self.assertTrue(codec.is_pubkey(SOL))
        self.assertFalse(codec.is_pubkey("bad"))
        self.assertEqual(codec.b58decode("ihFZiQrP7CM").hex(),"f945a4da9667548a")
    def test_queue_capacity(self):
        for n in range(121): database.save_token(candidate(str(n)))
        self.assertEqual(self.query("SELECT COUNT(*) FROM core_candidates WHERE state='NEW'")[0][0],120)
        self.assertEqual(self.query("SELECT COUNT(*) FROM core_candidates WHERE state='SKIPPED'")[0][0],1)
    def test_queue_superseded(self):
        database.save_token(candidate())
        database.save_token(candidate())
        self.assertEqual(self.query("SELECT state FROM core_candidates ORDER BY snapshot_id"),[("SKIPPED",),("NEW",)])
    def test_flow_unknown_and_spike(self):
        self.assertAlmostEqual(scout.flow_ratio(candidate()),4.8)
        self.assertIsNone(scout.flow_ratio({"volume":{"m5":1,"h1":0}}))
        self.assertIsNone(scout.flow_ratio({"volume":{"m5":2,"h1":1}}))
    def test_guard_unknown_kills(self):
        database.save_token(candidate())
        with patch.object(guard,"check_authorities",return_value=[]),patch.object(guard,"check_holders",return_value=[]),patch.object(guard,"check_pool",return_value=[]),patch.object(guard.time,"sleep"):
            guard.main()
        self.assertEqual(self.query("SELECT passed FROM guard_results"),[(0,)])
        self.assertIn("Unknown: lp_locked_30d",self.query("SELECT risks FROM guard_results")[0][0])
        self.assertEqual(self.query("SELECT state FROM core_candidates"),[("KILLED",)])
    def test_concentration_limit(self):
        class Response:
            def __init__(self,v):self.v=v
            def json(self):return {"result":{"value":self.v}}
        with patch.object(guard,"rpc_request",side_effect=[Response({"amount":"100"}),Response([{"amount":"13"},{"amount":"12"}])]):
            self.assertIn("High top 10 concentration",guard.check_holders(W))
    def test_duplicate_queue(self):
        self.assertEqual(whale.enqueue_wallet_signatures(W,[sig("x",1)]),1)
        self.assertEqual(whale.enqueue_wallet_signatures(W,[sig("x",1)]),0)
    def test_atomic_page_rollback(self):
        whale.save_wallet_signature_page(W,[sig("a",2)],None)
        with self.assertRaises(KeyError):
            whale.save_wallet_signature_page(W,[sig("b",1),{"signature":"bad"}],"a")
        self.assertEqual(whale.load_wallet_scan_state(W)["next_cursor"],"a")
        self.assertEqual(self.query("SELECT signature FROM whale_transaction_queue"),[("a",)])
    def test_forward_resume(self):
        whale_monitor.watch(W)
        with patch.object(whale,"fetch_wallet_signatures",return_value=[sig("old",10)]):
            self.assertTrue(whale_monitor.sync_recent(W)["complete"])
        with patch.object(whale,"fetch_wallet_signatures",return_value=[sig("new3",13),sig("new2",12)]):
            self.assertFalse(whale_monitor.sync_recent(W,max_pages=1)["complete"])
        self.assertEqual(whale_monitor._row(W)["head"],"old")
        with patch.object(whale,"fetch_wallet_signatures",return_value=[sig("new1",11),sig("old",10)]) as f:
            self.assertTrue(whale_monitor.sync_recent(W,max_pages=1)["complete"])
            self.assertEqual(f.call_args.kwargs["before"],"new2")
        self.assertEqual(whale_monitor._row(W)["head"],"new3")
        self.assertEqual(self.query("SELECT COUNT(*) FROM whale_transaction_queue"),[(4,)])
    def test_forward_gap_blocks(self):
        whale_monitor.watch(W)
        with patch.object(whale,"fetch_wallet_signatures",return_value=[sig("old",10)]):
            whale_monitor.sync_recent(W)
        with patch.object(whale,"fetch_wallet_signatures",return_value=[]):
            self.assertTrue(whale_monitor.sync_recent(W)["gap"])
        self.assertEqual(whale_monitor._row(W)["head"],"old")
    def test_retry_missing(self):
        whale.enqueue_wallet_signatures(W,[sig("a",1)])
        with patch.object(whale,"fetch_wallet_transaction",return_value=None):
            for _ in range(3):
                self.assertEqual(whale.process_wallet_queue(W)["results"],{"RETRY":1})
            self.assertEqual(whale.process_wallet_queue(W)["processed"],0)
        self.assertEqual(whale_monitor.reset_retries(W),1)
        self.assertEqual(self.query("SELECT status,attempts FROM whale_transaction_queue"),[("PENDING",0)])
    def test_retry_cooldown_and_redaction(self):
        whale.enqueue_wallet_signatures(W,[sig("a",1)])
        with patch.object(whale,"fetch_wallet_transaction",side_effect=RuntimeError("api-key=SECRET")):
            whale.process_wallet_queue(W,cooldown_seconds=60)
            self.assertEqual(whale.process_wallet_queue(W,cooldown_seconds=60)["processed"],0)
        self.assertNotIn("SECRET",self.query("SELECT last_error FROM whale_transaction_queue")[0][0])
    def test_validated_trade_storage_and_duplicate(self):
        t=buy_transaction()
        a=whale.extract_trade_amounts(t,W)
        self.assertTrue(whale.validate_isolated_trade(t,a))
        whale.enqueue_wallet_signatures(W,[sig("buy",100)])
        q=whale.load_pending_transactions(W)[0]
        self.assertTrue(whale.store_queued_trade(t,q,a))
        self.assertFalse(whale.store_queued_trade(t,q,a))
        self.assertEqual(self.query("SELECT side,token_amount_raw,quote_amount_raw FROM whale_trades"),[("BUY","5000","10000")])
    def test_rpc_is_read_only(self):
        with self.assertRaises(ValueError):
            guard.rpc_request({"method":"sendTransaction"})
    def test_conflicting_duplicate_not_marked_saved(self):
        t=buy_transaction()
        a=whale.extract_trade_amounts(t,W)
        whale.enqueue_wallet_signatures(W,[sig("buy",100)])
        self.assertTrue(whale.save_whale_trade(t,W,"buy"))
        with sqlite3.connect(self.db) as c:
            c.execute("UPDATE whale_trades SET quote_amount_raw='99999'")
        self.assertFalse(whale.store_queued_trade(t,whale.load_pending_transactions(W)[0],a))
        self.assertEqual(self.query("SELECT status FROM whale_transaction_queue"),[("PENDING",)])
    def test_old_queue_migration(self):
        with sqlite3.connect(self.db) as c:
            c.execute("DROP TABLE whale_transaction_queue")
            c.execute("CREATE TABLE whale_transaction_queue(wallet_address TEXT,signature TEXT,slot INTEGER,block_time INTEGER,status TEXT,attempts INTEGER,last_error TEXT,discovered_at TEXT,processed_at TEXT,PRIMARY KEY(wallet_address,signature))")
            c.execute("INSERT INTO whale_transaction_queue VALUES(?,?,? ,NULL,'PENDING',0,NULL,NULL,NULL)",(W,"legacy",1))
        whale.initialize_transaction_queue()
        self.assertEqual(self.query("SELECT signature,last_attempt_at,transaction_index FROM whale_transaction_queue"),[("legacy",None,None)])
    def test_wrong_amount_rejected(self):
        t=buy_transaction()
        a=whale.extract_trade_amounts(t,W)
        a["quote_amount_raw"]+=1
        self.assertFalse(whale.validate_isolated_trade(t,a))
    def test_wrong_wallet_rejected(self):
        self.assertIsNone(whale.extract_trade_amounts(buy_transaction(),W2))
    def test_commit_rollback(self):
        t=buy_transaction()
        whale.enqueue_wallet_signatures(W,[sig("buy",100)])
        q=whale.load_pending_transactions(W)[0]
        with sqlite3.connect(self.db) as conn:
            conn.execute("CREATE TRIGGER fail BEFORE UPDATE ON whale_transaction_queue BEGIN SELECT RAISE(ABORT,'simulated'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            whale.store_queued_trade(t,q,whale.extract_trade_amounts(t,W))
        self.assertEqual(self.query("SELECT COUNT(*) FROM whale_trades"),[(0,)])
        self.assertEqual(self.query("SELECT status FROM whale_transaction_queue"),[("PENDING",)])
    def test_observation_distinct_unqualified(self):
        now=datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.db) as c:
            for i,w in enumerate((W,W,W2,W3)):
                whale_monitor.watch(w)
                c.execute("INSERT INTO whale_transaction_queue(wallet_address,signature,slot,status) VALUES(?,?,?,'SAVED')",(w,str(i),i))
                c.execute("""
                    INSERT INTO whale_trades(wallet_address,token_address,signature,side,token_amount_raw,
                    token_decimals,quote_mint,quote_amount_raw,quote_decimals,traded_at)
                    VALUES(?,?,?,'BUY','1',6,?,'1',9,?)
                """,(w,"mint",str(i),SOL,now))
                c.commit()
        self.assertEqual(whale_monitor.refresh_observations()[0]["wallet_count"],3)
        self.assertEqual(whale_monitor.status()["qualified_whales"],0)
        whale_monitor.unwatch(W3)
        self.assertEqual(whale_monitor.refresh_observations(),[])
    def test_age_ambiguous_and_partial(self):
        self.assertFalse(whale_monitor.wallet_report(W)["qualified"])
    def test_missing_guard(self):
        self.assertFalse(decision.evaluate_entry(**policy(checks={})).allowed)
    def test_expired_guard(self):
        self.assertFalse(decision.evaluate_entry(**policy(guard_age=61)).allowed)
    def test_one_whale_cannot_trigger(self):
        self.assertFalse(decision.evaluate_entry(**policy(qualified_cluster=False)).allowed)
    def test_pulse_alone_and_unknown_score(self):
        self.assertEqual(decision.conviction(dict(flow=0,whale=0,depth=0,pulse=1,age=0)),D(".10"))
        self.assertIsNone(decision.conviction(dict(flow=None,whale=1,depth=1,pulse=1,age=1)))
    def test_skeptic_veto(self):
        self.assertFalse(decision.evaluate_entry(**policy(objections=["unanswered"])).allowed)
        self.assertFalse(decision.evaluate_entry(**policy(objections=None)).allowed)
    def test_market_mode(self):
        self.assertEqual(decision.market_mode(D("-.03"),0),"CAREFUL")
        self.assertEqual(decision.market_mode(D("-.05"),0),"STAND_DOWN")
        self.assertEqual(decision.market_mode(None,0),"STAND_DOWN")
    def test_stage_ladder(self):
        self.assertEqual(stages.update_stage(1,D("1200"),2),1)
        self.assertEqual(stages.update_stage(1,D("1200"),3),2)
        self.assertEqual(stages.update_stage(3,D("1200"),0),2)
        self.assertEqual(stages.max_position(1,D(100),D(100),D(40000),0),D(35))
        self.assertEqual(stages.max_position(2,D(1200),D(1200),D(10000),0),D(200))
        self.assertEqual(stages.max_position(3,D(12000),D(12000),D(40000),0),D(400))
        self.assertEqual(stages.max_position(1,D(100),D(100),D(40000),0,"CAREFUL"),D("17.5"))
    def test_pulse_filters(self):
        posts=[dict(account="a",text="hello",created_at=0,posted_at=3000000),
               dict(account="b",text="HELLO ",created_at=0,posted_at=3000000),
               dict(account="c",text="fresh",created_at=2999999,posted_at=3000000)]
        result=pulse.summarize_mentions(posts,3000000)
        self.assertEqual(result["mentions_1m"],1)
        self.assertIsNone(result["score"])
    def test_paper_slippage_timeout_and_stop(self):
        paper.seed(100)
        params=dict(reference_price=D(1),fill_price=D(1),delay_seconds=0,
                    liquidity=D(40000),marks={},now=0,policy=policy())
        self.assertFalse(paper.enter("x",**dict(params,fill_price=D("1.02"))))
        self.assertFalse(paper.enter("x",**dict(params,delay_seconds=4)))
        self.assertTrue(paper.enter("x",**params))
        self.assertEqual(self.query("SELECT stop FROM paper_positions"),[("0.94",)])
        paper.mark("x",D(".90"),1)
        self.assertEqual(D(self.query("SELECT remaining_qty FROM paper_positions")[0][0]),0)
    def test_paper_tiers_and_kill(self):
        paper.seed(100)
        self.assertTrue(paper.enter("x",reference_price=1,fill_price=1,delay_seconds=0,
            liquidity=D(40000),marks={},now=0,policy=policy()))
        paper.mark("x",D("1.30"),1)
        self.assertEqual(self.query("SELECT tier,stop FROM paper_positions"),[(1,"1")])
        paper.mark("x",D("1.70"),2)
        paper.mark("x",D("2.50"),3)
        self.assertEqual(D(self.query("SELECT remaining_qty FROM paper_positions")[0][0]),0)
        self.assertEqual(paper.kill({},4),[])
        self.assertEqual(self.query("SELECT killed FROM paper_accounts"),[(1,)])
    def test_paper_kill_unknown_quote(self):
        paper.seed(100)
        paper.enter("x",reference_price=1,fill_price=1,delay_seconds=0,
                    liquidity=D(40000),marks={},now=0,policy=policy())
        self.assertEqual(paper.kill({},1),["x"])
        self.assertEqual(self.query("SELECT killed FROM paper_accounts"),[(1,)])
    def test_boss_persistent_and_no_live(self):
        self.assertTrue(boss.main()["veto"])
        boss.set_veto(False,"test")
        self.assertFalse(boss.main()["live_enabled"])
    def test_skeptic_queue_block(self):
        database.save_token(candidate())
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE core_candidates SET state='REVIEW'")
        self.assertEqual(skeptic.main()["blocked"],1)
        self.assertEqual(self.query("SELECT state FROM core_candidates"),[("BLOCKED",)])
    def test_all_eight_agents_run(self):
        with patch.object(scout,"main",return_value=None),patch.object(guard,"main",return_value=None):
            r=main.run_cycle()
        self.assertEqual(len(r),8)
        self.assertTrue(all(x["ok"] for x in r.values()))
        self.assertFalse(main.status()["live_trading"])

if __name__=="__main__":
    unittest.main()
