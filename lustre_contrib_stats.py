#!/usr/bin/env python3
"""Contributor statistics for a Lustre git tree.

Counts merged (non-merge) commits per author landed in a date range, works out
each author's organisation at chosen dates from the email domains they used,
and writes JSON, CSV and a self-contained HTML report with pie charts.

Standard library only. Example:

    ./lustre_contrib_stats.py --repo ~/lustre-release --since 2021-12-10 \
        --snapshot "End of 2024=2024-12-31" --out out/

See README.md for how affiliation is decided.
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import html
import json
import math
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OTHER = "Other organisations"
INDEP = "Independent / personal email"
NOTYET = "Not yet contributing"
REST = "Everyone else"

# Window around a snapshot date in which commits count as evidence of where a
# person worked then: 180 days before to 90 days after (patches are often
# written well before they land, and a move shows up as a change of email).
WIN_BEFORE = dt.timedelta(days=180)
WIN_AFTER = dt.timedelta(days=90)
RECENT_N = 10  # "most recent" affiliation = majority of a person's last N commits
RECENT_MAX_AGE = dt.timedelta(days=365)  # ...written within a year of their last one
NOTYET_AFTER = dt.timedelta(days=365)


# --------------------------------------------------------------------------
# Data collection

def git_log(repo: str, ref: str, since: str, until: str | None) -> str:
    cmd = ["git", "-C", repo, "log", ref, "--no-merges", f"--since={since}",
           "--format=@@%H|%aN|%ae|%aI|%cI", "--numstat"]
    if until:
        cmd.append(f"--until={until}")
    return subprocess.run(cmd, check=True, capture_output=True, text=True,
                          errors="replace").stdout


def parse_log(text: str, cfg: dict) -> list[dict]:
    merge = cfg.get("merge_names", {})
    excl = tuple(cfg.get("loc_exclude_prefixes", []))
    commits, cur = [], None
    for line in text.splitlines():
        if line.startswith("@@"):
            sha, name, email, adate, cdate = line[2:].split("|", 4)
            cur = dict(sha=sha, name=merge.get(name, name), email=email.lower(),
                       adate=adate[:10], cdate=cdate[:10],
                       added=0, deleted=0, loc=0, loc_raw=0)
            commits.append(cur)
        elif line.strip() and cur is not None:
            a, d, path = line.split("\t", 2)
            if a == "-":  # binary
                continue
            n = int(a) + int(d)
            cur["loc_raw"] += n
            if not path.startswith(excl):
                cur["loc"] += n
                cur["added"] += int(a)
                cur["deleted"] += int(d)
    return commits


# --------------------------------------------------------------------------
# Affiliation

def domain_org(email: str, cfg: dict) -> str | None:
    """Organisation for an email, or None when the domain is personal."""
    dom = email.rsplit("@", 1)[-1]
    for k, v in cfg["domains"].items():
        if dom == k or dom.endswith("." + k):
            return v
    if dom in cfg.get("personal_domains", []) or dom.endswith(".name"):
        return None
    # Unknown corporate/institutional domain: name it after the domain.
    parts = dom.split(".")
    base = parts[-2] if len(parts) >= 2 else dom
    return base.upper() if parts[-1] in ("gov", "edu") or len(base) <= 4 else base.capitalize()


def commit_org(c: dict, cfg: dict) -> str | None:
    rule = cfg.get("people", {}).get(c["name"])
    if rule:
        if "always" in rule:
            return rule["always"]
        for r in rule.get("ranges", []):
            if r.get("from", "0000") <= c["adate"] <= r.get("to", "9999"):
                return r["org"]
    return domain_org(c["email"], cfg)


def majority(evidence: list[tuple[dt.date, str]], target: dt.date | None) -> str:
    """Most common org; ties go to the one seen closest to target (or latest)."""
    cnt = collections.Counter(o for _, o in evidence)
    top = max(cnt.values())
    cands = {o for o in cnt if cnt[o] == top}
    if len(cands) == 1:
        return cands.pop()
    key = (lambda e: -abs((e[0] - target).days)) if target else (lambda e: e[0])
    return max((e for e in evidence if e[1] in cands), key=key)[1]


def affiliation_at(events: list[tuple[dt.date, str | None]], t: dt.date) -> str:
    lo, hi = t - WIN_BEFORE, t + WIN_AFTER
    inwin = [(d, o) for d, o in events if lo <= d <= hi]
    known = [(d, o) for d, o in inwin if o]
    if known:
        return majority(known, t)
    if inwin:
        return INDEP
    before = [o for d, o in events if d < lo and o]
    if before:
        return before[-1]
    # First patch lands after the window: if within a year, they were very
    # likely already there (patches take months to land); otherwise not yet.
    if events[0][0] > t + NOTYET_AFTER:
        return NOTYET
    later = [o for d, o in events if o]
    return later[0] if later else INDEP


def affiliation_recent(events: list[tuple[dt.date, str | None]]) -> str:
    cutoff = events[-1][0] - RECENT_MAX_AGE
    last = [(d, o) for d, o in events[-RECENT_N:] if d >= cutoff]
    known = [(d, o) for d, o in last if o]
    return majority(known, None) if known else INDEP


def build_people(commits: list[dict], cfg: dict,
                 snapshots: list[tuple[str, dt.date]]) -> list[dict]:
    by = collections.defaultdict(list)
    for c in commits:
        by[c["name"]].append(c)
    people = []
    for name, cs in by.items():
        cs.sort(key=lambda c: c["adate"])
        ev = [(dt.date.fromisoformat(c["adate"]), commit_org(c, cfg)) for c in cs]
        p = dict(name=name, patches=len(cs),
                 loc=sum(c["loc"] for c in cs), added=sum(c["added"] for c in cs),
                 deleted=sum(c["deleted"] for c in cs),
                 loc_raw=sum(c["loc_raw"] for c in cs),
                 first=cs[0]["adate"], last=cs[-1]["adate"],
                 emails=sorted({c["email"] for c in cs}), aff={})
        for label, t in snapshots:
            p["aff"][label] = affiliation_at(ev, t)
        now = cfg.get("people", {}).get(name, {}).get("now")
        p["aff"]["Most recent"] = now or affiliation_recent(ev)
        people.append(p)
    people.sort(key=lambda p: (-p["patches"], p["name"]))
    return people


# --------------------------------------------------------------------------
# Reporting

def org_shares(people: list[dict], label: str) -> collections.Counter:
    c = collections.Counter()
    for p in people:
        c[p["aff"][label]] += p["patches"]
    return c


def chart_group(org: str, cfg: dict) -> str:
    if org in cfg["chart_orgs"] or org in (INDEP, NOTYET):
        return org
    return OTHER


def write_csv(path: str, people: list[dict], labels: list[str], key: str, n: int):
    rows = sorted(people, key=lambda p: -p[key])[:n]
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["rank", "name", "patches", "lines_changed", "lines_added",
                    "first_commit", "last_commit"] + labels)
        for i, p in enumerate(rows, 1):
            w.writerow([i, p["name"], p["patches"], p["loc"], p["added"],
                        p["first"], p["last"]] + [p["aff"][l] for l in labels])


def print_summary(people, labels, top):
    total = sum(p["patches"] for p in people)
    print(f"{total} patches from {len(people)} people\n")
    w = max(len(l) for l in labels)
    print(f"{'#':>3} {'name':24} {'patches':>7}  " + "  ".join(f"{l[:22]:22}" for l in labels))
    for i, p in enumerate(people[:top], 1):
        print(f"{i:3} {p['name'][:24]:24} {p['patches']:7}  " +
              "  ".join(f"{p['aff'][l][:22]:22}" for l in labels))
    print()
    for l in labels:
        sh = org_shares(people, l)
        print(f"{l:{w}}: " + ", ".join(f"{o} {100*v/total:.0f}%" for o, v in sh.most_common(8)))


# ---- HTML ----------------------------------------------------------------

CSS = """
:root{--surface:#ffffff;--surface-2:#f6f6f4;--text:#191919;--text-2:#666666;--rule:#e2e2e2;
--s1:#257de0;--s2:#f47230;--s3:#00b894;--s4:#f2a600;--s5:#ee7fac;--s6:#008a17;--s7:#6a4ce2;--s8:#ec4647;
--other:#8f8f8f;--indep:#c4c4c4;--notyet:#e9e9e9;--hatch:#b0b0b0;color-scheme:light}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--surface:#191919;--surface-2:#222222;--text:#efefef;--text-2:#9c9c9c;--rule:#333333;
--s1:#338ced;--s2:#e76624;--s3:#00a888;--s4:#d28e05;--s5:#e24d8b;--s6:#0aac23;--s7:#9887ef;--s8:#eb6263;
--other:#7a7a7a;--indep:#4d4d4d;--notyet:#2b2b2b;--hatch:#555555;color-scheme:dark}}
:root[data-theme="dark"]{--surface:#191919;--surface-2:#222222;--text:#efefef;--text-2:#9c9c9c;--rule:#333333;
--s1:#338ced;--s2:#e76624;--s3:#00a888;--s4:#d28e05;--s5:#e24d8b;--s6:#0aac23;--s7:#9887ef;--s8:#eb6263;
--other:#7a7a7a;--indep:#4d4d4d;--notyet:#2b2b2b;--hatch:#555555;color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;background:var(--surface);color:var(--text);font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
main{max-width:1100px;margin:0 auto;padding:32px 16px 64px}
h1{font-size:28px;line-height:1.2;margin:0 0 8px}
h2{font-size:20px;margin:48px 0 6px}
h3{font-size:15px;margin:0 0 8px}
p{max-width:72ch}
.sub{color:var(--text-2);margin:0 0 20px}
.lede p{font-size:16px}
.pies{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:24px;margin-top:16px}
.card{background:var(--surface-2);border-radius:10px;padding:16px}
.card .when{color:var(--text-2);font-size:13px;margin:-6px 0 8px}
svg.pie{display:block;width:100%;max-width:240px;margin:0 auto 10px;height:auto}
svg.pie path{stroke:var(--surface-2);stroke-width:2;cursor:default}
svg.pie path:hover{opacity:.82}
ul.leg{list-style:none;padding:0;margin:0;font-size:13px}
ul.leg li{display:flex;align-items:center;gap:8px;padding:2px 0}
ul.leg .v{margin-left:auto;font-variant-numeric:tabular-nums;color:var(--text-2)}
.sw{width:11px;height:11px;border-radius:3px;flex:none}
.people{display:grid;gap:20px}
.people .card{display:flex;flex-wrap:wrap;gap:24px;align-items:center;justify-content:center}
.people .card svg.pie{margin:0;max-width:260px}
.people .card ul.leg{min-width:200px}
.who{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:16px;margin-top:16px;align-items:start}
.who h3{display:flex;align-items:center;gap:8px;margin:0}
.who .tot{color:var(--text-2);font-size:13px;margin:2px 0 8px}
.who ol{margin:0;padding:0;list-style:none;font-size:13px}
.who li{display:flex;gap:8px;padding:2px 0;border-bottom:1px solid var(--rule)}
.who li .n{margin-left:auto;font-variant-numeric:tabular-nums;color:var(--text-2)}
.who li .o{color:var(--text-2)}
.who details summary{cursor:pointer;color:var(--text-2);font-size:13px;padding:6px 0 2px}
.tablewrap{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:13px;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:5px 8px;border-bottom:1px solid var(--rule);white-space:nowrap}
th{color:var(--text-2);font-weight:600}
td.n,th.n{text-align:right}
.chg{font-weight:600}
.tip{position:fixed;pointer-events:none;background:var(--text);color:var(--surface);font-size:12px;padding:6px 8px;border-radius:6px;display:none;z-index:9;max-width:260px}
.details{color:var(--text-2);font-size:14px}
h2.part{font-size:24px;margin:56px 0 8px;padding-top:16px;border-top:2px solid var(--rule)}
h3.sec{font-size:18px;margin:36px 0 6px}
nav.jump{display:flex;flex-wrap:wrap;gap:8px 18px;margin:24px 0 0;font-size:14px}
nav.jump a{color:var(--s1)}
.details li{margin:4px 0;max-width:80ch}
"""

TIP_JS = """
const tip=document.querySelector('.tip');
document.querySelectorAll('[data-tip]').forEach(el=>{
 el.addEventListener('mousemove',e=>{tip.textContent=el.dataset.tip;tip.style.display='block';
  const x=Math.min(e.clientX+14,innerWidth-tip.offsetWidth-8);tip.style.left=x+'px';tip.style.top=(e.clientY+14)+'px';});
 el.addEventListener('mouseleave',()=>tip.style.display='none');});
"""


def color_var(group: str, cfg: dict) -> str:
    if group in cfg["chart_orgs"]:
        return f"var(--s{cfg['chart_orgs'].index(group) + 1})"
    return {OTHER: "var(--other)", INDEP: "var(--indep)", NOTYET: "url(#hatch)", REST: "url(#hatch)"}[group]


def swatch(group, cfg):
    bg = color_var(group, cfg)
    if group in (NOTYET, REST):
        bg = "repeating-linear-gradient(45deg,var(--hatch) 0 2px,var(--notyet) 2px 5px)"
    return f'<span class="sw" style="background:{bg}"></span>'


def pie_svg(slices: list[tuple[str, float, str]], uid: str) -> str:
    """slices: (fill, value, tooltip)."""
    total = sum(v for _, v, _ in slices) or 1
    r, cx, cy = 100, 110, 110
    out = [f'<svg class="pie" viewBox="0 0 220 220" role="img">'
           f'<defs><pattern id="hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">'
           f'<rect width="6" height="6" fill="var(--notyet)"/><rect width="2" height="6" fill="var(--hatch)"/></pattern></defs>']
    a0 = -math.pi / 2
    for fill, v, t in slices:
        if v <= 0:
            continue
        a1 = a0 + 2 * math.pi * v / total
        if v == total:
            d = f"M{cx},{cy - r}A{r},{r} 0 1 1 {cx - 0.01},{cy - r}Z"
        else:
            x0, y0 = cx + r * math.cos(a0), cy + r * math.sin(a0)
            x1, y1 = cx + r * math.cos(a1), cy + r * math.sin(a1)
            large = 1 if a1 - a0 > math.pi else 0
            d = f"M{cx},{cy}L{x0:.2f},{y0:.2f}A{r},{r} 0 {large} 1 {x1:.2f},{y1:.2f}Z"
        out.append(f'<path d="{d}" fill="{fill}" data-tip="{html.escape(t)}"/>')
        a0 = a1
    out.append("</svg>")
    return "".join(out)


def group_order(cfg):
    return cfg["chart_orgs"] + [OTHER, INDEP, NOTYET]


def pick_chart_orgs(people, labels, cfg, n=8):
    """The n organisations with the largest share at any snapshot, slotted in
    the preferred order from the config, so colours stay put between runs.
    Shares are taken by patches and by lines, so both views use one set."""
    best = collections.Counter()
    for key in ("patches", "loc"):
        total = sum(p[key] for p in people) or 1
        for l in labels:
            for o, v in shares(people, l, key).items():
                if o not in (INDEP, NOTYET):
                    best[o] = max(best[o], v / total)
    chosen = [o for o, _ in best.most_common(n)]
    pref = cfg.get("chart_orgs", [])
    return sorted(chosen, key=lambda o: (pref.index(o) if o in pref else len(pref), -best[o]))


MEASURES = {
    "patches": dict(anchor="by-patches", title="By patches", unit="patches", one="patch",
                    what="patches", verb="wrote"),
    "loc": dict(anchor="by-lines", title="By lines changed", unit="lines", one="line",
                what="lines changed", verb="changed"),
}


def shares(people, label, key):
    c = collections.Counter()
    for p in people:
        c[p["aff"][label]] += p[key]
    return c


def measure_sections(key, people, labels, snap_dates, cfg, period, top, order, rec):
    """Organisation pies and table, who-is-where lists and the top-N people
    pie and table, all weighted by `key` ('patches' or 'loc')."""
    esc = html.escape
    m = MEASURES[key]
    unit = m["unit"]
    total = sum(p[key] for p in people) or 1
    parts = [f"<h2 class='part' id='{m['anchor']}'>{m['title']}</h2>"]
    if key == "loc":
        parts.append(f"<p class='sub'>Lines changed is lines added plus lines removed, {total:,} in all. "
                     f"Bulk-imported files (kernel configs and ldiskfs kernel patches) are left out because they "
                     f"would swamp everything else. Large one-off changes, such as a new test suite or an imported "
                     f"tool, count heavily here.</p>")

    # organisation pies
    parts.append(f"<h3 class='sec'>{m['what'].capitalize()} by organisation</h3><p class='sub'>Every patch landed from "
                 f"{esc(period)}, its {m['what']} counted under the organisation its author was at on that chart's "
                 f"date. So the three charts differ only because people moved.</p><div class='pies'>")
    for label in labels:
        sh = shares(people, label, key)
        grouped = collections.Counter()
        members = collections.defaultdict(list)
        for o, v in sh.items():
            g = chart_group(o, cfg)
            grouped[g] += v
            if g == OTHER and v:
                members[g].append((v, o))
        slices, leg = [], []
        for g in order:
            v = grouped.get(g, 0)
            pct = 100 * v / total
            if pct < 0.5:
                continue
            tipt = f"{g}: {v:,} {unit} ({pct:.1f}%)"
            if g == OTHER:
                tipt += " - " + ", ".join(f"{o} {n:,}" for n, o in sorted(members[g], reverse=True)[:8])
            slices.append((color_var(g, cfg), v, tipt))
            leg.append(f"<li data-tip='{esc(tipt)}'>{swatch(g, cfg)}{esc(g)}<span class='v'>{pct:.0f}%</span></li>")
        parts.append(f"<div class='card'><h3>{esc(label)}</h3><div class='when'>{esc(snap_dates.get(label, ''))}</div>"
                     f"{pie_svg(slices, label)}<ul class='leg'>{''.join(leg)}</ul></div>")
    parts.append("</div>")

    # organisation table
    allorgs = collections.Counter()
    per = {l: shares(people, l, key) for l in labels}
    for l in labels:
        allorgs.update(per[l])
    floor = 0.0015 * total
    small = [o for o in allorgs if max(per[l].get(o, 0) for l in labels) < floor]
    parts.append("<div class='tablewrap' style='margin-top:20px'><table><thead><tr><th>Organisation</th>" +
                 "".join(f"<th class='n'>{esc(l)}</th>" for l in labels) + "</tr></thead><tbody>")
    for o, _ in allorgs.most_common():
        if o in small:
            continue
        cells = "".join(f"<td class='n'>{per[l][o]:,} ({100 * per[l][o] / total:.1f}%)</td>" if per[l].get(o)
                        else "<td class='n'>-</td>" for l in labels)
        parts.append(f"<tr><td>{esc(o)}</td>{cells}</tr>")
    if small:
        cells = "".join(f"<td class='n'>{sum(per[l].get(o, 0) for o in small):,}</td>" for l in labels)
        parts.append(f"<tr data-tip='{esc(', '.join(sorted(small)))}'><td>{len(small)} organisations under "
                     f"0.15% each</td>{cells}</tr>")
    parts.append("</tbody></table></div>")

    # who is in each organisation now
    groups = collections.defaultdict(list)
    for p in people:
        if p[key]:
            groups[chart_group(p["aff"][rec], cfg)].append(p)
    parts.append(f"<h3 class='sec'>Who is in each organisation now</h3><p class='sub'>The people behind the "
                 f"&ldquo;{esc(rec)}&rdquo; chart above, with their {m['what']}. Organisation is the most common "
                 f"one among each person's last {RECENT_N} patches.</p><div class='who'>")
    SHOW = 12
    for g in order:
        ps = groups.get(g)
        if not ps:
            continue
        ps.sort(key=lambda p: -p[key])
        v = sum(p[key] for p in ps)

        def row(p, g=g):
            extra = f" <span class='o'>({esc(p['aff'][rec])})</span>" if g == OTHER else ""
            return f"<li><span>{esc(p['name'])}{extra}</span><span class='n'>{p[key]:,}</span></li>"
        more = ""
        if len(ps) > SHOW:
            more = (f"<details><summary>{len(ps) - SHOW} more</summary><ol>"
                    + "".join(row(p) for p in ps[SHOW:]) + "</ol></details>")
        parts.append(f"<div class='card'><h3>{swatch(g, cfg)}{esc(g)}</h3>"
                     f"<div class='tot'>{len(ps)} {'person' if len(ps) == 1 else 'people'}, "
                     f"{v:,} {unit} ({100 * v / total:.0f}%)</div><ol>{''.join(row(p) for p in ps[:SHOW])}</ol>{more}</div>")
    parts.append("</div>")

    # top N people
    ranked = sorted(people, key=lambda p: (-p[key], p["name"]))
    topn = ranked[:top]
    rest = sum(p[key] for p in ranked[top:])
    top_share = 100 * sum(p[key] for p in topn) / total
    parts.append(f"<h3 class='sec'>Top {top} people by {m['what']}</h3><p class='sub'>Patches landed from "
                 f"{esc(period)}. The top {top} {m['verb']} {top_share:.0f}% of the {m['what']}. Slices are coloured "
                 f"by each person's most recent organisation; hover for names. A bold cell marks a change from the "
                 f"column before.</p><div class='people'><div class='card'>")
    slices = [(color_var(chart_group(p["aff"][rec], cfg), cfg), p[key],
               f"#{i} {p['name']}: {p[key]:,} {unit} ({100 * p[key] / total:.1f}%), now {p['aff'][rec]}")
              for i, p in enumerate(topn, 1)]
    slices.append(("url(#hatch)", rest, f"Everyone else ({len(ranked) - top} people): {rest:,} {unit} "
                                        f"({100 * rest / total:.1f}%)"))
    used = sorted({chart_group(p["aff"][rec], cfg) for p in topn}, key=order.index)
    leg = "".join(f"<li>{swatch(g, cfg)}{esc(g)}</li>" for g in used)
    leg += f"<li>{swatch(REST, cfg)}Everyone else ({len(ranked) - top} people)</li>"
    parts.append(f"{pie_svg(slices, key)}<ul class='leg'>{leg}</ul></div>")
    if key == "loc":
        heads = ("<th class='n'>Lines changed</th><th class='n'>Share</th><th class='n'>Added</th>"
                 "<th class='n'>Removed</th><th class='n'>Patches</th>")
    else:
        heads = "<th class='n'>Patches</th><th class='n'>Share</th>"
    parts.append("<div class='tablewrap'><table><thead><tr><th class='n'>#</th><th>Name</th>" + heads +
                 "".join(f"<th>{esc(l)}</th>" for l in labels) + "<th>Active</th></tr></thead><tbody>")
    for i, p in enumerate(topn, 1):
        cells, prev = [], None
        for l in labels:
            a = p["aff"][l]
            cls = " class='chg'" if prev is not None and a != prev and prev != NOTYET else ""
            cells.append(f"<td{cls}>{esc(a)}</td>")
            prev = a
        nums = f"<td class='n'>{p[key]:,}</td><td class='n'>{100 * p[key] / total:.1f}%</td>"
        if key == "loc":
            nums += f"<td class='n'>{p['added']:,}</td><td class='n'>{p['deleted']:,}</td><td class='n'>{p['patches']}</td>"
        parts.append(f"<tr data-tip='{esc(', '.join(p['emails']))}'><td class='n'>{i}</td>"
                     f"<td style='display:flex;gap:8px;align-items:center'>{swatch(chart_group(p['aff'][rec], cfg), cfg)}"
                     f"{esc(p['name'])}</td>{nums}{''.join(cells)}<td>{p['first'][:7]} to {p['last'][:7]}</td></tr>")
    parts.append("</tbody></table></div></div>")
    return parts


def render_html(people, labels, snap_dates, cfg, meta, top, intro_html) -> str:
    esc = html.escape
    cfg = dict(cfg, chart_orgs=pick_chart_orgs(people, labels, cfg))
    d0, d1 = dt.date.fromisoformat(meta["since"]), dt.date.fromisoformat(meta["until"])
    yrs = round((d1 - d0).days / 365.25, 1)
    period = f"{d0:%-d %b %Y} to {d1:%-d %b %Y} ({yrs:g} years)"
    total = meta["total_patches"]
    parts = [f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
             f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
             f"<title>Lustre Contributor Stats</title>"
             f"<meta name='claude:search' content='Statistics on who writes the Lustre file system: merged patches per contributor and per organisation over a period. "
             f"Pie charts show the organisation share at several dates, with tables of the top contributors by patches and by lines changed. "
             f"Similar to a git contributor or company-affiliation report.'><style>{CSS}</style></head><body><main>"
             f"<h1>Who writes Lustre</h1>"
             f"<p class='sub'>Merged patches on {esc(meta['ref'])}, landed {esc(meta['since'])} to {esc(meta['until'])}: "
             f"{total:,} patches from {meta['people']} people.</p>"]
    if intro_html:
        parts.append(f"<div class='lede'>{intro_html}</div>")

    order = group_order(cfg)
    rec = labels[-1]
    parts.append("<nav class='jump'><a href='#by-patches'>By patches</a><a href='#by-lines'>By lines changed</a>"
                 "<a href='#method'>How this was worked out</a></nav>")
    for key in ("patches", "loc"):
        parts.extend(measure_sections(key, people, labels, snap_dates, cfg, period, top, order, rec))

    # ---- method
    parts.append(f"""<h2 id='method'>How this was worked out</h2><ul class='details'>
<li>Patches are non-merge commits on <code>{esc(meta['ref'])}</code> whose commit (landing) date is in the period, with author names merged through the tree's <code>.mailmap</code>. Generated by <code>lustre_contrib_stats.py</code> from tree {esc(meta['head'][:10])}.</li>
<li>Affiliation comes from the email domain each patch was committed with (not the <code>.mailmap</code> address, which rewrites old addresses to current ones), by the date the patch was written. For a date, it is the most common organisation among their commits written from 180 days before to 90 days after it. A patch is often written months before it lands, which is why the window reaches forward.</li>
<li>"Most recent" is the most common organisation among each person's last {RECENT_N} commits, ignoring any written more than a year before their latest.</li>
<li>Whamcloud addresses count as DDN, and Cray and SGI as HPE. Personal addresses (gmail, infradead.org, own domains) are ignored, so those patches count for the employer shown by the person's other patches around that date; someone with only personal addresses at a date is shown as {esc(INDEP)}. Fixed overrides live in <code>affiliations.json</code> (for example, James Simmons posts from infradead.org and is counted as ORNL).</li>
<li>{esc(NOTYET)} means the person's first patch in this period was written more than a year after that date. Someone whose first patch came sooner is counted at the organisation of that patch.</li>
<li>Email domain is a proxy. It lags a job change while old patches land, and it misses people who keep one address across jobs. Check the people table for anyone you know moved.</li>
</ul>""")
    parts.append(f"<div class='tip'></div><script>{TIP_JS}</script></main></body></html>")
    return "".join(parts)


# --------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", required=True, help="path to a lustre-release clone")
    ap.add_argument("--ref", default="origin/master", help="branch to count (default origin/master)")
    ap.add_argument("--fetch", action="store_true", help="git fetch the ref's remote first")
    ap.add_argument("--since", help="start date, YYYY-MM-DD (default: 5 years before --until)")
    ap.add_argument("--until", help="end date, YYYY-MM-DD (default: today)")
    ap.add_argument("--snapshot", action="append", default=[], metavar="LABEL=DATE",
                    help="extra affiliation date between start and most recent; repeatable")
    ap.add_argument("--top", type=int, default=30)
    ap.add_argument("--config", default=os.path.join(HERE, "affiliations.json"))
    ap.add_argument("--intro", help="HTML fragment file to put at the top of the report")
    ap.add_argument("--out", default="out")
    a = ap.parse_args(argv)

    until = dt.date.fromisoformat(a.until) if a.until else dt.date.today()
    since = dt.date.fromisoformat(a.since) if a.since else until.replace(year=until.year - 5)
    cfg = json.load(open(a.config))

    if a.fetch:
        remote, _, branch = a.ref.partition("/")
        subprocess.run(["git", "-C", a.repo, "fetch", remote, branch], check=True)
    head = subprocess.run(["git", "-C", a.repo, "rev-parse", a.ref], check=True,
                          capture_output=True, text=True).stdout.strip()
    commits = parse_log(git_log(a.repo, a.ref, since.isoformat(), (until + dt.timedelta(days=1)).isoformat()), cfg)
    if not commits:
        sys.exit("no commits in range")

    snaps = [(f"Start ({since:%b %Y})", since)]
    for s in a.snapshot:
        lab, _, d = s.rpartition("=")
        snaps.append((lab or d, dt.date.fromisoformat(d)))
    people = build_people(commits, cfg, snaps)
    labels = [l for l, _ in snaps] + ["Most recent"]
    snap_dates = {l: d.isoformat() for l, d in snaps}
    snap_dates["Most recent"] = "each person's last 10 patches"

    meta = dict(ref=a.ref, head=head, since=since.isoformat(), until=until.isoformat(),
                total_patches=len(commits), people=len(people),
                snapshots=snap_dates, generated=dt.datetime.now().isoformat(timespec="seconds"))
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "stats.json"), "w") as f:
        json.dump(dict(meta=meta, people=people), f, indent=1)
    write_csv(os.path.join(a.out, "top_by_patches.csv"), people, labels, "patches", a.top)
    write_csv(os.path.join(a.out, "top_by_lines.csv"), people, labels, "loc", a.top)
    intro = open(a.intro).read() if a.intro else ""
    with open(os.path.join(a.out, "report.html"), "w") as f:
        f.write(render_html(people, labels, snap_dates, cfg, meta, a.top, intro))
    print_summary(people, labels, a.top)
    print(f"\nwrote {a.out}/report.html, stats.json, top_by_patches.csv, top_by_lines.csv")


if __name__ == "__main__":
    main()
