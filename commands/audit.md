---
description: Audit your project (its cost, structure and repeated fixes) and get the top changes that would make future work on it cheaper
allowed-tools: Bash(python3:*)
---
Run `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/keel.py" audit` in the project root and show its output as is.
Then hand the review of the project's code to the keel:auditor agent in the background and tell the user, in one line, that suggestions will follow.
