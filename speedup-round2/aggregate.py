#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""決定性実験の集計（CI の aggregate ジョブで実行）。

使い方: python3 aggregate.py <results_root> <out_dir>
results_root 以下に exp-results-<rep>/exp_out/results.json が並ぶ前提。
CPU クラスで群分けし、E0/E1/E2 の判定とピン候補の青信号チェックを
summary.md / summary.json に出す。
"""
import json, statistics, sys
from pathlib import Path

root = Path(sys.argv[1])
outdir = Path(sys.argv[2])
outdir.mkdir(parents=True, exist_ok=True)

jobs = []
for p in sorted(root.rglob("results.json")):
    try:
        jobs.append(json.loads(p.read_text(encoding="utf-8")))
    except Exception as e:
        print(f"skip {p}: {e}")
print(f"jobs loaded: {len(jobs)}")


def cpu_class(job):
    m = job["runner"]["cpu_model"]
    if "9V45" in m:
        return "EPYC 9V45"
    if "7763" in m:
        return "EPYC 7763"
    return m


for j in jobs:
    j["_class"] = cpu_class(j)
classes = sorted(set(j["_class"] for j in jobs))
class_counts = {c: sum(1 for j in jobs if j["_class"] == c) for c in classes}

# ---- group id 割当: (対象キー) ごとに distinct sha を出現順に G1, G2...
def groupify(pairs):
    """pairs: [(job, sha)] -> {sha: 'G1'...}, {class: set(gid)}"""
    ids = {}
    for _job, sha in pairs:
        if sha not in ids:
            ids[sha] = f"G{len(ids) + 1}"
    by_class = {}
    for job, sha in pairs:
        by_class.setdefault(job["_class"], set()).add(ids[sha])
    return ids, by_class


def verdict_for(pairs):
    ids, by_class = groupify(pairs)
    if len(ids) == 1:
        return "identical", ids, by_class
    per_class_pure = all(len(v) == 1 for v in by_class.values())
    if per_class_pure and len(by_class) >= 2:
        return "clustered-by-CPU-class", ids, by_class
    return "other (within-class variance)", ids, by_class


lines = []
summary = {"classes": class_counts, "jobs": len(jobs)}

lines.append("# Determinism experiment — summary")
lines.append("")
lines.append(f"jobs: {len(jobs)} / CPU classes: {class_counts}")
ci_vals = set()
for j in jobs:
    ci = j["runner"]["cpu_independent"]
    ci_vals.add((ci["exists"], ci["bogus_control_rejected"],
                 ci["ci_equals_asm0"], ci["ci_differs_from_default"]))
lines.append(f"cpu-independent observations (exists, bogus_rejected, "
             f"ci==asm0, ci!=default): {sorted(ci_vals, key=str)}")
summary["cpu_independent"] = [
    {"exists": a, "bogus_rejected": b, "ci_eq_asm0": c, "ci_ne_default": d}
    for (a, b, c, d) in ci_vals]
lines.append(f"replica_ok: {[j.get('replica_ok') for j in jobs]}")
lines.append("")

# ---- E0
lines.append("## E0 — single path, current commands")
lines.append("")
lines.append("| scene | verdict | groups by class |")
lines.append("|---|---|---|")
e0_summary = {}
for si in ["11", "12", "16", "52", "3", "4"]:
    pairs = [(j, j["e0"][si]["sha"]) for j in jobs if si in j.get("e0", {})]
    if not pairs:
        lines.append(f"| {si} | NO DATA | |")
        continue
    v, ids, by_class = verdict_for(pairs)
    e0_summary[si] = v
    bc = "; ".join(f"{c}: {sorted(g)}" for c, g in sorted(by_class.items()))
    lines.append(f"| {si} | {v} | {bc} |")
summary["e0"] = e0_summary
lines.append("")

# ---- E2
lines.append("## E2 — split path vs single path on the same runner")
lines.append("")
e2_summary = {}
for si in ["11", "12"]:
    rows = [(j, j["e2"][si]) for j in jobs if si in j.get("e2", {})]
    same = [r["same_as_e0"] for _j, r in rows]
    deq = [r["dict_equal"] for _j, r in rows]
    e2_summary[si] = {"n": len(rows), "same_as_e0_all": all(same) and bool(same),
                      "dict_equal_all": all(deq) and bool(deq)}
    lines.append(f"- scene {si}: n={len(rows)}, framemd5 same as E0 in "
                 f"{sum(same)}/{len(rows)} jobs, scene dict identical in "
                 f"{sum(deq)}/{len(rows)} jobs")
summary["e2"] = e2_summary
lines.append("")

# ---- E1
lines.append("## E1 — capture points and variants")
lines.append("")
e1_summary = {}
for si in ["11", "12"]:
    rows = [j for j in jobs if si in j.get("e1", {})]
    if not rows:
        lines.append(f"### scene {si}: NO DATA")
        continue
    info = {}
    # 最初の分岐点
    if si == "11":
        pts = [("P1 (zoom filter out)", "p1"), ("P2 (zoom intermediate)", "p2_std"),
               ("P3 (final scene)", None)]
    else:
        pts = [("P2 (encode input frames)", "p2_std"),
               ("P3 (final scene)", None)]
    first_split = "no split observed"
    for label, key in pts:
        if key is None:
            pairs = [(j, j["e0"][si]["sha"]) for j in rows]
        else:
            pairs = [(j, j["e1"][si][key]["sha"]) for j in rows
                     if key in j["e1"][si]]
        if not pairs:
            continue
        v, _ids, _bc = verdict_for(pairs)
        info[label] = v
        if v != "identical" and first_split == "no split observed":
            first_split = label
    info["first_split"] = first_split
    lines.append(f"### scene {si}: first split point = {first_split}")
    for label, v in info.items():
        if label != "first_split":
            lines.append(f"- {label}: {v}")
    # 変種の統一性とコスト
    for var in ["v1", "v2", "v3"]:
        p3pairs = [(j, j["e1"][si][f"p3_{var}"]["sha"]) for j in rows
                   if f"p3_{var}" in j["e1"][si]]
        if not p3pairs:
            lines.append(f"- {var}: no data (skipped/absent)")
            info[var] = {"unified": None}
            continue
        v, _ids, _bc = verdict_for(p3pairs)
        unified = (v == "identical")
        ratios = []
        chain_ratios = []
        for j in rows:
            d = j["e1"][si]
            if f"enc_sec_{var}" in d and d.get("enc_sec_std", 0) > 0:
                ratios.append(d[f"enc_sec_{var}"] / d["enc_sec_std"])
            if si == "11" and f"zoom_sec_{var}" in d \
                    and d.get("zoom_sec_std", 0) > 0 \
                    and d.get("enc_sec_std", 0) > 0:
                chain_ratios.append(
                    (d[f"zoom_sec_{var}"] + d[f"enc_sec_{var}"])
                    / (d["zoom_sec_std"] + d["enc_sec_std"]))
        cost = (statistics.median(ratios) - 1) * 100 if ratios else None
        ccost = (statistics.median(chain_ratios) - 1) * 100 \
            if chain_ratios else None
        info[var] = {"unified": unified,
                     "enc_cost_pct": None if cost is None else round(cost, 1),
                     "chain_cost_pct": None if ccost is None else round(ccost, 1)}
        cmsg = f"enc cost {cost:+.1f}%" if cost is not None else "enc cost n/a"
        cmsg2 = f", chain cost {ccost:+.1f}%" if ccost is not None else ""
        lines.append(f"- {var}: unified across all jobs/classes = {unified} "
                     f"({v}), {cmsg}{cmsg2}")
    e1_summary[si] = info
summary["e1"] = e1_summary
lines.append("")

# ---- 青信号チェック
lines.append("## Green-light check (per REPORT §8)")
lines.append("")
gl = {}
for var in ["v1", "v2", "v3"]:
    ok_uni = all(e1_summary.get(si, {}).get(var, {}).get("unified")
                 for si in ["11", "12"])
    costs = []
    for si in ["11", "12"]:
        c = e1_summary.get(si, {}).get(var, {}).get("chain_cost_pct")
        if c is None:
            c = e1_summary.get(si, {}).get(var, {}).get("enc_cost_pct")
        if c is not None:
            costs.append(c)
    ok_cost = bool(costs) and max(costs) <= 5.0
    gl[var] = {"unified_both_scenes": bool(ok_uni),
               "cost_within_5pct": bool(ok_cost),
               "max_cost_pct": max(costs) if costs else None,
               "green": bool(ok_uni and ok_cost)}
    lines.append(f"- {var}: unified(11&12)={ok_uni}, "
                 f"max cost={max(costs) if costs else 'n/a'}%, "
                 f"GREEN={gl[var]['green']}")
summary["green_light"] = gl

text = "\n".join(lines) + "\n"
(outdir / "summary.md").write_text(text, encoding="utf-8")
(outdir / "summary.json").write_text(
    json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
print(text)
