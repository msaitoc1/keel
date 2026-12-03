#!/usr/bin/env python3
"""Keel: keeps vibe-coded projects from exploding. Stdlib only.

Roles: Librarian (map + reuse), Diagnoser (router), Tracker (cost log), Auditor (cheaper changes).
"""
import os, subprocess, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from keel_common import (SKIP_DIRS, emit, keel_dir, load_json, locked, project_root, read_goal,  # noqa: E402
                         read_input, save_json)
import keel_auditor, keel_diagnoser, keel_librarian, keel_tracker  # noqa: E402

REMAP_AFTER_EDITS = 15
AUDIT_EVERY_TURNS = 10


def load_state(root):
    return load_json(root, "state.json", {"prompts": [], "edits": {}, "session": None, "edits_since_map": 0})


def save_state(root, st):
    st["prompts"] = st["prompts"][-30:]
    save_json(root, "state.json", st)


def hot_files(st, min_edits=4):
    return [(f, n) for f, n in sorted(st.get("edits", {}).items(), key=lambda x: -x[1]) if n >= min_edits]


# ---------- checkpoints (shadow git repo, never touches the user's .git) ----------
def git(root, *args, check=False):
    env = dict(os.environ, GIT_DIR=os.path.join(root, ".keel", "snap.git"), GIT_WORK_TREE=root,
               GIT_AUTHOR_NAME="keel", GIT_AUTHOR_EMAIL="keel@local", GIT_COMMITTER_NAME="keel",
               GIT_COMMITTER_EMAIL="keel@local")
    r = subprocess.run(["git", *args], cwd=root, env=env, capture_output=True, text=True, timeout=30)
    if check and r.returncode:
        raise RuntimeError(r.stderr.strip())
    return r


def checkpoint(root, label):
    gd = os.path.join(root, ".keel", "snap.git")
    if not os.path.exists(gd):
        keel_dir(root)
        git(root, "init", "-q", check=True)
        with open(os.path.join(gd, "info", "exclude"), "a") as f:
            f.write("\n" + "\n".join(f"{d}/" for d in SKIP_DIRS) + "\n*.log\n.env\n.env.*\n")
        git(root, "config", "core.autocrlf", "false")
    git(root, "add", "-A", check=True)
    git(root, "commit", "-q", "--allow-empty", "--no-verify", "-m", label[:200], check=True)
    return git(root, "rev-parse", "--short", "HEAD").stdout.strip()


def checkpoints(root):
    r = git(root, "log", "--format=%H%x09%ct%x09%s", "-n", "15")
    return [l.split("\t", 2) for l in r.stdout.splitlines() if l.count("\t") >= 2] if r.returncode == 0 else []


def ago(ts):
    s = int(time.time() - int(ts))
    return f"{s}s" if s < 60 else f"{s // 60}m" if s < 3600 else f"{s // 3600}h" if s < 86400 else f"{s // 86400}d"


# ---------- hooks ----------
def on_session_start(data):
    root = project_root(data)
    st = load_state(root)
    if st.get("session") != data.get("session_id"):
        st["session"] = data.get("session_id")
        st["edits"] = {k: v // 2 for k, v in st.get("edits", {}).items() if v // 2}  # decay: "lately" means lately
    text, info = keel_librarian.build_map(root, hot_files(st, 2))
    st["edits_since_map"] = 0
    save_state(root, st)
    keel_tracker.log(root, "session", session=data.get("session_id"), source=data.get("source"),
                     files=info["files"], symbols=info["symbols"], stack=info["stack"], langs=info["langs"])
    ctx = text
    findings = keel_auditor.load_findings(root)
    if findings and findings[0]["severity"] >= 2:
        ctx += "\nTop project audit finding: " + findings[0]["title"] + " " + findings[0]["action"]
    msg = None
    if data.get("source") not in ("compact", "resume"):
        what = ", ".join(info["stack"][:3]) or ", ".join(list(info["langs"])[:2]) or "empty project"
        msg = f"⚓ Keel: mapped {info['files']} files ({what}). Undo any request with /keel:undo."
    emit("SessionStart", ctx, msg)


def on_prompt(data):
    root = project_root(data)
    prompt = (data.get("prompt") or "").strip()
    if not prompt or prompt.startswith("/"):
        return
    st = load_state(root)
    try:
        sha = checkpoint(root, "before: " + " ".join(prompt.split())[:80])
    except Exception as e:
        sha = None
        print(f"keel: checkpoint skipped ({e})", file=sys.stderr)

    route, ctx, user, repeat, topic = keel_diagnoser.route(prompt, st["prompts"], hot_files(st), read_goal(root),
                                                           keel_auditor.load_findings(root))
    st["prompts"].append({"t": int(time.time()), "route": route, "topic": topic})
    turn = keel_tracker.start_turn(root, data.get("session_id"), route, prompt, repeat)
    if sha:
        keel_tracker.log(root, "checkpoint", session=data.get("session_id"), turn=turn, sha=sha)

    if st.get("edits_since_map", 0) >= REMAP_AFTER_EDITS:
        text, _ = keel_librarian.build_map(root, hot_files(st, 2))
        st["edits_since_map"] = 0
        ctx.append("Updated " + text)
    save_state(root, st)
    emit("UserPromptSubmit", "\n\n".join(ctx) or None, user)


def _edit_text(tool, ti):
    if tool == "Write":
        return ti.get("content") or "", "", ti.get("content") or ""
    if tool == "MultiEdit":
        eds = ti.get("edits") or []
        new = "\n".join(e.get("new_string", "") for e in eds)
        return new, "\n".join(e.get("old_string", "") for e in eds), new
    return ti.get("new_string") or "", ti.get("old_string") or "", ti.get("new_string") or ""


def on_post_edit(data):
    root = project_root(data)
    tool, ti = data.get("tool_name", ""), data.get("tool_input") or {}
    path = ti.get("file_path") or ti.get("notebook_path")
    if not path:
        return
    rel = os.path.relpath(path, root).replace(os.sep, "/") if os.path.isabs(path) else path
    if rel.startswith("..") or rel.startswith(".keel/"):
        return
    new, old, scan = _edit_text(tool, ti)
    keel_tracker.record_edit(root, data.get("session_id"), tool, rel, new.count("\n") + bool(new),
                             old.count("\n") + bool(old))
    with locked(root, "state"):
        st = load_state(root)
        st.setdefault("edits", {})[rel] = st["edits"].get(rel, 0) + 1
        st["edits_since_map"] = st.get("edits_since_map", 0) + 1
        save_state(root, st)
    ctx, dups = keel_librarian.check_new_code(root, rel, scan)
    for d in dups:
        keel_tracker.log(root, "duplicate", session=data.get("session_id"), file=rel, **d)
    keel_librarian.reindex_file(root, rel)
    emit("PostToolUse", ctx)


def on_stop(data):
    root = project_root(data)
    time.sleep(1.5)  # the transcript is written asynchronously; let it catch up
    keel_tracker.end_turn(root, data)
    t = load_json(root, "tracker.json", {})
    if t.get("turns_since_audit", 0) >= AUDIT_EVERY_TURNS:
        with locked(root, "tracker"):
            t = load_json(root, "tracker.json", {})
            t["turns_since_audit"] = 0
            save_json(root, "tracker.json", t)
        keel_auditor.run_audit(root)


def on_subagent_stop(data):
    time.sleep(1.0)
    keel_tracker.end_agent(project_root(data), data)


# ---------- user commands ----------
def cmd_undo(root, arg):
    cps = checkpoints(root)
    if not cps:
        print("No checkpoints yet. Keel saves one before each request.")
        return
    if not arg:
        print("Checkpoints (newest first). Restore with /keel:undo <number>:")
        for i, (_, ts, msg) in enumerate(cps, 1):
            print(f"  {i}. {msg}  ({ago(ts)} ago)")
        return
    try:
        sha, ts, msg = cps[int(arg) - 1]
    except Exception:
        print(f"No checkpoint {arg}. Run /keel:undo to see the list.")
        return
    checkpoint(root, f"before: undo to '{msg[8:60]}'")  # so the undo itself can be undone
    for f in git(root, "diff", "--name-only", "--diff-filter=A", sha, "HEAD").stdout.splitlines():
        try:
            os.remove(os.path.join(root, f))
        except OSError:
            pass
    git(root, "checkout", sha, "--", ".", check=True)
    keel_tracker.log(root, "undo", to_sha=sha[:7], label=msg)
    print(f"Restored to {msg} ({ago(ts)} ago). Undo this with /keel:undo 1.")


def cmd_goal(root, text):
    text = text.strip()
    if not text:
        print(read_goal(root) or "No goal set.")
        return
    with open(os.path.join(keel_dir(root), "goal.md"), "w") as f:
        f.write(text + "\n")
    keel_tracker.log(root, "goal", text=text)
    print("Goal saved: " + text)


def main():
    if len(sys.argv) < 2:
        print("usage: keel.py undo [n] | goal <text> | map | cost [days] | audit")
        return
    cmd, rest = sys.argv[1], " ".join(sys.argv[2:]).strip()
    hooks = {"session-start": on_session_start, "prompt": on_prompt, "post-edit": on_post_edit,
             "stop": on_stop, "subagent-stop": on_subagent_stop}
    try:
        if cmd in hooks:
            hooks[cmd](read_input())
            return
        root = project_root()
        if cmd == "undo":
            cmd_undo(root, rest)
        elif cmd == "goal":
            cmd_goal(root, rest)
        elif cmd == "map":
            print(keel_librarian.build_map(root, hot_files(load_state(root), 2))[0])
        elif cmd == "cost":
            print(keel_tracker.cost_summary(root, int(rest) if rest.isdigit() else None))
        elif cmd == "audit":
            print(keel_auditor.run_audit(root)[1])
        else:
            print(f"unknown command: {cmd}")
    except Exception as e:  # a helper must never break the user's session
        print(f"keel: {type(e).__name__}: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
