"""Librarian: indexes the project's functions, keeps the tiny shared map, flags duplicates."""
import os, re, time
from collections import Counter
from keel_common import KEEL_CMD, keel_dir, list_files, load_json, save_json, read_goal

EXT_LANG = {".py": "Python", ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".ts": "TypeScript",
            ".tsx": "TypeScript", ".go": "Go", ".rs": "Rust", ".java": "Java", ".kt": "Kotlin", ".swift": "Swift",
            ".rb": "Ruby", ".php": "PHP", ".cs": "C#", ".cpp": "C++", ".c": "C", ".h": "C", ".vue": "Vue",
            ".svelte": "Svelte", ".dart": "Dart", ".html": "HTML", ".css": "CSS", ".scss": "CSS", ".sql": "SQL",
            ".ipynb": "Notebook"}
NOTABLE = ["next", "react", "vue", "svelte", "@sveltejs/kit", "nuxt", "astro", "express", "fastify", "hono", "vite",
           "tailwindcss", "prisma", "drizzle-orm", "@supabase/supabase-js", "firebase", "mongoose", "pg", "sqlite3",
           "better-sqlite3", "electron", "react-native", "expo", "three", "socket.io", "stripe", "openai",
           "@anthropic-ai/sdk", "zod", "@trpc/server", "redux", "zustand",
           "flask", "django", "fastapi", "streamlit", "gradio", "pandas", "numpy", "torch", "tensorflow",
           "scikit-learn", "sqlalchemy", "pydantic", "requests", "anthropic", "langchain", "celery", "pytest"]
CODE_EXT = {".py", ".js", ".jsx", ".mjs", ".ts", ".tsx", ".go", ".vue", ".svelte"}
DEF_RX = {
    "py": re.compile(r"^(?:async\s+)?(def|class)\s+([A-Za-z]\w*)", re.M),
    "js": re.compile(r"^(?:export\s+)?(?:default\s+)?(?:async\s+)?(function\*?|class|const|let)\s+([A-Za-z_$][\w$]*)"
                     r"(?=\s*(?:\(|=\s*(?:async\s*)?(?:\(|function|[A-Za-z_$][\w$]*\s*=>)|extends|\{|<))", re.M),
    "go": re.compile(r"^func\s+(?:\([^)]*\)\s*)?()([A-Za-z]\w*)", re.M),
}
GENERIC = {"main", "init", "index", "default", "app", "setup", "handler", "handle", "render", "run", "get", "set",
           "update", "create", "delete", "test", "start", "stop", "props", "config", "constructor", "page", "layout",
           "home", "load", "loader", "action", "middleware", "route", "router", "server", "client", "helper", "utils"}
ENTRY_HINT = re.compile(r"(^|/)(pages|app|routes|api|tests?|__tests__|migrations|scripts)/|(^|/)(main|index|app|"
                        r"server|manage|setup|conftest)\.\w+$|\.(test|spec)\.\w+$|(^|/)test_")
FILLER = {"the", "a", "an", "to", "of", "for", "my", "do", "get", "new", "helper", "util", "fn", "func"}
WORD = re.compile(r"[A-Za-z_$][\w$]{2,}")
MAX_BYTES = 200_000


def lang_of(path):
    ext = os.path.splitext(path)[1]
    return "py" if ext == ".py" else "go" if ext == ".go" else "js" if ext in CODE_EXT else None


def definitions(text, lang):
    rx = DEF_RX.get(lang)
    if not rx:
        return []
    out = []
    for m in rx.finditer(text):
        name = m.group(2)
        if name.startswith("_"):
            continue
        out.append((name, text.count("\n", 0, m.start()) + 1))
    return out


def tokens(name):
    parts = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).replace("$", "").lower().split("_")
    return frozenset(p[:-1] if len(p) > 3 and p.endswith("s") else p for p in parts if p and p not in FILLER)


def similar(a, b):
    if a == b:
        return True
    ta, tb = tokens(a), tokens(b)
    if len(ta) < 2 or len(tb) < 2:
        return False
    return ta == tb or len(ta & tb) / len(ta | tb) >= 0.75


# ---------- index ----------
def build_index(root, files=None):
    files = files if files is not None else list_files(root)
    symbols, words_by_file = [], {}
    for f in files:
        lang = lang_of(f)
        if not lang:
            continue
        p = os.path.join(root, f)
        try:
            if os.path.getsize(p) > MAX_BYTES:
                continue
            text = open(p, errors="ignore").read()
            mtime = int(os.path.getmtime(p))
        except OSError:
            continue
        words_by_file[f] = set(WORD.findall(text))
        for name, line in definitions(text, lang):
            symbols.append({"name": name, "file": f, "line": line, "lines": text.count("\n") + 1, "mtime": mtime})
    df = Counter()
    for ws in words_by_file.values():
        df.update(ws)
    for s in symbols:
        own = 1 if s["name"] in words_by_file.get(s["file"], ()) else 0
        s["refs"] = df[s["name"]] - own  # number of OTHER files that mention it
    idx = {"v": 1, "built": int(time.time()), "files": len(files), "symbols": symbols}
    save_json(root, "library.json", idx)
    return idx


def load_index(root):
    return load_json(root, "library.json", {"symbols": []})


def check_new_code(root, file_rel, new_text):
    """Return (context, duplicates) when freshly written code re-creates an existing helper."""
    lang = lang_of(file_rel)
    if not lang or not new_text:
        return None, []
    idx = load_index(root)
    existing_here = {s["name"] for s in idx["symbols"] if s["file"] == file_rel}
    dups = []
    for name, _ in definitions(new_text, lang):
        if name in existing_here or name.lower() in GENERIC:
            continue
        cands = [s for s in idx["symbols"] if s["file"] != file_rel and s["name"].lower() not in GENERIC
                 and similar(name, s["name"])]
        if cands:  # prefer an exact match in meaning, then the most-used helper
            s = max(cands, key=lambda c: (tokens(c["name"]) == tokens(name), c.get("refs", 0)))
            dups.append({"name": name, "existing": s["name"], "at": f"{s['file']}:{s['line']}"})
    if not dups:
        return None, []
    lines = [f"`{d['name']}` looks like existing `{d['existing']}` ({d['at']})" for d in dups[:3]]
    return ("Keel Librarian: " + "; ".join(lines) + ". Reuse or extend the existing one unless there's a clear "
            "reason not to, and say which in one line."), dups


def reindex_file(root, file_rel):
    """Cheap single-file refresh after an edit (refs left as-is until the next full build)."""
    idx = load_index(root)
    if "symbols" not in idx:
        return
    lang = lang_of(file_rel)
    try:
        text = open(os.path.join(root, file_rel), errors="ignore").read()
    except OSError:
        text = ""
    old = {s["name"]: s.get("refs", 0) for s in idx["symbols"] if s["file"] == file_rel}
    idx["symbols"] = [s for s in idx["symbols"] if s["file"] != file_rel]
    if lang and text:
        n = text.count("\n") + 1
        for name, line in definitions(text, lang):
            idx["symbols"].append({"name": name, "file": file_rel, "line": line, "lines": n,
                                   "mtime": int(time.time()), "refs": old.get(name, 0)})
    save_json(root, "library.json", idx)


# ---------- the tiny shared map ----------
def detect_stack(root):
    import json
    found = []
    pkg = os.path.join(root, "package.json")
    if os.path.exists(pkg):
        try:
            j = json.load(open(pkg))
            deps = {**j.get("dependencies", {}), **j.get("devDependencies", {})}
            found += [d for d in NOTABLE if d in deps]
        except Exception:
            pass
    pytxt = ""
    for n in ("requirements.txt", "pyproject.toml", "Pipfile"):
        p = os.path.join(root, n)
        if os.path.exists(p):
            pytxt += open(p, errors="ignore").read().lower()
    for d in NOTABLE:
        if pytxt and re.search(r"(^|[\s\"'])" + re.escape(d) + r"\b", pytxt, re.M):
            found.append(d)
    for marker, name in (("Cargo.toml", "cargo"), ("go.mod", "go modules"), ("Dockerfile", "docker"),
                         ("supabase", "supabase"), ("vercel.json", "vercel")):
        if os.path.exists(os.path.join(root, marker)):
            found.append(name)
    return list(dict.fromkeys(found))


def build_map(root, hot_files=None, max_chars=1600):
    files = list_files(root)
    idx = build_index(root, files)
    langs = Counter(EXT_LANG[os.path.splitext(f)[1]] for f in files if os.path.splitext(f)[1] in EXT_LANG)
    top = Counter(f.split("/")[0] + ("/" if "/" in f else "") for f in files)
    goal = read_goal(root)
    lines = [f"# Keel map: {os.path.basename(os.path.abspath(root))} ({len(files)} files)"]
    lines.append("Goal: " + (goal or "not set. Before a sizeable new feature, ask the user one short question (what "
                             f"is it, who is it for), then save it with: {KEEL_CMD} goal \"<answer>\""))
    if langs:
        lines.append("Languages: " + ", ".join(f"{k} {v}" for k, v in langs.most_common(5)))
    stack = detect_stack(root)
    if stack:
        lines.append("Stack: " + ", ".join(stack))
    dirs = [k for k, _ in top.most_common(12) if k.endswith("/")]
    if dirs:
        lines.append("Layout: " + ", ".join(f"{d}({top[d]})" for d in dirs))
    # helpers worth reusing: defined once, used from other files, most-used first
    reusable = [s for s in idx["symbols"] if s["refs"] > 0 and s["name"].lower() not in GENERIC
                and not ENTRY_HINT.search(s["file"])]
    reusable.sort(key=lambda s: (-s["refs"], s["file"]))
    by_file = {}
    for s in reusable:
        by_file.setdefault(s["file"], []).append(s["name"])
    if by_file:
        lines.append("Reuse these before writing new ones (file: names):")
        for f, names in list(by_file.items())[:10]:
            lines.append(f"- {f}: {', '.join(names[:6])}")
    if hot_files:
        lines.append("Most-edited files lately: " + ", ".join(f"{f}({n})" for f, n in hot_files[:5]))
    lines.append("Keel helpers: agents keel:librarian (what to reuse), keel:debugger (root cause, fresh context).")
    lines.append("User prefers: short answers (3 sentences of explanation max unless asked); no new README/notes "
                 "files unless asked; reuse existing code and patterns; fix causes, not symptoms.")
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[:max_chars - 20].rsplit("\n", 1)[0] + "\n- (trimmed)"
    with open(os.path.join(keel_dir(root), "map.md"), "w") as f:
        f.write(text + "\n")
    return text, {"files": len(files), "stack": stack, "langs": dict(langs.most_common(5)),
                  "symbols": len(idx["symbols"])}
