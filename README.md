# ⚓ Keel

Stops vibe-coded projects from exploding. Free Claude Code plugin, zero setup.

A small team works behind every request:

- **Librarian** keeps a tiny project map (goal, stack, the helpers to reuse) in every session, and flags it the moment Claude writes a function that already exists.
- **Diagnoser** routes each request (bug, feature, refactor...) for free, with no model call. Repeat bugs go to a fresh-context **Debugger** for the root cause instead of another patch.
- **Tracker** logs prompts, edits and token cost to `.keel/log/events.jsonl` (format: `schema/events.schema.json`).
- **Auditor** reviews *your project* in the background: where its spend goes, fix loops, structure that won't fit the goal, copied and dead code.
- **Undo** any request: `/keel:undo`. Your own git is never touched.

Commands: `/keel:undo [n]`, `/keel:cost [days]`, `/keel:audit`, `/keel:goal <what, for whom>`, `/keel:map`.

Install: `claude plugin marketplace add msaitoc1/keel && claude plugin install keel@keel`

Or try it without installing: `claude --plugin-dir ./keel`. Needs python3 and git.

---
Copyright (c) 2026 mia. All rights reserved.
