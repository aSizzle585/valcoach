"""Renders a self-contained local HTML report from packet.json, media.json and report.json."""

from __future__ import annotations

import html
import json
from pathlib import Path

CSS = """
:root { color-scheme: dark; --bg:#0f1115; --card:#181b22; --muted:#9aa3b2; --text:#e8ebf0; --accent:#ff4655; --line:#2a2f3a; }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--text); font:15px/1.55 system-ui, -apple-system, Segoe UI, sans-serif; }
main { max-width: 1040px; margin: 0 auto; padding: 32px 20px 64px; }
h1 { font-size: 26px; margin: 0 0 4px; }
h2 { font-size: 18px; margin: 32px 0 12px; }
h3 { font-size: 16px; margin: 0 0 8px; }
.muted { color: var(--muted); }
.card { background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 18px; margin: 12px 0; }
.focus { border-left: 4px solid var(--accent); }
.tag { display:inline-block; font-size:12px; padding:2px 8px; border-radius:999px; background:#262b36; color:var(--muted); margin:0 6px 6px 0; }
.grid { display:grid; grid-template-columns: 1fr 1fr; gap: 16px; }
@media (max-width: 800px) { .grid { grid-template-columns: 1fr; } }
video { width:100%; border-radius:8px; background:#000; }
.frames { display:flex; gap:6px; overflow-x:auto; margin-top:8px; }
.frames figure { margin:0; flex:0 0 160px; }
.frames img { width:160px; border-radius:6px; display:block; }
.frames figcaption { font-size:12px; color:var(--muted); text-align:center; }
dl { margin:0; } dt { font-weight:600; margin-top:8px; } dd { margin:2px 0 0; }
details pre { white-space: pre-wrap; font-size: 12.5px; color: var(--muted); }
ul { margin: 6px 0; padding-left: 20px; }
"""


def _e(s) -> str:
    return html.escape(str(s if s is not None else ""))


def render_report(match_dir: Path) -> Path:
    packet = json.loads((match_dir / "packet.json").read_text(encoding="utf-8"))
    media_p = match_dir / "media.json"
    media = json.loads(media_p.read_text(encoding="utf-8")) if media_p.exists() else {}
    report_p = match_dir / "report.json"
    report = json.loads(report_p.read_text(encoding="utf-8")) if report_p.exists() else None

    m = packet["match"]
    coaching_by_round = {r["round"]: r for r in (report or {}).get("rounds", [])}
    out: list[str] = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        f"<title>ValCoach – {_e(m['map'])} {_e(m['result'])}</title><style>{CSS}</style></head><body><main>",
        f"<h1>{_e(m['map'])} · {_e(m['result'])}</h1>",
        f"<div class='muted'>{_e(m['your_agent'])} · {_e(m['mode'])} · K/D/A {_e(m['your_kda'])} · ADR {_e(m['your_adr'])}</div>",
    ]

    if report:
        out += [
            f"<div class='card focus'><h3>Focus for your next match</h3>{_e(report['focus_for_next_match'])}</div>",
            f"<div class='card'>{_e(report['match_summary'])}</div>",
            "<h2>Top habits</h2>",
        ]
        for h in report["top_habits"]:
            rounds = ", ".join(f"R{n}" for n in h["evidence_rounds"])
            out.append(
                f"<div class='card'><h3>{_e(h['habit'])}</h3><span class='tag'>{_e(rounds)}</span>"
                f"<dl><dt>Fix</dt><dd>{_e(h['fix'])}</dd><dt>Drill</dt><dd>{_e(h['drill'])}</dd></dl></div>"
            )
        out.append(f"<h2>Economy</h2><div class='card'>{_e(report['economy_review'])}</div>")
    else:
        out.append("<div class='card muted'>No coaching yet. Run <code>python -m valcoach analyze</code> without --dry-run.</div>")

    out.append("<h2>Flagged rounds</h2>")
    for fr in packet["flagged_rounds"]:
        n = fr["round"]
        rm = media.get(str(n - 1), {})
        c = coaching_by_round.get(n)
        tags = "".join(f"<span class='tag'>{_e(t)}</span>" for t in fr["detector_reasons"])
        left = ""
        if rm.get("clip"):
            left += f"<video controls preload='metadata' src='{_e(rm['clip'])}'></video>"
        if rm.get("frames"):
            figs = "".join(
                f"<figure><img src='{_e(f['path'])}' loading='lazy' alt=''><figcaption>{f['offset_s']:+g}s</figcaption></figure>"
                for f in rm["frames"]
            )
            left += f"<div class='frames'>{figs}</div>"
        if not left:
            left = "<div class='muted'>No video for this round.</div>"
        right = "<div class='muted'>Not coached yet.</div>"
        if c:
            right = (
                f"<span class='tag'>confidence: {_e(c['confidence'])}</span><dl>"
                f"<dt>What happened</dt><dd>{_e(c['what_happened'])}</dd>"
                f"<dt>Key mistake</dt><dd>{_e(c['key_mistake'])}</dd>"
                f"<dt>Why it matters</dt><dd>{_e(c['why_it_matters'])}</dd>"
                f"<dt>Do instead</dt><dd>{_e(c['do_instead'])}</dd>"
                f"<dt>Drill</dt><dd>{_e(c['drill'])}</dd></dl>"
            )
        timeline = "\n".join(fr["timeline"])
        out.append(
            f"<div class='card'><h3>Round {n} · {_e(fr['side'])} · {_e(fr['result'])}</h3>{tags}"
            f"<div class='grid'><div>{left}</div><div>{right}</div></div>"
            f"<details><summary class='muted'>Round timeline</summary><pre>{_e(timeline)}</pre></details></div>"
        )

    positives = (report or {}).get("positives") or packet.get("highlights") or []
    if positives:
        out.append("<h2>What went well</h2><div class='card'><ul>")
        out += [f"<li>{_e(p)}</li>" for p in positives]
        out.append("</ul></div>")

    out.append("<h2>All rounds</h2><div class='card'><pre style='white-space:pre-wrap;font-size:12.5px'>")
    out.append(_e("\n".join(packet["rounds_overview"])))
    out.append("</pre></div></main></body></html>")

    path = match_dir / "report.html"
    path.write_text("\n".join(out), encoding="utf-8")
    return path
