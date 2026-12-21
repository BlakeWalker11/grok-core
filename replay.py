"""Read-only, deterministic replay of explicitly hypothetical scenario inputs.

Every run gets a fresh temporary SQLite database. Never opens the monitoring
database, contacts a network, signs, submits an order or moves funds.
"""
import argparse
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import paper
import decision


def market(event, red_days):
    raw=event.get("sol_1h_change")
    if raw is None:
        return "STAND_DOWN"
    n=Decimal(str(raw))
    if not n.is_finite():
        return "STAND_DOWN"
    return decision.market_mode(n,red_days)


def run(scenario):
    if not isinstance(scenario,dict) or scenario.get("mode")!="HYPOTHETICAL_PAPER_ONLY":
        raise ValueError("Scenario must explicitly declare hypothetical paper mode")
    if "fee_bps" not in scenario:
        raise ValueError("Supply hypothetical fee_bps explicitly (zero for no fee model)")
    rows=scenario.get("events")
    if not isinstance(rows,list) or not 1<=len(rows)<=10000:
        raise ValueError("Expected 1 to 10000 replay events")
    with TemporaryDirectory(prefix="grok-core-replay-") as tmp, patch.object(paper,"DB_NAME",Path(tmp)/"replay.sqlite"):
        paper.seed(scenario["starting_balance"],scenario["fee_bps"],scenario.get("trailing_pct"))
        results=[]
        marks={}
        previous=-1
        red_days=0
        for event in rows:
            if not isinstance(event,dict):
                raise ValueError("Invalid replay event")
            now=event["at"]
            if type(now) is not int or now<previous or now<0:
                raise ValueError("Replay timestamps must be nonnegative and ordered")
            previous=now
            marks=event.get("marks",{})
            if not isinstance(marks,dict):
                raise ValueError("Mark snapshot must map token identifiers to prices")
            kind=event["kind"]
            mode=market(event,red_days)
            if kind=="enter":
                evidence=event.get("hypothetical_evidence") or {}
                policy={
                    "checks":evidence.get("checks",{}),
                    "guard_age":evidence.get("guard_age"),
                    "components":evidence.get("components",{}),
                    "qualified_cluster":evidence.get("qualified_cluster"),
                    "objections":evidence.get("objections"),
                    "mode":mode,"boss_block":event.get("boss_block",True),
                    "killed":False,"paused":False
                }
                # An explicit veto field is required even in an isolated replay.
                liquidity=event.get("liquidity")
                outcome=paper.enter(event["token"],reference_price=event["reference_price"],
                    fill_price=event["fill_price"],delay_seconds=event["delay_seconds"],
                    liquidity=None if liquidity is None else Decimal(str(liquidity)),
                    marks=marks,now=now,policy=policy)
            elif kind=="mark":
                outcome=paper.mark_all(marks,now,mode)
            elif kind=="day_close":
                outcome=paper.close_day(marks,now,mode)
                days=paper.report(marks)["days"]
                red_days=0
                for day in reversed(days):
                    if Decimal(day["end_equity"])<Decimal(day["start_equity"]):
                        red_days+=1
                    else:
                        break
            elif kind=="vault_reserve":
                outcome=str(paper.reserve_vault(now,marks))
            elif kind=="kill":
                outcome=paper.kill(marks,now,"Hypothetical operator veto")
            else:
                raise ValueError("Unsupported replay event")
            results.append({"at":now,"kind":kind,"market_mode":mode,"outcome":outcome})
        report=paper.report(marks)
        report["processed_events"]=results
        report["assumptions"]={"fee_bps":str(scenario["fee_bps"]),"trailing_pct":scenario.get("trailing_pct"),
                              "day_boundary":"UTC midnight","simulated_reserve_time":"07:00 UTC",
                              "quotes":"Scenario-supplied only; no market fills modeled"}
        return report


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario",type=Path)
    args=parser.parse_args(argv)
    if args.scenario.stat().st_size>5_000_000:
        parser.error("Scenario exceeds 5 MB")
    result=run(json.loads(args.scenario.read_text(encoding="utf-8")))
    print(json.dumps(result,indent=2,default=str))


if __name__=="__main__":
    main()
