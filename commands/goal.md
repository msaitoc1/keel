---
description: Set the project's goal and audience (keeps every fix pointed the same way)
argument-hint: "<what it is, who it's for>"
allowed-tools: Bash(python3:*)
---
Run `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/keel.py" goal "$ARGUMENTS"` in the project root, then confirm in one line.
If no text was given, ask in one line: what is this project and who is it for?
