"""Fail-closed policy shared by the research queue and offline paper engine."""
from decimal import Decimal as D, InvalidOperation
from dataclasses import dataclass
import risk

GUARD_CHECKS = (
    "mint_revoked","freeze_revoked","lp_locked_30d","sell_simulation",
    "sell_tax_lt_5pct","top10_lt_25pct","dev_lt_5pct","unbundled_launch",
    "dev_wallet_gt_14d","dev_funding_not_rug","top3_funding_days_distinct",
    "not_copycat","pool_gt_90s","stage_liquidity",
)

def evaluate_guard(checks):
    failed=[k for k in GUARD_CHECKS if checks.get(k) is False]
    unknown=[k for k in GUARD_CHECKS if checks.get(k) is not True and checks.get(k) is not False]
    return {"passed":not failed and not unknown,"failed":failed,"unknown":unknown}

def conviction(parts):
    total=D(0)
    for name,weight in risk.WEIGHTS.items():
        value=parts.get(name)
        if value is None or isinstance(value,bool):
            return None
        try:
            n=D(str(value))
        except (InvalidOperation,TypeError,ValueError):
            return None
        if not n.is_finite() or not D(0)<=n<=D(1):
            return None
        total+=n*weight
    return total

def market_mode(sol_1h_change,red_days):
    if sol_1h_change is None or red_days is None:
        return "STAND_DOWN"
    if sol_1h_change <= D("-.05") or red_days>=3:
        return "STAND_DOWN"
    if sol_1h_change <= D("-.03"):
        return "CAREFUL"
    return "ARMED"

@dataclass(frozen=True)
class Decision:
    allowed:bool
    score:D|None
    reason:str

def evaluate_entry(*,checks,guard_age,components,qualified_cluster,objections,
                   mode,boss_block,killed,paused):
    if killed or boss_block or paused or mode not in ("ARMED","CAREFUL"):
        return Decision(False,None,"Operator or risk veto")
    if guard_age is None or not 0<=guard_age<=risk.GUARD_TTL_SECONDS:
        return Decision(False,None,"GUARD evidence missing or stale")
    guard=evaluate_guard(checks)
    if not guard["passed"]:
        return Decision(False,None,"GUARD KILL: "+", ".join(guard["failed"]+guard["unknown"]))
    if objections is None or len(objections):
        return Decision(False,None,"SKEPTIC has unanswered objections or is unavailable")
    # A single wallet, a watchlist, or an unqualified cluster contributes nothing.
    normalized=dict(components)
    if qualified_cluster is False:
        normalized["whale"]=0
    elif qualified_cluster is not True:
        normalized["whale"]=None
    score=conviction(normalized)
    if score is None:
        return Decision(False,None,"Conviction input unknown")
    if score<risk.MIN_SCORE:
        return Decision(False,score,"Score below threshold")
    return Decision(True,score,"All supplied policy checks passed")
