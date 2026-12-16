---
type: runbook
id: RUN-set-up-claude-federation
status: current
date: 2026-12-14
related: [adr-0030-llm-access-via-github-models, adr-0035-no-vendor-sdk, adr-0031-the-harvest-never-fails-on-llm-unavailability, no-secrets-to-rotate, drain-the-pending-extraction-queue]
tags: [runbook, llm, security, setup]
last_executed: 2026-12-14
---

# Runbook — set up keyless Claude access for the harvest

The weekly harvest calls Claude (`claude-haiku-5-5`) for Tier-3 pages
([[adr-0030-llm-access-via-github-models]] as amended). **There is no API key and
no repository secret.** Instead the harvest job proves who it is with the
identity token GitHub signs for every run. The Claude Console trusts that token
through **Workload Identity Federation** and mints a Claude token that lasts ten
minutes:

1. The harvest job (`permissions: id-token: write`) asks GitHub for an identity
   token with audience `https://api.anthropic.com`.
2. `harvest.extract.federated_token()` posts it to
   `https://api.anthropic.com/v1/oauth/token` with the four IDs below.
3. Anthropic checks the token against the **federation rule** and, if it
   matches, returns a short-lived Claude token. Every Messages API call sends that
   token as `Authorization: Bearer …`.

If any step fails, the pages queue and the run still succeeds
([[adr-0031-the-harvest-never-fails-on-llm-unavailability]]).

You need to be an admin of the Claude Console organization. It takes about ten
minutes.

## 1. Connect the workload in the Claude Console

In the Console, open **Workload identity**
(`platform.claude.com/keys/workload-identity`), choose **Connect workload**,
then **GitHub Actions**. The wizard asks for the following.

**Match conditions** (which runs may get a token):

| Field | Value | Why |
|---|---|---|
| GitHub organization | `weid-ost` | the repository's owner |
| Repository | `iea-wind-data-catalogue` | this repository only |
| Branch / ref | `refs/heads/main` | the harvest only runs on `main`. Pull-request runs carry `refs/pull/N/merge`, so they can never match, fork PRs included |
| Allowed events | `schedule` and `workflow_dispatch` (any event, if the dropdown can't name two) | the weekly cron and manual runs. The harvest never runs on `push` or `pull_request` |
| Organization numeric ID | `147419557` | `weid-ost`'s numeric id (`gh api users/weid-ost --jq .id`). It survives a rename, so the org name can't be re-registered by someone else |

Audience and issuer are filled in by the wizard: `https://api.anthropic.com`
and `https://token.actions.githubusercontent.com`.

**Workspace:** a workspace of its own (`IEA Wind Data Catalogue`), not
`Default` and not "All workspaces", so the harvest's usage and spend limit
are separate.

**Service account:** a new one, for example `iea-wind-data-catalogue-gha`. It
is the identity the harvest becomes, and the Console's usage pages name it.

Once the rule exists, the wizard shows a test workflow with four IDs in it.
Copy the IDs. Don't commit that workflow as it is: it runs on `ubuntu-latest`
with an unpinned action ([[adr-0034-toolchain-pinning-and-no-auto-updates]]).

## 2. Store the four IDs as repository variables

They are identifiers, not secrets: without an identity token GitHub signed for
a run the rule accepts, they grant nothing. Store them as **variables**
(Settings → Secrets and variables → Actions → *Variables*), not secrets:

```sh
R=weid-ost/iea-wind-data-catalogue
gh variable set ANTHROPIC_FEDERATION_RULE_ID --repo $R --body fdrl_…
gh variable set ANTHROPIC_ORGANIZATION_ID    --repo $R --body <uuid>
gh variable set ANTHROPIC_SERVICE_ACCOUNT_ID --repo $R --body svac_…
gh variable set ANTHROPIC_WORKSPACE_ID       --repo $R --body wrkspc_…
```

`.github/workflows/catalogue.yml` passes them to the harvest step.

## 3. Fund it, and cap it

The Console organization is an account with billing. That is the one thing
[[adr-0030-llm-access-via-github-models]] §5 asks you to handle with care:

- **prepaid credit, never a card on auto-recharge**;
- registered to a **shared address, not a personal mailbox**;
- a **spend limit** on the catalogue's workspace.

Expect cents a month. About twenty Tier-3 pages a week on Haiku 5.5
($0.10 / $0.50 per million tokens) is far below a dollar.

## 4. Check it works

Run the workflow by hand (Actions → catalogue → *Run workflow* on `main`), or
wait for Monday's run. Then:

- the run log shows no `Claude token exchange refused` warning;
- `data/state/last-run.json` reports `cache.misses` turning into new files
  under `data/cache/` with `"model": "claude-haiku-5-5"`;
- the Console's **authentication history** for the rule shows the exchange.

A refused exchange is logged once per run, with its HTTP status. The reason is
only in the Console's authentication history. The usual causes:

| History says | Means | Fix |
|---|---|---|
| a subject or ref mismatch | the run was not on the branch the rule names | run on `main`, or fix *Branch / ref* |
| an event mismatch | the rule allows `push` only | allow `schedule` and `workflow_dispatch` |
| `jti_reused` | an identity token was presented twice | a bug: `federated_token()` fetches a fresh one for every exchange |
| no such rule, or the wrong workspace | a variable is stale | re-copy the four IDs (§2) |

If `id-token: write` is missing from the harvest job, nothing is even
attempted, and the log says so at INFO.

## 5. Locally: sign in, don't create a key

People draining the queue by hand use the same Console organization through
the `ant` CLI. There is no key to create or rotate:

```sh
ant auth login
export HARVEST_LLM_TOKEN="$(ant auth print-credentials --access-token)"
```

The details are in [[drain-the-pending-extraction-queue]] §2.

## Moving or removing it

- **Renaming the repository or the org:** update the rule's match conditions.
  The numeric org ID stays the same.
- **Turning it off:** delete the rule, or disable the service account, in the
  Console. The harvest keeps running and queues Tier-3 pages
  ([[adr-0031-the-harvest-never-fails-on-llm-unavailability]]).
- **A different provider:** that is a change to `harvest.extract.extract()`
  and an amendment to [[adr-0035-no-vendor-sdk]], not a configuration value.

---

**Last executed:** 2026-12-14. The rule was created with the wizard, at first
matching only the `claude-wif` branch, for the pull request that introduced
this. A throwaway workflow on that branch exchanged its identity token (the
Claude token lasted 597 s) and got `"ready"` back from `claude-haiku-5-5`.
After the merge, *Branch / ref* is `refs/heads/main`.
