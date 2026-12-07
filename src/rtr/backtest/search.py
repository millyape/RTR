"""Strategy search: generate many rule combinations, test them cheaply, and guard against data mining.

Pipeline (each step is checkpointed under <reports>/search/):
  1. panel   - for every quarterly rebalance date t and every ticker, the point-in-time RTR signal
               (engine.signal: SEC facts filed <= t-1, prices <= t-1) plus price features measured at t-1
               (12-1 and 3 month momentum, 1y volatility). Also EUR total-return prices for every trading day.
  2. search  - N strategies drawn at random (without repetition) from a finite rule space (see SPACE).
               Each is simulated over the TRAINING period 2012-2018 and the VALIDATION period 2019-2021
               on a monthly grid. The 2022+ hold-out is NOT touched in this step.
  3. select  - ranking uses training data only (information ratio vs SPY in EUR). The top candidates must
               also beat SPY in validation. Multiple-testing checks on 2012-2021:
                 * Deflated Sharpe Ratio (Bailey & Lopez de Prado 2014) with the true number of trials,
                 * Probability of Backtest Overfitting via CSCV (Bailey, Borwein, Lopez de Prado, Zhu 2017).
  4. holdout - only the frozen finalists (and the current RTR rules for comparison) are run once on
               2022+, on a DAILY grid, against SPY and against random portfolios with the same number of
               holdings drawn from the same eligible names.

Simulation model (same code for the monthly screen and the daily final run):
  fills at the close of the rebalance day t (signals use t-1), whole shares, ING commission
  (4.90 EUR + 0.25 %, max 69.90) plus estimated FX margin and half spread, EUR account, dividends
  reinvested before tax. Positions drift with prices between rebalances. Continuing positions are not
  re-weighted (no trade), exactly like the main engine. Survivorship bias of the current S&P 100 list
  applies here too.
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

import numpy as np

from rtr.portfolio.costs import IngCostModel

TRAIN = ("2012-01-01", "2018-12-31")
VALID = ("2019-01-01", "2021-12-31")
HOLDOUT = ("2022-01-01", "2100-01-01")

# ---------------------------------------------------------------- rule space
SCORE_FEATURES = ["value", "value_pe", "value_dcf", "mom12", "lowvol", "confidence", "mom3"]
SCORE_GRID = {"value": (0, .5, 1), "value_pe": (0, .5, 1), "value_dcf": (0, .5, 1), "mom12": (0, .5, 1),
              "lowvol": (0, .5, 1), "confidence": (0, .5, 1), "mom3": (-.5, 0, .5)}
SPACE = {
    "label": ("any", "not_over", "under"),        # verdict filter
    "min_conf": ("none", "MEDIUM", "HIGH"),
    "min_upside": (None, 0.0, 0.15, 0.30),
    "excl_red": (False, True),                    # drop forensics red flags
    "mom_filter": (False, True),                  # require 12-1 momentum > 0
    "trend": (False, True),                       # hold no stocks when SPY is below its 10-month average
    "n": (3, 4, 5, 6, 8, 10, 12, 15, 20, 25),
    "weighting": ("equal", "invvol"),
    "idle": ("cash", "spy"),
    "cash_buffer": (0.0, 0.10),
    "hold_buffer": (False, True),                 # keep a holding while it ranks in the top 2n
    "freq": ("quarterly", "semiannual"),
}
_ZERO = 0
for _f in SCORE_FEATURES:
    _ZERO = _ZERO * len(SCORE_GRID[_f]) + SCORE_GRID[_f].index(0)
N_SCORE = math.prod(len(v) for v in SCORE_GRID.values()) - 1      # all-zero score excluded
SPACE_SIZE = N_SCORE * math.prod(len(v) for v in SPACE.values())
LABEL_CODE = {"NO VERDICT": 0, "OVERVALUED": 1, "FAIR": 2, "UNDERVALUED": 3}
CONF_CODE = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}


@dataclass(frozen=True)
class Strategy:
    weights: tuple          # one weight per SCORE_FEATURES
    label: str
    min_conf: str
    min_upside: float | None
    excl_red: bool
    mom_filter: bool
    trend: bool
    n: int
    weighting: str
    idle: str
    cash_buffer: float
    hold_buffer: bool
    freq: str

    def describe(self) -> str:
        sc = " + ".join(f"{w:g}*{f}" for f, w in zip(SCORE_FEATURES, self.weights) if w) or "nothing (ticker order A-Z)"
        flt = [f"verdict {self.label}"]
        if self.min_conf != "none":
            flt.append(f"confidence >= {self.min_conf}")
        if self.min_upside is not None:
            flt.append(f"upside >= {self.min_upside:.0%}")
        if self.excl_red:
            flt.append("no forensic red flag")
        if self.mom_filter:
            flt.append("12-1 momentum > 0")
        if self.trend:
            flt.append("only when SPY above 10-month average")
        return (f"rank by {sc}; filters: {', '.join(flt)}; top {self.n}, {self.weighting} weight, idle money in "
                f"{self.idle}, cash buffer {self.cash_buffer:.0%}, {'hold while in top 2n' if self.hold_buffer else 'no hold buffer'}, "
                f"{self.freq} rebalance")


def decode(i: int) -> Strategy:
    vals = {}
    for k in reversed(list(SPACE)):
        opts = SPACE[k]
        i, r = divmod(i, len(opts))
        vals[k] = opts[r]
    s = i if i < _ZERO else i + 1               # skip the all-zero score (no signal)
    w = []
    for f in reversed(SCORE_FEATURES):
        opts = SCORE_GRID[f]
        s, r = divmod(s, len(opts))
        w.append(opts[r])
    w = tuple(reversed(w))
    return Strategy(weights=w, **vals)


def encode(s: Strategy) -> int:
    i = 0
    for f, w in zip(SCORE_FEATURES, s.weights):
        i = i * len(SCORE_GRID[f]) + SCORE_GRID[f].index(w)
    if i == _ZERO:
        raise ValueError("all-zero score is not part of the search space")
    i = i if i < _ZERO else i - 1
    d = asdict(s)
    for k in SPACE:
        i = i * len(SPACE[k]) + SPACE[k].index(d[k])
    return i


CONTROL_NO_SIGNAL = Strategy(weights=(0,) * len(SCORE_FEATURES), label="any", min_conf="none", min_upside=None,
                             excl_red=False, mom_filter=False, trend=False, n=20, weighting="equal", idle="spy",
                             cash_buffer=0.0, hold_buffer=False, freq="semiannual")   # first 20 tickers A-Z: no signal at all
RTR_BASE = Strategy(weights=(1, 0, 0, 0, 0, 0, 0), label="under", min_conf="MEDIUM", min_upside=0.15, excl_red=True,
                    mom_filter=False, trend=False, n=6, weighting="equal", idle="cash", cash_buffer=0.10,
                    hold_buffer=False, freq="quarterly")


def sample(n: int, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = min(n, SPACE_SIZE)
    out = np.unique(rng.integers(0, SPACE_SIZE, size=int(n * 1.05) + 10))
    while len(out) < n:
        out = np.unique(np.concatenate([out, rng.integers(0, SPACE_SIZE, size=n)]))
    return rng.permutation(out)[:n]


# ---------------------------------------------------------------- panel
def _upside(v, price):
    return v / price - 1 if v is not None and price and v > 0 else np.nan


def build_panel(data, start: date, end: date, out_dir: Path, log=print) -> Path:
    """Point-in-time signal + price-feature panel. Resumable: one JSON per rebalance date."""
    from rtr.backtest.engine import StrategyParams, rebalance_dates, signal
    out_dir.mkdir(parents=True, exist_ok=True)
    sig_dir = out_dir / "signals"
    sig_dir.mkdir(exist_ok=True)
    days = sorted(d for d in data.spy["px_date"].to_list() if d <= end)
    rdates = rebalance_dates(days, start, end, "quarterly")
    tickers = sorted(data.prices)
    params = StrategyParams()
    for k, t in enumerate(rdates, 1):
        f = sig_dir / f"{t.isoformat()}.json"
        if f.exists():
            continue
        t0 = time.time()
        rows = []
        for tk in tickers:
            try:
                s = signal(data, tk, t, params)
            except Exception as e:  # noqa: BLE001 - a failed analysis is a missing signal, never a guess
                s = {"ticker": tk, "label": "NO VERDICT", "reason": f"error: {str(e)[:80]}"}
            m = s.pop("methods", None) or {}
            p = s.get("price")
            s["up_dcf"] = _upside(m.get("DCF (base)"), p)
            s["up_ri"] = _upside(m.get("Residual income"), p)
            s["up_pe"] = _upside(m.get("P/E vs own history"), p)
            rows.append(s)
        f.write_text(json.dumps(rows, default=str))
        log(f"panel {k}/{len(rdates)} {t} ({time.time() - t0:.0f}s)")

    # prices: EUR total-return and USD adjusted matrices on SPY trading days
    fx_rows = data.fx.sort("obs_date")
    fxd, fxv = fx_rows["obs_date"].to_list(), fx_rows["value"].to_list()
    import bisect

    def fx_on(d):
        i = bisect.bisect_right(fxd, d) - 1
        return fxv[i] if i >= 0 else np.nan

    fx = np.array([fx_on(d) for d in days], dtype=float)
    pos = {d: i for i, d in enumerate(days)}

    def mat(df, col):
        a = np.full(len(days), np.nan)
        for d, v in zip(df["px_date"].to_list(), df[col].to_list()):
            if d in pos and v is not None:
                a[pos[d]] = v
        # forward-fill holidays/gaps of at most 5 days
        last, gap = np.nan, 0
        for i in range(len(a)):
            if np.isnan(a[i]):
                gap += 1
                if gap <= 5:
                    a[i] = last
            else:
                last, gap = a[i], 0
        return a

    adj_usd = np.stack([mat(data.prices[t], "adj_close") for t in tickers], axis=1)
    close_usd = np.stack([mat(data.prices[t], "close") for t in tickers], axis=1)
    spy_usd = mat(data.spy, "adj_close")

    # features at t-1 for each rebalance date
    D, T = len(rdates), len(tickers)
    F = {k: np.full((D, T), np.nan) for k in ("upside", "up_dcf", "up_ri", "up_pe", "mom12", "mom3", "vol")}
    label = np.zeros((D, T), dtype=np.int8)
    conf = np.full((D, T), -1, dtype=np.int8)
    red = np.zeros((D, T), dtype=bool)
    trend = np.zeros(D, dtype=bool)
    for di, t in enumerate(rdates):
        rows = {r["ticker"]: r for r in json.loads((sig_dir / f"{t.isoformat()}.json").read_text())}
        c = pos[t] - 1                                   # t-1
        for j, tk in enumerate(tickers):
            r = rows.get(tk) or {}
            label[di, j] = LABEL_CODE.get(r.get("label"), 0)
            conf[di, j] = CONF_CODE.get(r.get("confidence"), -1)
            red[di, j] = r.get("forensics") == "red"
            for k in ("upside", "up_dcf", "up_ri", "up_pe"):
                v = r.get(k)
                F[k][di, j] = np.nan if v is None else float(v)
        if c >= 252:
            a = adj_usd
            F["mom12"][di] = a[c - 21] / a[c - 252] - 1
            F["mom3"][di] = a[c] / a[c - 63] - 1
            lr = np.diff(np.log(a[c - 252:c + 1]), axis=0)
            F["vol"][di] = np.nanstd(lr, axis=0) * math.sqrt(252)
        # SPY trend: price at t-1 vs mean of the last 10 month-end closes
        me = [i for i in range(1, c + 1) if days[i].month != days[i - 1].month][-10:]
        if len(me) == 10:
            trend[di] = spy_usd[c] > np.nanmean(spy_usd[[i - 1 for i in me]])
    path = out_dir / "panel.npz"
    np.savez_compressed(path, days=np.array([d.isoformat() for d in days]), rdates=np.array([d.isoformat() for d in rdates]),
                        tickers=np.array(tickers), fx=fx, adj_usd=adj_usd, close_usd=close_usd, spy_usd=spy_usd,
                        label=label, conf=conf, red=red, trend=trend, **F)
    return path


# ---------------------------------------------------------------- fast simulation
class Panel:
    def __init__(self, path: Path):
        z = np.load(path, allow_pickle=False)
        self.days = [str(x) for x in z["days"]]
        self.rdates = [str(x) for x in z["rdates"]]
        self.tickers = [str(x) for x in z["tickers"]]
        self.fx = z["fx"]
        self.adj_eur = z["adj_usd"] / self.fx[:, None]
        self.close_eur = z["close_usd"] / self.fx[:, None]
        self.spy_eur = z["spy_usd"] / self.fx
        self.label, self.conf, self.red, self.trend = z["label"], z["conf"], z["red"], z["trend"]
        self.raw = {k: z[k] for k in ("upside", "up_dcf", "up_ri", "up_pe", "mom12", "mom3", "vol")}
        self.day_ix = {d: i for i, d in enumerate(self.days)}
        self.rday = np.array([self.day_ix[d] for d in self.rdates])
        has = ~np.isnan(self.adj_eur[self.rday]) & ~np.isnan(self.adj_eur[self.rday - 1]) & ~np.isnan(self.raw["vol"])
        self.has_px = has

        def rank(x, higher_better=True):
            out = np.full(x.shape, 0.5)
            for di in range(x.shape[0]):
                ok = has[di] & ~np.isnan(x[di])
                if ok.sum() > 1:
                    v = x[di, ok] if higher_better else -x[di, ok]
                    out[di, ok] = (np.argsort(np.argsort(v)) / (ok.sum() - 1))
            return out
        conf_f = np.where(self.conf >= 0, self.conf, np.nan).astype(float)
        self.ranks = np.stack([rank(self.raw["upside"]), rank(self.raw["up_pe"]), rank(self.raw["up_dcf"]),
                               rank(self.raw["mom12"]), rank(self.raw["vol"], False), rank(conf_f),
                               rank(self.raw["mom3"])], axis=2)           # D x T x 7, order = SCORE_FEATURES
        self._masks: dict = {}

    def grid(self, start: str, end: str, kind: str) -> np.ndarray:
        """Indices of grid days (rebalance days always included) between start and end."""
        idx = [i for i, d in enumerate(self.days) if start <= d <= end]
        if kind == "daily":
            return np.array(idx)
        rset = set(self.rday.tolist())
        return np.array([i for k, i in enumerate(idx) if k == 0 or i in rset
                         or self.days[i][:7] != self.days[idx[k - 1]][:7]])

    def mask(self, s: Strategy) -> np.ndarray:
        key = (s.label, s.min_conf, s.min_upside, s.excl_red, s.mom_filter)
        m = self._masks.get(key)
        if m is None:
            m = self.has_px.copy()
            if s.label == "not_over":
                m &= self.label != LABEL_CODE["OVERVALUED"]
            elif s.label == "under":
                m &= self.label == LABEL_CODE["UNDERVALUED"]
            if s.min_conf != "none":
                m &= self.conf >= CONF_CODE[s.min_conf]
            if s.min_upside is not None:
                m &= np.nan_to_num(self.raw["upside"], nan=-9) >= s.min_upside
            if s.excl_red:
                m &= ~self.red
            if s.mom_filter:
                m &= np.nan_to_num(self.raw["mom12"], nan=-9) > 0
            self._masks[key] = m
        return m


def simulate(P: Panel, s: Strategy, start: str, end: str, kind: str = "monthly", costs: IngCostModel = IngCostModel(),
             initial: float = 10_000.0, record: bool = False, forced: dict | None = None) -> dict:
    """Run one strategy. Returns per-period net returns on the grid and the SPY returns on the same grid.
    `forced` maps rebalance-date index -> list of ticker indices to hold instead of the rule's picks
    (used for the random-portfolio test)."""
    g = P.grid(start, end, kind)
    if len(g) < 3:
        raise ValueError("period too short")
    rpos = {int(d): k for k, d in enumerate(P.rday)}
    score = P.ranks @ np.asarray(s.weights, dtype=float)
    mask = P.mask(s)
    prop = costs.half_spread + costs.fx_spread
    nav = initial
    w = {}            # ticker index -> current weight (drifts)
    w_spy = 0.0
    rets, spy_rets, fees, trades, invested, counts, log = [], [], 0.0, 0, [], [], []
    for k in range(len(g) - 1):
        d0, d1 = g[k], g[k + 1]
        di = rpos.get(int(d0))
        cost = 0.0
        if di is not None and (s.freq == "quarterly" or P.rdates[di][5:7] in ("01", "07")):
            # ----- choose targets with data up to t-1 (panel is point in time)
            risk_on = (not s.trend) or bool(P.trend[di])
            if forced is not None:
                picks = [j for j in forced.get(di, []) if P.has_px[di, j]][: s.n]
            elif not risk_on:
                picks = []
            else:
                cand = np.flatnonzero(mask[di])
                order = cand[np.argsort(-score[di, cand], kind="stable")]
                if s.hold_buffer:
                    top2 = set(order[: 2 * s.n].tolist())
                    keep = [j for j in w if j in top2]
                    picks = keep + [j for j in order.tolist() if j not in keep][: max(s.n - len(keep), 0)]
                else:
                    picks = order[: s.n].tolist()
            pick_set = set(picks)
            # ----- sells
            for j in list(w):
                if j not in pick_set:
                    v = w.pop(j) * nav
                    cost += costs.commission(v) + prop * v
                    trades += 1
            # ----- buys (whole shares at the close of t)
            room = 1 - s.cash_buffer - sum(w.values())
            new = [j for j in picks if j not in w]
            if new and room > 0:
                base = (1 - s.cash_buffer) / s.n
                if s.weighting == "invvol":
                    vol = P.raw["vol"][di, new]
                    med = np.nanmedian(P.raw["vol"][di][P.has_px[di]])
                    tw = base * np.clip(med / vol, 0.5, 2.0)
                else:
                    tw = np.full(len(new), base)
                if tw.sum() > room:
                    tw *= room / tw.sum()
                for j, x in zip(new, tw):
                    px = P.close_eur[d0, j] * (1 + prop)
                    if not px or np.isnan(px):
                        continue
                    n_sh = math.floor(x * nav / px)
                    if n_sh < 1:
                        continue
                    v = n_sh * px
                    c = costs.commission(v)
                    w[j] = v / nav
                    cost += c + prop * v
                    trades += 1
            # ----- idle money
            target_spy = 0.0
            if s.idle == "spy" and risk_on:
                target_spy = max(1 - s.cash_buffer - sum(w.values()), 0.0)
            over = sum(w.values()) + w_spy > 1 - s.cash_buffer + 1e-9      # stock buys were paid from parked SPY
            if abs(target_spy - w_spy) > 0.05 or (target_spy == 0 and w_spy > 0) or (over and w_spy > target_spy):
                v = abs(target_spy - w_spy) * nav
                cost += costs.commission(v) + prop * v
                trades += 1
                w_spy = target_spy
            fees += cost
            if record:
                log.append({"date": P.rdates[di], "holdings": [P.tickers[j] for j in w], "spy_weight": round(float(w_spy), 3),
                            "cost_eur": round(float(cost), 2), "nav_eur": round(float(nav), 2)})
        # ----- returns over (d0, d1]
        ra = P.adj_eur[d1] / P.adj_eur[d0] - 1
        rspy = P.spy_eur[d1] / P.spy_eur[d0] - 1
        gross = sum(x * (0.0 if np.isnan(ra[j]) else ra[j]) for j, x in w.items()) + w_spy * rspy
        r = (1 - cost / nav) * (1 + gross) - 1
        invested.append(sum(w.values()) + w_spy)
        counts.append(len(w))
        # drift weights
        if w or w_spy:
            for j in w:
                w[j] *= (1 + (0.0 if np.isnan(ra[j]) else ra[j])) / (1 + gross)
            w_spy *= (1 + rspy) / (1 + gross)
        nav *= 1 + r
        rets.append(r)
        spy_rets.append(rspy)
    out = {"r": np.asarray(rets), "spy": np.asarray(spy_rets), "fees": fees, "trades": trades,
           "invested": float(np.mean(invested)), "avg_names": float(np.mean(counts)),
           "dates": [P.days[i] for i in g]}
    if record:
        out["log"] = log
    return out


def perf(r: np.ndarray, spy: np.ndarray, per_year: float) -> dict:
    if len(r) < 2:
        return {}
    eq = np.cumprod(1 + r)
    beq = np.cumprod(1 + spy)
    yrs = len(r) / per_year
    cagr = eq[-1] ** (1 / yrs) - 1
    bcagr = beq[-1] ** (1 / yrs) - 1
    sd = r.std(ddof=1)
    ex = r - spy
    te = ex.std(ddof=1)
    return {"cagr": float(cagr), "spy_cagr": float(bcagr), "excess_cagr": float(cagr - bcagr),
            "total": float(eq[-1] - 1), "spy_total": float(beq[-1] - 1),
            "vol": float(sd * math.sqrt(per_year)), "sharpe": float(r.mean() / sd * math.sqrt(per_year)) if sd > 0 else 0.0,
            "ir": float(ex.mean() / te * math.sqrt(per_year)) if te > 1e-12 else 0.0,
            "max_dd": float((eq / np.maximum.accumulate(eq) - 1).min()),
            "spy_max_dd": float((beq / np.maximum.accumulate(beq) - 1).min())}


# ---------------------------------------------------------------- multiple-testing statistics
def deflated_sharpe(sr: float, n_obs: int, skew: float, kurt: float, n_trials: int, sr_var: float) -> dict:
    """Bailey & Lopez de Prado (2014). All Sharpe ratios in per-period (not annualised) units.
    kurt is the raw (non-excess) kurtosis. Returns the expected max SR under the null and the DSR."""
    from scipy.stats import norm
    g = 0.5772156649
    n = max(n_trials, 2)
    sr0 = math.sqrt(max(sr_var, 0)) * ((1 - g) * norm.ppf(1 - 1 / n) + g * norm.ppf(1 - 1 / (n * math.e)))
    den = math.sqrt(max(1 - skew * sr + (kurt - 1) / 4 * sr ** 2, 1e-12))
    z = (sr - sr0) * math.sqrt(n_obs - 1) / den
    return {"sr0": sr0, "z": z, "dsr": float(norm.cdf(z))}


def pbo_cscv(block_sum: np.ndarray, block_sq: np.ndarray, block_n: int) -> dict:
    """Probability of Backtest Overfitting by combinatorially symmetric cross-validation.
    block_sum/block_sq: (n_strategies, S) sums of per-period excess returns and their squares per block."""
    from itertools import combinations
    n, S = block_sum.shape
    logits = []
    for is_blocks in combinations(range(S), S // 2):
        oos_blocks = [b for b in range(S) if b not in is_blocks]

        def sharpe(bl):
            m = len(bl) * block_n
            s1 = block_sum[:, bl].sum(1, dtype=np.float64)
            s2 = block_sq[:, bl].sum(1, dtype=np.float64)
            mu = s1 / m
            var = np.maximum(s2 / m - mu ** 2, 1e-18)
            return mu / np.sqrt(var)
        si, so = sharpe(list(is_blocks)), sharpe(oos_blocks)
        best = int(np.argmax(si))
        w = (so < so[best]).sum() / n + 0.5 / n          # relative OOS rank in (0, 1)
        logits.append(math.log(w / (1 - w)))
    lg = np.asarray(logits)
    return {"pbo": float((lg <= 0).mean()), "n_splits": len(lg), "median_logit": float(np.median(lg))}


# ---------------------------------------------------------------- search driver (multiprocessing)
_P: Panel | None = None


def _init(path):
    global _P
    _P = Panel(Path(path))


def _eval_chunk(ids):
    P = _P
    rows, bsum, bsq = [], [], []
    t_end = TRAIN[1]
    for i in ids:
        s = decode(int(i))
        sim = simulate(P, s, TRAIN[0], VALID[1], "monthly")
        dates = sim["dates"][1:]
        cut = sum(1 for d in dates if d <= t_end)
        r, b = sim["r"], sim["spy"]
        tr, va = perf(r[:cut], b[:cut], 12), perf(r[cut:], b[cut:], 12)
        ex = r - b
        nb = len(ex) // 10
        blocks = ex[-nb * 10:].reshape(10, nb)
        bsum.append(blocks.sum(1))
        bsq.append((blocks ** 2).sum(1))
        rows.append((int(i), tr["ir"], tr["excess_cagr"], tr["cagr"], tr["max_dd"], va["ir"], va["excess_cagr"],
                     va["cagr"], va["max_dd"], sim["trades"], sim["fees"], sim["invested"],
                     float(ex.mean()), float(ex.std(ddof=1)), nb))
    return np.asarray(rows, dtype=np.float64), np.asarray(bsum, np.float32), np.asarray(bsq, np.float32)


COLS = ["id", "train_ir", "train_excess", "train_cagr", "train_maxdd", "val_ir", "val_excess", "val_cagr", "val_maxdd",
        "trades", "fees", "invested", "ex_mean", "ex_sd", "block_n"]


def run_search(panel_path: Path, out_dir: Path, n: int, workers: int, seed: int = 1, chunk: int = 2000, log=print) -> Path:
    """Evaluate n sampled strategies on 2012-2021. Resumable by chunk files."""
    import multiprocessing as mp
    ids = sample(n, seed)
    cdir = out_dir / "chunks"
    cdir.mkdir(parents=True, exist_ok=True)
    jobs = [(k, ids[k:k + chunk]) for k in range(0, len(ids), chunk)]
    todo = [(k, c) for k, c in jobs if not (cdir / f"{k:09d}.npz").exists()]
    log(f"strategies: {n:,} sampled from a space of {SPACE_SIZE:,}; {len(jobs) - len(todo)} of {len(jobs)} chunks done")
    t0, done = time.time(), 0
    ctx = mp.get_context("spawn")
    with ctx.Pool(workers, initializer=_init, initargs=(str(panel_path),)) as pool:
        for (k, _), res in zip(todo, pool.imap(_eval_chunk, [c for _, c in todo])):
            rows, bs, bq = res
            np.savez(cdir / f"{k:09d}.npz", rows=rows, bsum=bs, bsq=bq)
            done += len(rows)
            el = time.time() - t0
            log(f"  {done:,}/{sum(len(c) for _, c in todo):,} strategies  {done / el:,.0f}/s  eta {(sum(len(c) for _, c in todo) - done) / max(done / el, 1e-9) / 60:,.0f} min")
    rows, bs, bq = [], [], []
    for k, _ in jobs:
        z = np.load(cdir / f"{k:09d}.npz")
        rows.append(z["rows"]), bs.append(z["bsum"]), bq.append(z["bsq"])
    path = out_dir / "results.npz"
    np.savez(path, rows=np.concatenate(rows), bsum=np.concatenate(bs), bsq=np.concatenate(bq), seed=seed, n=n)
    return path


def finalize(panel_path: Path, results_path: Path, out_dir: Path, n_finalists: int = 5, n_random: int = 1000,
             log=print) -> dict:
    """Selection on training data, validation check, multiple-testing statistics, then ONE hold-out run."""
    from scipy.stats import kurtosis, skew
    P = Panel(panel_path)
    z = np.load(results_path)
    R = z["rows"]
    col = {c: k for k, c in enumerate(COLS)}
    n_trials = len(R)
    train_ir = np.nan_to_num(R[:, col["train_ir"]])
    # 1) rank by training information ratio only
    top = np.argsort(-train_ir)[:1000]
    # 2) must also beat SPY in validation (frozen before looking at the hold-out)
    passed = [k for k in top if R[k, col["val_excess"]] > 0 and R[k, col["val_ir"]] > 0]
    finalists = [int(R[k, col["id"]]) for k in passed[:n_finalists]]
    log(f"trials {n_trials:,}; top-1000 by training IR; {len(passed)} of them also beat SPY in validation")

    # 3) multiple-testing checks on 2012-2021 excess returns vs SPY
    sr_all = R[:, col["ex_mean"]] / np.where(R[:, col["ex_sd"]] > 1e-12, R[:, col["ex_sd"]], np.nan)
    sr_all = np.nan_to_num(sr_all)
    best_k = int(np.argmax(sr_all))
    best = decode(int(R[best_k, col["id"]]))
    sim = simulate(P, best, TRAIN[0], VALID[1], "monthly")
    ex = sim["r"] - sim["spy"]
    dsr = deflated_sharpe(float(ex.mean() / ex.std(ddof=1)), len(ex), float(skew(ex)), float(kurtosis(ex, fisher=False)),
                          n_trials, float(np.var(sr_all)))
    dsr.update({"strategy": best.describe(), "id": int(R[best_k, col["id"]]),
                "sr_monthly": float(ex.mean() / ex.std(ddof=1)), "ir_annual_2012_2021": float(ex.mean() / ex.std(ddof=1) * math.sqrt(12))})
    pbo = pbo_cscv(z["bsum"], z["bsq"], int(R[0, col["block_n"]]))
    log(f"deflated Sharpe {dsr['dsr']:.3f}, PBO {pbo['pbo']:.2f}")
    # freeze the selection on disk before the hold-out is looked at
    (out_dir / "selection_frozen.json").write_text(json.dumps(
        {"finalists": [{"id": i, "rules": decode(i).describe()} for i in finalists],
         "best_2012_2021": dsr["id"], "frozen_at": time.strftime("%Y-%m-%dT%H:%M:%S")}, indent=1))

    # 4) hold-out: daily grid, finalists + current RTR rules + best-by-2012-2021, run ONCE
    end = P.days[-1]
    hold = []
    for label, s in ([("RTR current rules", RTR_BASE), ("CONTROL: no signal, first 20 tickers A-Z", CONTROL_NO_SIGNAL),
                      ("best 2012-2021 IR", best)]
                     + [(f"finalist {k + 1}", decode(i)) for k, i in enumerate(finalists)]):
        full = simulate(P, s, TRAIN[0], end, "daily", record=True)
        h = simulate(P, s, HOLDOUT[0], end, "daily", record=True)
        rt = _random_test(P, s, h, n_random)
        hold.append({"name": label, "rules": s.describe(), "id": None if s == CONTROL_NO_SIGNAL else encode(s),
                     "full_2012_now": perf(full["r"], full["spy"], 252),
                     "train": perf(*_slice(full, TRAIN), 252), "validation": perf(*_slice(full, VALID), 252),
                     "holdout": perf(h["r"], h["spy"], 252), "holdout_trades": h["trades"], "holdout_fees_eur": h["fees"],
                     "holdout_invested": h["invested"], "holdout_random": rt,
                     "last_holdings": h["log"][-1] if h["log"] else None})
        log(f"{label}: hold-out {hold[-1]['holdout'].get('total', 0):+.1%} vs SPY {hold[-1]['holdout'].get('spy_total', 0):+.1%}")

    dist = {k: {"p5": float(np.percentile(R[:, col[k]], 5)), "p50": float(np.median(R[:, col[k]])),
                "p95": float(np.percentile(R[:, col[k]], 95))} for k in ("train_excess", "val_excess", "train_ir", "val_ir")}
    dist["share_train_beats_spy"] = float((R[:, col["train_excess"]] > 0).mean())
    dist["share_val_beats_spy"] = float((R[:, col["val_excess"]] > 0).mean())
    dist["share_both_beat_spy"] = float(((R[:, col["train_excess"]] > 0) & (R[:, col["val_excess"]] > 0)).mean())
    res = {"generated": time.strftime("%Y-%m-%d"), "n_trials": n_trials, "space_size": SPACE_SIZE,
           "periods": {"train": TRAIN, "validation": VALID, "holdout": [HOLDOUT[0], end]},
           "universe": P.tickers, "distribution": dist, "passed_validation_of_top1000": len(passed),
           "deflated_sharpe": dsr, "pbo": pbo, "results": hold,
           "notes": ["Universe is today's S&P 100 list: survivorship bias favours every long-only rule.",
                     "Monthly screen: whole shares and ING costs modelled; final numbers use a daily grid.",
                     "Taxes (Abgeltungsteuer, US withholding) not modelled."]}
    (out_dir / "search_result.json").write_text(json.dumps(res, indent=1, default=str))
    return res


def _slice(sim, period):
    d = sim["dates"][1:]
    ix = [k for k, x in enumerate(d) if period[0] <= x <= period[1]]
    return sim["r"][ix], sim["spy"][ix]


def _random_test(P: Panel, s: Strategy, h: dict, n: int, seed: int = 11) -> dict:
    """Same dates and number of holdings, names drawn at random from all names with prices."""
    if not h["log"]:
        return {}
    rng = np.random.default_rng(seed)
    counts = {P.rdates.index(e["date"]): len(e["holdings"]) for e in h["log"]}
    strat = float(np.prod(1 + simulate(P, s, HOLDOUT[0], P.days[-1], "monthly")["r"]))   # same grid as the draws
    finals = []
    for _ in range(n):
        forced = {}
        for di, k in counts.items():
            pool = np.flatnonzero(P.has_px[di])
            forced[di] = rng.choice(pool, size=min(k, len(pool)), replace=False).tolist() if k else []
        r = simulate(P, s, HOLDOUT[0], P.days[-1], "monthly", forced=forced)
        finals.append(float(np.prod(1 + r["r"])))
    f = np.asarray(finals)
    return {"n": n, "percentile": float((f < strat).mean()), "random_median_total": float(np.median(f) - 1),
            "random_p5_total": float(np.percentile(f, 5) - 1), "random_p95_total": float(np.percentile(f, 95) - 1)}


# ---------------------------------------------------------------- results page
def page(res: dict) -> str:
    from html import escape

    def pc(x, d=1):
        if x is None or (isinstance(x, float) and math.isnan(x)):
            return "–"
        c = "pos" if x > 0 else "neg" if x < 0 else ""
        return f'<span class="{c}">{x * 100:+.{d}f}%</span>'

    def num(x, d=2):
        return "–" if x is None else f"{x:.{d}f}"

    rows = []
    for h in res["results"]:
        ho, va, tr, rt = h["holdout"], h["validation"], h["train"], h["holdout_random"] or {}
        rows.append(f"<tr><td>{escape(h['name'])}</td><td>{pc(tr.get('excess_cagr'))}</td><td>{pc(va.get('excess_cagr'))}</td>"
                    f"<td>{pc(ho.get('total'))}</td><td>{pc(ho.get('spy_total'))}</td><td>{pc(ho.get('excess_cagr'))}</td>"
                    f"<td>{pc(ho.get('max_dd'))}</td><td>{num(ho.get('sharpe'))}</td><td>{num(rt.get('percentile'))}</td>"
                    f"<td>{h['holdout_trades']}</td><td>{h['holdout_fees_eur']:,.0f}</td></tr>"
                    f"<tr class='rule'><td colspan=11>{escape(h['rules'])}</td></tr>")
    d, ds, pb = res["distribution"], res["deflated_sharpe"], res["pbo"]
    verdict_ok = ds["dsr"] >= 0.95 and pb["pbo"] < 0.5
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>RTR strategy search</title>
<link href="https://fonts.googleapis.com/css2?family=PT+Mono&display=swap" rel="stylesheet">
<style>
body{{margin:0;background:#000;color:#e8e8e8;font:13px/1.45 "PT Mono",Menlo,monospace}}
.bar{{background:#b3261e;color:#fff;padding:4px 10px;font-weight:bold}} .amb{{color:#ffb000}}
.wrap{{padding:10px 14px}} h2{{color:#ffb000;font-size:14px;margin:16px 0 6px;border-bottom:1px solid #333}}
table{{border-collapse:collapse;width:100%}} th,td{{padding:3px 8px;text-align:right;border-bottom:1px solid #1d1d1d}}
th{{color:#ffb000;font-weight:normal;border-bottom:1px solid #444}} td:first-child,th:first-child{{text-align:left}}
tr.rule td{{color:#8a8a8a;font-size:11px;text-align:left;padding-bottom:8px}}
.pos{{color:#3fd16b}} .neg{{color:#ff5a4f}} .box{{border:1px solid #333;padding:8px 10px;margin:8px 0}}
.big{{font-size:18px}} .mut{{color:#8a8a8a}}
</style></head><body>
<div class="bar">RTR &lt;GO&gt; STRATEGY SEARCH · {res['n_trials']:,} strategies tested of {res['space_size']:,} possible · generated {res['generated']}</div>
<div class="wrap">
<div class="box big">{'<span class="pos">A rule survived the overfitting checks.</span>' if verdict_ok else '<span class="neg">No rule survived the overfitting checks.</span>'}
 <span class="mut">Deflated Sharpe {ds['dsr']:.2f} (needs ≥ 0.95) · Probability of backtest overfitting {pb['pbo']:.0%} (needs &lt; 50%)</span></div>
<h2>HOW IT WAS TESTED</h2>
<div>Training {res['periods']['train'][0]}–{res['periods']['train'][1]} (ranking) · Validation {res['periods']['validation'][0]}–{res['periods']['validation'][1]} (must also beat SPY) · Hold-out {res['periods']['holdout'][0]}–{res['periods']['holdout'][1]} (run once, after the choice was frozen).
 Costs: ING 4.90 € + 0.25 %, FX margin and spread, whole shares, EUR account, benchmark SPY total return in EUR.</div>
<h2>ALL {res['n_trials']:,} STRATEGIES</h2>
<table><tr><th></th><th>p5</th><th>median</th><th>p95</th></tr>
<tr><td>Excess return vs SPY per year, training</td><td>{pc(d['train_excess']['p5'])}</td><td>{pc(d['train_excess']['p50'])}</td><td>{pc(d['train_excess']['p95'])}</td></tr>
<tr><td>Excess return vs SPY per year, validation</td><td>{pc(d['val_excess']['p5'])}</td><td>{pc(d['val_excess']['p50'])}</td><td>{pc(d['val_excess']['p95'])}</td></tr></table>
<div class="mut">Beat SPY in training: {d['share_train_beats_spy']:.1%} · in validation: {d['share_val_beats_spy']:.1%} · in both: {d['share_both_beat_spy']:.1%} · of the top 1,000 by training, {res['passed_validation_of_top1000']} also beat SPY in validation.</div>
<h2>FINALISTS AND CURRENT RULES</h2>
<table><tr><th></th><th>Excess/yr train</th><th>Excess/yr valid.</th><th>Hold-out total</th><th>SPY hold-out</th><th>Excess/yr hold-out</th><th>Max DD</th><th>Sharpe</th><th>Random pct</th><th>Trades</th><th>Fees €</th></tr>
{''.join(rows)}</table>
<h2>MULTIPLE TESTING</h2>
<div>Best of all strategies on 2012–2021: information ratio {ds['ir_annual_2012_2021']:.2f} per year. With {res['n_trials']:,} trials, pure luck alone is expected to reach a monthly Sharpe of {ds['sr0']:.3f}; this one has {ds['sr_monthly']:.3f}. Deflated Sharpe = {ds['dsr']:.2f}.
 CSCV over {pb['n_splits']} splits: the in-sample winner ranks below the median out of sample in {pb['pbo']:.0%} of splits.</div>
<h2>CAVEATS</h2><ul>{''.join(f'<li>{escape(n)}</li>' for n in res['notes'])}</ul>
</div></body></html>"""
