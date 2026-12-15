---
type: reference
id: git
status: current
date: 2026-12-15
related: [index]
tags: [git, conventions]
---

# Git conventions

## Branch names

**No slashes, ever.** A branch name is a single hyphenated name:
`claude-wif`, `fix-pdf-crash`, `docs-git-conventions`. Never `feat/claude-wif`,
`fix/pdf-crash` or `docs/update-readme`.

If a branch was created with a slash, rename it before pushing
(`git branch -m <hyphenated-name>`), and never push the slashed name.
Older branches in this repository's history that contain a slash, such as
`fix/suppress-mis-keyed-dois`, came before this rule. Don't follow them.

## Issues and pull requests

- **Every pull request closes the issues it completes.** Its description says
  `Closes #N`, once per issue. That links the PR in the issue's Development
  section and closes the issue on merge. "Part of #N" and "Covers #N" only
  mention an issue; they link nothing.
- **An epic's work is its sub-issues.** Each piece of an epic is a GitHub
  sub-issue of it, not just a line in its description. Before a PR does work
  that has no issue, create the issue as a sub-issue of its epic, then close
  it from the PR. A PR that does only part of an issue gets a sub-issue for
  that part, so it still closes something.
- **One parent each.** GitHub gives an issue a single parent. When an issue
  spans epics, its parent is the epic whose work closes it, and the other
  epics mention it in their descriptions.
- **A link added after the merge still counts.** Add `Closes #N` to the merged
  PR's description (GitHub links it), then close the issue by hand: the merge
  that would have closed it has already happened.

## Commits

The commit rules live in `CLAUDE.md` § Committing: no AI attribution, and any
relitigated ADR is named in the commit message ([[index]] § Reading order).
