"""Tracker: logs prompts, edits, and token cost to .keel/log/events.jsonl (schema v1, see schema/events.schema.json)."""
import json, os, re, time
from keel_common import SCHEMA_VERSION, keel_dir, load_json, locked, now_iso, save_json

# USD per million tokens: (input, output, cache_read). Cache writes: 1.25x input (5m), 2x input (1h).
# Anthropic first-party API list prices, cached 2026-11-03. Subscription plans don't bill per token:
# treat the number as "what this would cost on the API", which is still the right relative measure.
PRICES = {
    "claude-fable-5-2": (8, 40, 0.20), "claude-mythos-5-2": (8, 40, 0.20),
    "claude-fable-5-1": (10, 50, 1.0), "claude-mythos-5-1": (10, 50, 1.0), "claude-fable-5": (10, 50, 1.0),
    "claude-opus-5-5": (4, 20, 0.20), "claude-opus-5": (5, 25, 0.50),
    "claude-opus-4-8": (5, 25, 0.50), "claude-opus-4-7": (5, 25, 0.50), "claude-opus-4-6": (5, 25, 0.50),
    "claude-opus-4-5": (5, 25, 0.50),
    "claude-sonnet-5-5": (2, 10, 0.10), "claude-sonnet-5": (2, 10, 0.20),
    "claude-sonnet-4-6": (3, 15, 0.30), "claude-sonnet-4-5": (3, 15, 0.30),
    "claude-haiku-5-5": (0.10, 0.50, 0.01), "claude-haiku-4-5": (1, 5, 0.10),
}


def price_for(model):
    m = re.sub(r"(-\d{8}|\[.*\]|@.*)$", "", (model or "").split("/")[-1]).replace("anthropic.", "")
    m = re.sub(r"^(global|us|eu|apac)\.", "", m)
    for k in sorted(PRICES, key=len, reverse=True):
        if m.startswith(k):
            return PRICES[k]
    return None


def cost_of(model, u):
    p = price_for(model)
    if not p:
        return None
    pin, pout, pread = p
    cc = u.get("cache_creation") or {}
    w5 = cc.get("ephemeral_5m_input_tokens")
    w1h = cc.get("ephemeral_1h_input_tokens") or 0
    if w5 is None:
        w5 = (u.get("cache_creation_input_tokens") or 0) - w1h
    return (u.get("input_tokens", 0) * pin + u.get("output_tokens", 0) * pout + (u.get("cache_read_input_tokens") or 0)
            * pread + w5 * pin * 1.25 + w1h * pin * 2) / 1e6


def log(root, type_, **fields):
    ev = {"v": SCHEMA_VERSION, "ts": now_iso(), "type": type_, **fields}
    with open(os.path.join(keel_dir(root, "log"), "events.jsonl"), "a") as f:
        f.write(json.dumps(ev, separators=(",", ":")) + "\n")
    return ev


def read_events(root, types=None):
    p = os.path.join(root, ".keel", "log", "events.jsonl")
    if not os.path.exists(p):
        return []
    out = []
    for line in open(p):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not types or e.get("type") in types:
            out.append(e)
    return out


# ---------- turn bookkeeping ----------
def start_turn(root, session, route, prompt, repeat):
    with locked(root, "tracker"):
        t = load_json(root, "tracker.json", {})
        t["turn"] = t.get("turn", 0) + 1
        t["turn_started"] = time.time()
        t["turn_route"] = route
        save_json(root, "tracker.json", t)
    log(root, "prompt", session=session, turn=t["turn"], route=route, repeat_bug=repeat, chars=len(prompt),
        text=" ".join(prompt.split())[:120])
    return t["turn"]


def record_edit(root, session, tool, file_rel, added, removed):
    with locked(root, "tracker"):
        t = load_json(root, "tracker.json", {})
        files = t.setdefault("turn_files", [])
        if file_rel not in files:
            files.append(file_rel)
        save_json(root, "tracker.json", t)
    log(root, "edit", session=session, turn=t.get("turn", 0), tool=tool, file=file_rel, added=added, removed=removed)


def _usage_from_transcript(path, start_offset, seen):
    """Sum usage of assistant messages after start_offset. Lines of one message repeat usage: count each id once."""
    per_model, new_offset = {}, start_offset
    try:
        with open(path, "rb") as f:
            f.seek(start_offset)
            for raw in f:
                if not raw.endswith(b"\n"):
                    break  # partial line still being written
                new_offset += len(raw)
                try:
                    j = json.loads(raw)
                except ValueError:
                    continue
                if j.get("type") != "assistant":
                    continue
                m = j.get("message") or {}
                mid, model, u = m.get("id") or j.get("requestId"), m.get("model"), m.get("usage")
                if not u or not model or model.startswith("<") or mid in seen:
                    continue
                seen.append(mid)
                agg = per_model.setdefault(model, {"input": 0, "output": 0, "cache_write": 0, "cache_read": 0,
                                                   "cost_usd": 0.0, "priced": True})
                agg["input"] += u.get("input_tokens", 0)
                agg["output"] += u.get("output_tokens", 0)
                agg["cache_write"] += u.get("cache_creation_input_tokens") or 0
                agg["cache_read"] += u.get("cache_read_input_tokens") or 0
                c = cost_of(model, u)
                if c is None:
                    agg["priced"] = False
                else:
                    agg["cost_usd"] += c
    except OSError:
        pass
    return per_model, new_offset


def _rollup(per_model):
    tot = {"input": 0, "output": 0, "cache_write": 0, "cache_read": 0, "cost_usd": 0.0}
    for agg in per_model.values():
        for k in tot:
            tot[k] += agg[k]
    tot["cost_usd"] = round(tot["cost_usd"], 6)
    for agg in per_model.values():
        agg["cost_usd"] = round(agg["cost_usd"], 6)
    return tot


def end_turn(root, data):
    path = data.get("transcript_path")
    if not path:
        return None
    path = os.path.expanduser(path)
    with locked(root, "tracker"):
        t = load_json(root, "tracker.json", {})
        offs = t.setdefault("offsets", {})
        seen = t.setdefault("seen", [])
        per_model, offs[path] = _usage_from_transcript(path, offs.get(path, 0), seen)
        t["seen"] = seen[-200:]
        files, turn, route = t.get("turn_files", []), t.get("turn", 0), t.get("turn_route")
        started = t.get("turn_started")
        t["turn_files"] = []
        t["turns_since_audit"] = t.get("turns_since_audit", 0) + 1
        save_json(root, "tracker.json", t)
    if not per_model:
        return None
    tot = _rollup(per_model)
    return log(root, "turn", session=data.get("session_id"), turn=turn, route=route, files=files,
               duration_s=round(time.time() - started, 1) if started else None, models=per_model, **tot)


def end_agent(root, data):
    path = data.get("agent_transcript_path")
    if not path:
        return None
    per_model, _ = _usage_from_transcript(os.path.expanduser(path), 0, [])
    if not per_model:
        return None
    t = load_json(root, "tracker.json", {})
    tot = _rollup(per_model)
    return log(root, "agent", session=data.get("session_id"), turn=t.get("turn", 0),
               agent_type=data.get("agent_type"), agent_id=data.get("agent_id"), models=per_model, **tot)


# ---------- summaries ----------
def cost_summary(root, days=None):
    evs = read_events(root, {"turn", "agent", "prompt"})
    if days:
        cutoff = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * 86400))
        evs = [e for e in evs if e["ts"] >= cutoff]
    spend = [e for e in evs if e["type"] in ("turn", "agent")]
    if not spend:
        return "No cost data yet. Keel logs it after each reply."
    total = sum(e.get("cost_usd", 0) for e in spend)
    by_route, by_file, by_agent = {}, {}, {}
    for e in spend:
        if e["type"] == "agent":
            k = e.get("agent_type") or "agent"
            by_agent[k] = by_agent.get(k, 0) + e["cost_usd"]
            continue
        r = e.get("route") or "other"
        by_route[r] = by_route.get(r, 0) + e["cost_usd"]
        fs = e.get("files") or []
        for f in fs:
            by_file[f] = by_file.get(f, 0) + e["cost_usd"] / len(fs)
    turns = sum(1 for e in spend if e["type"] == "turn")

    def top(d, n=3):
        return ", ".join(f"{k} ${v:.2f}" for k, v in sorted(d.items(), key=lambda x: -x[1])[:n])
    lines = [f"Spend{' (last %dd)' % days if days else ''}: ${total:.2f} over {turns} replies "
             f"(API-rate estimate)."]
    if by_route:
        lines.append("By kind of request: " + top(by_route, 5))
    if by_file:
        lines.append("Costliest files: " + top(by_file))
    if by_agent:
        lines.append("Subagents: " + top(by_agent))
    return "\n".join(lines)
