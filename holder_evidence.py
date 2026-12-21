"""Conservative wallet-address concentration evidence for classic SPL mints.

Uses finalized, same-slot RPC data and reconciles the entire account supply.
A wallet address is not proof of an independent beneficial owner. Token-2022
extensions, provider truncation, slot divergence and missing data stay unknown.
"""
import base64
from solana_codec import b58decode, is_pubkey

TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
MAX_RESPONSE_BYTES = 4_000_000
MAX_ACCOUNTS = 12_000


def request_for_mint(mint):
    if not is_pubkey(mint):
        raise ValueError("Invalid mint")
    return {"jsonrpc":"2.0","id":1,"method":"getProgramAccounts","params":[
        TOKEN_PROGRAM,{"commitment":"finalized","withContext":True,
                       "encoding":"base64","dataSlice":{"offset":0,"length":72},
                       "filters":[{"dataSize":165},{"memcmp":{"offset":0,"bytes":mint}}]}]}


def assess(mint, scan, mint_info):
    """Returns outcome, diagnostic. Includes pool accounts conservatively."""
    try:
        if not is_pubkey(mint):
            raise ValueError()
        a, b = scan["result"], mint_info["result"]
        slot = a["context"]["slot"]
        if type(slot) is not int or slot < 0 or b["context"]["slot"] != slot:
            return None, "Owner accounts and mint supply not from the same finalized slot"
        account = b["value"]
        if account["owner"] != TOKEN_PROGRAM:
            return None, "Only classic SPL full-account reconciliation is supported"
        parsed = account["data"]["parsed"]
        info = parsed["info"]
        if parsed["type"] != "mint" or info["isInitialized"] is not True or info.get("extensions"):
            raise ValueError()
        supply=int(info["supply"])
        if supply<=0 or not isinstance(a["value"],list) or not 1<=len(a["value"])<=MAX_ACCOUNTS:
            raise ValueError()
        seen, owners = set(), {}
        mint_bytes=b58decode(mint)
        for entry in a["value"]:
            key, account = entry["pubkey"], entry["account"]
            if not is_pubkey(key) or key in seen or account["owner"]!=TOKEN_PROGRAM or account["executable"] is not False:
                raise ValueError()
            seen.add(key)
            encoded, encoding = account["data"]
            if encoding!="base64":
                raise ValueError()
            data=base64.b64decode(encoded,validate=True)
            if len(data)!=72 or data[:32]!=mint_bytes:
                raise ValueError()
            owner, amount=data[32:64],int.from_bytes(data[64:72],"little")
            if amount:
                owners[owner]=owners.get(owner,0)+amount
        if sum(owners.values())!=supply:
            return None,"Complete account supply could not be reconciled"
        top10=sum(sorted(owners.values(),reverse=True)[:10])
        # This is a wallet-address lower bound: many addresses can share one owner.
        # It can prove a failure; never promotes an address-level result to
        # beneficial-owner independence.
        detail=f"Finalized slot {slot}; {len(owners)} funded owner addresses; top ten {top10/supply:.2%}; supply reconciled"
        return (False if top10*4>=supply else None), detail + "; beneficial ownership not certified"
    except (KeyError,TypeError,ValueError,OverflowError):
        return None,"Owner scan malformed or incomplete"


def scan(mint, rpc):
    try:
        # Cheap eligibility check avoids a whole-program query for Token-2022.
        initial=rpc({"jsonrpc":"2.0","id":1,"method":"getAccountInfo",
                     "params":[mint,{"encoding":"jsonParsed","commitment":"finalized"}]}).json()
        if initial["result"]["value"]["owner"]!=TOKEN_PROGRAM:
            return None,"Classic SPL owner scan unavailable for this mint program"
        response=rpc(request_for_mint(mint)).json()
        slot=response["result"]["context"]["slot"]
        if type(slot) is not int or slot<0:
            raise ValueError()
        info=rpc({"jsonrpc":"2.0","id":1,"method":"getAccountInfo",
                  "params":[mint,{"encoding":"jsonParsed","commitment":"finalized","minContextSlot":slot}]}).json()
        return assess(mint,response,info)
    except Exception as exc:
        return None,"Owner scan unavailable: "+type(exc).__name__
