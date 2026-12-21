"""Local-only status dashboard. No commands, secrets, external assets or orders."""
from html import escape
from decimal import Decimal as D, InvalidOperation
from http.server import BaseHTTPRequestHandler, HTTPServer
import argparse
import json
import readiness

STYLE="""*{box-sizing:border-box}body{margin:0;background:#0d141b;color:#e5edf3;font:15px system-ui,sans-serif}
main{max-width:1160px;margin:auto;padding:32px}header{display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap}
h1{font-size:28px;margin:0}h2{font-size:18px;margin:0 0 16px}p{color:#a8b8c6;line-height:1.5}
.mode{background:#29351d;color:#d5e8a9;padding:10px 14px;border-radius:8px;font-weight:600}
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:12px;margin:24px 0}
.metric,section{background:#17222c;border:1px solid #2a3d4b;border-radius:12px;padding:18px;min-width:0}
.metric span{color:#9cb0c0;font-size:13px}.metric strong{display:block;font-size:28px;margin-top:6px;font-variant-numeric:tabular-nums}
.panels{margin-top:14px;display:grid;grid-template-columns:repeat(auto-fit,minmax(270px,1fr));gap:14px;margin-bottom:14px}
.line{display:flex;justify-content:space-between;border-bottom:1px solid #2a3d4b;padding:10px 0;gap:12px}
.good{color:#8bd8ab}.warn{color:#efc27f}.muted{color:#9cb0c0}small{color:#9cb0c0}
.table{overflow:auto}table{width:100%;border-collapse:collapse;text-align:left}th,td{padding:12px;border-bottom:1px solid #2a3d4b;vertical-align:top}
th{font-size:12px;color:#9cb0c0}td{max-width:540px;overflow-wrap:anywhere}details{margin-top:8px}summary{cursor:pointer;color:#a7c7ed}
a{color:#a7c7ed}ul{padding-left:20px;color:#a8b8c6;line-height:1.6}footer{color:#9cb0c0;margin-top:20px;font-size:13px}"""


def render_paper(data):
    e=lambda v:escape(str(v),quote=True)
    p=data.get("paper") or {}
    if p.get("status","NOT_ENABLED")=="NOT_ENABLED":
        return '<section><h2>Strict paper trading</h2><p>Not enabled. Run the service with the paper option to create a virtual ledger; no wallet needed.</p></section>'
    def money(v):
        if v is None:
            return "Unknown / stale"
        try:
            return f"${D(v):,.2f}"
        except (InvalidOperation,ValueError,TypeError):
            return "Unknown"
    def pct(v):
        return "Not available" if v is None else f"{D(v)*100:.1f}%"
    decisions=p.get("decisions",{})
    items=(("Virtual balance",money(p.get("marked_total_equity"))),("Net simulated PnL",money(p.get("net_simulated_pnl"))),
           ("Virtual cash",money(p["cash"])),("Simulated reserve",money(p["virtual_reserve"])),
           ("Win rate",pct(p["win_rate"])),("Observed max drawdown",pct(p["max_observed_drawdown"])),
           ("Closed positions",p["completed_positions"]),("Open positions",len(p["open_positions"])),
           ("Blocked or skipped",decisions.get("BLOCKED",0)+decisions.get("SKIPPED",0)),("Modeled fees",money(p["modeled_fees"])))
    cards="".join(f'<div class="metric"><span>{e(k)}</span><strong>{e(v)}</strong></div>' for k,v in items)
    reasons="".join(f'<li>{e(k)} ({e(v)})</li>' for k,v in p["recent_blockers"].items()) or "<li>No recorded candidate rejections yet.</li>"
    trades=""
    for event in p["recent_events"]:
        at=event["at"]
        from datetime import datetime,timezone
        stamp=datetime.fromtimestamp(at,timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        trades+=f'<tr><td>{e(stamp)}</td><td>{e(event["event"])}</td><td>{e(event["token"] or "—")}</td><td>{e(money(event["amount"]))}</td><td>{e(money(event.get("realized_pnl")))}</td><td>{e(event["reason"])}</td></tr>'
    trades=trades or '<tr><td colspan="6">No simulated trade events yet.</td></tr>'
    positions="".join(f'<tr><td>{e(r["mint"])}</td><td>{e(r["quantity"])}</td><td>{e(r["entry"])}</td><td>{e(r["stop"])}</td><td>{e(money(r["realized"]))}</td></tr>' for r in p["open_positions"])
    positions=positions or '<tr><td colspan="5">No open positions.</td></tr>'
    return f"""<section><h2>Strict paper trading · {e(p['status'])}</h2>
<p>Virtual USD only. Market mode: {e(p['market_mode'])}. Original strategy checks remain strict. A simulated entry is not a live fill.</p>
<div class="metrics">{cards}</div><p>Model: {e(p['fee_bps'])} bps per fill fee, {e(p['slippage_bps'])} bps adverse price adjustment. Observed drawdown does not capture missing prices or unobserved intraday moves. Daily observation gaps: {e(p['daily_gaps'])}.</p>
<h2>Open virtual positions</h2><div class="table"><table><thead><tr><th>Mint</th><th>Quantity</th><th>Entry</th><th>Stop</th><th>Realized PnL</th></tr></thead><tbody>{positions}</tbody></table></div>
<h2>Recent rejection reasons</h2><ul>{reasons}</ul>
<h2>Simulated event ledger</h2><div class="table"><table><thead><tr><th>UTC</th><th>Event</th><th>Mint</th><th>Virtual amount</th><th>Realized PnL</th><th>Reason</th></tr></thead><tbody>{trades}</tbody></table></div>
<p>Source: {e(p['quote_source'])}. No real money, no wallet signing, and no actual returns.</p></section>"""

def render(data):
    e=lambda v:escape(str(v),quote=True)
    names={"snapshots":"Token snapshots","guard_results":"Security reviews",
           "watched_wallets":"Watched wallets","analyzed_trades":"Analyzed swaps"}
    metrics="".join(f'<div class="metric"><span>{label}</span><strong>{e(data["counts"].get(key,0))}</strong></div>' for key,label in names.items())
    stages={r["stage"]:r for r in data["stages"]}
    health=""
    for name in ("SCOUT","GUARD","WHALE","PULSE","SKEPTIC","SNIPER","BANKER","BOSS"):
        s=stages.get(name)
        status="Last cycle OK" if s and s["successful"] else "Error" if s else "Not run"
        detail=e(s["checked_at"])+" UTC" if s else ""
        health+=f'<div class="line"><strong>{name}</strong><span><span class="{"good" if status=="Last cycle OK" else "warn"}">{status}</span> <small>{detail}</small></span></div>'
    config="".join(f'<div class="line">{label}<span class="{"good" if data["config"][key] else "muted"}">{"Configured" if data["config"][key] else "Not configured"}</span></div>'
                   for key,label in (("helius_configured","Helius RPC"),("telegram_configured","Telegram"),("x_configured","X (optional)")))
    blockers="".join("<li>"+e(v)+"</li>" for v in data["live_blockers"])
    queue="".join(f'<div class="line">{e(k)}<strong>{e(v)}</strong></div>' for k,v in sorted(data["queue"].items())) or "<p>No wallet transactions queued.</p>"
    candidates=""
    for r in data["candidates"]:
        try:
            reasons=json.loads(r.get("entry_blockers") or "[]")
            detail="<details><summary>Entry blockers</summary><ul>"+"".join("<li>"+e(v)+"</li>" for v in reasons)+"</ul></details>" if reasons else ""
        except (TypeError,ValueError):
            detail=""
        try:
            depth=f'${float(r["liquidity"]):,.0f}'
        except (TypeError,ValueError):
            depth="Unknown"
        candidates+=f'<tr><td><strong>{e(r["symbol"] or "(unknown)")}</strong><br><small>{e(r["address"])}</small></td><td>{e(r["state"])}</td><td>{e(depth)}</td><td>{e(r["reason"] or "Awaiting review")}{detail}</td><td>{e(r["scanned_at"])}</td></tr>'
    candidates=candidates or '<tr><td colspan="5">No snapshots yet. Start the monitoring process separately.</td></tr>'
    db="Database available" if data["db_available"] else "Database unavailable or not initialized"
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="20"><title>Grok Core</title><link rel="stylesheet" href="/style.css"></head><body><main>
<header><div><h1>Grok Core</h1><p>Solana research and monitoring · {db}</p></div><div class="mode">MONITOR ONLY · NO LIVE ORDERS</div></header>
<div class="metrics">{metrics}</div>{render_paper(data)}<div class="panels"><section><h2>Agents</h2>{health}
<p>Last completed cycle status, not proof that every check passed.</p></section>
<section><h2>Connections &amp; controls</h2>{config}
<div class="line">BOSS veto<strong>{'Active' if data['veto'] else 'Inactive (no live adapter)'}</strong></div>
<div class="line">Telegram state<strong>{e(data['telegram'])}</strong></div>
<div class="line">Market mode<strong>{e(data['market'])}</strong></div>
<p>Use the owner-only Telegram commands or CLI to control the monitoring process. This page is read-only.</p>
<h2>Transaction queue</h2>{queue}</section></div>
<div class="panels"><section><h2>Live trading blockers</h2><ul>{blockers}</ul></section></div>
<section><h2>Latest candidates</h2><div class="table"><table><thead><tr><th>Token / mint</th><th>Disposition</th><th>Liquidity snapshot</th><th>Reason</th><th>Scanned UTC</th></tr></thead><tbody>{candidates}</tbody></table></div></section>
<footer>Refreshes every 20 seconds · <a href="/api/status">JSON status</a> · All prices are observations, not executable quotes.</footer></main></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def do_GET(self):
        port=self.server.server_port
        if self.headers.get("Host") not in (f"127.0.0.1:{port}",f"localhost:{port}"):
            self.send_error(403)
            return
        if self.path=="/style.css":
            content,kind=STYLE,"text/css"
        elif self.path in ("/","/api/status"):
            data=readiness.snapshot()
            if self.path=="/":
                content,kind=render(data),"text/html"
            else:
                content,kind=json.dumps(data),"application/json"
        else:
            self.send_error(404)
            return
        raw=content.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type",kind+"; charset=utf-8")
        self.send_header("Content-Length",str(len(raw)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("X-Frame-Options","DENY")
        self.send_header("Content-Security-Policy","default-src 'none'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self,*args):
        pass


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port",type=int,default=8765)
    args=parser.parse_args(argv)
    if not 1<=args.port<=65535:
        parser.error("Invalid port")
    with HTTPServer(("127.0.0.1",args.port),Handler) as server:
        print(f"Local dashboard http://127.0.0.1:{args.port}/ (read-only)",flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__=="__main__":
    main()
