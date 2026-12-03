"""Shared helpers: paths, state files, hook output."""
import json, os, sys, time
from contextlib import contextmanager

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

PLUGIN_ROOT = os.environ.get("CLAUDE_PLUGIN_ROOT", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KEEL_CMD = f'python3 "{PLUGIN_ROOT}/scripts/keel.py"'
SKIP_DIRS = {".git", ".keel", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build",
             ".next", ".nuxt", "target", ".cache", "coverage", ".idea", ".vscode", "vendor", ".turbo", "out"}
SCHEMA_VERSION = 1


def read_input():
    try:
        return json.loads(sys.stdin.read() or "{}")
    except Exception:
        return {}


def project_root(data=None):
    return (data or {}).get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()


def keel_dir(root, *sub):
    d = os.path.join(root, ".keel", *sub)
    os.makedirs(d, exist_ok=True)
    gi = os.path.join(root, ".keel", ".gitignore")
    if not os.path.exists(gi):
        with open(gi, "w") as f:
            f.write("# goal.md is worth committing; the rest is local\n*\n!.gitignore\n!goal.md\n")
    return d


@contextmanager
def locked(root, name):
    """Serialize read-modify-write of a state file across concurrent hooks."""
    path = os.path.join(keel_dir(root), name + ".lock")
    with open(path, "w") as lf:
        if fcntl:
            fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl:
                fcntl.flock(lf, fcntl.LOCK_UN)


def load_json(root, name, default):
    try:
        with open(os.path.join(keel_dir(root), name)) as f:
            return json.load(f)
    except Exception:
        return default


def save_json(root, name, obj):
    p = os.path.join(keel_dir(root), name)
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f)
    os.replace(tmp, p)


def read_goal(root):
    p = os.path.join(root, ".keel", "goal.md")
    return open(p).read().strip() if os.path.exists(p) else ""


def emit(event, context=None, user_msg=None):
    out = {}
    if context:
        out["hookSpecificOutput"] = {"hookEventName": event, "additionalContext": context}
    if user_msg:
        out["systemMessage"] = user_msg
    if out:
        print(json.dumps(out))


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def list_files(root, limit=20000):
    import subprocess
    try:
        r = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=root, capture_output=True,
                           text=True, timeout=10)
        if r.returncode == 0:
            return [f for f in r.stdout.splitlines()
                    if f and not any(p in SKIP_DIRS for p in f.split("/")[:-1])][:limit + 1]
    except Exception:
        pass
    files = []
    for d, dirs, names in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS and not x.startswith(".")]
        for n in names:
            files.append(os.path.relpath(os.path.join(d, n), root).replace(os.sep, "/"))
            if len(files) > limit:
                return files
    return files
