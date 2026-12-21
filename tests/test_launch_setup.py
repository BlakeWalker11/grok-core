"""Offline tests using artificial public keys and transactions, never real credentials."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import sqlite3
import time

import database, guard, launch_evidence as le, preflight, setup_local, telegram_control as tg
from solana_codec import b58encode
from test_core import candidate

def key(n):
    return b58encode(bytes([n])*32).decode()


def signature(n):
    return b58encode(bytes([n])*64).decode()


MINT,WALLET,OTHER=key(1),key(2),key(3)
NOW=1_900_000_000
OLD=NOW-15*86400
CREATED=NOW-600


def create_instruction(creator=WALLET,user=WALLET,v2=False):
    disc=list(le.CREATES)[int(v2)]
    name,ix,sys,token,count=le.CREATES[disc]
    accounts=[key(4)]*count
    accounts[0]=MINT
    accounts[ix]=user
    accounts[sys]=le.SYSTEM
    accounts[token]=le.TOKEN_2022 if v2 else le.CLASSIC
    accounts[count-1]=le.PUMP
    from solana_codec import b58decode
    data=disc+b"".join(len(a).to_bytes(4,"little")+a for a in (b"Example",b"EX",b"URI"))+b58decode(creator)
    if v2:
        data+=b"\x00"
    return {"programId":le.PUMP,"accounts":accounts,"data":b58encode(data).decode()}


def tx(sig,slot,block,inst=(),signers=(MINT,WALLET)):
    return {"slot":slot,"blockTime":block,"meta":{"err":None},
            "transaction":{"signatures":[sig],"message":{"instructions":list(inst),
              "accountKeys":[{"pubkey":k,"signer":True} for k in signers]}}}


def row(sig,slot,block):
    return {"signature":sig,"slot":slot,"blockTime":block,"err":None,"confirmationStatus":"finalized"}


class Response:
    def __init__(self,result): self.value=result
    def json(self): return {"result":self.value}


def holdings(amount,supply=100,slot=1):
    return {"context":{"slot":slot},"value":[{"pubkey":key(6),"account":{"owner":le.CLASSIC,
        "executable":False,"data":{"parsed":{"type":"account","info":{"owner":WALLET,"mint":MINT,
        "tokenAmount":{"amount":str(amount)}}}}}}]}


def mint_account(supply=100,slot=1):
    return {"context":{"slot":slot},"value":{"owner":le.CLASSIC,"data":{"parsed":{"type":"mint",
        "info":{"isInitialized":True,"supply":str(supply)}}}}}


class LaunchEvidenceTests(TestCase):
    def test_both_documented_creation_types(self):
        for v2 in (False,True):
            t=tx(signature(1),1,CREATED,[create_instruction(v2=v2)])
            self.assertEqual(le.extract_creation(t,MINT)["declared_creator"],WALLET)
            self.assertIsNone(le.extract_creation(t,OTHER))

    def test_bad_signer_discriminator_and_program(self):
        t=tx(signature(1),1,CREATED,[create_instruction()],signers=(MINT,))
        self.assertIsNone(le.extract_creation(t,MINT))
        t=tx(signature(1),1,CREATED,[dict(create_instruction(),data="1111111111111111")])
        self.assertIsNone(le.extract_creation(t,MINT))
        t=tx(signature(1),1,CREATED,[dict(create_instruction(),programId=OTHER)])
        self.assertIsNone(le.extract_creation(t,MINT))

    def test_age_requires_signed_transaction_and_strict_boundary(self):
        sig=signature(2)
        with patch.object(le,"signatures",return_value=[row(sig,1,OLD)]):
            with patch.object(le,"fetch_transaction",return_value=tx(sig,1,OLD,signers=(WALLET,))):
                self.assertIs(le.wallet_age(None,WALLET,NOW,CREATED)[0],True)
            with patch.object(le,"fetch_transaction",return_value=tx(sig,1,OLD,signers=(OTHER,))):
                self.assertIsNone(le.wallet_age(None,WALLET,NOW,CREATED)[0])
        with patch.object(le,"signatures",return_value=[row(sig,1,NOW-le.MIN_WALLET_AGE)]):
            self.assertIsNone(le.wallet_age(None,WALLET,NOW,CREATED)[0])

    def test_duplicate_or_unfinalized_page_rejected(self):
        r=row(signature(1),1,OLD)
        for items in ([r,r],[dict(r,confirmationStatus="confirmed")]):
            with self.assertRaises(ValueError):
                le.signatures(lambda _:Response(items),MINT)

    def test_account_slot_and_concentration(self):
        for amount,outcome in ((5,False),(4,None),(100,False)):
            with patch.object(le,"result",side_effect=[holdings(amount),mint_account()]):
                self.assertIs(le.direct_holdings(MINT,WALLET,None)[0],outcome)
        with patch.object(le,"result",side_effect=[holdings(6),mint_account(slot=2)]):
            self.assertIsNone(le.direct_holdings(MINT,WALLET,None)[0])

    def test_end_to_end_finalized_launch_evidence(self):
        creation_sig,age_sig=signature(1),signature(2)
        created=tx(creation_sig,10,CREATED,[create_instruction()])
        older=tx(age_sig,1,OLD,signers=(WALLET,))
        responses=[
            [row(creation_sig,10,CREATED)],created,
            [row(creation_sig,10,CREATED),row(age_sig,1,OLD)],older,
            holdings(6),mint_account(),
        ]
        with patch.object(le,"result",side_effect=responses) as mock:
            report=le.assess(MINT,None,NOW)
        self.assertEqual(report["creation"]["signature"],creation_sig)
        self.assertIs(report["checks"]["dev_wallet_gt_14d"][0],True)
        self.assertIs(report["checks"]["dev_lt_5pct"][0],False)
        self.assertIn(age_sig,report["checks"]["dev_wallet_gt_14d"][2])
        self.assertEqual(mock.call_count,len(responses))

    def test_conflicting_creator_not_verified(self):
        sig=signature(1)
        with patch.object(le,"signatures",return_value=[row(sig,1,CREATED)]),patch.object(le,"fetch_transaction",return_value=tx(sig,1,CREATED,[create_instruction(creator=OTHER)])):
            r=le.assess(MINT,None,NOW)
            self.assertFalse(r["checks"])
            self.assertIn("ambiguous",r["reason"])

    def test_launch_report_still_blocks_other_guards(self):
        report={"reason":"fixture","checks":{"dev_wallet_gt_14d":(True,"fixture","signed"),"dev_lt_5pct":(None,"fixture","unverified affiliates")}}
        checks,evidence=guard.build_evidence([],[],[],None,50000,NOW,launch=report)
        self.assertIs(checks["dev_wallet_gt_14d"],True)
        self.assertIsNone(checks["dev_lt_5pct"])
        self.assertFalse(guard.evaluate_guard(checks)["passed"])
        self.assertEqual(evidence["dev_wallet_gt_14d"][1],"signed")

    def test_launch_audit_saved_atomically(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/"test.sqlite"
            report={"mint":"mint","creation":{"launch_signer":WALLET},"checks":{"dev_wallet_gt_14d":(True,"fixture","signed")},"reason":"fixture"}
            with patch.object(database,"DB_NAME",p),patch.object(guard,"DB_NAME",p):
                database.initialize_database()
                database.save_token(candidate())
                with patch.object(guard,"check_authorities",return_value=[]),patch.object(guard,"check_pool",return_value=[]),patch.object(guard,"check_holders",return_value=[]),patch.object(le,"assess",return_value=report),patch.object(guard.time,"sleep"):
                    guard.main(launch_audit=True)
                r=database.candidate_report("mint")
                self.assertEqual(r["launch_audit"]["creation"]["launch_signer"],WALLET)
                self.assertFalse(r["approved"])


class SetupTests(TestCase):
    def update(self,uid=42,text="challenge",kind="private",date=NOW,forward=False):
        m={"text":text,"date":date,"chat":{"type":kind,"id":uid},"from":{"id":uid,"is_bot":False}}
        if forward: m["forward_origin"]={}
        return {"message":m}

    def test_private_challenge(self):
        self.assertEqual(setup_local.private_owner([self.update()],"challenge",NOW,NOW),42)
        for update in (self.update(kind="group"),self.update(date=NOW-1),self.update(forward=True),self.update(text="guess")):
            self.assertIsNone(setup_local.private_owner([update],"challenge",NOW,NOW))
        with self.assertRaises(RuntimeError):
            setup_local.private_owner([self.update(),self.update(uid=43)],"challenge",NOW,NOW)

    def test_setup_preserves_env_and_refuses_changed_file(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/".env"
            original=b"OTHER_SETTING=keep\n"
            p.write_bytes(original)
            setup_local.write_missing(p,original,{"TELEGRAM_OWNER_ID":"42"})
            self.assertEqual(p.read_bytes(),original+b"TELEGRAM_OWNER_ID=42\n")
            with self.assertRaises(RuntimeError):
                setup_local.write_missing(p,original,{"HELIUS_API_KEY":"fake_key_123"})
            self.assertNotIn(b"fake_key",p.read_bytes())

    def test_preflight_only_reads_and_no_secret_errors(self):
        with patch.object(tg,"load_settings",return_value=tg.Settings("1:secret",42)),patch.object(tg,"api",side_effect=[{"is_bot":True,"id":100},{"url":""},{"id":42,"type":"private"}]) as mock:
            self.assertEqual(preflight.check_telegram()["status"],"PASS")
            self.assertEqual([call.args[1] for call in mock.call_args_list],["getMe","getWebhookInfo","getChat"])
        with patch.object(tg,"load_settings",side_effect=RuntimeError("secret-value")):
            self.assertEqual(preflight.check_telegram(),{"status":"FAIL","reason":"RuntimeError"})
        with patch.object(guard,"rpc_request",return_value=Response(123)):
            self.assertEqual(preflight.check_helius()["status"],"PASS")

    def test_webhook_conflict_preflight(self):
        with patch.object(tg,"load_settings",return_value=tg.Settings("1:secret",42)),patch.object(tg,"api",side_effect=[{"is_bot":True,"id":100},{"url":"https://private.example/"}]) as mock:
            r=preflight.check_telegram()
            self.assertEqual(r["status"],"FAIL")
            self.assertNotIn("private.example",str(r))
            self.assertEqual(mock.call_count,2)
