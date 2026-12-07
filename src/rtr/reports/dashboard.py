"""RTR terminal: one self-contained dark HTML page (no server, no external files).

Home screen: watchlist with valuation, consensus and quality for every analysed company, plus the
paper account. Company screen: quote strip, function tabs (overview charts, key stats, income
statement, balance sheet, cash flow, ratios, valuation, consensus, forensics, full report).
Every number comes from the same analysis run as the Markdown reports.
"""
from __future__ import annotations

import html
import json
import math
import re
from datetime import date

from rtr import __version__
from rtr.core.provenance import utcnow
from rtr.reports.company_report import render

IS_ROWS = [("revenue", "Revenue"), ("cost_of_revenue", "Cost of revenue"), ("gross_profit", "Gross profit"),
           ("sga", "Selling, general & admin"), ("rnd", "Research & development"),
           ("operating_income", "Operating income"), ("interest_expense", "Interest expense"),
           ("pretax_income", "Pre-tax income"), ("income_tax", "Income tax"), ("net_income", "Net income"),
           ("dna", "Depreciation & amortisation"), ("sbc", "Stock-based compensation"),
           ("eps_diluted", "EPS diluted"), ("shares_diluted", "Diluted shares")]
BS_ROWS = [("cash", "Cash & equivalents"), ("short_term_investments", "Short-term investments"),
           ("receivables", "Receivables"), ("inventory", "Inventory"), ("current_assets", "Current assets"),
           ("total_assets", "Total assets"), ("current_liabilities", "Current liabilities"),
           ("short_term_debt", "Short-term debt"), ("long_term_debt", "Long-term debt"),
           ("total_liabilities", "Total liabilities"), ("equity", "Shareholders' equity"),
           ("liabilities_and_equity", "Liabilities & equity")]
CF_ROWS = [("cfo", "Cash from operations"), ("capex", "Capital expenditure"), ("fcf", "Free cash flow"),
           ("dividends_paid", "Dividends paid"), ("buybacks", "Share buybacks")]
PER_SHARE = {"eps_diluted"}
COUNT = {"shares_diluted"}
RATIO_ROWS = [("revenue_growth", "Revenue growth", "pct"), ("gross_margin", "Gross margin", "pct"),
              ("operating_margin", "Operating margin", "pct"), ("net_margin", "Net margin", "pct"),
              ("fcf_margin", "FCF margin", "pct"), ("cash_conversion", "Cash conversion (FCF/NI)", "x"),
              ("roic", "ROIC", "pct"), ("roe", "ROE", "pct"), ("roa", "ROA", "pct"),
              ("interest_coverage", "Interest coverage", "x"), ("net_debt", "Net debt", "m"),
              ("share_dilution", "Share dilution", "pct"), ("sbc_to_revenue", "SBC / revenue", "pct"),
              ("payout_ratio", "Payout ratio", "pct"), ("incremental_roic", "Incremental ROIC", "pct")]


def _clean(x):
    if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
        return None
    if isinstance(x, date):
        return x.isoformat()
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items() if not str(k).startswith("_")}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    return x


def md_to_html(md: str) -> str:
    out, table, lst = [], [], False

    def inline(s):
        s = html.escape(s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
        s = re.sub(r"`(.+?)`", r"<code>\1</code>", s)
        return re.sub(r"(?<!\w)_(.+?)_(?!\w)", r"<i>\1</i>", s)

    def flush():
        nonlocal table, lst
        if table:
            rows = [r for r in table if not re.match(r"^\|[-:| ]+\|$", r)]
            h = "<table class='grid'>"
            for i, r in enumerate(rows):
                cells = [c.strip() for c in r.strip("|").split("|")]
                tag = "th" if i == 0 else "td"
                h += "<tr>" + "".join(f"<{tag}>{inline(c)}</{tag}>" for c in cells) + "</tr>"
            out.append(h + "</table>")
            table = []
        if lst:
            out.append("</ul>")
            lst = False

    for line in md.splitlines():
        if line.startswith("|"):
            table.append(line)
            continue
        if line.startswith("- "):
            if table:
                flush()
            if not lst:
                out.append("<ul>")
                lst = True
            out.append(f"<li>{inline(line[2:])}</li>")
            continue
        flush()
        if line.startswith("# "):
            continue
        if line.startswith("## "):
            out.append(f"<h3>{inline(line[3:])}</h3>")
        elif line.startswith("> "):
            out.append(f"<p class='note'>{inline(line[2:])}</p>")
        elif line.strip():
            out.append(f"<p>{inline(line)}</p>")
    flush()
    return "\n".join(out)


def _table(df, cols) -> dict:
    if df is None or df.is_empty():
        return {"periods": [], "rows": []}
    tail = df.tail(10)
    periods = [str(p)[:10] for p in tail["period_end"].to_list()]
    rows = []
    for key, label, *kind in cols:
        if key not in tail.columns:
            continue
        rows.append({"key": key, "label": label, "kind": (kind[0] if kind else
                     ("ps" if key in PER_SHARE else "n" if key in COUNT else "m")),
                     "values": _clean(tail[key].to_list())})
    return {"periods": periods, "rows": rows}


def company_payload(res: dict, px, spy, sources: list[str]) -> dict:
    t = res.get("ticker")
    p: dict = {"ticker": t, "name": res.get("name") or "", "status": res.get("status"),
               "as_of": res.get("as_of"), "dq": _clean(res.get("data_quality")), "sources": sources}
    # prices: last ~2 years, benchmark aligned by date
    if px is not None and not px.is_empty():
        px = px.tail(1260)
        d = [str(x) for x in px["px_date"].to_list()]
        c = (px["adj_close"] if "adj_close" in px.columns and px["adj_close"].null_count() == 0 else px["close"]).to_list()
        s_map = {}
        if spy is not None and not spy.is_empty():
            scol = "adj_close" if "adj_close" in spy.columns and spy["adj_close"].null_count() == 0 else "close"
            s_map = dict(zip([str(x) for x in spy["px_date"].to_list()], spy[scol].to_list()))
        last = px.tail(2).to_dicts()
        yr = px.tail(252)
        p["px"] = {"d": d, "c": _clean(c), "spy": _clean([s_map.get(x) for x in d])}
        q = last[-1]
        p["quote"] = _clean({"date": str(q["px_date"]), "close": q["close"], "open": q.get("open"), "high": q.get("high"),
                             "low": q.get("low"), "volume": q.get("volume"),
                             "prev": last[0]["close"] if len(last) == 2 else None,
                             "hi52": max(yr["high"].drop_nulls().to_list() or yr["close"].to_list()),
                             "lo52": min(yr["low"].drop_nulls().to_list() or yr["close"].to_list()),
                             "provider": q.get("provider")})
    if res.get("status") != "ok":
        p["verdict"] = _clean(res.get("verdict"))
        p["report"] = md_to_html(render(res, sources))
        return p
    st, m = res.get("statements"), res.get("metrics")
    if st is not None and "fcf" not in st.columns and m is not None and "fcf" in m.columns:
        st = st.join(m.select(["period_end", "fcf"]), on="period_end", how="left")
    p["is"], p["bs"], p["cf"] = _table(st, IS_ROWS), _table(st, BS_ROWS), _table(st, CF_ROWS)
    p["ratios"] = _table(m, RATIO_ROWS)
    p["market"] = _clean(res.get("market"))
    fo = res.get("forensics") or {}
    p["forensics"] = {"status": fo.get("status"), "note": fo.get("note"), "flags": fo.get("flags", []),
                      "scores": [_clean({"name": s.name, "value": s.value, "applicable": s.applicable,
                                         "reason": s.reason, "reading": s.reading}) for s in fo.get("scores", [])]}
    v = res.get("valuation") or {}
    p["val"] = _clean({k: v.get(k) for k in ("status", "method", "reason", "assumptions", "scenarios", "monte_carlo",
                                             "sensitivity", "reverse_dcf", "margin_of_safety", "upside_to_base",
                                             "prob_value_above_price", "terminal_share", "base", "cost_of_equity",
                                             "value_at_consensus_growth", "ev", "net_debt")})
    p["cons"] = _clean(res.get("consensus"))
    p["beta"] = _clean(res.get("beta_estimate"))
    p["fv"] = _clean(res.get("fair_value"))
    p["verdict"] = _clean(res.get("verdict"))
    p["mult"] = _clean({k: v for k, v in (res.get("multiples_history") or {}).items()})
    p["report"] = md_to_html(render(res, sources))
    return p


def build(companies: list[dict], paper: dict | None = None) -> str:
    data = json.dumps({"companies": companies, "paper": _clean(paper), "generated": utcnow().strftime("%Y-%m-%d %H:%M UTC"),
                       "version": __version__, "as_of": date.today().isoformat()}, default=str)
    data = data.replace("</", "<\\/")
    return PAGE.replace("/*DATA*/null", data)


PAGE = r"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>RTR terminal</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{--bg:#000;--panel:#000;--panel2:#0b0b0b;--line:#2b2b2b;--fg:#f2f2f2;--mut:#9b9b9b;--amb:#ff9a00;--amb2:#ffb340;
--red:#ff433d;--grn:#4af6c3;--blu:#4aa8ff;--cya:#2ec4c4;--pur:#b48cff;--ylw:#ffd54a}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:500 15px/1.4 "Helvetica Neue",Helvetica,Arial,"Liberation Sans",sans-serif;letter-spacing:.02em;font-variant-numeric:tabular-nums}
.top{display:flex;align-items:center;gap:10px;padding:6px 10px;background:#000;border-bottom:1px solid var(--line);position:sticky;top:0;z-index:5}
.brand{color:#000;background:var(--amb);padding:2px 10px;font-weight:700;letter-spacing:.08em}
.tk{cursor:pointer;padding:3px 9px;border:1px solid #444;color:#fff;background:#1a1a1a}
.tk.on{background:var(--amb);color:#000;border-color:var(--amb)} .tk:hover{border-color:var(--amb)}
.sp{flex:1} .mut{color:var(--mut)} .pos{color:var(--grn)} .neg{color:var(--red)} .amb{color:var(--amb)}
.wrap{padding:10px}
.quote{display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 22px;padding:8px 10px;background:#000;border:1px solid var(--line)}
.quote .sym{font-size:30px;font-weight:500} .quote .px{font-size:32px;font-weight:500}
.quote .kv span{color:var(--amb);margin-right:6px}
.fbar{display:flex;align-items:center;background:#b2261e;margin-top:6px}
.fbar .l{background:var(--amb);color:#000;font-weight:500;padding:5px 12px;font-size:20px;min-width:260px}
.fbar .r{margin-left:auto;padding:5px 12px;color:#fff;font-weight:500;font-size:20px}
.sub{display:flex;gap:20px;padding:6px 10px;background:#000;font-size:15px;border:1px solid var(--line);border-top:0;color:var(--blu)}
.sub b{color:var(--amb)}
.tabs{display:flex;flex-wrap:wrap;background:#2a2a2a;border:1px solid var(--line);border-top:0}
.tab{padding:6px 18px;cursor:pointer;color:#d8d8d8;border-right:2px solid #000;background:#3a3a3a;font-size:15px}
.tab:hover{background:#4a4a4a} .tab.on{background:#bdbdbd;color:#000}
.tab i{font-style:normal;color:var(--mut);margin-right:4px}
.pane{display:none} .pane.on{display:block}
.grid2{display:grid;grid-template-columns:1.6fr 1fr;gap:10px;margin-top:10px}
@media(max-width:1000px){.grid2{grid-template-columns:1fr}}
.card{background:#0a0a0a;border:1px solid var(--line);padding:8px 10px}
.card h4{margin:0 0 6px;font-size:15px;color:var(--amb);font-weight:500;text-align:center;letter-spacing:.02em}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
.fin th,.fin td{padding:5px 10px;border-bottom:1px solid #141414;text-align:right;white-space:nowrap}
.fin th{color:#e6e6e6;background:#1a1a1a;font-weight:500;border-bottom:1px solid var(--line)}
.fin td:first-child,.fin th:first-child{text-align:left;color:#e9e9e9;position:sticky;left:0;background:var(--panel)}
.fin th:first-child{background:#1a1a1a}
.fin tr.hl td{color:var(--amb)} .fin td{color:#f2f2f2} .fin tr.hl td:first-child{color:var(--amb)}
.fin tr:hover td{background:#1c1c1c}
.fin td.pc{color:#f2f2f2;font-size:15px;padding-left:4px}
.scroll{overflow-x:auto;background:var(--panel);border:1px solid var(--line);margin-top:10px}
.grid th,.grid td{padding:5px 10px;border-bottom:1px solid #141414;text-align:right} .grid td:first-child,.grid th:first-child{text-align:left}
.grid th{background:#1a1a1a;color:#e6e6e6}
.wl tr{cursor:pointer} .wl tr:hover td{background:#1c1c1c}
.badge{padding:0 6px;border:1px solid currentColor;font-size:11px}
.ok,.green{color:var(--grn)} .amber,.warning{color:var(--ylw)} .error,.red,.insufficient_data{color:var(--red)}
svg text{fill:#c8c8c8;font-size:11px;font-family:inherit}
.report{background:#000;border:1px solid var(--line);padding:4px 14px;margin-top:10px}
.report h3{color:var(--amb);font-size:14px;border-bottom:1px solid var(--line);padding-bottom:3px}
.report .note{color:var(--mut)}
.ticker{background:#0a1a4a;color:var(--amb2);padding:6px 12px;margin-top:10px;border-top:2px solid #233a8a;font-size:16px;letter-spacing:.05em}
.ticker div{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.kpis{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:6px}
.kpi{background:var(--panel2);border:1px solid var(--line);padding:6px 8px}
.kpi .k{color:var(--amb);font-size:13px} .kpi .v{font-size:20px;font-weight:500;margin-top:2px}
.legend span{margin-right:12px} .legend i{display:inline-block;width:14px;height:2px;vertical-align:middle;margin-right:4px}

/* ---- terminal look (reference 1) ---- */
body{font:500 18px/1.38 "Helvetica Neue",Helvetica,Arial,sans-serif;letter-spacing:.035em;background:#000}
.wrap{padding:6px 8px}
.qbar{background:#000;padding:4px 6px 2px}
.qbar .r1,.qbar .r2{display:flex;align-items:baseline;gap:26px;white-space:nowrap;overflow:hidden}
.qbar .sym{font-size:38px;color:#fff;background:#000;border-left:10px solid #3d8bff;padding-left:6px}
.qbar .cur{font-size:34px;color:#bbb}
.qbar .last{font-size:40px} .qbar .chg{font-size:40px}
.qbar .r2{font-size:30px} .qbar .r2 .lab{color:var(--amb);margin-right:10px}
.qbar .bidask{font-size:34px;color:#ddd}
.menubar{display:flex;align-items:stretch;margin-top:4px;font-size:30px}
.menubar .eq{background:var(--amb);color:#000;padding:2px 12px;min-width:380px}
.menubar .m{background:#c0281e;color:#fff;padding:2px 14px;border-left:3px solid #000;cursor:pointer;white-space:nowrap}
.menubar .m i{font-style:normal;font-size:22px;margin-right:6px}
.menubar .fill{background:#c0281e;flex:1;color:#fff;text-align:right;padding:2px 14px;border-left:3px solid #000}
.opts{display:flex;align-items:center;gap:18px;padding:4px 6px;font-size:26px;background:#000;white-space:nowrap;overflow:hidden}
.opts .n{font-size:18px;color:#ddd} .opts .adj{background:#d9d9d9;color:#000;padding:0 8px;font-weight:700;font-size:20px}
.opts .co{color:#4aa8ff} .opts .lab{color:var(--amb)} .opts .box{background:var(--amb);color:#000;padding:0 10px}
.opts .boxw{background:var(--amb);color:#000;padding:0 60px 0 10px}
.ftabs{display:flex;gap:0;background:#000;padding-top:2px;overflow-x:auto}
.ftab{background:#333;color:#d6d6d6;padding:3px 26px 3px 18px;font-size:24px;margin-right:4px;cursor:pointer;white-space:nowrap;
 clip-path:polygon(0 0,calc(100% - 12px) 0,100% 100%,0 100%)}
.ftab:hover{background:#444} .ftab.on{background:#bdbdbd;color:#111}
.ftab i{font-style:normal;font-size:17px;margin-right:6px}
.stabs{display:flex;gap:30px;background:#c9c9c9;padding:2px 10px;font-size:24px;color:#333}
.stabs span{cursor:pointer;padding:0 10px} .stabs span.on{background:#2f7de1;color:#fff}
.stabs i{font-style:normal;font-size:17px;margin-right:6px}
table.bt{border-collapse:collapse;width:100%;font-size:24px;background:#000}
table.bt th{background:#1f1f1f;color:#e8e8e8;font-weight:500;padding:3px 10px;text-align:center;border-left:2px solid #3a3a3a}
table.bt th:first-child{text-align:left;border-left:0;white-space:nowrap}
table.bt td{padding:2px 10px;text-align:right;color:#f2f2f2;white-space:nowrap}
table.bt td.v{border-left:2px solid #2e2e2e}
table.bt td.p{padding-left:4px}
table.bt td.lab{text-align:left;color:#f2f2f2;padding-left:6px}
table.bt td.ic{width:36px;text-align:center;color:#3d8bff;padding:0 4px}
table.bt tr.sec td{color:var(--amb)} table.bt tr td.ic{color:#3d8bff!important} table.bt tr.sec td.lab{color:var(--amb)}
table.bt tr.child td.lab{padding-left:46px}
table.bt tr:hover td{background:#141a26}
table.bt .tri{display:inline-block;width:26px;color:#ddd;font-size:18px}
.bt-wrap{border:2px solid #444;border-top:0;overflow-x:auto}
.newsbar{background:#0b1a55;margin-top:8px;padding:4px 10px;font-size:26px;color:var(--amb2);border-top:3px solid #1e3c9c}
.newsbar div{white-space:nowrap;overflow:hidden;text-overflow:ellipsis} .newsbar .src{color:#ff9a00;display:inline-block;width:80px}
.newsbar .tm{color:#ffbf5f;display:inline-block;width:110px}
.bars-ic{font-size:18px;letter-spacing:-2px}

/* ---- pixel pass vs reference ---- */
body{font:400 19px/1.32 "PT Mono","Andale Mono","Lucida Sans Typewriter","Lucida Console",Menlo,monospace;letter-spacing:.01em}
.tbar{display:flex;align-items:center;gap:10px;background:#000;padding:3px 6px;font-size:22px}
.tbar .nav{color:#fff;font-size:24px;padding:0 6px}
.tbar .dd{background:#d6d6d6;color:#000;padding:0 10px;border:1px solid #888}
.tbar .sp{flex:1} .tbar .msg{color:#ddd} .tbar .help{background:#ffd200;color:#000;padding:0 8px;font-weight:700}
.qbar .sym{font-size:30px;border-left:12px solid #3d8bff} .qbar .cur{font-size:28px}
.qbar .last,.qbar .chg{font-size:32px} .qbar .r2{font-size:28px} .qbar .bidask{font-size:28px}
.menubar{font-size:26px} .menubar .eq{min-width:300px}
.opts{font-size:22px} .ftab{font-size:21px;background:#3c3c3c} .stabs{font-size:21px}
table.bt{font-size:21px}
table.bt td{padding:1px 10px} table.bt td.lab,table.bt td.ic{background:#1c1c1c}
table.bt td.v{border-left:2px solid #4a4a4a} table.bt td.p{padding-left:6px}
table.bt th{background:#2b2b2b;border-left:2px solid #4a4a4a;padding:1px 10px}
table.bt tr.hd2 th{background:#262626;color:#e8e8e8}
table.bt th.lh{background:#1c1c1c;text-align:left}
.pager{display:flex;gap:16px;background:#000;padding:4px 6px}
.pager span{background:#3a3a3a;color:#fff;padding:0 22px;cursor:pointer;font-size:20px} .pager span:hover{background:#555}
.panelbar{background:#0b1a55;color:#fff;text-align:right;padding:2px 12px;font-size:24px;margin-top:8px}
.panelbar .n{color:#9fb0d8;margin-left:28px}
.newsbar{margin-top:0;font-size:22px;border-top:0}

/* ---- pass 3: measured against reference ---- */
table.bt td{padding:0 10px;line-height:24px} table.bt th{padding:0 10px;line-height:24px}
table.bt td.v{border-left:2px solid #3a3a3a} table.bt th{border-left:2px solid #3a3a3a}
table.bt td.lab{max-width:440px;overflow:hidden;text-overflow:ellipsis}
table.bt,.qbar,.menubar,.opts,.ftab,.stabs,.newsbar,.panelbar,.tbar{-webkit-text-stroke:.35px currentColor}
.menubar .eq,.menubar .m,.menubar .fill{padding-top:0;padding-bottom:0;line-height:27px}
.opts{padding:0 6px;line-height:24px} .opts .box,.opts .boxw,.opts .adj{line-height:22px}
.ftabs{background:#4a4a4a;padding-top:2px} .ftab{background:#3c3c3c;color:#cfcfcf;font-size:19px;line-height:23px;padding:0 26px 0 14px}
.ftab.on{background:#6a6a6a;color:#e0e0e0} .ftab i{font-size:16px;color:#bdbdbd}
.stabs{line-height:23px;padding:0 10px} .stabs span{line-height:23px}
.top{padding:2px 6px;font-size:15px} .top #gen{font-size:12px}
.tk{padding:0 6px}

/* ---- pass 4 ---- */
table.bt{font-size:24px;letter-spacing:1px} table.bt td,table.bt th{line-height:25px}
.ftab{font-size:22px;letter-spacing:1px} .stabs{font-size:22px;letter-spacing:1px} .opts{font-size:23px;letter-spacing:1px}
.menubar{font-size:27px;letter-spacing:1px} .newsbar{font-size:23px;letter-spacing:1px} .panelbar{font-size:23px}
table.bt,.qbar,.menubar,.opts,.ftab,.stabs,.newsbar,.panelbar,.tbar{-webkit-text-stroke:.5px currentColor}
.newsbar div{display:grid;grid-template-columns:4ch 12ch 1fr;column-gap:1ch}
.newsbar .src,.newsbar .tm{width:auto}
.top{font-size:16px} .top #gen{font-size:13px}

/* ---- pass 5: fit 1549px ---- */
table.bt{table-layout:fixed;width:100%}
table.bt td.lab{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:none}
table.bt td.v,table.bt td.p{overflow:hidden} table.bt td.v{padding-right:6px} table.bt th.lh{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ftab{letter-spacing:0;font-size:19px;padding:0 18px 0 10px}
.newsbar div>*:last-child{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}

.vd{display:inline-block;padding:0 14px;font-weight:700;color:#000;-webkit-text-stroke:0}
.vd.UNDERVALUED{background:#4af6c3} .vd.FAIR{background:#ffd54a} .vd.OVERVALUED{background:#ff433d;color:#fff} .vd.NO{background:#777;color:#fff}
.vdline{display:flex;align-items:center;gap:18px;background:#000;padding:4px 6px;font-size:24px;letter-spacing:1px;flex-wrap:wrap}
.vdline .lab{color:var(--amb)}
</style></head><body>
<div class="top"><span class="brand">RTR</span><span id="tks"></span><span class="sp"></span>
<span class="mut" id="gen"></span></div>
<div class="wrap" id="app"></div>
<script>
const D=/*DATA*/null;
const $=s=>document.querySelector(s);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fm=(x,d=2)=>x==null||isNaN(x)?'–':Number(x).toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d});
const fp=(x,d=1,sign=true)=>x==null||isNaN(x)?'–':(sign&&x>0?'+':'')+(x*100).toFixed(d)+'%';
const fM=x=>x==null?'–':fm(x/1e6,1);
const big=x=>x==null?'–':Math.abs(x)>=1e12?fm(x/1e12,2)+'T':Math.abs(x)>=1e9?fm(x/1e9,2)+'B':Math.abs(x)>=1e6?fm(x/1e6,1)+'M':fm(x,0);
const cls=x=>x==null?'':x>0?'pos':x<0?'neg':'';
let cur=null, curTab='is';
$('#gen').textContent=`as of ${D.as_of} · built ${D.generated} · RTR ${D.version} · research output, not investment advice`;

function tickers(){
  $('#tks').innerHTML=`<span class="tk ${cur?'':'on'}" onclick="go(null)">HOME</span> `+
   D.companies.map(c=>`<span class="tk ${cur===c.ticker?'on':''}" onclick="go('${c.ticker}')">${c.ticker}</span>`).join(' ');
}
function go(t){cur=t;yOff=null;if(location.hash.slice(1).toUpperCase()!==(t||'HOME'))history.replaceState(null,'','#'+(t||'HOME'));tickers();t?company(D.companies.find(c=>c.ticker===t)):home();window.scrollTo(0,0)}

/* ---------- charts (plain SVG) ---------- */
function scale(d0,d1,r0,r1,log){if(log){d0=Math.log(d0);d1=Math.log(d1)}const k=(r1-r0)/((d1-d0)||1);return v=>r0+((log?Math.log(v):v)-d0)*k}
function lineChart({series,dates,w=900,h=300,log=false,fmt=v=>fm(v,2),pctAxis=false,fill=null,yMin=null,yMax=null}){
  const pad={l:56,r:12,t:10,b:22};const all=series.flatMap(s=>s.v.filter(v=>v!=null));
  if(!all.length)return '<p class="mut">No data.</p>';
  let lo=yMin??Math.min(...all),hi=yMax??Math.max(...all);if(lo===hi){lo-=1;hi+=1}
  const n=dates.length,X=i=>pad.l+i*(w-pad.l-pad.r)/Math.max(n-1,1),Y=scale(lo,hi,h-pad.b,pad.t,log);
  let g='';for(let k=0;k<=4;k++){const v=log?Math.exp(Math.log(lo)+(Math.log(hi)-Math.log(lo))*k/4):lo+(hi-lo)*k/4;const y=Y(v);
    g+=`<line x1="${pad.l}" x2="${w-pad.r}" y1="${y}" y2="${y}" stroke="#222"/><text x="${pad.l-6}" y="${y+3}" text-anchor="end">${pctAxis?fp(v,0,false):fmt(v)}</text>`}
  const step=Math.max(1,Math.floor(n/6));for(let i=0;i<n;i+=step){g+=`<text x="${X(i)}" y="${h-6}" text-anchor="middle">${dates[i].slice(0,7)}</text>`}
  let p='';for(const s of series){let d='',on=false;s.v.forEach((v,i)=>{if(v==null){on=false;return}d+=(on?'L':'M')+X(i).toFixed(1)+','+Y(v).toFixed(1);on=true});
    if(fill&&s.fill){p+=`<path d="${d}L${X(n-1)},${Y(Math.min(0,hi))}L${X(0)},${Y(Math.min(0,hi))}Z" fill="${s.fill}" stroke="none"/>`}
    p+=`<path d="${d}" fill="none" stroke="${s.c}" stroke-width="${s.wd||1.6}" ${s.dash?'stroke-dasharray="4 3"':''}/>`}
  return `<svg viewBox="0 0 ${w} ${h}" width="100%">${g}${p}</svg>`;
}
function bars({labels,values,w=520,h=260,color='#4f9dff',fmt=v=>fm(v,2),ref=null,refLabel=''}){
  const pad={l:150,r:60,t:6,b:6},n=labels.length,bh=(h-pad.t-pad.b)/n;
  const mx=Math.max(...values.filter(v=>v!=null),ref||0)*1.05||1,X=v=>pad.l+(w-pad.l-pad.r)*Math.max(v,0)/mx;
  let s='';labels.forEach((l,i)=>{const v=values[i],y=pad.t+i*bh;s+=`<text x="${pad.l-6}" y="${y+bh/2+3}" text-anchor="end">${esc(l)}</text>`;
    if(v!=null){const c=typeof color==='function'?color(v,i):color;s+=`<rect x="${pad.l}" y="${y+3}" width="${X(v)-pad.l}" height="${bh-6}" fill="${c}"/><text x="${X(v)+4}" y="${y+bh/2+3}">${fmt(v)}</text>`}});
  if(ref!=null){const x=X(ref);s+=`<line x1="${x}" x2="${x}" y1="0" y2="${h}" stroke="#ffa028" stroke-dasharray="3 3"/><text x="${x+3}" y="${h-4}" style="fill:#ffa028">${refLabel}</text>`}
  return `<svg viewBox="0 0 ${w} ${h}" width="100%" style="max-width:${w*1.25}px">${s}</svg>`;
}
function hist({counts,edges},price,w=420,h=230){
  const pad={l:34,r:8,t:8,b:22},n=counts.length,mx=Math.max(...counts),lo=edges[0],hi=edges[edges.length-1];
  const X=v=>pad.l+(w-pad.l-pad.r)*(v-lo)/(hi-lo),bw=(w-pad.l-pad.r)/n;let s='';
  counts.forEach((c,i)=>{const x0=pad.l+i*bw,hh=(h-pad.t-pad.b)*c/mx,mid=(edges[i]+edges[i+1])/2;
    s+=`<rect x="${x0+.5}" y="${h-pad.b-hh}" width="${bw-1}" height="${hh}" fill="${price!=null&&mid>=price?'#1f8f4e':'#6b7380'}"/>`});
  for(let k=0;k<=4;k++){const v=lo+(hi-lo)*k/4;s+=`<text x="${X(v)}" y="${h-6}" text-anchor="middle">${fm(v,0)}</text>`}
  if(price!=null&&price>=lo&&price<=hi){const x=X(price);s+=`<line x1="${x}" x2="${x}" y1="0" y2="${h-pad.b}" stroke="#ffa028" stroke-width="1.5"/><text x="${x+3}" y="12" style="fill:#ffa028">price ${fm(price,2)}</text>`}
  else if(price!=null){s+=`<text x="${w-pad.r}" y="12" text-anchor="end" style="fill:#ffa028">price ${fm(price,2)} (off scale)</text>`}
  return `<svg viewBox="0 0 ${w} ${h}" width="100%">${s}</svg>`;
}
function heat(sens,price){
  if(!sens)return '<p class="mut">n/a</p>';
  let s='<table class="fin"><tr><th>WACC \\ growth</th>'+sens.growth.map(g=>`<th>${fp(g,1,false)}</th>`).join('')+'</tr>';
  sens.wacc.forEach((wc,i)=>{s+=`<tr><td>${fp(wc,1,false)}</td>`+sens.value[i].map(v=>{if(v==null)return '<td>–</td>';
    const r=price?v/price-1:0,a=Math.min(Math.abs(r),1)*0.55;const bg=r>=0?`rgba(60,207,122,${a})`:`rgba(255,90,78,${a})`;
    return `<td style="background:${bg}">${fm(v,0)}</td>`}).join('')+'</tr>'});return s+'</table>';
}
function spark(v){v=v.filter(x=>x!=null);if(v.length<2)return '';const lo=Math.min(...v),hi=Math.max(...v),w=140,h=30;
  const pts=v.map((x,i)=>`${(i*w/(v.length-1)).toFixed(1)},${(h-2-(x-lo)/((hi-lo)||1)*(h-4)).toFixed(1)}`).join(' ');
  return `<svg width="${w}" height="${h}" style="vertical-align:middle"><polyline points="${pts}" fill="none" stroke="${v[v.length-1]>=v[0]?'#9a9a9a':'#d23a32'}" stroke-width="1.5"/></svg>`}
function drawdown(c){let pk=-Infinity;return c.map(v=>{if(v==null)return null;pk=Math.max(pk,v);return v/pk-1})}

/* ---------- home ---------- */
function home(){
  const rows=D.companies.map(c=>{const q=c.quote||{},v=c.val||{},k=c.cons||{};const px=q.close;
    const base=v.scenarios?v.scenarios.base.value_per_share:v.base;const chg=q.prev?q.close/q.prev-1:null;
    return `<tr onclick="go('${c.ticker}')"><td><b class="amb">${c.ticker}</b> <span class="mut">${esc(c.name.slice(0,26))}</span></td>
    <td><span class="vd ${(c.verdict?.label||'NO').split(' ')[0]}" style="font-size:13px;padding:0 6px">${esc(c.verdict?.label||'NO VERDICT')}</span><br><span class="mut">${c.verdict?.confidence||''}</span></td>
    <td>${fm(c.fv?.fair)}<br><span class="mut">${fm(c.fv?.low,0)}–${fm(c.fv?.high,0)}</span></td>
    <td>${fm(px)}</td><td class="${cls(chg)}">${fp(chg,2)}</td><td>${big(c.market?.market_cap)}</td>
    <td>${fm(v.scenarios?.conservative?.value_per_share)}</td><td><b>${fm(base)}</b></td><td>${fm(v.scenarios?.optimistic?.value_per_share)}</td>
    <td class="${cls(base&&px?base/px-1:null)}">${fp(base&&px?base/px-1:null)}</td>
    <td>${fm(k.value_at_consensus_growth)}</td>
    <td>${fp(k.model_growth??v.assumptions?.growth)}</td><td>${fp(k.revenue_cagr)}</td><td>${fp(k.implied_growth??v.reverse_dcf?.implied_growth)}</td>
    <td>${fm(k.mean_target)}</td><td class="${cls(k.target_upside)}">${fp(k.target_upside)}</td>
    <td><span class="badge ${c.dq?.status}">${c.dq?.status||'–'}</span></td><td><span class="badge ${c.forensics?.status||''}">${c.forensics?.status||'–'}</span></td></tr>`}).join('');
  const P=D.paper;let paper='<p class="mut">No paper account opened yet. Run <code>rtr paper-open --start YYYY-MM-DD</code>.</p>';
  if(P){const h=Object.entries(P.holdings||{});paper=`<div class="kpis"><div class="kpi"><div class="k">Cash (EUR)</div><div class="v">${fm(P.cash)}</div></div>
   <div class="kpi"><div class="k">Positions</div><div class="v">${h.length}</div></div><div class="kpi"><div class="k">Mode</div><div class="v amb">PAPER</div></div></div>
   <table class="fin" style="margin-top:6px"><tr><th>Ticker</th><th>Shares</th><th>Avg cost EUR</th></tr>${h.map(([t,x])=>`<tr><td>${t}</td><td>${fm(x.qty,0)}</td><td>${fm(x.avg_cost_eur)}</td></tr>`).join('')||'<tr><td colspan=3 class="mut">No positions.</td></tr>'}</table>
   <p class="mut">Simulated only. Not connected to any broker.</p>`}
  $('#app').innerHTML=`<div class="fbar"><span class="l">WATCHLIST</span><span class="r">Equity Research Monitor</span></div>
  <div class="sub"><span><b>${D.companies.length}</b> companies</span><span>Value = intrinsic value per share (ESTIMATE)</span><span>Growth = revenue, years 1-5</span><span>Consensus: Capital Fluere capture</span></div>
  <div class="scroll"><table class="fin wl"><tr><th>Company</th><th>Verdict</th><th>Fair value</th><th>Last</th><th>Chg</th><th>Mkt cap</th><th>Cons.</th><th>Base</th><th>Opt.</th><th>Base vs px</th>
  <th>Value @ cons. growth</th><th>g model</th><th>g consensus</th><th>g priced in</th><th>Target</th><th>vs px</th><th>DQ</th><th>Forensics</th></tr>${rows}</table></div>
  <div class="grid2"><div class="card"><h4>Base value vs price (ratio; 1.0 = fairly priced)</h4>${bars({labels:D.companies.map(c=>c.ticker),
    values:D.companies.map(c=>{const b=c.val?.scenarios?.base?.value_per_share??c.val?.base,p=c.quote?.close;return b&&p?b/p:null}),
    color:v=>v>=1?'#3ccf7a':'#ff5a4e',fmt:v=>fm(v,2)+'x',ref:1,refLabel:'price',h:Math.max(160,D.companies.length*26)})}</div>
  <div class="card"><h4>Paper account</h4>${paper}</div></div>
  <div class="card" style="margin-top:10px"><h4>Revenue growth: model vs consensus vs priced in</h4>${growthChart()}</div>`;
}
function growthChart(){
  const C=D.companies.filter(c=>c.cons||c.val?.assumptions);const w=900,h=260,pad={l:40,r:10,t:16,b:24},n=C.length;if(!n)return '';
  const vals=C.flatMap(c=>[c.cons?.model_growth??c.val?.assumptions?.growth,c.cons?.revenue_cagr,c.cons?.implied_growth??c.val?.reverse_dcf?.implied_growth]).filter(v=>v!=null);
  const mx=Math.max(...vals,0.05)*1.1,mn=Math.min(...vals,0),Y=scale(mn,mx,h-pad.b,pad.t),gw=(w-pad.l-pad.r)/n,bw=gw/4;
  let s='';for(let k=0;k<=4;k++){const v=mn+(mx-mn)*k/4;s+=`<line x1="${pad.l}" x2="${w-pad.r}" y1="${Y(v)}" y2="${Y(v)}" stroke="#222"/><text x="${pad.l-4}" y="${Y(v)+3}" text-anchor="end">${fp(v,0,false)}</text>`}
  const cols=['#4f9dff','#2ec4c4','#ffa028'];
  C.forEach((c,i)=>{const vs=[c.cons?.model_growth??c.val?.assumptions?.growth,c.cons?.revenue_cagr,c.cons?.implied_growth??c.val?.reverse_dcf?.implied_growth];
    vs.forEach((v,j)=>{if(v==null)return;const x=pad.l+i*gw+bw*(j+.5),y0=Y(0),y=Y(v);s+=`<rect x="${x}" y="${Math.min(y,y0)}" width="${bw-2}" height="${Math.abs(y0-y)}" fill="${cols[j]}"/>`});
    s+=`<text x="${pad.l+i*gw+gw/2}" y="${h-6}" text-anchor="middle">${c.ticker}</text>`});
  return `<div class="legend mut"><span><i style="background:#4f9dff"></i>RTR model</span><span><i style="background:#2ec4c4"></i>analyst consensus</span><span><i style="background:#ffa028"></i>priced in by market</span></div><svg viewBox="0 0 ${w} ${h}" width="100%">${s}</svg>`;
}

/* ---------- company ---------- */
const TABS=[['ks','Key Stats'],['is','I/S'],['bs','B/S'],['cf','C/F'],['ra','Ratios'],['va','Valuation'],['co','Consensus'],['fo','Forensics'],['ov','Charts'],['rp','Report']];
let subMode='val', yOff=null; const NY=4;
function company(c){
  const q=c.quote||{};const chg=q.prev?q.close-q.prev:null;const up=chg!=null&&chg>=0;
  const col=chg==null?'#fff':up?'#4af6c3':'#ff433d';
  $('#app').innerHTML=`<div class="tbar"><span class="nav" onclick="go(null)">&lt;</span><span class="nav">&gt;</span>
   <span class="dd">${esc(c.name.toUpperCase().slice(0,22))} Equity ▾</span><span class="dd">FA ▾</span><span class="dd">Related Functions Menu ⌄</span>
   <span class="sp"></span><span class="msg">✉ Message</span><span class="help">? ▾</span></div><div class="qbar"><div class="r1"><span class="sym">${c.ticker} US</span><span class="cur">$</span>
   <span class="last" style="color:${col}">${chg==null?'':up?'↑':'↓'} ${fm(q.close)}</span><span class="chg" style="color:${col}">${chg==null?'':(up?'+':'')+fm(chg)}</span>
   ${c.px?spark(c.px.c.slice(-22)):''}<span class="bidask">52w ${fm(q.lo52)} / ${fm(q.hi52)}</span></div>
   <div class="r2"><span><span class="lab">At</span>${q.date||'–'} d</span><span><span class="lab">Vol</span>${q.volume!=null?Number(q.volume).toLocaleString('en-US'):'–'}</span>
   <span><span class="lab">O</span>${fm(q.open)}</span><span><span class="lab">H</span>${fm(q.high)}</span><span><span class="lab">L</span>${fm(q.low)}</span>
   <span><span class="lab">Mkt cap</span>${big(c.market?.market_cap)}</span></div></div>
  <div class="menubar"><span class="eq">${c.ticker} US Equity</span><span class="m" onclick="go(null)"><i>96)</i>Actions ▾</span>
   <span class="m" onclick="window.print()"><i>97)</i>Export ▾</span><span class="m" onclick="go(null)"><i>98)</i>Settings</span><span class="fill">Financial Analysis</span></div>
  <div class="opts"><span class="n">39)</span><span class="adj">ADJ</span><span class="co">${esc(c.name)}</span><span class="lab">SEC XBRL</span>
   <span class="lab">Periods</span><span class="box">${(c.is?.periods||[]).length}</span><span class="boxw">Annuals&nbsp;▾</span>
   <span class="lab">Cur</span><span class="box">USD (USD)&nbsp;▾</span><span class="lab">DQ</span><span class="box" style="background:${c.dq?.status==='ok'?'#4af6c3':c.dq?.status==='error'?'#ff433d':'#ffd54a'}">${(c.dq?.status||'').toUpperCase()}</span></div>
  <div class="vdline"><span class="lab">RTR Verdict</span><span class="vd ${(c.verdict?.label||'NO').split(' ')[0]}">${esc(c.verdict?.label||'NO VERDICT')}</span>
   ${c.verdict?.confidence?`<span><span class="lab">Conf</span> ${c.verdict.confidence}</span>`:''}
   <span><span class="lab">Fair</span> ${fm(c.fv?.fair)}</span><span><span class="lab">Range</span> ${fm(c.fv?.low)} – ${fm(c.fv?.high)}</span>
   <span><span class="lab">vs Px</span> <span class="${cls(c.fv?.upside)}">${fp(c.fv?.upside)}</span></span>
   ${c.cons?.mean_target?`<span><span class="lab">Analyst tgt</span> ${fm(c.cons.mean_target)}</span>`:''}</div>
  <div class="ftabs">${TABS.map(([k,l],i)=>`<span class="ftab ${k===curTab?'on':''}" data-k="${k}" onclick="tab('${k}')"><i>${i+1})</i>${l}</span>`).join('')}</div>
  <div id="stabs"></div>
  <div id="panes"></div>
  <div class="panelbar"><span class="n">300)</span> Edit Panel <span class="n">301)</span> Expand Panel</div><div class="newsbar">${(c.dq?.issues||[]).slice(0,3).map(i=>`<div><span class="src">DQ</span><span class="tm">${esc(i.period_end||c.as_of)}</span><span>*${esc(i.check.toUpperCase())}: ${esc(i.detail)}</span></div>`).join('')}
   ${(c.forensics?.flags||[]).slice(0,2).map(f=>`<div><span class="src">FX</span><span class="tm">${esc(c.as_of)}</span><span>*${esc(f.toUpperCase())}</span></div>`).join('')}
   ${c.cons?`<div><span class="src">CF</span><span class="tm">${esc((c.cons.ratings_as_of||''))}</span><span>*${c.cons.n_analysts?fm(c.cons.n_analysts,0):'?'} ANALYSTS · MEAN TARGET ${fm(c.cons.mean_target)} · ${esc(c.cons.consensus_label||'')} · REV CAGR ${fp(c.cons.revenue_cagr)} ${esc(c.cons.window||'')}</span></div>`:''}
   ${!(c.dq?.issues||[]).length&&!(c.forensics?.flags||[]).length&&!c.cons?'<div><span class="src">DQ</span><span></span><span>*NO DATA-QUALITY ISSUES</span></div>':''}</div>`;
  window._c=c;tab(curTab);
}
function tab(k){curTab=k;document.querySelectorAll('.ftab').forEach(e=>e.classList.toggle('on',e.dataset.k===k));
  $('#stabs').innerHTML=['is','bs','cf'].includes(k)?`<div class="stabs">${[['val','By Value'],['pct','% of Revenue'],['yoy','YoY Growth']].map(([m,l],i)=>`<span class="${m===subMode?'on':''}" onclick="subMode='${m}';tab('${k}')"><i>${11+i})</i>${l}</span>`).join('')}</div>`:'';const c=window._c;
  const f={ov,ks,is:()=>bt(c.is,IS_G,c.is),bs:()=>bt(c.bs,BS_G,c.is),cf:()=>bt(c.cf,CF_G,c.is),ra:()=>bt(c.ratios,RA_G,null),va,co,fo,rp:()=>`<div class="report">${c.report}</div>`}[k];
  $('#panes').innerHTML=c.status!=='ok'&&k!=='rp'&&k!=='ov'?`<div class="report"><p class="neg">Insufficient data for this company: ${esc((c.dq?.issues||[]).map(i=>i.detail).join('; '))}</p></div>`:f(c);
}
function ov(c){
  if(!c.px)return '<p class="mut">No prices.</p>';
  const p0=c.px.c.find(v=>v!=null),s0=c.px.spy.find(v=>v!=null);
  const rel=c.px.c.map(v=>v==null?null:v/p0),srel=c.px.spy.map(v=>v==null||!s0?null:v/s0);
  const r1=rel[rel.length-1]-1,rs=srel[srel.length-1]!=null?srel[srel.length-1]-1:null;
  const v=c.val||{},k=c.cons||{},px=c.quote?.close;
  const labels=[],vals=[];const add=(l,x)=>{if(x!=null){labels.push(l);vals.push(x)}};
  if(v.scenarios){add('Conservative',v.scenarios.conservative.value_per_share);add('Base (ESTIMATE)',v.scenarios.base.value_per_share);add('Optimistic',v.scenarios.optimistic.value_per_share)}
  else add('Residual income',v.base);
  if(v.monte_carlo){add('Monte Carlo p50',v.monte_carlo.percentiles.p50)}
  add('DCF @ consensus g',k.value_at_consensus_growth);add('Analyst min target',k.min_target);add('Analyst mean target',k.mean_target);add('Analyst max target',k.max_target);
  return `<div class="grid2"><div class="card"><h4>Total return vs S&amp;P 500 (SPY), rebased, log scale · 5y</h4>
   <div class="legend mut"><span><i style="background:#4f9dff"></i>${c.ticker} ${fp(r1)}</span><span><i style="background:#e08a3c"></i>SPY ${fp(rs)}</span></div>
   ${lineChart({series:[{v:srel,c:'#e08a3c',dash:true,wd:1.2},{v:rel,c:'#4aa8ff',wd:2.2}],dates:c.px.d,log:true,fmt:v=>fm(v,2)+'x',h:300})}</div>
   <div class="card"><h4>Value per share vs price</h4>${bars({labels,values:vals,ref:px,refLabel:'price '+fm(px),color:(x,i)=>labels[i].startsWith('Analyst')?'#2ec4c4':labels[i].startsWith('DCF @')?'#b48cff':'#4f9dff',h:Math.max(180,labels.length*30)})}</div></div>
  <div class="grid2"><div class="card"><h4>Drawdown</h4>${lineChart({series:[{v:drawdown(c.px.c),c:'#ff5a4e',fill:true,wd:1}],fill:true,dates:c.px.d,pctAxis:true,h:170,yMax:0})}</div>
   <div class="card"><h4>${v.monte_carlo?.histogram?'Monte Carlo value distribution ('+fm(v.monte_carlo.n,0)+' draws)':'Valuation'}</h4>
   ${v.monte_carlo?.histogram?hist(v.monte_carlo.histogram,px)+`<p class="mut">Green: simulated values above the current price (${fp(v.prob_value_above_price,1,false)} of draws). Dispersion of assumptions, not a calibrated probability.</p>`:`<p class="mut">${esc(v.method||v.reason||'')}</p>`}</div></div>
  ${summary(c)}`;
}
function summary(c){const v=c.val||{},k=c.cons||{},m=c.ratios,last=key=>{const r=m?.rows.find(r=>r.key===key);return r?r.values[r.values.length-1]:null};
  const items=[['Base value',fm(v.scenarios?.base?.value_per_share??v.base)],['Margin of safety',fp(v.margin_of_safety)],['Implied growth',fp(v.reverse_dcf?.implied_growth)],
   ['Consensus rev. CAGR',fp(k.revenue_cagr)],['Consensus EPS CAGR',fp(k.eps_cagr)],['Analysts',k.n_analysts?fm(k.n_analysts,0)+' · '+(k.consensus_label||''):'–'],
   ['WACC',fp(v.assumptions?.wacc?.wacc,1,false)],['Beta',fm(v.assumptions?.beta_used)],['ROIC (last FY)',fp(last('roic'),1,false)],['Op. margin (last FY)',fp(last('operating_margin'),1,false)],
   ['FCF margin (last FY)',fp(last('fcf_margin'),1,false)],['Forensics',(c.forensics?.status||'–').toUpperCase()]];
  return `<div class="card" style="margin-top:10px"><h4>Summary</h4><div class="kpis">${items.map(([a,b])=>`<div class="kpi"><div class="k">${a}</div><div class="v">${b}</div></div>`).join('')}</div></div>`}
function ks(c){
  const t=c.is,r=c.ratios;if(!t?.periods.length)return '';const P=t.periods.slice(-6),get=(tb,key)=>{const x=tb.rows.find(r=>r.key===key);return x?x.values.slice(-6):P.map(_=>null)};
  const rows=[['Revenue',get(t,'revenue'),'m'],['Net income',get(t,'net_income'),'m'],['EPS diluted',get(t,'eps_diluted'),'ps'],['Free cash flow',get(c.cf,'fcf'),'m'],
   ['Gross margin',get(r,'gross_margin'),'pct'],['Operating margin',get(r,'operating_margin'),'pct'],['Net margin',get(r,'net_margin'),'pct'],['ROE',get(r,'roe'),'pct'],['ROA',get(r,'roa'),'pct'],
   ['ROIC',get(r,'roic'),'pct'],['Net debt',get(r,'net_debt'),'m'],['Share dilution',get(r,'share_dilution'),'pct']];
  const tiles=[['Revenue',big(get(t,'revenue').slice(-1)[0])],['Net income',big(get(t,'net_income').slice(-1)[0])],['EPS',fm(get(t,'eps_diluted').slice(-1)[0])],
   ['Market cap',big(c.market?.market_cap)],['P / E',c.market?.price&&get(t,'eps_diluted').slice(-1)[0]>0?fm(c.market.price/get(t,'eps_diluted').slice(-1)[0]):'–'],
   ['P / S',c.market?.market_cap&&get(t,'revenue').slice(-1)[0]?fm(c.market.market_cap/get(t,'revenue').slice(-1)[0]):'–'],
   ['P / FCF',c.market?.market_cap&&get(c.cf,'fcf').slice(-1)[0]>0?fm(c.market.market_cap/get(c.cf,'fcf').slice(-1)[0]):'–'],['Shares',big(c.market?.shares_outstanding)]];
  return `<div class="card" style="margin-top:10px"><div class="kpis">${tiles.map(([a,b])=>`<div class="kpi"><div class="k">${a}</div><div class="v">${b}</div></div>`).join('')}</div></div>
  <div class="scroll"><table class="fin"><tr><th>In millions of USD except per share</th>${P.map(p=>`<th>${p.slice(0,4)} Y<br><span class="mut">${p}</span></th>`).join('')}</tr>
  ${rows.map(([l,vs,k])=>`<tr><td>${l}</td>${vs.map(v=>`<td>${k==='pct'?fp(v,1,false):k==='ps'?fm(v):fM(v)}</td>`).join('')}</tr>`).join('')}</table></div>`;
}
function fin(t,hl,pctOf){
  if(!t?.periods.length)return '<p class="mut">No data.</p>';const base=pctOf?t.rows.find(r=>r.key===pctOf):null;
  const fmtv=(r,v)=>r.kind==='pct'?fp(v,1,false):r.kind==='x'?(v==null?'–':fm(v,2)+'x'):r.kind==='ps'?fm(v):r.kind==='n'?fM(v):fM(v);
  return `<div class="scroll"><table class="fin"><tr><th>${t.rows[0]?.kind==='pct'||t.rows[0]?.kind==='x'?'Ratio':'In millions of USD except per share'}</th>${t.periods.map(p=>`<th colspan="${base?2:1}">${p.slice(0,4)} Y<br><span class="mut">${p}</span></th>`).join('')}</tr>
  ${t.rows.map(r=>`<tr class="${hl.includes(r.key)?'hl':''}"><td>${r.label}</td>${r.values.map((v,i)=>`<td>${fmtv(r,v)}</td>${base?`<td class="pc">${v!=null&&base.values[i]&&r.kind==='m'?(v/base.values[i]*100).toFixed(1)+'%':''}</td>`:''}`).join('')}</tr>`).join('')}</table></div>
  ${miniCharts(t,hl)}`;
}
const IS_G=[['revenue',['cost_of_revenue','gross_profit']],['operating_income',['sga','rnd']],['net_income',['interest_expense','pretax_income','income_tax']],['eps_diluted',['shares_diluted']],['dna',['sbc']]];
const BS_G=[['total_assets',['cash','short_term_investments','receivables','inventory','current_assets']],['total_liabilities',['current_liabilities','short_term_debt','long_term_debt']],['equity',['liabilities_and_equity']]];
const CF_G=[['cfo',['capex']],['fcf',[]],['dividends_paid',['buybacks']]];
const RA_G=[['operating_margin',['gross_margin','net_margin','fcf_margin']],['roic',['roe','roa','incremental_roic']],['revenue_growth',['share_dilution','sbc_to_revenue','payout_ratio']],['interest_coverage',['net_debt','cash_conversion']]];
function bt(t,groups,ist){
  if(!t?.periods.length)return '<p class="mut">No data.</p>';
  const N=t.periods.length; if(yOff==null||yOff>Math.max(N-NY,0))yOff=Math.max(N-NY,0);
  const sl=a=>a.slice(yOff,yOff+NY);
  const full=t; t={periods:sl(full.periods),rows:full.rows.map(r=>({...r,values:sl(r.values),prev:full.values}))};
  full.rows.forEach((r,i)=>{t.rows[i].prevv=yOff>0?r.values[yOff-1]:null});
  if(ist){const rv=ist.rows.find(r=>r.key==='revenue');ist={rows:rv?[{...rv,values:sl(rv.values)}]:[]}}
  const R=k=>t.rows.find(r=>r.key===k);const rev=ist?ist.rows.find(r=>r.key==='revenue'):null;const n=t.periods.length;
  const fv=(r,v)=>v==null?'—':r.kind==='pct'?(v*100).toFixed(1)+'%':r.kind==='x'?fm(v,2)+'x':r.kind==='ps'?fm(v,2):fm(v/1e6,1);
  const second=(r,i)=>{const v=r.values[i];if(v==null||r.kind==='pct'||r.kind==='x')return '';
    if(subMode==='yoy'){const p=i>0?r.values[i-1]:r.prevv;return p?((v/p-1)*100).toFixed(1)+'%':''}
    if(r.kind!=='m'||!rev||!rev.values[i])return '';return (v/rev.values[i]*100).toFixed(1)+'%'};
  const row=(r,sec)=>`<tr class="${sec?'sec':'child'}"><td class="ic"><svg width="24" height="18" viewBox="0 0 24 18"><rect x="2" y="9" width="4" height="9" fill="#3d8bff"/><rect x="8" y="4" width="4" height="14" fill="#3d8bff"/><rect x="14" y="7" width="4" height="11" fill="#3d8bff"/><rect x="0" y="16" width="24" height="2" fill="#3d8bff"/></svg></td><td class="lab">${sec?'<span class="tri">▾</span>':''}${r.label}</td>${r.values.map((v,i)=>`<td class="v">${subMode==='pct'&&r.kind==='m'&&rev?(second(r,i)||'—'):fv(r,v)}</td><td class="p">${subMode==='val'?second(r,i):subMode==='yoy'?second(r,i):''}</td>`).join('')}</tr>`;
  let body='',used=new Set();
  for(const [k,kids] of groups){const r=R(k);if(!r)continue;used.add(k);body+=row(r,true);for(const c of kids){const x=R(c);if(x){used.add(c);body+=row(x,false)}}}
  for(const r of t.rows)if(!used.has(r.key))body+=row(r,true);
  const unit=t.rows[0]?.kind==='pct'||t.rows[0]?.kind==='x'?'Ratios':'In Millions of USD exc. Per Share';
  return `<div class="bt-wrap"><table class="bt"><colgroup><col style="width:2.3%"><col style="width:28.7%">${t.periods.map(_=>'<col style="width:10.85%"><col style="width:6.4%">').join('')}</colgroup><tr><th colspan="2" class="lh">${unit}</th>${t.periods.map(p=>`<th colspan="2">${p.slice(0,4)} Y</th>`).join('')}</tr>
   <tr class="hd2"><th colspan="2" class="lh">12 Months Ending</th>${t.periods.map(p=>`<th colspan="2">${p.slice(5,7)}/${p.slice(8,10)}/${p.slice(0,4)}</th>`).join('')}</tr>${body}</table></div>
   <div class="pager"><span onclick="yOff=0;tab(curTab)">&lt;&lt;</span><span onclick="yOff=Math.max(0,yOff-1);tab(curTab)">&lt;</span><span onclick="yOff=yOff+1;tab(curTab)">&gt;</span><span onclick="yOff=999;tab(curTab)">&gt;&gt;</span>
   <span style="background:none;color:#888;cursor:default">${t.periods[0]?.slice(0,4)}–${t.periods[t.periods.length-1]?.slice(0,4)} of ${N} years</span></div>`;
}
function miniCharts(t,keys){const rs=t.rows.filter(r=>keys.includes(r.key)).slice(0,2);if(!rs.length)return '';
  return `<div class="grid2">${rs.map(r=>`<div class="card"><h4>${r.label}</h4>${bars({labels:t.periods.map(p=>p.slice(0,4)),values:r.values.map(v=>v==null?null:Math.max(v,0)),fmt:v=>big(v),h:Math.max(150,t.periods.length*22),color:'#4f9dff'})}</div>`).join('')}</div>`}
function fvBlock(c){const f=c.fv||{},px=c.quote?.close,vd=c.verdict||{};const ms=Object.entries(f.methods||{});
  return `<div class="card" style="margin-top:10px"><h4>Fair value: ${fm(f.fair)} · verdict <span class="vd ${(c.verdict?.label||'NO').split(' ')[0]}">${esc(vd.label||'NO VERDICT')}</span> ${vd.confidence?'· confidence '+vd.confidence:''}</h4>
  <table class="fin"><tr><th>Method (ESTIMATE)</th><th>Value / share</th><th>vs price</th></tr>${ms.map(([k,x])=>`<tr><td>${esc(k)}</td><td>${fm(x)}</td><td class="${cls(px&&x?x/px-1:null)}">${fp(px&&x?x/px-1:null)}</td></tr>`).join('')}
  <tr class="hl"><td>Fair value (median of methods)</td><td>${fm(f.fair)}</td><td class="${cls(f.upside)}">${fp(f.upside)}</td></tr></table>
  <ul>${(vd.reasons||[]).map(r=>`<li>${esc(r)}</li>`).join('')}</ul>
  ${c.mult?.median?`<p class="mut">Own-history medians over ${c.mult.years} annual reports: P/E ${fm(c.mult.median.pe,1)} · ${c.val?.scenarios?`P/FCF ${fm(c.mult.median.pfcf,1)} · EV/EBIT ${fm(c.mult.median.ev_ebit,1)}`:`P/B ${fm(c.mult.median.pb,2)}`} (on 3-year average earnings). Each measured on the day the report became public, with the share count on file then.</p>`:''}</div>`}
function va(c){const v=c.val||{},a=v.assumptions||{},px=c.quote?.close;
  if(!v.scenarios)return fvBlock(c)+`<div class="report"><h3>${esc(v.method||'Valuation')}</h3><p>${v.base!=null?'Value per share: <b>'+fm(v.base)+'</b> vs price '+fm(px):esc(v.reason||'')}</p>${v.cost_of_equity?'<p>Cost of equity '+fp(v.cost_of_equity,1,false)+'</p>':''}</div>`;
  const mc=v.monte_carlo?.percentiles||{};
  return fvBlock(c)+`<div class="grid2"><div class="card"><h4>DCF scenarios (ESTIMATE)</h4><table class="fin"><tr><th>Scenario</th><th>Value / share</th><th>vs price</th></tr>
   ${['conservative','base','optimistic'].map(s=>{const x=v.scenarios[s].value_per_share;return `<tr class="${s==='base'?'hl':''}"><td>${s}</td><td>${fm(x)}</td><td class="${cls(px?x/px-1:null)}">${fp(px?x/px-1:null)}</td></tr>`}).join('')}
   <tr><td>DCF @ consensus growth</td><td>${fm(v.value_at_consensus_growth)}</td><td class="${cls(px&&v.value_at_consensus_growth?v.value_at_consensus_growth/px-1:null)}">${fp(px&&v.value_at_consensus_growth?v.value_at_consensus_growth/px-1:null)}</td></tr></table>
   <h4 style="margin-top:12px">Monte Carlo percentiles</h4><table class="fin"><tr>${Object.keys(mc).map(k=>`<th>${k}</th>`).join('')}</tr><tr>${Object.values(mc).map(x=>`<td>${fm(x)}</td>`).join('')}</tr></table></div>
   <div class="card"><h4>Assumptions</h4><table class="fin">
   <tr><td>Base growth yrs 1-5</td><td>${fp(a.growth,1,false)}</td></tr><tr><td>Historical revenue CAGR (${a.cagr_years||'?'}y)</td><td>${fp(a.historical_revenue_cagr,1,false)}</td></tr>
   <tr><td>FCFF margin</td><td>${fp(a.fcff_margin,1,false)}</td></tr><tr><td>WACC</td><td>${fp(a.wacc?.wacc,2,false)}</td></tr><tr><td>Cost of equity</td><td>${fp(a.wacc?.cost_of_equity,2,false)}</td></tr>
   <tr><td>Beta (${esc(a.beta_source||'')})</td><td>${fm(a.beta_used)}</td></tr><tr><td>Equity risk premium (ESTIMATE)</td><td>${fp(a.erp,1,false)}</td></tr>
   <tr><td>Terminal growth (ESTIMATE)</td><td>${fp(a.terminal_growth,1,false)}</td></tr><tr><td>Terminal value share of EV</td><td>${fp(v.terminal_share,1,false)}</td></tr>
   <tr><td>Net debt</td><td>${big(v.net_debt)}</td></tr><tr><td>Implied growth at price</td><td class="amb">${fp(v.reverse_dcf?.implied_growth,1,false)}</td></tr>
   <tr><td>Implied FCFF margin at base growth</td><td class="amb">${fp(v.reverse_dcf?.implied_fcff_margin,1,false)}</td></tr></table></div></div>
  <div class="card" style="margin-top:10px"><h4>Sensitivity: value per share by WACC and growth (green above price ${fm(px)}, red below)</h4><div class="scroll" style="margin:0;border:0">${heat(v.sensitivity,px)}</div></div>`}
function co(c){const k=c.cons;if(!k)return '<div class="report"><p>Analyst consensus: NOT AVAILABLE (no Capital Fluere capture for this ticker).</p></div>';
  const px=c.quote?.close,v=c.val||{};
  const items=[['Consensus revenue CAGR',fp(k.revenue_cagr)],['Consensus EPS CAGR',fp(k.eps_cagr)],['Window',k.window||'–'],['Analysts',k.n_analysts?fm(k.n_analysts,0):'–'],
   ['Rating',k.consensus_label||'–'],['Mean target',fm(k.mean_target)],['Target vs price',fp(k.target_upside)],['DCF @ consensus growth',fm(k.value_at_consensus_growth)]];
  return `<div class="card" style="margin-top:10px"><div class="kpis">${items.map(([a,b])=>`<div class="kpi"><div class="k">${a}</div><div class="v">${b}</div></div>`).join('')}</div>
   <p class="${k.reading&&k.reading.includes('MORE')?'neg':k.reading&&k.reading.includes('LESS')?'pos':'mut'}">${esc(k.reading||'')}</p>
   <p class="mut">Source: Capital Fluere browser capture ${esc(k.captured_at||'')} (secondary source). Ratings as of ${esc(k.ratings_as_of||'–')}.</p></div>
  <div class="grid2"><div class="card"><h4>Revenue growth, years 1-5</h4>${bars({labels:['Historical CAGR (SEC)','RTR model (ESTIMATE)','Analyst consensus','Priced in by market'],
    values:[k.historical_revenue_cagr,k.model_growth,k.revenue_cagr,k.implied_growth].map(x=>x==null?null:x*100),fmt:x=>x.toFixed(1)+'%',color:(x,i)=>['#6b7380','#4f9dff','#2ec4c4','#ffa028'][i],h:160})}</div>
   <div class="card"><h4>1-year price targets</h4>${bars({labels:['Min target','Mean target','Max target','RTR base value','DCF @ consensus'],values:[k.min_target,k.mean_target,k.max_target,v.scenarios?.base?.value_per_share??v.base,k.value_at_consensus_growth],
    ref:px,refLabel:'price '+fm(px),color:(x,i)=>i<3?'#2ec4c4':'#4f9dff',h:190})}<p class="mut">Max targets of exactly 446.25 appear for several tickers in the source; treat max targets with caution.</p></div></div>`}
function fo(c){const f=c.forensics||{};
  return `<div class="card" style="margin-top:10px"><h4>Financial quality: <span class="${f.status}">${(f.status||'').toUpperCase()}</span></h4><p class="mut">${esc(f.note||'')}</p>
  <table class="fin"><tr><th>Model</th><th>Value</th><th>Reading</th><th>Basis</th></tr>${(f.scores||[]).map(s=>`<tr><td>${esc(s.name)}</td><td>${s.applicable?fm(s.value,2):'n/a'}</td><td style="text-align:left">${esc(s.applicable?s.reading:'not applicable')}</td><td style="text-align:left" class="mut">${esc(s.reason)}</td></tr>`).join('')}</table>
  ${(f.flags||[]).length?'<h4 style="margin-top:10px">Flags</h4><ul>'+f.flags.map(x=>`<li class="amber">${esc(x)}</li>`).join('')+'</ul>':''}
  <h4 style="margin-top:10px">Data quality</h4><ul>${(c.dq?.issues||[]).map(i=>`<li class="${i.severity==='error'?'neg':'amber'}">[${esc(i.severity)}] ${esc(i.check)}: ${esc(i.detail)} ${i.period_end?'('+i.period_end+')':''}</li>`).join('')||'<li class="pos">No issues.</li>'}</ul></div>`}
window.addEventListener('hashchange',()=>{const t=location.hash.slice(1).toUpperCase();if(t!==(cur||''))go(t||null)});
{const h=location.hash.slice(1).toUpperCase();go(D.companies.some(c=>c.ticker===h)?h:(h==='HOME'||!D.companies.length?null:D.companies[0].ticker));}
</script></body></html>"""
