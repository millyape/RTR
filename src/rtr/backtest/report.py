"""Backtest evaluation and the results page (dark, chart-panel layout)."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import date

import numpy as np

from rtr import __version__
from rtr.backtest.engine import Data, StrategyParams, bootstrap, random_portfolios, run, trade_returns
from rtr.core.provenance import utcnow
from rtr.portfolio.performance import stats

SEGMENTS = [("In-sample", "2000-01-01", "2018-12-31"), ("Validation", "2019-01-01", "2021-12-31"),
            ("Hold-out", "2022-01-01", "2100-01-01")]


def equal_weight_index(data: Data, days: list[str], fx_of) -> list[float]:
    """Equal-weight, daily-rebalanced index of every name in the list (no costs), in EUR."""
    idx = {t: dict(zip([d.isoformat() for d in df["px_date"].to_list()], df["adj_close"].to_list()))
           for t, df in data.prices.items()}
    out, level = [], 1.0
    for i, d in enumerate(days):
        if i:
            rs = [idx[t][d] / idx[t][days[i - 1]] - 1 for t in idx if d in idx[t] and days[i - 1] in idx[t]]
            usd = float(np.mean(rs)) if rs else 0.0
            f0, f1 = fx_of(days[i - 1]), fx_of(d)
            level *= (1 + usd) * (f0 / f1 if f0 and f1 else 1)
        out.append(level)
    return out


def segment_stats(days, nav, bench, ew, trades) -> list[dict]:
    rows = []
    for name, a, b in SEGMENTS:
        ix = [i for i, d in enumerate(days) if a <= d <= b]
        if len(ix) < 30:
            continue
        i0, i1 = ix[0], ix[-1] + 1
        s, bm, e = stats(nav[i0:i1]), stats(bench[i0:i1]), stats(ew[i0:i1])
        tr = [t for t in trades if a <= t["date"] <= b]
        rows.append({"segment": name, "start": days[i0], "end": days[i1 - 1], "strategy": s, "spy_eur": bm,
                     "equal_weight": e, "trades": len(tr), "fees_eur": sum(t["fee_eur"] for t in tr)})
    return rows


def evaluate(data: Data, start: date, end: date, params: StrategyParams = StrategyParams(), n_random: int = 200,
             progress=None) -> dict:
    cache: dict = {}
    res = run(data, start, end, params, progress=progress, signal_cache=cache)
    fx_rows = data.fx.sort("obs_date")
    fxd = {d.isoformat(): v for d, v in zip(fx_rows["obs_date"].to_list(), fx_rows["value"].to_list())}

    def fx_of(d):
        while d not in fxd and d > "1990":
            d = (date.fromisoformat(d).toordinal() - 1)
            d = date.fromordinal(d).isoformat()
        return fxd.get(d)

    ew = equal_weight_index(data, res["days"], fx_of)
    ew = [x * params.initial_eur for x in ew]
    rt = trade_returns(res)
    sens = []
    for label, p in [("base", params), ("min confidence LOW", replace(params, min_confidence="LOW")),
                     ("min confidence HIGH", replace(params, min_confidence="HIGH")),
                     ("4 positions", replace(params, max_positions=4)), ("8 positions", replace(params, max_positions=8)),
                     ("upside >= 25%", replace(params, min_upside=0.25)),
                     ("idle money in SPY", replace(params, park_in_spy=True))]:
        r = res if label == "base" else run(data, start, end, p, signal_cache=cache)
        st = stats(r["nav"], r["bench"])
        sens.append({"variant": label, "cagr": st["annualized_return"], "max_dd": st["max_drawdown"],
                     "sharpe": st["sharpe"], "excess_vs_spy": st.get("excess_return_annualized"),
                     "trades": len(r["trades"])})
    out = {"version": __version__, "generated": utcnow().isoformat(), "start": res["days"][0], "end": res["days"][-1],
           "universe": sorted(data.prices), "params": res["params"], "days": res["days"], "nav": res["nav"],
           "bench": res["bench"], "ew": ew, "trades": res["trades"], "holdings": res["holdings"],
           "segments": segment_stats(res["days"], res["nav"], res["bench"], ew, res["trades"]),
           "overall": {"strategy": stats(res["nav"], res["bench"]), "spy_eur": stats(res["bench"]), "equal_weight": stats(ew)},
           "round_trips": {"n": len(rt), "win_rate": float(np.mean([x > 0 for x in rt])) if rt else None,
                           "mean": float(np.mean(rt)) if rt else None, "median": float(np.median(rt)) if rt else None},
           "bootstrap_6m": bootstrap(res["nav"], horizon_days=126),
           "bootstrap_3m": bootstrap(res["nav"], horizon_days=63),
           "random_test": random_portfolios(data, res, n=n_random, params=params) if n_random else None,
           "sensitivity": sens,
           "signals_last": res["signals"][-1] if res["signals"] else None,
           "caveats": [
               "Universe = today's S&P 100 members: survivorship bias. Compare against the equal-weight line, not only SPY.",
               "Dividends reinvested before tax; German withholding tax and Abgeltungsteuer are not modelled.",
               "Costs: ING order fee 4.90 EUR + 0.25% (max 69.90), direct-trade venue; FX margin 0.10% and half-spread 0.05% are ESTIMATES.",
               "Signals use only SEC filings filed before each rebalance date and prices up to the previous close.",
               "Analyst consensus is not used (no history available).",
               "Rules were fixed before the first run; the sensitivity table shows variants, none was chosen from it."]}
    return out


def page(r: dict) -> str:
    data = json.dumps(r, default=str).replace("</", "<\\/")
    return PAGE.replace("/*DATA*/null", data)


PAGE = r"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>RTR backtest</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{margin:0;background:#0b0f17;color:#dfe3ea;font:14px/1.4 -apple-system,BlinkMacSystemFont,"Helvetica Neue",Arial,sans-serif}
h1{font-size:22px;text-align:center;margin:14px 0 4px;color:#fff} .sub{text-align:center;color:#8b93a3;margin-bottom:10px}
.grid{display:grid;grid-template-columns:1.9fr 1fr;gap:16px;padding:0 16px 16px}
.card{background:#0f1420;border:1px solid #1c2333;padding:8px 10px} .card h3{margin:2px 0 6px;font-size:15px;text-align:center;color:#fff}
svg text{fill:#aab2c0;font-size:11px} table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{padding:4px 8px;text-align:center;border-bottom:1px solid #1c2333} th{background:#17213a;color:#7fb0ff}
td:first-child{text-align:left} .pos{color:#4cd07d} .neg{color:#ff6b62} .mut{color:#8b93a3}
.legend span{margin-right:14px} .legend i{display:inline-block;width:16px;height:3px;vertical-align:middle;margin-right:5px}
ul{margin:4px 0 0 18px;padding:0} .big{font-size:20px;color:#fff}
@media(max-width:1100px){.grid{grid-template-columns:1fr}}
</style></head><body><div id="app"></div><script>
const R=/*DATA*/null;
const fp=(x,d=1)=>x==null||isNaN(x)?'–':(x>0?'+':'')+(x*100).toFixed(d)+'%';
const fm=(x,d=2)=>x==null||isNaN(x)?'–':Number(x).toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d});
const cls=x=>x==null?'':x>=0?'pos':'neg';
const SEGC={'In-sample':'rgba(40,120,70,.13)','Validation':'rgba(120,80,200,.13)','Hold-out':'rgba(200,120,40,.13)'};
function line({series,w=1100,h=420,log=false,pct=false,shade=true,zeroTop=false}){
  const pad={l:62,r:12,t:12,b:26},d=R.days,n=d.length;const all=series.flatMap(s=>s.v).filter(v=>v!=null&&(!log||v>0));
  let lo=Math.min(...all),hi=zeroTop?0:Math.max(...all);if(lo===hi)hi=lo+1;const tf=v=>log?Math.log(v):v;
  const X=i=>pad.l+i*(w-pad.l-pad.r)/(n-1),Y=v=>h-pad.b-(tf(v)-tf(lo))/(tf(hi)-tf(lo))*(h-pad.t-pad.b);let g='';
  if(shade)for(const s of R.segments){const i0=d.indexOf(s.start),i1=d.indexOf(s.end);g+=`<rect x="${X(i0)}" y="${pad.t}" width="${X(i1)-X(i0)}" height="${h-pad.t-pad.b}" fill="${SEGC[s.segment]}"/><text x="${(X(i0)+X(i1))/2}" y="${h-pad.b-6}" text-anchor="middle" style="fill:#9fb3c8;font-weight:600">${s.segment}</text>`}
  for(let k=0;k<=5;k++){const v=log?Math.exp(tf(lo)+(tf(hi)-tf(lo))*k/5):lo+(hi-lo)*k/5;g+=`<line x1="${pad.l}" x2="${w-pad.r}" y1="${Y(v)}" y2="${Y(v)}" stroke="#1c2333"/><text x="${pad.l-6}" y="${Y(v)+4}" text-anchor="end">${pct?(v*100).toFixed(0)+'%':log?(v/R.params.initial_eur).toFixed(2)+'x':fm(v,0)}</text>`}
  let yr='';for(let i=0;i<n;i++){if(i===0||d[i].slice(0,4)!==d[i-1].slice(0,4)){const y=+d[i].slice(0,4);if(y%2===0)g+=`<text x="${X(i)}" y="${h-6}" text-anchor="middle">${y}</text>`}}
  for(const s of series){let p='';s.v.forEach((v,i)=>{if(v==null||(log&&v<=0))return;p+=(p?'L':'M')+X(i).toFixed(1)+','+Y(v).toFixed(1)});
    if(s.fill)g+=`<path d="${p}L${X(n-1)},${Y(0)}L${X(0)},${Y(0)}Z" fill="${s.fill}"/>`;g+=`<path d="${p}" fill="none" stroke="${s.c}" stroke-width="${s.wd||1.5}" ${s.dash?'stroke-dasharray="5 4"':''}/>`}
  return `<svg viewBox="0 0 ${w} ${h}" width="100%">${g}</svg>`}
function dd(v){let pk=-1e18;return v.map(x=>{pk=Math.max(pk,x);return x/pk-1})}
function hist(b,w=520,h=250){if(!b||b.status!=='ok')return '<p class="mut">n/a</p>';const c=b.histogram.counts,e=b.histogram.edges,mx=Math.max(...c),pad={l:30,r:8,t:8,b:24},bw=(w-pad.l-pad.r)/c.length;
  let s='';c.forEach((k,i)=>{const hh=(h-pad.t-pad.b)*k/mx,mid=(e[i]+e[i+1])/2;s+=`<rect x="${pad.l+i*bw}" y="${h-pad.b-hh}" width="${bw-1}" height="${hh}" fill="${mid>=0?'#2f8f55':'#8a93a3'}"/>`});
  for(let k=0;k<=4;k++){const v=e[0]+(e[e.length-1]-e[0])*k/4;s+=`<text x="${pad.l+(w-pad.l-pad.r)*k/4}" y="${h-6}" text-anchor="middle">${(v*100).toFixed(0)}%</text>`}
  return `<svg viewBox="0 0 ${w} ${h}" width="100%">${s}</svg>`}
function bars(rows,w=520){const h=rows.length*26+10,mx=Math.max(...rows.map(r=>Math.abs(r[1]||0)),0.01);let s='';
  rows.forEach(([l,v],i)=>{const y=6+i*26,x0=170,ww=(w-x0-60)*Math.abs(v||0)/mx;s+=`<text x="${x0-6}" y="${y+15}" text-anchor="end">${l}</text><rect x="${x0}" y="${y+3}" width="${ww}" height="18" fill="${(v||0)>=0?'#3d8bff':'#ff6b62'}"/><text x="${x0+ww+4}" y="${y+15}">${fp(v)}</text>`});
  return `<svg viewBox="0 0 ${w} ${h}" width="100%">${s}</svg>`}
function perfTable(){const S=R.segments;const row=(lab,f,c=true)=>`<tr><td>${lab}</td>${S.map(s=>{const v=f(s);return `<td class="${c?cls(v):''}">${typeof v==='string'?v:fp(v)}</td>`}).join('')}</tr>`;
  return `<table><tr><th>Metric</th>${S.map(s=>`<th>${s.segment}<br><span class="mut">${s.start.slice(0,7)} → ${s.end.slice(0,7)}</span></th>`).join('')}</tr>
  ${row('Total return',s=>s.strategy.cumulative_return)}${row('SPY (EUR) return',s=>s.spy_eur.cumulative_return)}${row('Equal-weight universe',s=>s.equal_weight.cumulative_return)}
  ${row('Ann. return',s=>s.strategy.annualized_return)}${row('Ann. vol',s=>s.strategy.volatility,false)}
  ${row('Sharpe',s=>fm(s.strategy.sharpe),false)}${row('Sortino',s=>fm(s.strategy.sortino),false)}${row('Max DD',s=>s.strategy.max_drawdown)}
  ${row('SPY max DD',s=>s.spy_eur.max_drawdown)}${row('Calmar',s=>fm(s.strategy.max_drawdown?s.strategy.annualized_return/Math.abs(s.strategy.max_drawdown):null),false)}
  ${row('# Trades',s=>String(s.trades),false)}${row('Fees (EUR)',s=>fm(s.fees_eur,0),false)}</table>`}
function holdingsChart(){const H=R.holdings,names=[...new Set(H.flatMap(h=>h.holdings))].sort(),w=1100,rowh=14,h=names.length*rowh+30,d=R.days,n=d.length,X=i=>110+i*(w-120)/(n-1);
  let s='';names.forEach((t,j)=>{s+=`<text x="104" y="${18+j*rowh+10}" text-anchor="end">${t}</text>`;H.forEach((hh,k)=>{if(!hh.holdings.includes(t))return;const i0=d.indexOf(hh.date),i1=k+1<H.length?d.indexOf(H[k+1].date):n-1;
   s+=`<rect x="${X(i0)}" y="${18+j*rowh+2}" width="${Math.max(X(i1)-X(i0)-1,1)}" height="${rowh-4}" fill="#2f8f55"/>`})});
  return `<svg viewBox="0 0 ${w} ${h}" width="100%">${s}</svg>`}
const o=R.overall,rt=R.random_test,b6=R.bootstrap_6m;
document.getElementById('app').innerHTML=`<h1>RTR Valuation Strategy Backtest · US large caps (${R.universe.length} names) · quarterly · ING costs · EUR</h1>
<div class="sub">${R.start} → ${R.end} · max ${R.params.max_positions} positions · ≤${(R.params.max_weight*100).toFixed(0)}% each · ≥${(R.params.min_cash*100).toFixed(0)}% cash · buy UNDERVALUED (upside ≥ ${(R.params.min_upside*100).toFixed(0)}%, confidence ≥ ${R.params.min_confidence}) · sell at fair value · RTR ${R.version}</div>
<div class="grid"><div class="card"><h3>Equity curve (log scale, EUR)</h3><div class="legend mut"><span><i style="background:#4aa3ff"></i>Strategy ${fp(o.strategy.cumulative_return,0)}</span><span><i style="background:#e08a3c"></i>SPY total return in EUR ${fp(o.spy_eur.cumulative_return,0)}</span><span><i style="background:#9a9a9a"></i>Equal-weight universe ${fp(o.equal_weight.cumulative_return,0)}</span></div>
${line({series:[{v:R.ew,c:'#9a9a9a',dash:true,wd:1.1},{v:R.bench,c:'#e08a3c',dash:true,wd:1.3},{v:R.nav,c:'#4aa3ff',wd:2.2}],log:true})}</div>
<div class="card"><h3>Is it skill? Random-portfolio test</h3>${rt?`<p>The strategy's final value beats <span class="big">${(rt.percentile*100).toFixed(0)}%</span> of ${rt.n} random portfolios that held the same number of names from the same universe on the same dates with the same costs.</p>
<p class="mut">Random median ${fm(rt.random_median,0)} EUR · 5–95%: ${fm(rt.random_p5,0)} – ${fm(rt.random_p95,0)} · strategy ${fm(rt.strategy_final,0)} EUR. Above 95% would be evidence of skill; below that, the result is within luck.</p>`:'<p class="mut">not run</p>'}
<h3 style="margin-top:14px">Parameter sensitivity (CAGR)</h3>${bars(R.sensitivity.map(s=>[s.variant,s.cagr]))}
<p class="mut">Variants are shown, not chosen: the base rules were fixed before the first run.</p></div>
<div class="card"><h3>Drawdown</h3>${line({series:[{v:dd(R.bench),c:'#e08a3c',wd:1},{v:dd(R.nav),c:'#ff5a4e',fill:'rgba(255,90,78,.35)',wd:1}],h:230,pct:true,zeroTop:true,shade:false})}</div>
<div class="card"><h3>Monte Carlo: next 6 months (block bootstrap, ${b6.n_paths?.toLocaleString()} paths)</h3>${hist(b6)}
<p class="mut">6-month return p5 ${fp(b6.return?.p5)} · median ${fp(b6.return?.p50)} · p95 ${fp(b6.return?.p95)} · chance of a loss ${fp(b6.prob_loss,0).replace('+','')} · max drawdown p5 ${fp(b6.max_drawdown?.p5)}. Resamples the strategy's own history, so it inherits its biases.</p></div>
<div class="card"><h3>Holdings over time</h3>${holdingsChart()}</div>
<div class="card"><h3>Performance summary</h3>${perfTable()}<p class="mut">Round trips: ${R.round_trips.n} · win rate ${fp(R.round_trips.win_rate,0).replace('+','')} · median ${fp(R.round_trips.median)}</p></div>
<div class="card" style="grid-column:1/-1"><h3>Caveats</h3><ul>${R.caveats.map(c=>`<li>${c}</li>`).join('')}</ul></div></div>`;
</script></body></html>"""
