#!/usr/bin/env python3
"""Build out/index.html: the self-contained review viewer for uk-law-as-lean.

One page, embedded JSON, plain HTML/CSS/JS, no external requests, no build
step - works opened directly from disk. Read-only. Runs with whatever data
exists (tabs/statistics show "not run yet" placeholders for missing stages).

Usage: uv run python scripts/build_viewer.py
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

DATA_DIR = REPO_ROOT / "data"
OUT_DIR = REPO_ROOT / "out"

DOCUMENT_TITLES = {
    "ukpga/1992/4": "Social Security Contributions and Benefits Act 1992",
    "ukpga/1992/5": "Social Security Administration Act 1992",
    "ukpga/2012/5": "Welfare Reform Act 2012",
    "uksi/2013/376": "The Universal Credit Regulations 2013",
}

DOC_BASE = "https://www.legislation.gov.uk"


def prov_url(document: str, pid: str) -> str:
    """Best-effort public URL for a provision id (fragment-style ids)."""
    base = f"{DOC_BASE}/{document}"
    if pid.startswith("section-"):
        return base + "/section/" + "/".join(pid[len("section-"):].split("-"))
    if pid.startswith("schedule-"):
        toks = pid[len("schedule-"):].split("-")
        out = [toks[0]]
        i = 1
        while i < len(toks):
            if toks[i] in ("paragraph", "subparagraph", "point", "item") and i + 1 < len(toks):
                out += [toks[i], toks[i + 1]]
                i += 2
            else:
                out.append(toks[i])
                i += 1
        return base + "/schedule/" + "/".join(out)
    return base + "/contents"


def read_jsonl(path: Path):
    if not path.exists():
        return
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)


# ---------------------------------------------------------------------------
# data preparation
# ---------------------------------------------------------------------------

def provision_summary() -> dict:
    by_doc: dict[str, dict] = {}
    total = {"total": 0, "in_force": 0, "repealed": 0, "prospective": 0, "dot_stub": 0}
    spent_instrument: dict[tuple[str, str], str] = {}
    for rec in read_jsonl(DATA_DIR / "provisions.jsonl"):
        doc = rec["document"]
        d = by_doc.setdefault(doc, {"title": DOCUMENT_TITLES.get(doc, doc), "total": 0,
                                    "in_force": 0, "repealed": 0, "prospective": 0,
                                    "dot_stub": 0})
        d["total"] += 1
        total["total"] += 1
        for k in ("in_force", "repealed", "prospective"):
            if rec["status"] == k:
                d[k] += 1
                total[k] += 1
        if rec.get("status_basis") == "dot_stub":
            d["dot_stub"] += 1
            total["dot_stub"] += 1
        if rec.get("spent_instrument"):
            spent_instrument[(doc, rec["id"])] = rec["spent_instrument"]
    return {"by_doc": by_doc, "total": total, "spent_instrument": spent_instrument}


def citation_rows(prov: dict) -> tuple[list[dict], dict]:
    """Tab 2 rows + citation summary stats."""
    effects_by_uri: dict[str, list[dict]] = {}
    effects_by_ref: dict[tuple[str, str], list[dict]] = {}
    for eff in read_jsonl(DATA_DIR / "effects.jsonl"):
        for ref in eff.get("affected_refs", []):
            uri = ref.get("uri") or ""
            if uri:
                effects_by_uri.setdefault(uri, []).append(eff)
            r = ref.get("ref") or ""
            if r:
                m = re.match(r"https://www\.legislation\.gov\.uk/id/([^/]+)/", uri)
                doc = m.group(1) if m else ""
                effects_by_ref.setdefault((doc, r), []).append(eff)

    rows: list[dict] = []
    stats = {"total": 0, "resolved": 0, "external": 0, "internal_missing": 0,
             "repealed_target": 0, "via_stub": 0}
    for c in read_jsonl(DATA_DIR / "citation_analysis.jsonl"):
        stats["total"] += 1
        if c["external"]:
            stats["external"] += 1
        if c["targets"]:
            stats["resolved"] += 1
        if c["internal_missing"]:
            stats["internal_missing"] += 1
        if c.get("via_stub"):
            stats["via_stub"] += 1
            stats["repealed_target"] += 1
        elif any(t["status"] == "repealed" for t in c["targets"]):
            stats["repealed_target"] += 1

        targets = []
        for t in c["targets"]:
            targets.append({"uri": t["uri"], "document": t["document"],
                            "id": t["id"], "status": t["status"],
                            "url": prov_url(t["document"], t["id"])})
        via = c.get("via_stub")
        if via:
            targets.append({"uri": "", "document": via["document"], "id": via["id"],
                            "status": "repealed (dot-stub)",
                            "url": prov_url(via["document"], via["id"])})

        # amending effects: effects feed join, then commentary attribution
        effects: list[dict] = []
        seen = set()
        for t in c["targets"]:
            cands = effects_by_uri.get(t["uri"], [])
            cands += effects_by_ref.get((t["document"], t["id"]), [])
            for eff in cands:
                eid = eff.get("effect_id")
                if eid in seen:
                    continue
                seen.add(eid)
                effects.append({"type": eff.get("type") or "",
                                "title": eff.get("affecting_title") or "",
                                "uri": eff.get("affecting_uri") or "",
                                "modified": (eff.get("modified") or "")[:10]})
        for t in targets:
            si = prov["spent_instrument"].get((t["document"], t["id"]))
            if si and (si, "commentary note") not in seen:
                seen.add((si, "commentary note"))
                effects.append({"type": "commentary note", "title": si,
                                "uri": "", "modified": ""})

        broken = bool(c["internal_missing"]) or bool(via) or \
            any(t["status"] == "repealed" for t in c["targets"])
        rows.append({
            "citing": c["citing"],
            "citing_url": prov_url(c["document"], c["id"]),
            "kind": c["kind"],
            "raw": c["raw"],
            "external": c["external"],
            "internal_missing": c["internal_missing"],
            "broken": broken,
            "targets": targets,
            "effects": effects,
        })
    return rows, stats


def rules_summary() -> dict:
    kept = dropped = errors = 0
    exact = snapped = 0
    provisions = 0
    tin = tout = 0
    usage_n = 0
    for rec in read_jsonl(DATA_DIR / "rules.jsonl"):
        provisions += 1
        if rec.get("error"):
            errors += 1
        rules = rec.get("rules") or []
        kept += len(rules)
        dropped += len(rec.get("dropped") or [])
        for r in rules:
            if r.get("snapped"):
                snapped += 1
            else:
                exact += 1
        u = rec.get("usage") or {}
        if u:
            usage_n += 1
            tin += u.get("prompt_tokens", 0)
            tout += u.get("completion_tokens", 0)
    total_rules = kept + dropped
    return {
        "provisions": provisions, "kept": kept, "dropped": dropped,
        "errors": errors, "exact": exact, "snapped": snapped,
        "exact_share": exact / kept if kept else 0,
        "snapped_share": snapped / kept if kept else 0,
        "dropped_share": dropped / total_rules if total_rules else 0,
        "avg_in": tin / usage_n if usage_n else 0,
        "avg_out": tout / usage_n if usage_n else 0,
    }


def sample_with_verdicts() -> list[dict]:
    from uk_law_as_lean.judge import sample_rules

    verdicts = {}
    for v in read_jsonl(DATA_DIR / "judge_rules.jsonl"):
        verdicts[v["rule_id"]] = v

    out = []
    for rec, i, rule in sample_rules():
        span = rec["text"][rule["char_start"]:rule["char_end"]]
        rid = f"{rec['key']}#{i}"
        v = verdicts.get(rid)
        out.append({
            "rule_id": rid,
            "key": rec["key"],
            "document": rec["document"],
            "kind": rec["kind"],
            "number": rec.get("number"),
            "heading": rec.get("heading") or "",
            "text": rec["text"],
            "type": rule["type"],
            "subject": rule["subject"],
            "char_start": rule["char_start"],
            "char_end": rule["char_end"],
            "span": span,
            "value": rule.get("value"),
            "unit": rule.get("unit"),
            "defined_terms": rule.get("defined_terms") or [],
            "snapped": bool(rule.get("snapped")),
            "url": prov_url(rec["document"], rec["id"]),
            "verdicts": (v or {}).get("verdicts"),
            "reason": (v or {}).get("reason", ""),
            "judge_error": (v or {}).get("judge_error"),
            "judged": v is not None,
        })
    return out


def judge_summary(sample: list[dict]) -> dict | None:
    judged = [r for r in sample if r["judged"] and not r["judge_error"]]
    n_err = sum(1 for r in sample if r["judge_error"])
    if not judged:
        return None
    fields = ("type", "span", "value_unit", "defined_terms")
    per = {}
    for f in fields:
        counts = {"correct": 0, "wrong": 0, "unsure": 0}
        for r in judged:
            counts[r["verdicts"][f]] += 1
        per[f] = {**counts, "accuracy": counts["correct"] / len(judged)}
    overall = sum(p["accuracy"] for p in per.values()) / len(per)
    return {"n_judged": len(judged), "judge_errors": n_err,
            "overall": overall, "per_field": per}


def main() -> int:
    prov = provision_summary()
    citations, cite_stats = citation_rows(prov)
    rules = rules_summary()
    sample = sample_with_verdicts()

    # ---- build-time checks: fail loudly on span mismatch ------------------
    bad = [r["rule_id"] for r in sample
           if r["text"][r["char_start"]:r["char_end"]] != r["span"]]
    if bad:
        raise SystemExit(f"[viewer] FATAL: {len(bad)} sample spans do not "
                         f"match source text at their offsets: {bad[:5]}")

    spend = {}
    p = DATA_DIR / "spend.json"
    if p.exists():
        spend = json.loads(p.read_text())

    clusters = sum(1 for _ in read_jsonl(DATA_DIR / "clusters.jsonl")) \
        if (DATA_DIR / "clusters.jsonl").exists() else None
    flags = sum(1 for _ in read_jsonl(DATA_DIR / "flags.jsonl")) \
        if (DATA_DIR / "flags.jsonl").exists() else None
    findings_ready = (OUT_DIR / "findings.md").exists()

    data = {
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "summary": {
            "provisions": prov["total"],
            "provisions_by_doc": prov["by_doc"],
            "citations": cite_stats,
            "rules": rules,
            "clusters": clusters,
            "flags": flags,
            "judge": judge_summary(sample),
            "agreement": None,  # stage 5: second-reading vs judge
            "spend": {"total": spend.get("total", 0),
                      "by_stage": {k: {"cost": v.get("cost", 0),
                                       "requests": v.get("requests", 0)}
                                   for k, v in (spend.get("by_stage") or {}).items()}},
            "judge_cost": 0.0,  # Claude Max plan, $0 API cost
        },
        "sample": sample,
        "citations": citations,
        "findings": None if not findings_ready else {"note": "see out/findings.md"},
    }

    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("</", "<\\/")  # safe inside <script>

    html = TEMPLATE.replace("__DATA_JSON__", payload)

    # ---- build-time checks: no external requests possible ------------------
    for pat in ("<script src", "<link ", "<img", "fetch(", "XMLHttpRequest",
                "@import", "url("):
        if pat in html:
            raise SystemExit(f"[viewer] FATAL: external-request pattern {pat!r} "
                             f"found in generated HTML")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUT_DIR / "index.html"
    out_path.write_text(html)
    size_kb = out_path.stat().st_size / 1024
    print(f"[viewer] wrote {out_path} ({size_kb:.0f} KB)")
    print(f"[viewer] sample rules: {len(sample)}, citations: {len(citations)}, "
          f"judge: {'yes' if data['summary']['judge'] else 'not run yet'}, "
          f"clusters: {clusters}, flags: {flags}, findings: {findings_ready}")
    return 0


# ---------------------------------------------------------------------------
# HTML template
# ---------------------------------------------------------------------------

TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>UK law as Lean - review viewer</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--ink:#1a1d21;--mut:#5c6370;--line:#dcdfe4;
--ok:#1a7f37;--okbg:#e6f4ea;--bad:#c62828;--badbg:#fdecea;--warn:#9a6700;
--warnbg:#fff8e1;--na:#5c6370;--nabg:#eef0f3;--acc:#0b57d0;--hl:#ffe9a8}
*{box-sizing:border-box}
body{margin:0;font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
background:var(--bg);color:var(--ink)}
header{padding:18px 22px 10px}
h1{font-size:19px;margin:0 0 2px}
.gen{color:var(--mut);font-size:12px;margin-bottom:12px}
.strip{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px 10px}
.stat .k{color:var(--mut);font-size:11px;text-transform:uppercase;letter-spacing:.04em}
.stat .v{font-size:16px;font-weight:600;margin-top:2px}
.stat .s{color:var(--mut);font-size:11px;margin-top:2px}
#selfcheck{margin:10px 22px 0;padding:10px 12px;border-radius:8px;display:none;
background:var(--badbg);border:1px solid var(--bad);color:var(--bad);font-weight:600}
nav{display:flex;gap:6px;padding:12px 22px 0;flex-wrap:wrap}
nav button{border:1px solid var(--line);background:var(--card);border-radius:8px 8px 0 0;
padding:8px 16px;font-size:14px;cursor:pointer;border-bottom:none}
nav button.active{background:var(--acc);color:#fff;border-color:var(--acc)}
section.tab{display:none;padding:14px 22px 40px}
section.tab.active{display:block}
.toolbar{display:flex;gap:10px;align-items:center;margin-bottom:12px;flex-wrap:wrap}
.toolbar select,.toolbar input[type=text]{padding:6px 8px;border:1px solid var(--line);
border-radius:6px;font-size:13px;background:#fff}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(430px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.card.err{border-color:var(--bad)}
.card .top{display:flex;justify-content:space-between;gap:8px;align-items:baseline;flex-wrap:wrap}
.card a{color:var(--acc);text-decoration:none;font-weight:600;font-size:13px}
.card a:hover{text-decoration:underline}
.badge{display:inline-block;background:var(--nabg);border-radius:20px;padding:1px 9px;
font-size:11px;color:var(--mut);margin-right:4px}
.badge.snapped{background:var(--warnbg);color:var(--warn)}
.srctext{background:#fbfbfc;border:1px solid var(--line);border-radius:6px;padding:8px 10px;
margin:8px 0;white-space:pre-wrap;word-break:break-word;font-size:13px;max-height:220px;
overflow-y:auto}
.srctext mark{background:var(--hl);border-radius:2px;padding:0 1px}
.meta{font-size:12px;color:var(--mut);margin:4px 0}
.judge{display:flex;gap:5px;flex-wrap:wrap;align-items:center;margin-top:8px}
.judge .lbl{font-size:11px;color:var(--mut);text-transform:uppercase;letter-spacing:.04em}
.chip{border-radius:20px;padding:1px 9px;font-size:11px;font-weight:600}
.chip-correct{background:var(--okbg);color:var(--ok)}
.chip-wrong{background:var(--badbg);color:var(--bad)}
.chip-unsure{background:var(--warnbg);color:var(--warn)}
.chip-na,.chip-null{background:var(--nabg);color:var(--na)}
.reason{font-size:12px;color:var(--mut);margin-top:5px;font-style:italic}
.jerr{color:var(--bad);font-size:12px;margin-top:5px;font-weight:600}
table{border-collapse:collapse;width:100%;background:var(--card);font-size:13px}
th,td{border:1px solid var(--line);padding:6px 9px;text-align:left;vertical-align:top}
th{background:#eef0f3;cursor:pointer;user-select:none;white-space:nowrap}
th .arr{color:var(--acc)}
td a{color:var(--acc);text-decoration:none}
td a:hover{text-decoration:underline}
tr.grouprow td{background:#e8ecf3;font-weight:700}
.placeholder{background:var(--card);border:1px dashed var(--line);border-radius:10px;
padding:30px;text-align:center;color:var(--mut)}
.sub{color:var(--mut);font-size:12px;margin:14px 0 6px}
@media (max-width:700px){
.cards{grid-template-columns:1fr}
header,nav,section.tab{padding-left:10px;padding-right:10px}
.strip{grid-template-columns:repeat(auto-fill,minmax(120px,1fr))}
table{display:block;overflow-x:auto}
}
</style>
</head>
<body>
<header>
<h1>UK social security legislation as Lean &mdash; review viewer</h1>
<div class="gen" id="gen"></div>
<div class="strip" id="strip"></div>
</header>
<div id="selfcheck"></div>
<nav id="nav"></nav>
<section class="tab" id="tab-rules"><div class="toolbar" id="rules-toolbar"></div><div class="cards" id="rules-cards"></div></section>
<section class="tab" id="tab-cites"><div class="toolbar" id="cites-toolbar"></div><div id="cites-table"></div><div id="cites-unexplained"></div></section>
<section class="tab" id="tab-findings"><div id="findings-body"></div></section>
<script id="data" type="application/json">__DATA_JSON__</script>
<script>
"use strict";
const DATA = JSON.parse(document.getElementById("data").textContent);
const problems = [];
function recordProblem(msg){ problems.push(msg); renderSelfcheck(); }
window.addEventListener("error", function(e){ recordProblem("console error: " + e.message); });
(function(){ const orig = console.error.bind(console);
  console.error = function(){ recordProblem("console.error: " +
    Array.prototype.map.call(arguments, String).join(" ")); orig.apply(null, arguments); }; })();

function el(tag, attrs){
  const n = document.createElement(tag);
  if (attrs) for (const k in attrs){
    const v = attrs[k];
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else if (k.slice(0,2) === "on") n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v);
  }
  for (let i = 2; i < arguments.length; i++){
    const c = arguments[i];
    if (c == null) continue;
    if (Array.isArray(c)) { c.forEach(x => x != null && n.append(x.nodeType ? x : document.createTextNode(String(x)))); }
    else n.append(c.nodeType ? c : document.createTextNode(String(c)));
  }
  return n;
}
function chip(v){ return el("span", {class: "chip chip-" + (v == null ? "na" : v)}, v == null ? "n/a" : v); }
function statBox(k, v, s){ return el("div", {class:"stat"}, el("div",{class:"k",text:k}), el("div",{class:"v",text:v}), s ? el("div",{class:"s",text:s}) : null); }
function pct(x){ return (x*100).toFixed(1) + "%"; }
function notRun(){ return "not run yet"; }

// ---- self-check -----------------------------------------------------------
function runSelfcheck(){
  for (const r of DATA.sample){
    if (r.text.slice(r.char_start, r.char_end) !== r.span)
      recordProblem("span mismatch at offsets for " + r.rule_id);
  }
}
function renderSelfcheck(){
  const box = document.getElementById("selfcheck");
  if (problems.length === 0){ box.style.display = "none";
    box.textContent = "SELFCHECK-OK"; return; }
  box.style.display = "block";
  box.textContent = "SELFCHECK-FAIL: " + problems.slice(0,5).join(" | ") +
    (problems.length > 5 ? " (+" + (problems.length-5) + " more)" : "");
}

// ---- summary strip ----------------------------------------------------------
function renderStrip(){
  const s = DATA.summary;
  document.getElementById("gen").textContent =
    "Generated " + DATA.generated + " - read-only; rebuild with scripts/build_viewer.py";
  const strip = document.getElementById("strip");
  const pt = s.provisions;
  strip.append(statBox("Provisions", pt.total.toLocaleString(),
    pt.in_force.toLocaleString() + " in force / " + pt.repealed.toLocaleString() + " repealed"));
  const c = s.citations;
  strip.append(statBox("Citations", c.total,
    c.resolved + " resolved / " + c.external + " external / " +
    c.internal_missing + " missing / " + c.repealed_target + " to repealed"));
  const r = s.rules;
  strip.append(statBox("Rules", r.kept.toLocaleString(),
    r.dropped + " dropped at validation"));
  strip.append(statBox("Clusters", s.clusters == null ? notRun() : s.clusters,
    s.clusters == null ? "stage 4" : ""));
  strip.append(statBox("Flags", s.flags == null ? notRun() : s.flags,
    s.flags == null ? "stage 4" : ""));
  strip.append(statBox("Spans exact / snapped",
    pct(r.exact_share) + " / " + pct(r.snapped_share),
    pct(r.dropped_share) + " dropped"));
  const j = s.judge;
  strip.append(statBox("Judge accuracy",
    j ? pct(j.overall) : notRun(),
    j ? Object.keys(j.per_field).map(f => f + " " + pct(j.per_field[f].accuracy)).join(" - ") : "stage 3 sample"));
  strip.append(statBox("2nd reading vs judge", notRun(), "stage 5"));
  strip.append(statBox("DeepSeek spend", "$" + s.spend.total.toFixed(4),
    Object.keys(s.spend.by_stage).map(k => k + " $" + s.spend.by_stage[k].cost.toFixed(4)).join(" - ") || "-"));
  strip.append(statBox("Judge cost", "$0.0000", "Claude Max plan"));
  strip.append(statBox("Avg tokens / provision",
    Math.round(r.avg_in) + " in / " + Math.round(r.avg_out) + " out", "DeepSeek"));
}

// ---- tab 1: extraction check -------------------------------------------------
const RULE_FILTERS = [
  ["all", "All rules"], ["wrong", "Any field wrong"], ["unsure", "Any field unsure"],
  ["correct", "All correct"], ["error", "Judge error"], ["snapped", "Snapped spans"]
];
let ruleFilter = "all", ruleSearch = "";
function ruleRank(r){
  if (r.judge_error) return 3;
  if (!r.verdicts) return 4;
  const vs = Object.values(r.verdicts);
  if (vs.includes("wrong")) return 0;
  if (vs.includes("unsure")) return 1;
  return 2;
}
function ruleMatches(r){
  if (ruleFilter === "wrong" && !(r.verdicts && Object.values(r.verdicts).includes("wrong"))) return false;
  if (ruleFilter === "unsure" && !(r.verdicts && Object.values(r.verdicts).includes("unsure"))) return false;
  if (ruleFilter === "correct" && !(r.verdicts && Object.values(r.verdicts).every(v => v === "correct"))) return false;
  if (ruleFilter === "error" && !r.judge_error) return false;
  if (ruleFilter === "snapped" && !r.snapped) return false;
  if (ruleSearch){
    const hay = (r.rule_id + " " + r.subject + " " + r.span + " " + r.text).toLowerCase();
    if (!hay.includes(ruleSearch)) return false;
  }
  return true;
}
function renderRuleCards(){
  const host = document.getElementById("rules-cards");
  host.textContent = "";
  const shown = DATA.sample.filter(ruleMatches)
    .sort((a,b) => ruleRank(a) - ruleRank(b) || a.rule_id.localeCompare(b.rule_id));
  for (const r of shown){
    const card = el("div", {class: "card" + (r.judge_error ? " err" : "")});
    const top = el("div", {class:"top"},
      el("a", {href: r.url, target: "_blank", rel: "noopener", text: r.key}),
      el("span", {}, el("span", {class:"badge", text:r.type}),
        r.snapped ? el("span", {class:"badge snapped", text:"snapped"}) : null));
    card.append(top);
    card.append(el("div", {class:"meta", text:
      (r.kind + " " + (r.number || "") + (r.heading ? " - " + r.heading : "")) +
      " | rule " + r.rule_id.split("#").pop()}));
    const st = el("div", {class:"srctext"});
    st.append(document.createTextNode(r.text.slice(0, r.char_start)));
    st.append(el("mark", {text: r.span}));
    st.append(document.createTextNode(r.text.slice(r.char_end)));
    card.append(st);
    card.append(el("div", {class:"meta", text:
      "subject: " + r.subject +
      (r.value != null ? " | value: " + r.value : "") +
      (r.unit != null ? " (" + r.unit + ")" : "") +
      (r.defined_terms.length ? " | defines: " + r.defined_terms.join(", ") : "")}));
    if (r.judge_error){
      card.append(el("div", {class:"jerr", text:"judge_error: " + r.judge_error}));
    } else if (r.verdicts){
      const j = el("div", {class:"judge"}, el("span", {class:"lbl", text:"judge"}));
      for (const f of ["type","span","value_unit","defined_terms"])
        j.append(chip(r.verdicts[f]));
      card.append(j);
      if (r.reason) card.append(el("div", {class:"reason", text:r.reason}));
    } else {
      card.append(el("div", {class:"meta", text:"not judged (outside sample verdicts)"}));
    }
    card.append(el("div", {class:"meta"}, el("a", {href:r.url, target:"_blank",
      rel:"noopener", text:"legislation.gov.uk"})));
    host.append(card);
  }
  if (shown.length === 0)
    host.append(el("div", {class:"placeholder", text:"No rules match the current filter."}));
}
function renderRulesToolbar(){
  const tb = document.getElementById("rules-toolbar");
  const sel = el("select", {onchange: function(e){ ruleFilter = e.target.value; renderRuleCards(); }});
  for (const [v, label] of RULE_FILTERS)
    sel.append(el("option", {value: v, text: label}));
  const inp = el("input", {type:"text", placeholder:"search text, subject, id...",
    oninput: function(e){ ruleSearch = e.target.value.toLowerCase(); renderRuleCards(); }});
  tb.append(sel, inp, el("span", {class:"meta",
    text: DATA.sample.length + " sampled rules"}));
}

// ---- tab 2: broken references -------------------------------------------------
let citeSort = {col: "citing", dir: 1}, citeSearch = "", citeGroup = false;
function citeInstruments(row){
  return row.effects.map(e => e.title || "(unknown)").join("; ") || "";
}
function citeStatus(row){
  if (row.external) return "external";
  if (row.internal_missing) return "missing";
  const sts = row.targets.map(t => t.status);
  if (sts.includes("repealed (dot-stub)")) return "repealed (dot-stub)";
  if (sts.includes("repealed")) return "repealed";
  if (sts.length === 0) return "missing";
  return sts.join(", ");
}
function renderCitesTable(){
  const host = document.getElementById("cites-table");
  host.textContent = "";
  let rows = DATA.citations.filter(c => c.broken);
  const unexplained = rows.filter(c => c.effects.length === 0);
  if (citeSearch){
    rows = rows.filter(c => (c.citing + " " + c.raw + " " +
      c.targets.map(t => t.id).join(" ") + " " + citeInstruments(c)).toLowerCase().includes(citeSearch));
  }
  const cols = [["citing","Citing provision"],["kind","Kind"],["raw","Raw text"],
    ["status","Target status"],["instrument","Amending effect(s)"]];
  rows.sort(function(a,b){
    const va = citeSortKey(a, citeSort.col), vb = citeSortKey(b, citeSort.col);
    return (va < vb ? -1 : va > vb ? 1 : 0) * citeSort.dir;
  });
  if (citeGroup){
    rows.sort(function(a,b){
      const g = citeInstruments(a).localeCompare(citeInstruments(b));
      return g !== 0 ? g * citeSort.dir : 0;
    });
  }
  const table = el("table");
  const thead = el("thead"), htr = el("tr");
  for (const [key, label] of cols){
    const th = el("th", {onclick: function(){
      if (citeSort.col === key) citeSort.dir = -citeSort.dir;
      else { citeSort.col = key; citeSort.dir = 1; }
      renderCitesTable();
    }}, label + (citeSort.col === key ? (citeSort.dir > 0 ? " ▲" : " ▼") : ""));
    htr.append(th);
  }
  thead.append(htr); table.append(thead);
  const tbody = el("tbody");
  let lastGroup = null;
  for (const c of rows){
    if (citeGroup){
      const g = citeInstruments(c) || "(none)";
      if (g !== lastGroup){ lastGroup = g;
        tbody.append(el("tr", {class:"grouprow"}, el("td", {colspan:"5", text:"Amending effect: " + g}))); }
    }
    const tds = el("tr");
    tds.append(el("td", {}, el("a", {href:c.citing_url, target:"_blank", rel:"noopener", text:c.citing})));
    tds.append(el("td", {text:c.kind}));
    tds.append(el("td", {text:c.raw}));
    const statusCell = el("td");
    if (c.targets.length === 0) statusCell.append(el("span", {class:"chip chip-wrong", text:citeStatus(c)}));
    for (const t of c.targets){
      statusCell.append(el("a", {href:t.url || "#", target:"_blank", rel:"noopener", text:t.id}),
        el("span", {class:"chip " + (t.status.indexOf("repealed") === 0 ? "chip-wrong" : "chip-correct"), text:" " + t.status}));
      statusCell.append(el("br"));
    }
    tds.append(statusCell);
    const effCell = el("td");
    if (c.effects.length === 0) effCell.append(el("span", {class:"chip chip-na", text:"unexplained"}));
    for (const e of c.effects){
      effCell.append(e.uri ? el("a", {href:e.uri, target:"_blank", rel:"noopener", text:e.title})
                           : document.createTextNode(e.title));
      effCell.append(document.createTextNode(" (" + e.type + (e.modified ? ", " + e.modified : "") + ")"));
      effCell.append(el("br"));
    }
    tds.append(effCell);
    tbody.append(tds);
  }
  table.append(tbody);
  host.append(table);
  const un = document.getElementById("cites-unexplained");
  un.textContent = "";
  if (unexplained.length > 0){
    un.append(el("div", {class:"sub", text:"Unexplained broken references (" +
      unexplained.length + "): target repealed or missing but no amending effect found in the effects feeds or commentary"}));
    const t2 = el("table");
    const h = el("tr");
    for (const label of ["Citing provision","Raw text","Target"]) h.append(el("th", {text:label}));
    t2.append(el("thead", {}, h));
    const tb2 = el("tbody");
    for (const c of unexplained){
      const tr = el("tr");
      tr.append(el("td", {}, el("a", {href:c.citing_url, target:"_blank", rel:"noopener", text:c.citing})));
      tr.append(el("td", {text:c.raw}));
      tr.append(el("td", {text:c.targets.map(t => t.document + "#" + t.id + " [" + t.status + "]").join(", ") || "(missing)"}));
      tb2.append(tr);
    }
    t2.append(tb2);
    un.append(t2);
  }
}
function citeSortKey(row, col){
  if (col === "citing") return row.citing;
  if (col === "kind") return row.kind;
  if (col === "raw") return row.raw;
  if (col === "status") return citeStatus(row);
  return citeInstruments(row);
}
function renderCitesToolbar(){
  const tb = document.getElementById("cites-toolbar");
  const inp = el("input", {type:"text", placeholder:"filter...",
    oninput: function(e){ citeSearch = e.target.value.toLowerCase(); renderCitesTable(); }});
  const grp = el("label", {}, el("input", {type:"checkbox",
    onchange: function(e){ citeGroup = e.target.checked; renderCitesTable(); }}),
    document.createTextNode(" group by amending instrument"));
  const nBroken = DATA.citations.filter(c => c.broken).length;
  tb.append(inp, grp, el("span", {class:"meta",
    text: nBroken + " broken/repealed-target citations of " + DATA.citations.length}));
}

// ---- tab 3: findings -----------------------------------------------------------
function renderFindings(){
  const host = document.getElementById("findings-body");
  host.textContent = "";
  if (!DATA.findings){
    host.append(el("div", {class:"placeholder"},
      el("div", {text:"Findings: " + notRun()}),
      el("div", {class:"meta", text:"Stage 4 (clustering and impossible pairs) and stage 5 " +
        "(deepseek-v4-pro second reading, judge review) have not run yet. " +
        "This tab fills in after stage 5."})));
  } else {
    host.append(el("div", {class:"placeholder", text:"Findings available - see out/findings.md"}));
  }
}

// ---- tabs ------------------------------------------------------------------------
const TABS = [["rules","1. Extraction check"],["cites","2. Broken references"],["findings","3. Findings"]];
function renderNav(){
  const nav = document.getElementById("nav");
  TABS.forEach(function(t, i){
    const b = el("button", {class: i === 0 ? "active" : "", text: t[1],
      onclick: function(){
        document.querySelectorAll("nav button").forEach(x => x.classList.remove("active"));
        document.querySelectorAll("section.tab").forEach(x => x.classList.remove("active"));
        b.classList.add("active");
        document.getElementById("tab-" + t[0]).classList.add("active");
      }});
    nav.append(b);
  });
  document.getElementById("tab-rules").classList.add("active");
}

renderStrip();
runSelfcheck();
renderSelfcheck();
renderNav();
renderRulesToolbar(); renderRuleCards();
renderCitesToolbar(); renderCitesTable();
renderFindings();
</script>
</body>
</html>
"""


if __name__ == "__main__":
    sys.exit(main())