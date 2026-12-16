---
type: runbook
id: RUN-promote-to-ckan
status: current
date: 2026-08-31
related: [adr-0021-canonical-record-is-a-ckan-package-dict, adr-0020-aggregation-only, adr-0027-withdrawn-records-are-retained, materialize-and-validate, record-format]
tags: [runbook, ckan, promotion, drill]
last_executed: never
---

# Runbook — promote to CKAN

**Goal:** stand up CKAN and load the catalogue into it, in about a day, without
changing a single record file.
**Governed by:** [[adr-0021-canonical-record-is-a-ckan-package-dict]].
**Design:** [[ckan-promotion-path]] — the CKAN architecture is retained *solely*
as this promotion path. It is not the current architecture. This runbook is the
procedure; that page is the reasoning behind each step.

---

## 0. When this is the right move

Only when the thing that was missing appears: **a named owner and a named budget
holder, and institutions who will actually log in and maintain records.** Those
are separate people and both are required
([[ckan-promotion-path]] §§1, 8). Without them, do not promote — leave the static
catalogue running at $0 and revisit.

Note that promotion **adds** a renderer; it does not replace one. The static site
and `data/records/*.json` remain. CKAN buys exactly one thing:
[[adr-0020-aggregation-only]]'s missing half — a multi-institution ownership and
permissions model — and it costs roughly $90/month plus a patch upgrade every
few months.

The claim this runbook makes true is the one that inverts the optics: *the
records are already in CKAN's exact format, and standing CKAN up is a day's
work whenever there is a reason to.*

## 1. Preconditions — check them before spending a day

```sh
make materialize
make validate
```

**`validate-ckan-compat: OK` is the go/no-go.** The gate checks precisely what
CKAN's API refuses ([[record-format]] §4.5). If it is green, `data/records/*.json`
POSTs unmodified.

**On `owner_org`, which nearly falsified that sentence.** CKAN's
`owner_org_validator` raises *"An organization must be provided"* whenever the
field is missing and `ckan.auth.create_unowned_dataset` is false — which is the
default, and which is schema-level, so it fires even for a sysadmin token. For a
while the gate only checked `owner_org` *when present*, and every record omitted
it, so a green gate would still have failed all 30 POSTs on promotion day
(compliance-01). Both halves are closed now:
`harvest.institutions.infer_owner_org` always returns an organisation — falling
back to the `unattributed` org that ADR-0020 names — and `harvest/ckan_compat.py`
**requires** `owner_org`, so a record without one cannot pass the gate. Every
record carries one: a record whose sources name no institution in the register
hangs under `unattributed`, and a repository such as Zenodo is not an
institution (#76). No CKAN config change is needed; leave
`create_unowned_dataset` at its default.

Also confirm:

- [ ] every `groups[].name` exists in `groups.yaml`
- [ ] every `owner_org` exists in `organizations.yaml` (the gate enforces this;
      the checklist entry is a reminder that `organizations.yaml` must be
      *loaded into CKAN* before the records are)
- [ ] `schema/ckan-scheming.json` and `harvest.materialize.EXTRA_KEYS` agree
      (a test enforces this — `make test`)
- [ ] a named owner and a named budget holder exist

## 2. Stand up the infrastructure (about half a day)

From [[ckan-promotion-path]] §§3–5, in a **fresh, empty GCP project**:

1. **Spike 3 first, if it has not been done**: settle who owns the project, on
   which Google accounts, against which billing account. "Nobody at OST can own
   a billing account" is a stop condition, and it blocks everything else.
2. `terraform apply` — one root module, envs via tfvars. State in a GCS bucket
   **inside the same project**, so it moves with the project. Creates: project +
   APIs, Artifact Registry, Cloud SQL Postgres (automated backups on), GCS
   buckets, Secret Manager entries (**all Terraform-generated; no human ever
   reads a secret**), Cloud Run service + job, Cloud Scheduler, and a billing
   budget alert.
3. **Two deliberate prototype wrinkles**: turn Cloud SQL deletion protection
   **off** (it otherwise blocks the `terraform destroy` half of the rebuild
   test, and people work around that by clicking in the console), and skip PITR
   — daily automated backups are ample.
4. **The most important alert is the budget alert, not the uptime check.** An
   orphaned instance's realistic failure mode is a bill accruing against a card
   nobody watches. Alerts at 50/90/100%, routed to a **shared OST mailbox or
   distribution list, never an individual.**
5. Leave `enable_load_balancer = false`. The `*.run.app` URL is perfectly
   demonstrable, and requesting DNS from IEA Wind for something not yet adopted
   invites a governance conversation you do not need.

**Architecture, for orientation:** one Cloud Run service with `ckan`, `solr` and
`redis` **sidecars**, `max-instances = 1` (two instances means two divergent
Solr indexes — this is correctness, not economy), CPU always-allocated, Cloud
SQL over the built-in connector on a unix socket so **there is no VPC at all**.

## 3. Configure CKAN (about an hour)

- Extensions, minimum only: **`ckanext-scheming`** (required — it consumes
  `schema/ckan-scheming.json`) and **`ckanext-dcat`**. Every extension is an
  upgrade-blocker.
- `ckan.auth.create_user_via_web = false` — invite-only. This removes spam
  registration, the number one recurring admin task on a public CKAN.
- **DataStore and xloader disabled.** This is a catalogue of records and their
  locations; it does not host data files.
- Everything public; no private datasets, no `member` role.
- `robots.txt` disallowing `/dataset?`-style faceted URLs while allowing dataset
  pages.
- **No SMTP in v1.** A sysadmin creates accounts via `user_create` and
  communicates credentials out of band; hide the password-reset link so it does
  not fail silently in front of a user.

## 4. Load the records (about an hour)

Bootstrap the registers first — organisations and groups must exist before a
package can reference them:

```sh
# organizations.yaml -> organization_create
# groups.yaml        -> group_create
```

Then load every record **unmodified**:

```sh
for f in data/records/*.json; do
  curl -sS -X POST "$CKAN_URL/api/3/action/package_create" \
       -H "Authorization: $CKAN_API_TOKEN" \
       -H 'Content-Type: application/json' \
       --data-binary "@$f"
done
```

Re-running against an existing record uses `package_patch` keyed on `name`.
Because `name` is derived deterministically from the identity key, **every run
is an upsert rather than a duplicate-generator**.

Things that must work first time, and will if the gate was green:

- `extras` values are all strings; structured fields are JSON inside them.
- `license_id` is in CKAN's register.
- `tags` pass CKAN's character rules.
- Withdrawn records load with `state: "active"` and
  `extras.lifecycle_state: "withdrawn"` — CKAN's `deleted` means "hidden and
  purgeable", which [[adr-0027-withdrawn-records-are-retained]] forbids.

## 5. Verify

- Record count in CKAN == `ls data/records/*.json | wc -l`.
- Spot-check one record against its `data/records/*.json` field by field.
- `search-index rebuild` completes (expect well under 60 seconds at this scale).
- DCAT output is served by `ckanext-dcat`.
- A withdrawn record is present and visible, not hidden.

## 6. Afterwards

The static site does **not** get switched off. `data/events/` remains the source of
truth, `data/records/` remains derived, and CKAN becomes a second renderer of the
same files. The harvest continues to write records; a load step pushes them to
CKAN.

The one thing a rebuild cannot regenerate is human curation — which in this
architecture is already in `data/events/` and `data/annotations/` in the repository
(the CKAN plan had to invent a nightly export job for this; here it is the
design — [[ckan-promotion-path]] §2).

## 7. Drills to run while someone still knows how

From [[ckan-promotion-path]] §9. **An untested runbook is fiction; a
runbook whose author has left and which was never executed is worse.**

- **Drill 0 — rebuild from zero.** From a clean clone into a fresh empty
  project: `terraform apply`, bootstrap, load, then diff the resulting catalogue
  against the original. **This is the acceptance test for the whole promotion.**
  Anything requiring a manual step gets fixed in code, not written up as an
  instruction.
- Tear down and rebuild (`terraform destroy` then `apply`).
- Restore Cloud SQL from an automated backup.
- Perform a CKAN patch upgrade (2.11.x → 2.11.y) end to end, including reindex.
- Roll back a Cloud Run revision.
- Add and remove a sysadmin.

## 8. What you are signing up for

State it explicitly in the handoff agreement rather than letting it be
discovered: **a patch upgrade roughly every few months**, because only the
latest patch of the current and previous minor CKAN versions receives security
fixes. Plus ≈$90/month, Postgres, Solr and Redis.

---

**Last executed:** never — promotion is a future decision, not a pending task.
§1 was re-verified on 2026-09-01 against the first coherent harvest: `make
materialize` and `make validate` both green over 30 real records, so what CKAN
would receive on promotion day now exists and passes the gate.
