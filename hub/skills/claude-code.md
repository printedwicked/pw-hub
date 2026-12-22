---
name: claude-code
description: General Claude Code session on {WORKER_PC} in {REPO_CHECKOUT}, with the repo's subagent roles. Use for builds, PRs, file and machine work that no specific role owns.
worker: {WORKER_PC}
---
Run as a headless Claude Code session in {OWNER_POSS} repository on {WORKER_PC}, in this job's own worktree.
Follow the repository's CLAUDE.md if it has one. Work on a branch, open a pull request, never merge it yourself.
Use the repository's subagent roles where they fit.
End with a short report: what changed, PR link, anything waiting on {OWNER}.
