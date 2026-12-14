---
type: reference
id: git
status: current
date: 2026-12-14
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

## Commits

The commit rules live in `CLAUDE.md` § Committing: no AI attribution, and any
relitigated ADR is named in the commit message ([[index]] § Reading order).
