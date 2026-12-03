"""Diagnoser: a quick, free (no model call) router. Classifies each request and adds one line of guidance."""
import re
from collections import Counter

ROUTES = [  # first match wins
    ("bug", re.compile(r"\b(bugs?|broken|breaks?|doesn'?t work|does not work|not working|isn'?t working|errors?|"
                       r"crash\w*|fails?|failing|failed|wrong|undefined|null|exception|traceback|blank|nothing happens|"
                       r"stuck|freez\w*|glitch\w*|weird|fix\w*|still|again)\b", re.I)),
    ("design", re.compile(r"\b(ui|ux|design|layout|style|styling|css|colou?rs?|fonts?|looks?|pretty|ugly|spacing|"
                          r"responsive|mobile view|theme|animation|mock\s?up|wireframe)\b", re.I)),
    ("refactor", re.compile(r"\b(refactor\w*|clean ?up|restructur\w*|reorgani[sz]\w*|simplif\w*|rename|split|"
                            r"dedupe|consolidat\w*|migrat\w*)\b", re.I)),
    ("feature", re.compile(r"\b(add|build|create|make|implement|new|support|integrate|allow|let users?|feature|"
                           r"page|screen|endpoint|button)\b", re.I)),
    ("question", re.compile(r"^(what|why|how|where|which|who|when|can|could|should|is|are|does|do|explain)\b|\?\s*$",
                            re.I)),
]
STOP = set("the a an and or but to of in on for with is it this that be are was my me i you we can do does dont don't "
           "not now still again fix please make just when what why how its it's at from by as so if then there have has "
           "work working broken bug error errors wrong page app button add new build create".split())


def classify(prompt):
    for name, rx in ROUTES:
        if rx.search(prompt):
            return name
    return "chore"


def topic(prompt):
    return {w for w in re.findall(r"[a-z][a-z0-9_-]{2,}", prompt.lower()) if w not in STOP}


def route(prompt, history, hot_files, goal, audit_findings):
    """Return (route, context_lines, user_line, repeat_flag). history = recent prompt records."""
    r = classify(prompt)
    tp = topic(prompt)
    ctx, user, repeat = [], None, False
    recent = history[-5:]
    if r == "bug":
        bug_recent = [p for p in recent if p.get("route") == "bug"]
        shared = Counter(w for p in bug_recent for w in tp & set(p.get("topic", [])))
        same = [w for w, _ in shared.most_common(2)]
        n = len(bug_recent) + 1
        if n >= 3 or (n >= 2 and (same or hot_files)):
            repeat = True
            facts = [f"Keel: repeat-bug signal, fix request {n} of the last {len(recent) + 1} messages"]
            if same:
                facts.append("same topic as earlier fixes: " + ", ".join(same))
            if hot_files:
                facts.append("most-patched files: " + ", ".join(f"{f} ({c} edits)" for f, c in hot_files[:3]))
            ctx.append("; ".join(facts) + ". Repeated patches in one area usually mean the structure doesn't fit what "
                       "the project needs" + (f" (goal: {goal})" if goal else "") + ". Recommended: hand diagnosis to "
                       "the keel:debugger agent (fresh context, so it's cheaper and unbiased by earlier attempts), then "
                       "state the root cause in one or two sentences and whether it's structural. If structural, "
                       "propose that fix (and mention /keel:undo) before another patch.")
            user = f"⚓ Keel: fix #{n}" + (f" on '{same[0]}'" if same else "") + \
                   ". Asking for the root cause first. /keel:undo rolls back."
        else:
            ctx.append("Keel route: bug. Name the likely root cause in one sentence before editing, and fix the cause "
                       "rather than the symptom.")
    elif r == "feature":
        big = len(prompt.split()) > 25 or re.search(r"\b(system|dashboard|auth|login|payments?|database|api|sync)\b",
                                                    prompt, re.I)
        line = "Keel route: feature. Check the Keel map's reuse list first"
        if big:
            line += "; for multi-file work, ask the keel:librarian agent what already exists before writing new code"
            if not goal:
                line += ". The project goal isn't set: ask the user one short question about who it's for first"
        ctx.append(line + ".")
    elif r == "refactor":
        ctx.append("Keel route: refactor. Keep behavior identical; reuse existing helpers; mention /keel:undo if "
                   "the change is large.")
    # question / design / chore: no extra tokens
    if r in ("bug", "feature", "refactor"):
        for f in audit_findings or []:
            if tp & set(f.get("keywords", [])):
                ctx.append("Related project audit finding: " + f["title"])
                break
    return r, ctx, user, repeat, sorted(tp)[:20]
