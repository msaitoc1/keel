---
description: Roll the project back to before one of your recent requests
argument-hint: "[number]"
allowed-tools: Bash(python3:*)
---
Run `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/keel.py" undo $ARGUMENTS` in the project root.
If no number was given, show the list it prints and ask which one, in one line.
If it restored, say so in one line. Don't explain more.
