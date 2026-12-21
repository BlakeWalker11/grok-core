"""Bounded finalized launch evidence for Pump mints, not a developer identity oracle.

Public instruction schema:
https://github.com/pump-fun/pump-public-docs/blob/main/idl/pump.json
https://github.com/pump-fun/pump-public-docs/blob/main/docs/instructions/COIN_CREATION.md
Only the original signed creation is used; mutable fee recipients are not dev identity.
Absence of evidence never proves a clean launch, a young wallet, or no affiliates.
"""
import time
from solana_codec import b58decode, b58encode, is_pubkey

PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
SYSTEM = "11111111111111111111111111111111"
CLASSIC = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
# discriminator: (instruction, signer index, system program index, token program index, min accounts)
CREATES = {
    bytes((24,30,200,40,5,28,7,119)): ("create",7,8,9,14),
    bytes((214,144,76,236,95,139,49,180)): ("create_v2",5,6,7,16),
}
PAGE_SIZE=1000
MAX_PAGES=2
OLDEST_SAMPLE=4
MIN_WALLET_AGE=14*86400


def valid_signature(s):
    try:
        return isinstance(s,str) and 64<=len(s)<=88 and len(b58decode(s))==64
    except (ValueError,TypeError):
        return False


def result(rpc,method,params):
    body=rpc({"jsonrpc":"2.0","id":1,"method":method,"params":params}).json()
    if not isinstance(body,dict) or "error" in body or "result" not in body:
        raise RuntimeError("Unavailable RPC result")
    return body["result"]


def signatures(rpc,address):
    """Return a bounded, ordered history sample; no claim of archival completeness."""
    if not is_pubkey(address):
        raise ValueError("Invalid public address")
    seen=set()
    rows=[]
    for _ in range(MAX_PAGES):
        config={"commitment":"finalized","limit":PAGE_SIZE}
        if rows:
            config["before"]=rows[-1]["signature"]
        page=result(rpc,"getSignaturesForAddress",[address,config])
        if not isinstance(page,list) or len(page)>PAGE_SIZE:
            raise ValueError("Invalid signature page")
        for row in page:
            s=row["signature"]
            slot=row["slot"]
            if (not valid_signature(s) or s in seen or type(slot) is not int or slot<0
                    or (rows and slot>rows[-1]["slot"])
                    or row.get("confirmationStatus")!="finalized" or "err" not in row):
                raise ValueError("Unverifiable signature ordering")
            rows.append(row)
            seen.add(s)
        if len(page)<PAGE_SIZE:
            break
    return rows


def fetch_transaction(rpc,row,now):
    tx=result(rpc,"getTransaction",[row["signature"],{"encoding":"jsonParsed",
                         "commitment":"finalized","maxSupportedTransactionVersion":1}])
    if not isinstance(tx,dict) or not isinstance(tx.get("meta"),dict):
        return None
    block=tx.get("blockTime")
    if (tx["meta"].get("err",True) is not None or tx.get("slot")!=row["slot"]
            or type(block) is not int or not 0<block<=now
            or row.get("blockTime")!=block):
        return None
    sigs=(tx.get("transaction") or {}).get("signatures") or []
    if not sigs or sigs[0]!=row["signature"]:
        return None
    return tx


def signers(tx):
    keys=tx["transaction"]["message"]["accountKeys"]
    if not isinstance(keys,list) or any(not isinstance(k,dict) for k in keys):
        raise ValueError("Expected parsed transaction account keys")
    return {k["pubkey"] for k in keys if k.get("signer") is True and is_pubkey(k.get("pubkey"))}


def _creator_arg(data):
    # Anchor/Borsh strings: u32 little-endian byte length and UTF-8 content.
    pos=8
    for _ in range(3):
        if pos+4>len(data):
            raise ValueError("Truncated create argument")
        n=int.from_bytes(data[pos:pos+4],"little")
        pos+=4
        if n>1024 or pos+n>len(data):
            raise ValueError("Invalid create argument")
        data[pos:pos+n].decode("utf-8")
        pos+=n
    if len(data)<pos+32:
        raise ValueError("Missing creator address")
    return b58encode(data[pos:pos+32]).decode(),pos+32


def extract_creation(tx,mint):
    """Recognize only signed, successful, direct documented creation instructions."""
    try:
        if not is_pubkey(mint) or tx["meta"]["err"] is not None:
            return None
        signed=signers(tx)
        found=[]
        for i in tx["transaction"]["message"]["instructions"]:
            if i.get("programId")!=PUMP:
                continue
            data=i.get("data")
            if not isinstance(data,str) or not 8<=len(data)<=4096:
                continue
            raw=b58decode(data)
            spec=CREATES.get(raw[:8])
            if not spec:
                continue
            name,user_index,system_index,token_index,min_accounts=spec
            accounts=i["accounts"]
            if not isinstance(accounts,list) or len(accounts)<min_accounts or accounts[0]!=mint:
                continue
            user=accounts[user_index]
            creator,end=_creator_arg(raw)
            if ((name=="create" and end!=len(raw)) or
                    (name=="create_v2" and (end>=len(raw) or raw[end] not in (0,1))) or
                    accounts[min_accounts-1]!=PUMP):
                return None
            expected_token=CLASSIC if name=="create" else TOKEN_2022
            if (mint not in signed or user not in signed or creator==SYSTEM
                    or not is_pubkey(user) or mint==user or accounts[system_index]!=SYSTEM
                    or accounts[token_index]!=expected_token):
                return None
            found.append({"instruction":name,"launch_signer":user,"declared_creator":creator})
        return found[0] if len(found)==1 else None
    except (KeyError,TypeError,ValueError,AttributeError,IndexError):
        return None


def wallet_age(rpc,wallet,now,creation_time):
    """Positive proof requires an older *signed* successful finalized transaction."""
    attempts=0
    for row in reversed(signatures(rpc,wallet)):
        block=row.get("blockTime")
        if row["err"] is not None or type(block) is not int or not 0<block<min(now-MIN_WALLET_AGE,creation_time):
            continue
        attempts+=1
        tx=fetch_transaction(rpc,row,now)
        if tx and wallet in signers(tx):
            return True, f"Signed finalized activity at {block}; transaction {row['signature']}"
        # Limit transaction fetches even for a large wallet history.
        if attempts>=OLDEST_SAMPLE:
            break
    return None,"No sufficiently old signed transaction verified in bounded history"


def direct_holdings(mint,wallet,rpc):
    """Same-finalized-slot direct holdings; low direct holdings do not prove dev <5%."""
    a=result(rpc,"getTokenAccountsByOwner",[wallet,{"mint":mint},
                                {"encoding":"jsonParsed","commitment":"finalized"}])
    slot=a["context"]["slot"]
    if type(slot) is not int or slot<0:
        raise ValueError("Invalid holdings context")
    b=result(rpc,"getAccountInfo",[mint,{"encoding":"jsonParsed","commitment":"finalized","minContextSlot":slot}])
    if b["context"]["slot"]!=slot:
        return None,"Holdings and mint supply not from the same finalized slot"
    mint_account=b["value"]
    program=mint_account["owner"]
    if program not in (CLASSIC,TOKEN_2022):
        raise ValueError("Unsupported mint program")
    parsed=mint_account["data"]["parsed"]
    info=parsed["info"]
    if parsed["type"]!="mint" or info["isInitialized"] is not True:
        raise ValueError("Not an initialized mint")
    supply=int(info["supply"])
    if supply<=0 or not isinstance(a["value"],list) or len(a["value"])>1000:
        raise ValueError("Invalid token supply/accounts")
    seen=set()
    total=0
    for row in a["value"]:
        key,account=row["pubkey"],row["account"]
        if not is_pubkey(key) or key in seen or account["owner"]!=program or account["executable"] is not False:
            raise ValueError("Invalid token account")
        seen.add(key)
        parsed=account["data"]["parsed"]
        info=parsed["info"]
        if parsed["type"]!="account" or info["owner"]!=wallet or info["mint"]!=mint:
            raise ValueError("Wrong owner/mint")
        amount=int(info["tokenAmount"]["amount"])
        if amount<0:
            raise ValueError("Negative token amount")
        total+=amount
    if total>supply:
        raise ValueError("Holdings exceed mint supply")
    return (False if total*20>=supply else None),(
        f"Finalized slot {slot}; direct launch-wallet holdings {total}/{supply} "
        f"({total/supply:.2%}); affiliates and beneficial ownership not certified")

def assess(mint,rpc,now=None):
    """Return guard evidence and public proof references; never accept caller-supplied approvals."""
    now=int(time.time()) if now is None else now
    report={"mint":mint,"creation":None,"checks":{},
            "reason":"Original creation transaction not verified in bounded history"}
    try:
        rows=signatures(rpc,mint)
        for row in list(reversed(rows))[:OLDEST_SAMPLE]:
            if row["err"] is not None:
                continue
            tx=fetch_transaction(rpc,row,now)
            if not tx:
                continue
            creation=extract_creation(tx,mint)
            if not creation:
                continue
            creation.update(signature=row["signature"],slot=row["slot"],block_time=tx["blockTime"])
            report["creation"]=creation
            if creation["launch_signer"]!=creation["declared_creator"]:
                report["reason"]="Creation signer differs from declared creator; dev identity ambiguous"
                break
            wallet=creation["launch_signer"]
            report["reason"]="Original signer and declared creator match; affiliates not certified"
            try:
                outcome,detail=wallet_age(rpc,wallet,now,tx["blockTime"])
            except Exception as exc:
                outcome,detail=None,"Signed history unavailable: "+type(exc).__name__
            report["checks"]["dev_wallet_gt_14d"]=(outcome,"Finalized Pump creation and signed wallet history",
                  f"Launch wallet {wallet}; creation {row['signature']}; {detail}")
            try:
                amount,why=direct_holdings(mint,wallet,rpc)
                report["checks"]["dev_lt_5pct"]=(amount,"Finalized same-slot direct wallet token balances",why)
            except Exception as exc:
                report["checks"]["dev_lt_5pct"]=(None,"Finalized direct wallet token balances",
                                                   "Holdings unavailable: "+type(exc).__name__)
            break
    except Exception as exc:
        report["reason"]="Launch proof unavailable: "+type(exc).__name__
    return report
