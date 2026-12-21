"""Offline final-delivery checks; no external network."""
import base64
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from unittest.mock import patch
from contextlib import closing

import database, boss, sniper, readiness, dashboard, holder_evidence as h, guard
from solana_codec import b58encode
from test_core import candidate


class HolderTests(unittest.TestCase):
    mint=b58encode(b"m"*32).decode()
    def fixtures(self, amounts, owners=None):
        owners=owners or range(len(amounts))
        scan={"result":{"context":{"slot":9},"value":[
            {"pubkey":b58encode((i+1).to_bytes(32,"little")).decode(),
             "account":{"owner":h.TOKEN_PROGRAM,"executable":False,
                        "data":[base64.b64encode(b"m"*32+int(owner).to_bytes(32,"little")+amount.to_bytes(8,"little")).decode(),"base64"]}}
            for i,(amount,owner) in enumerate(zip(amounts,owners))]}}
        mint={"result":{"context":{"slot":9},"value":{
            "owner":h.TOKEN_PROGRAM,"data":{"parsed":{"type":"mint","info":{"isInitialized":True,"supply":str(sum(amounts))}}}}}}
        return scan,mint

    def test_owner_aggregation(self):
        a,b=self.fixtures([1]*50,[0]*30+list(range(1,21)))
        result,detail=h.assess(self.mint,a,b)
        self.assertIs(result,False)
        self.assertIn("supply reconciled",detail)

    def test_address_distribution_not_beneficial_ownership(self):
        a,b=self.fixtures([1]*50)
        self.assertIsNone(h.assess(self.mint,a,b)[0])

    def test_missing_supply(self):
        a,b=self.fixtures([1]*50)
        a["result"]["value"].pop()
        self.assertIn("could not be reconciled",h.assess(self.mint,a,b)[1])

    def test_duplicate_account(self):
        a,b=self.fixtures([1]*50)
        a["result"]["value"][1]=a["result"]["value"][0]
        self.assertIsNone(h.assess(self.mint,a,b)[0])

    def test_slot_mismatch(self):
        a,b=self.fixtures([1]*50)
        b["result"]["context"]["slot"]=10
        self.assertIsNone(h.assess(self.mint,a,b)[0])

    def test_guard_honors_owner_rejection(self):
        c,_=guard.build_evidence([],[],[],None,50000,1000,(False,"test"),800)
        self.assertIs(c["top10_lt_25pct"],False)
        self.assertIs(c["pool_gt_90s"],True)

    def test_scan_shape_rejects_unbounded(self):
        with self.assertRaises(ValueError):
            guard.rpc_request({"method":"getProgramAccounts","params":[]})

    def test_wrong_mint(self):
        a,b=self.fixtures([1]*50)
        self.assertIsNone(h.assess(b58encode(b"n"*32).decode(),a,b)[0])


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db=Path(self.tmp.name)/"test.sqlite"
        for m in (database,boss):
            p=patch.object(m,"DB_NAME",self.db)
            p.start()
            self.addCleanup(p.stop)

    def test_absent_db_readonly(self):
        self.assertFalse(readiness.snapshot()["db_available"])
        self.assertFalse(self.db.exists())

    def test_secrets_not_exposed(self):
        with patch.dict(os.environ,{"HELIUS_API_KEY":"fake_secret","TELEGRAM_BOT_TOKEN":"another_secret","TELEGRAM_OWNER_ID":"123"}):
            data=readiness.snapshot()
            self.assertTrue(data["config"]["helius_configured"])
            self.assertTrue(data["config"]["telegram_configured"])
            self.assertNotIn("fake_secret",json.dumps(data))
            self.assertNotIn("another_secret",dashboard.render(data))

    def test_candidate_assessment(self):
        database.initialize_database()
        database.save_token(candidate())
        boss.set_veto(False,"fixture")
        self.assertEqual(sniper.main()["allowed"],0)
        with closing(sqlite3.connect(self.db)) as conn:
            row=conn.execute("SELECT allowed,blockers FROM entry_assessments").fetchone()
            self.assertEqual(row[0],0)
            self.assertIn("No live execution adapter",json.loads(row[1]))
        result=readiness.snapshot()
        self.assertFalse(result["live_trading"])
        self.assertEqual(len(result["candidates"]),1)

    def test_html_escapes_candidate_data(self):
        data=readiness.snapshot()
        data["candidates"]=[dict(symbol="<script>bad</script>",address="mint",state="KILLED",
                                 liquidity=1,reason="<img onerror=bad>",scanned_at="now")]
        html=dashboard.render(data)
        self.assertNotIn("<script>bad</script>",html)
        self.assertIn("&lt;script&gt;",html)
        self.assertNotIn("<img onerror=bad>",html)


if __name__=="__main__":
    unittest.main()
