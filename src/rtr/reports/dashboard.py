"""Self-contained HTML dashboard: one page with the summary table, a price chart and the full
research report per company, plus the paper account. Opens in any browser, no server needed.
Every number comes from the same analysis run as the Markdown reports.
"""
from __future__ import annotations

import html
import re
from datetime import date

from rtr import __version__
from rtr.core.provenance import utcnow
from rtr.reports.company_report import render


def _pct(x):
    return "–" if x is None else f"{x*100:+.1f}%"


def _num(x, d=2):
    return "–" if x is None else f"{x:,.{d}f}"


def _cls(x):
    return "" if x is None else ("pos" if x > 0 else "neg")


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
            h = "<table>"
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


def sparkline(closes: list[float], dates: list[str], w=520, h=120) -> str:
    if len(closes) < 2:
        return "<p class='muted'>No price history.</p>"
    lo, hi = min(closes), max(closes)
    span = (hi - lo) or 1
    pts = " ".join(f"{i*(w-10)/(len(closes)-1)+5:.1f},{h-8-(c-lo)/span*(h-24):.1f}" for i, c in enumerate(closes))
    chg = closes[-1] / closes[0] - 1
    return (f"<svg viewBox='0 0 {w} {h}' class='spark'><polyline points='{pts}' fill='none' stroke='currentColor' stroke-width='1.6'/>"
            f"<text x='5' y='12'>{dates[0]}  {closes[0]:,.2f}</text>"
            f"<text x='{w-5}' y='12' text-anchor='end'>{dates[-1]}  {closes[-1]:,.2f} ({chg*100:+.1f}%)</text></svg>")


def build(results: list[dict], prices: dict[str, tuple[list[float], list[str]]], sources: dict[str, list[str]],
          paper: dict | None = None) -> str:
    rows = []
    for r in results:
        t = r.get("ticker")
        mk, v, c = r.get("market") or {}, r.get("valuation") or {}, r.get("consensus") or {}
        price = mk.get("price")
        if "scenarios" in v:
            base = v["scenarios"]["base"]["value_per_share"]
            cons_, opt = v["scenarios"]["conservative"]["value_per_share"], v["scenarios"]["optimistic"]["value_per_share"]
            method = "DCF"
        else:
            base, cons_, opt = v.get("base"), None, None
            method = "Residual income" if base else "–"
        up = base / price - 1 if (base and price) else None
        tgt = c.get("mean_target")
        rows.append(f"""<tr onclick="show('{t}')">
<td><b>{t}</b><br><span class='muted'>{html.escape((r.get('name') or '')[:28])}</span></td>
<td>{_num(price)}<br><span class='muted'>{mk.get('price_date') or ''}</span></td>
<td>{_num(cons_)} / <b>{_num(base)}</b> / {_num(opt)}<br><span class='muted'>{method}</span></td>
<td class='{_cls(up)}'>{_pct(up)}</td>
<td>{_num(c.get('value_at_consensus_growth'))}</td>
<td>{_pct((c.get('model_growth')))} / {_pct(c.get('revenue_cagr'))} / {_pct(c.get('implied_growth'))}</td>
<td>{_num(tgt)}<br><span class='muted {_cls(c.get('target_upside'))}'>{_pct(c.get('target_upside'))}</span></td>
<td><span class='badge {r['data_quality']['status']}'>{r['data_quality']['status']}</span></td>
<td><span class='badge {(r.get('forensics') or {}).get('status','')}'>{(r.get('forensics') or {}).get('status','–')}</span></td>
</tr>""")
    details = []
    for r in results:
        t = r.get("ticker")
        cl, dt = prices.get(t, ([], []))
        details.append(f"<section id='d-{t}' class='detail'><h2>{html.escape(r.get('name') or '')} ({t})</h2>"
                       f"{sparkline(cl, dt)}{md_to_html(render(r, sources.get(t, [])))}</section>")
    paper_html = ""
    if paper:
        hold = "".join(f"<tr><td>{k}</td><td>{_num(h.get('qty'),0)}</td><td>{_num(h.get('avg_cost_eur'))}</td></tr>"
                       for k, h in (paper.get("holdings") or {}).items()) or "<tr><td colspan=3 class='muted'>No positions yet.</td></tr>"
        paper_html = (f"<h2>Paper account (simulated, EUR)</h2><p>Cash: <b>{_num(paper.get('cash'))}</b> EUR. "
                      "Simulated only, not connected to any broker.</p><table><tr><th>Ticker</th><th>Shares</th><th>Avg cost EUR</th></tr>"
                      f"{hold}</table>")
    first = results[0]["ticker"] if results else ""
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>RTR dashboard</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{{--bg:#fbfbfa;--fg:#1d1d1b;--mut:#76746e;--line:#e4e2dc;--pos:#1f7a4d;--neg:#b3362f;--amb:#a86b00;--acc:#2a5bd7}}
@media (prefers-color-scheme:dark){{:root{{--bg:#161615;--fg:#ecebe6;--mut:#9a988f;--line:#2e2d2a;--pos:#5cc48d;--neg:#ef7a70;--amb:#e0a640;--acc:#7da2ff}}}}
body{{margin:0;font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;background:var(--bg);color:var(--fg)}}
main{{max-width:1200px;margin:0 auto;padding:24px}} h1{{font-size:22px;margin:0 0 4px}} h2{{font-size:18px;margin:28px 0 8px}}
h3{{font-size:15px;margin:22px 0 6px;border-bottom:1px solid var(--line);padding-bottom:4px}}
table{{border-collapse:collapse;width:100%;margin:6px 0;font-variant-numeric:tabular-nums}}
th,td{{text-align:right;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}} th:first-child,td:first-child{{text-align:left}}
th{{font-weight:600;color:var(--mut);font-size:12px}} #summary tr{{cursor:pointer}} #summary tr:hover td{{background:color-mix(in srgb,var(--acc) 8%,transparent)}}
#summary tr.sel td{{background:color-mix(in srgb,var(--acc) 14%,transparent)}}
.muted{{color:var(--mut);font-size:12px}} .pos{{color:var(--pos)}} .neg{{color:var(--neg)}} .note{{color:var(--mut)}}
.badge{{padding:1px 7px;border:1px solid currentColor;font-size:12px}} .ok,.green{{color:var(--pos)}} .amber,.warning{{color:var(--amb)}} .error,.red,.insufficient_data{{color:var(--neg)}}
.detail{{display:none}} .detail.on{{display:block}} .spark{{width:100%;max-width:620px;color:var(--acc);font-size:11px;fill:var(--mut)}}
code{{font-size:12px}} ul{{padding-left:18px}}
</style></head><body><main>
<h1>RTR research dashboard</h1>
<p class="muted">Generated {utcnow().strftime('%Y-%m-%d %H:%M UTC')} · RTR {__version__} · as of {date.today().isoformat()}.
Research output, not investment advice. Values marked ESTIMATE are model outputs from stated assumptions.</p>
<table id="summary"><tr><th>Company</th><th>Price</th><th>Value / share<br>cons. / base / opt.</th><th>Base vs price</th>
<th>Value at consensus growth</th><th>Revenue growth<br>model / consensus / priced in</th><th>Analyst mean target</th><th>Data quality</th><th>Forensics</th></tr>
{''.join(rows)}</table>
<p class="muted">Click a row for the full report. Consensus and targets: Capital Fluere browser capture (secondary source).</p>
{''.join(details)}
{paper_html}
</main><script>
function show(t){{document.querySelectorAll('.detail').forEach(e=>e.classList.toggle('on',e.id==='d-'+t));
document.querySelectorAll('#summary tr').forEach(e=>e.classList.toggle('sel',(e.getAttribute('onclick')||'').includes("'"+t+"'")));}}
show('{first}');
</script></body></html>"""
