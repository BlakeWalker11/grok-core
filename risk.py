"""Blueprint risk constants. Changing these requires the owner's decision."""
from decimal import Decimal as D

STOP_LOSS = D("0.06")
TIGHT_STOP = D("0.04")
MAX_SLIPPAGE = D("0.015")
ORDER_TIMEOUT_SECONDS = 3
DAILY_LOSS_LIMIT = D("0.12")
LOSS_STREAK_LIMIT = 3
PAUSE_SECONDS = 45 * 60
VAULT_SHARE = D("0.20")
TAKE_PROFIT_TIERS = (D("0.30"), D("0.70"), D("1.50"))
MIN_SCORE = D("0.78")
GUARD_TTL_SECONDS = 60
MAX_CANDIDATES = 120
CLUSTER_WALLETS = 3
CLUSTER_SECONDS = 600
WEIGHTS = {"flow":D("0.30"),"whale":D("0.25"),"depth":D("0.25"),
           "pulse":D("0.10"),"age":D("0.10")}
