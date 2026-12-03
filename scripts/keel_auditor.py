"""Auditor: audits the user's project (never Keel itself) from Tracker + Librarian data. No model calls."""
import json, os, re, time
from collections import defaultdict
from keel_common import keel_dir, now_iso
from keel_librarian import ENTRY_HINT, GENERIC, build_index, tokens
from keel_tracker import read_events

DAY = 86400


def _kw(*paths_or_names):
    out = set()
    for x in paths_or_names:
        base = os.path.splitext(os.path.basename(x))[0]
        out |= {t for t in tokens(base.replace("-", "_").replace(".", "_")) if len(t) > 2}
        out.add(base.lower())
    return sorted(out)


def run_audit(root):
    idx = build_index(root)
    evs = read_events(root)
    turns = [e for e in evs if e["type"] == "turn"]
    agents = [e for e in evs if e["type"] == "agent"]
    findings = []
    total = sum(e.get("cost_usd", 0) for e in turns + agents)

    # 1. where the money goes, by file
    by_file = defaultdict(float)
    for e in turns:
        fs = e.get("files") or []
        for f in fs:
            by_file[f] += e.get("cost_usd", 0) / len(fs)
    if total > 0:
        for f, c in sorted(by_file.items(), key=lambda x: -x[1])[:2]:
            share = c / total
            if share >= 0.2:
                findings.append({"id": "cost-hotspot", "severity": 2, "files": [f], "keywords": _kw(f),
                                 "title": f"{f} drew {share:.0%} of spend (${c:.2f}).",
                                 "action": "Check whether it mixes several jobs; splitting it makes each fix cheaper."})

    # 2. fix loops: 3+ bug turns in a row touching the same file
    run, run_files = [], set()
    loops = []
    for e in turns:
        fs = set(e.get("files") or [])
        if e.get("route") == "bug" and (not run or fs & run_files or not fs):
            run.append(e)
            run_files |= fs
        else:
            if len(run) >= 3:
                loops.append((run, run_files))
            run, run_files = ([e], fs) if e.get("route") == "bug" else ([], set())
    if len(run) >= 3:
        loops.append((run, run_files))
    for run, fs in loops[-2:]:
        c = sum(e.get("cost_usd", 0) for e in run)
        fl = sorted(fs)[:3]
        findings.append({"id": "fix-loop", "severity": 3, "files": fl, "keywords": _kw(*fl),
                         "title": f"Fix loop: {len(run)} bug fixes in a row on {', '.join(fl) or 'the same area'} "
                                  f"(${c:.2f}).",
                         "action": "Likely a structural mismatch. Ask keel:debugger for the root cause, or "
                                   "/keel:undo to before the loop and rebuild that part on purpose."})

    # 3. duplicate helpers
    groups = defaultdict(list)
    for s in idx["symbols"]:
        if s["name"].lower() in GENERIC or ENTRY_HINT.search(s["file"]):
            continue
        tk = tokens(s["name"])
        if len(tk) >= 2:
            groups[tk].append(s)
    dups = [g for g in groups.values() if len({s["file"] for s in g}) > 1]
    for g in sorted(dups, key=len, reverse=True)[:3]:
        where = ", ".join(f"{s['name']} ({s['file']})" for s in g[:3])
        findings.append({"id": "duplicate", "severity": 2, "files": [s["file"] for s in g[:3]],
                         "keywords": _kw(*[s["file"] for s in g[:3]], g[0]["name"]),
                         "title": f"Same helper written more than once: {where}.",
                         "action": "Keep one, point the others at it. Fewer copies means fewer places a bug hides."})

    # 4. probably-unused code (the 'maintainer' job)
    stale = [s for s in idx["symbols"] if s["refs"] == 0 and s["name"].lower() not in GENERIC
             and not ENTRY_HINT.search(s["file"]) and time.time() - s["mtime"] > 14 * DAY]
    if stale:
        names = ", ".join(f"{s['name']} ({s['file']})" for s in stale[:4])
        findings.append({"id": "unused", "severity": 1, "files": sorted({s["file"] for s in stale})[:5],
                         "keywords": _kw(*[s["name"] for s in stale[:4]]),
                         "title": f"{len(stale)} function(s) nobody calls and untouched for 2+ weeks, e.g. {names}.",
                         "action": "Delete, or wire them in if they were meant to be used. Dead code still costs "
                                   "tokens every time Claude reads the file."})

    # 5. big files that keep getting edited
    edits = defaultdict(int)
    for e in evs:
        if e["type"] == "edit":
            edits[e["file"]] += 1
    sizes = {s["file"]: s["lines"] for s in idx["symbols"]}
    for f, n in sorted(edits.items(), key=lambda x: -x[1])[:5]:
        if sizes.get(f, 0) > 500 and n >= 5:
            findings.append({"id": "big-file", "severity": 2, "files": [f], "keywords": _kw(f),
                             "title": f"{f} is {sizes[f]} lines and was edited {n} times.",
                             "action": "Split it by job. Claude rereads the whole file on each edit."})

    # 6. context bloat
    recent = turns[-20:]
    if len(recent) >= 5:
        avg_in = sum(e.get("input", 0) + e.get("cache_read", 0) + e.get("cache_write", 0) for e in recent) / len(recent)
        if avg_in > 150_000:
            findings.append({"id": "context", "severity": 2, "files": [], "keywords": [],
                             "title": f"Replies read ~{avg_in / 1000:.0f}k tokens of context each.",
                             "action": "Run /clear between unrelated tasks; Keel's map carries the essentials over."})

    # 7. expensive model on cheap requests
    cheap_kinds = [e for e in turns if e.get("route") in ("question", "chore")]
    big_model = sum(e.get("cost_usd", 0) for e in cheap_kinds
                    if any(re.search(r"opus|fable|mythos", m) for m in (e.get("models") or {})))
    if total > 0 and big_model / total > 0.25:
        findings.append({"id": "model-mix", "severity": 1, "files": [], "keywords": [],
                         "title": f"{big_model / total:.0%} of spend was a top-tier model answering simple questions.",
                         "action": "Use /model sonnet (or haiku) for quick questions and switch back for hard work."})

    findings.sort(key=lambda f: -f["severity"])
    report = {"v": 1, "generated": now_iso(), "total_cost_usd": round(total, 4), "turns": len(turns),
              "symbols": len(idx["symbols"]), "findings": findings}
    d = keel_dir(root)
    with open(os.path.join(d, "audit.json"), "w") as f:
        json.dump(report, f, indent=1)
    md = [f"# Project audit ({report['generated'][:10]}): ${total:.2f} spent on this project over {len(turns)} replies"]
    md += [f"{i}. {f['title']} {f['action']}" for i, f in enumerate(findings[:6], 1)] or ["Nothing worth fixing."]
    with open(os.path.join(d, "audit.md"), "w") as f:
        f.write("\n".join(md) + "\n")
    return report, "\n".join(md)


def load_findings(root):
    try:
        return json.load(open(os.path.join(root, ".keel", "audit.json"))).get("findings", [])
    except Exception:
        return []
