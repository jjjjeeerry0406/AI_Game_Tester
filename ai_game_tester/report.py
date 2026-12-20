"""產生一次測試（可能多台、多規格）的 HTML 報告：規格比較表、效能圖、bug 清單。

圖表規則：FPS／CPU／記憶體單位不同 → 分成三張小圖（不用雙 Y 軸）；
每台模擬器一條線，顏色依固定順序指派（不循環）；滑鼠移上去顯示十字線與各線數值。
"""
from __future__ import annotations

import csv
import html
import json
import time
from pathlib import Path

from .bugs import CATEGORY_ZH, SEVERITY_ZH, SEVERITIES, signature
from .knowledge import SCOPE_ZH, GameKnowledge

# 參考色盤（已驗證色盲友善）的前 8 個分類色：淺色 / 深色
SERIES_LIGHT = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
SERIES_DARK = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"]


def _load_instance(d: Path) -> dict | None:
    try:
        summary = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        bugs = json.loads((d / "bugs.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        bugs = []
    series = []
    try:
        with open(d / "metrics.csv", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                series.append({"t": float(r["t"]), "fps": float(r["fps"]), "cpu": float(r["cpu_app"]),
                               "mem": float(r["mem_mb"]), "run": r["running"] == "True"})
    except (OSError, ValueError, KeyError):
        pass
    # 每 5 秒取一點，報告不要太大
    thin, last = [], -99.0
    for p in series:
        if p["t"] - last >= 5:
            thin.append(p)
            last = p["t"]
    return {"dir": d, "summary": summary, "bugs": bugs, "series": thin}


def verdict(m: dict, bugs: list[dict]) -> tuple[str, str]:
    """(狀態, 說明)：good / warning / critical。"""
    crit = sum(1 for b in bugs if b["severity"] == "critical")
    fps = m.get("fps_avg", 0)
    low = m.get("fps_1pct_low", fps)
    if crit or (fps and fps < 20):
        return "critical", "不通過"
    if (fps and fps < 30) or (low and low < 15) or any(b["severity"] == "major" for b in bugs):
        return "warning", "需注意"
    if not fps:
        return "warning", "無資料"
    return "good", "通過"


def _chart(insts: list[dict], key: str, title: str, unit: str) -> str:
    return (f'<figure class="chart" data-key="{key}" data-unit="{html.escape(unit)}">'
            f'<figcaption>{html.escape(title)}</figcaption><svg role="img" aria-label="{html.escape(title)}"></svg>'
            f'<div class="tip" hidden></div></figure>')


def _regression_cell(reg: dict) -> str:
    """和上次同規格測試的比較：變差的指標標示出來，沒有變差就寫持平。"""
    if not reg or not reg.get("changes"):
        return "<span class='sub'>第一次測試</span>"
    bad = [c for c in reg["changes"] if c["regressed"]]
    if not bad:
        return "<span class='status good'>✔ 沒有變差</span>"
    items = "<br>".join(f"{html.escape(c['label'])} {c['before']} → {c['after']}（{c['change']:+g}%）" for c in bad)
    return f"<span class='status warning'>▲ 變差</span><div class='sub'>{items}</div>"


def _knowledge_section(kn: GameKnowledge | None) -> str:
    """AI 學到的東西與功能覆蓋率（跨測試累積）。"""
    if kn is None or not (kn.data["features"] or any(kn.data["notes"].values())):
        return ""
    e = html.escape
    feats = sorted(kn.data["features"].items(), key=lambda kv: -kv[1]["total"])
    tested = sum(1 for _, f in feats if f["total"])
    rows = "".join(
        f"<tr><td>{e(n)}</td><td class='num'>{f['total']}</td>"
        f"<td>{e('、'.join(f'{p} {c}' for p, c in f['tested'].items()) or '尚未測試')}</td>"
        f"<td class='sub'>{e(f.get('how_to_reach', ''))}</td></tr>" for n, f in feats[:60])
    notes = sum(len(v) for v in kn.data["notes"].values())
    md = (kn.folder / "knowledge.md").resolve()
    return (f"<h2>遊戲知識庫與功能覆蓋率</h2><div class='card'>"
            f"<div class='sub'>AI 已學到 {notes} 條操作／畫面／功能入口筆記；已知功能 {len(feats)} 個，"
            f"其中 {tested} 個測試過。累積多次測試，完整內容見 <a href='{e(md.as_uri())}'>knowledge.md</a>。</div>"
            f"<table><thead><tr><th>功能</th><th class='num'>測試步數</th><th>各規格</th><th>怎麼進去</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></div>")


def build(run_dir: Path, knowledge: GameKnowledge | None = None) -> Path:
    run_dir = Path(run_dir)
    insts = [x for x in (_load_instance(d) for d in sorted(run_dir.iterdir()) if d.is_dir()) if x]
    if knowledge is None and insts:   # 單獨重新產生報告時，從快取讀知識庫
        s0 = insts[0]["summary"]
        knowledge = GameKnowledge(s0.get("package", ""), s0.get("target", ""), s0.get("game", ""))
    e = html.escape
    rows, cards, legend = [], [], []
    chart_data = []
    for i, inst in enumerate(insts):
        s, m, bugs = inst["summary"], inst["summary"].get("metrics", {}), inst["bugs"]
        prof = s.get("profile") or {}
        label = f"{s['instance']} · {prof.get('name', '預設')}"
        status, vtext = verdict(m, bugs)
        icon = {"good": "✔", "warning": "▲", "critical": "✖"}[status]
        sev = {k: sum(1 for b in bugs if b["severity"] == k) for k in SEVERITIES}
        rows.append(
            f"<tr><td><span class='sw' style='--c:var(--series-{i % 8 + 1})'></span>{e(label)}"
            f"<div class='sub'>{e(prof.get('model', ''))}</div></td>"
            f"<td class='num'>{m.get('fps_avg', '–')}</td><td class='num'>{m.get('fps_1pct_low', '–')}</td>"
            f"<td class='num'>{m.get('fps_p5', '–')}</td><td class='num'>{m.get('jank_total', '–')}</td>"
            f"<td class='num'>{m.get('cpu_app_avg', '–')}</td><td class='num'>{m.get('mem_peak_mb', '–')}</td>"
            f"<td class='num'>{s.get('restarts', 0)}</td>"
            f"<td class='num'>{sev['critical']} / {sev['major']} / {sev['minor'] + sev['info']}</td>"
            f"<td><span class='status {status}'>{icon} {vtext}</span></td>"
            f"<td>{_regression_cell(s.get('regression') or {})}</td></tr>")
        chart_data.append({"label": label, "slot": i % 8 + 1, "points": inst["series"]})
        rel = inst["dir"].name
        for b in sorted(bugs, key=lambda b: (SEVERITIES.index(b["severity"]), b["id"])):
            img = (f"<a href='{e(rel + '/' + b['screenshot'])}'><img loading='lazy' src='{e(rel + '/' + b['screenshot'])}' alt='{e(b['id'])} 截圖'></a>"
                   if b.get("screenshot") else "")
            steps = "".join(f"<li>{e(x)}</li>" for x in b.get("repro_steps", []))
            logl = f" · <a href='{e(rel + '/' + b['log_file'])}'>log</a>" if b.get("log_file") else ""
            scope = ""
            if knowledge is not None and signature(b["category"], b["title"]) in knowledge.data["bugs"]:
                sc = knowledge.scope(signature(b["category"], b["title"]))
                scope = f"<div class='scope scope-{sc}'>影響範圍：{e(SCOPE_ZH[sc])}</div>"
            cards.append(
                f"<article class='bug sev-{b['severity']}'>{img}<div>"
                f"<h3><span class='badge {b['severity']}'>{SEVERITY_ZH.get(b['severity'], b['severity'])}</span> "
                f"{e(b['title'])}</h3>"
                f"<div class='meta'>{e(b['id'])} · {CATEGORY_ZH.get(b['category'], b['category'])} · {e(label)} · "
                f"出現 {b.get('occurrences', 1)} 次 · {'Claude 判斷' if b.get('source') == 'ai' else '自動偵測'}{logl}</div>"
                f"{scope}<p>{e(b['description'])}</p>{'<ol>' + steps + '</ol>' if steps else ''}</div></article>")
    if len(insts) >= 2:
        legend = [f"<span><span class='sw' style='--c:var(--series-{c['slot']})'></span>{e(c['label'])}</span>"
                  for c in chart_data]
    first = insts[0]["summary"] if insts else {}
    total_cost = sum((x["summary"].get("claude") or {}).get("cost_usd", 0) for x in insts)
    total_tokens = sum((x["summary"].get("tokens") or {}).get("total", 0) for x in insts)
    total_calls = sum((x["summary"].get("tokens") or {}).get("calls", 0) for x in insts)
    css_vars_light = "".join(f"--series-{i + 1}:{c};" for i, c in enumerate(SERIES_LIGHT))
    css_vars_dark = "".join(f"--series-{i + 1}:{c};" for i, c in enumerate(SERIES_DARK))
    page = f"""<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>遊戲測試報告 · {e(first.get('game', ''))} · {e(run_dir.name)}</title>
<style>
.viz-root{{color-scheme:light;--surface-1:#fff;--surface-2:#f6f6f4;--text-primary:#191919;--text-secondary:#666;
 --grid:#e4e4e4;--good:#008a17;--warning:#b77d00;--critical:#d03b3c;{css_vars_light}}}
@media (prefers-color-scheme:dark){{.viz-root{{color-scheme:dark;--surface-1:#191919;--surface-2:#222;--text-primary:#efefef;
 --text-secondary:#9c9c9c;--grid:#333;--good:#0aac23;--warning:#d28e05;--critical:#eb6263;{css_vars_dark}}}}}
body{{margin:0;font:15px/1.55 "Microsoft JhengHei UI","Noto Sans TC",system-ui,sans-serif}}
.viz-root{{background:var(--surface-2);color:var(--text-primary);min-height:100vh;padding:28px clamp(16px,4vw,48px)}}
h1{{font-size:24px;margin:0 0 4px}} h2{{font-size:18px;margin:32px 0 12px}}
.sub,.meta,figcaption{{color:var(--text-secondary);font-size:13px}}
.card{{background:var(--surface-1);border-radius:10px;padding:16px 18px;overflow-x:auto}}
table{{border-collapse:collapse;width:100%;font-size:14px}} th,td{{padding:8px 10px;border-bottom:1px solid var(--grid);text-align:left;vertical-align:top}}
th{{color:var(--text-secondary);font-weight:600;font-size:12.5px}} td.num,th.num{{text-align:right;font-variant-numeric:tabular-nums}}
.sw{{display:inline-block;width:10px;height:10px;border-radius:3px;background:var(--c);margin-right:7px;vertical-align:baseline}}
.status{{font-weight:600}} .status.good{{color:var(--good)}} .status.warning{{color:var(--warning)}} .status.critical{{color:var(--critical)}}
.charts{{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:14px}}
.chart{{margin:0;background:var(--surface-1);border-radius:10px;padding:12px 14px;position:relative}}
.chart svg{{width:100%;height:200px;display:block}}
.tip{{position:absolute;pointer-events:none;background:var(--surface-1);border:1px solid var(--grid);border-radius:6px;
 padding:6px 9px;font-size:12.5px;box-shadow:0 2px 8px rgba(0,0,0,.15);white-space:nowrap}}
.legend{{display:flex;flex-wrap:wrap;gap:6px 18px;font-size:13px;margin:0 0 10px}}
.bug{{display:grid;grid-template-columns:150px 1fr;gap:16px;background:var(--surface-1);border-radius:10px;padding:14px;margin-bottom:12px}}
.bug img{{width:150px;border-radius:6px;display:block}} .bug h3{{margin:0 0 4px;font-size:15.5px}} .bug p{{margin:8px 0}}
.bug ol{{margin:4px 0 0;padding-left:22px;font-size:13.5px;color:var(--text-secondary)}}
.badge{{font-size:12px;padding:1px 7px;border-radius:4px;border:1px solid currentColor;margin-right:4px}}
.badge.critical{{color:var(--critical)}} .badge.major{{color:var(--warning)}} .badge.minor,.badge.info{{color:var(--text-secondary)}}
a{{color:var(--series-1)}} .note{{font-size:13px;color:var(--text-secondary);margin-top:8px}}
.scope{{font-size:13px;font-weight:600;margin-top:6px}} .scope-all{{color:var(--critical)}} .scope-spec{{color:var(--warning)}}
.scope-single,.scope-unreproduced{{color:var(--text-secondary)}}
@media (max-width:600px){{.bug{{grid-template-columns:1fr}}}}
</style></head>
<body><div class="viz-root">
<h1>遊戲效能與 Bug 測試報告</h1>
<div class="sub">{e(first.get('game', ''))}{(' · 目標 ' + e(first.get('target'))) if first.get('target') else ''} ·
 {e(time.strftime('%Y-%m-%d %H:%M', time.localtime(first.get('started', time.time()))))} ·
 {len(insts)} 台模擬器 · 模式 {e(first.get('mode', ''))}{f' · Claude {total_calls:,} 次呼叫、{total_tokens:,} tokens' if total_tokens else ''}{f' · 依 API 定價約 US${total_cost:.2f}' if total_cost else ''}</div>

<h2>規格比較</h2>
<div class="card"><table>
<thead><tr><th>模擬器 · 規格</th><th class="num">平均 FPS</th><th class="num">1% Low</th><th class="num">P5 FPS</th>
<th class="num">卡頓畫格</th><th class="num">CPU %</th><th class="num">記憶體峰值 MB</th><th class="num">重開次數</th>
<th class="num">問題 嚴重/重大/其他</th><th>結果</th><th>和上次同規格比較</th></tr></thead>
<tbody>{''.join(rows) or '<tr><td colspan=11>沒有資料</td></tr>'}</tbody></table>
<div class="note">CPU % 以模擬器全部核心合計為 100%。1% Low ＝ 最慢 1% 畫格換算的 FPS。模擬器的單核速度等於主機 CPU，
低階規格的結果偏樂觀，請以實機複驗嚴重問題。</div></div>

<h2>效能曲線</h2>
<div class="legend">{''.join(legend)}</div>
<div class="charts">{_chart(insts, 'fps', 'FPS', 'fps')}{_chart(insts, 'cpu', '遊戲 CPU %', '%')}{_chart(insts, 'mem', '記憶體 MB', 'MB')}</div>

<h2>問題清單（{sum(len(x['bugs']) for x in insts)}）</h2>
{''.join(cards) or '<div class="card">沒有發現問題。</div>'}
{_knowledge_section(knowledge)}
</div>
<script>
const DATA = {json.dumps(chart_data, ensure_ascii=False)};
function draw(fig) {{
  const key = fig.dataset.key, unit = fig.dataset.unit, svg = fig.querySelector('svg'), tip = fig.querySelector('.tip');
  const W = svg.clientWidth || 400, H = 200, L = 40, R = 10, T = 8, B = 22;
  const all = DATA.flatMap(s => s.points.filter(p => p.run));
  if (!all.length) {{ svg.innerHTML = '<text x="10" y="20" fill="currentColor" font-size="13">沒有資料</text>'; return; }}
  const tmax = Math.max(...all.map(p => p.t)) || 1, vmax = Math.max(...all.map(p => p[key])) * 1.1 || 1;
  const x = t => L + (W - L - R) * t / tmax, y = v => T + (H - T - B) * (1 - v / vmax);
  let g = '';
  for (let i = 0; i <= 4; i++) {{ const v = vmax * i / 4, yy = y(v);
    g += `<line x1="${{L}}" x2="${{W - R}}" y1="${{yy}}" y2="${{yy}}" stroke="var(--grid)"/>` +
         `<text x="${{L - 6}}" y="${{yy + 4}}" text-anchor="end" font-size="11" fill="var(--text-secondary)">${{vmax < 10 ? v.toFixed(1) : Math.round(v)}}</text>`; }}
  for (let i = 0; i <= 4; i++) {{ const t = tmax * i / 4;
    g += `<text x="${{x(t)}}" y="${{H - 6}}" text-anchor="${{i == 0 ? 'start' : i == 4 ? 'end' : 'middle'}}" font-size="11" fill="var(--text-secondary)">${{(t / 60).toFixed(1)}} 分</text>`; }}
  for (const s of DATA) {{
    const pts = s.points.filter(p => p.run).map(p => `${{x(p.t).toFixed(1)}},${{y(p[key]).toFixed(1)}}`).join(' ');
    g += `<polyline points="${{pts}}" fill="none" stroke="var(--series-${{s.slot}})" stroke-width="2" stroke-linejoin="round"/>`;
  }}
  g += `<line class="xh" y1="${{T}}" y2="${{H - B}}" stroke="var(--text-secondary)" stroke-dasharray="3 3" visibility="hidden"/>`;
  g += `<rect x="${{L}}" y="${{T}}" width="${{W - L - R}}" height="${{H - T - B}}" fill="transparent"/>`;
  svg.setAttribute('viewBox', `0 0 ${{W}} ${{H}}`); svg.innerHTML = g;
  const xh = svg.querySelector('.xh');
  svg.onmousemove = ev => {{
    const r = svg.getBoundingClientRect(), px = (ev.clientX - r.left) * W / r.width;
    const t = Math.max(0, Math.min(tmax, (px - L) / (W - L - R) * tmax));
    xh.setAttribute('x1', x(t)); xh.setAttribute('x2', x(t)); xh.setAttribute('visibility', 'visible');
    let rows = `<b>${{(t / 60).toFixed(1)}} 分</b>`;
    for (const s of DATA) {{
      let best = null; for (const p of s.points) if (p.run && (!best || Math.abs(p.t - t) < Math.abs(best.t - t))) best = p;
      if (best) rows += `<br><span class="sw" style="--c:var(--series-${{s.slot}})"></span>${{s.label}}：${{best[key]}} ${{unit}}`;
    }}
    tip.innerHTML = rows; tip.hidden = false;
    tip.style.left = Math.min(ev.clientX - fig.getBoundingClientRect().left + 12, fig.clientWidth - tip.offsetWidth - 4) + 'px';
    tip.style.top = '36px';
  }};
  svg.onmouseleave = () => {{ tip.hidden = true; xh.setAttribute('visibility', 'hidden'); }};
}}
const figs = document.querySelectorAll('.chart'); figs.forEach(draw);
addEventListener('resize', () => figs.forEach(draw));
</script></body></html>"""
    out = run_dir / "report.html"
    out.write_text(page, encoding="utf-8")
    return out
