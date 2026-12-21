"""Owner-specified stage ladder; no automatic risk-number changes."""
from dataclasses import dataclass
from decimal import Decimal as D

@dataclass(frozen=True)
class Stage:
    minimum_equity: D
    fraction: D
    max_open: int
    minimum_liquidity: D | None
    pool_fraction: D | None

STAGES = {
    1: Stage(D("100"),D(".35"),3,D("40000"),None),
    2: Stage(D("1000"),D(".20"),4,None,D(".02")),
    3: Stage(D("10000"),D(".10"),5,None,D(".01")),
}

def eligible_stage(equity):
    return max((n for n,s in STAGES.items() if equity>=s.minimum_equity),default=0)

def update_stage(current,equity,green_days_above_next):
    target=eligible_stage(equity)
    if target < current:
        return target
    if current == 0:
        return min(target,1)
    if target>current and green_days_above_next>=3:
        return current+1
    return current

def max_position(stage,equity,available,liquidity,open_count,mode="ARMED"):
    if stage not in STAGES or mode not in ("ARMED","CAREFUL") or liquidity is None:
        return D(0)
    s=STAGES[stage]
    if equity<s.minimum_equity or open_count>=s.max_open or liquidity<=0 or available<=0:
        return D(0)
    if s.minimum_liquidity is not None and liquidity<s.minimum_liquidity:
        return D(0)
    size=equity*s.fraction
    if mode=="CAREFUL":
        size/=2
    if s.pool_fraction is not None:
        size=min(size,liquidity*s.pool_fraction)
    return max(D(0),min(size,available))
