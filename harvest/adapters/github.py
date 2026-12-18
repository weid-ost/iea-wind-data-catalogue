"""GitHub adapter — **owner: Track D (github)**.

Source
    ``https://api.github.com``. Three discovery paths, in this order:

    1. **Org enumeration** — ``GET /orgs/{login}/repos`` for every org in
       ``sources.yaml`` ``github.orgs``, ten on 2026-12-15 (#31), each one's
       profile or README naming its Task. A configured org that answers 404
       is reported every run. ``IEA-Task-43`` did, from December 2026: it was
       renamed ``iea-wind-digitalisation``, Task 66's org, and is configured
       under that login with ``renamed_from`` (``gh-14``), so a repository
       first seen under the old login keeps its Task 43 attribution.
    2. **Explicit repositories** — ``github.repos``, fetched by path. This is
       the path that follows GitHub's rename/transfer 301 redirect, and it is
       also where code living in an individual's account goes (``gh-08``).
    3. **Topic search** — ``GET /search/repositories?q=topic:...`` for every
       topic in ``github.topics``, read after 1 and 2 on every run, **every
       page** of it (``gh-12``): 100 a page, until a short page, the stated
       ``total_count`` or a page of repositories already listed. The search API
       serves the first 1,000 results of a query and no more; a topic that
       outgrows that is reported, because reading past it means splitting the
       query.

    A listing and a search answer with whole repository objects, which carry
    everything the key and ``map()`` read, so a listed repository costs two
    requests of its own: its README and its one-item release list, and a
    third, ``/releases/latest``, when the newest release on the list has
    moved. Only a repository named by path is fetched itself
    (``/repos/{path}``, which follows a rename).

Conditional requests (#67, ``gh-15``)
    The README and the release list are asked with the ``ETag`` the last
    committed run kept (#29), and GitHub does not charge a ``304`` to an
    authenticated request. A memo kept with each stands in for the body: the
    README's blob SHA, whether it has text, and what its badge resolved to;
    the latest release's tag, date and page. The release *list* is asked
    rather than ``/releases/latest`` because most repositories have no
    release, and ``/releases/latest`` answers them with a ``404``, which
    carries no validator and is charged every run; the list answers ``[]``
    with an ``ETag``. A ``404`` README is charged every run for the same
    reason. A badge no read has resolved is resolved again every run, from
    the README memo (H1).

    A repository whose README and release list both answer 304 is built from
    the memos. When that would write nothing (its key has not moved and this
    run's routes are recorded, as #29 requires) it is not yielded and counts
    as ``not_modified``; otherwise it is yielded like a full read, so a new
    route or a new description is written all the same. The memos change what
    is asked, never what is written.

The request budget (``gh-13``)
    The Actions ``GITHUB_TOKEN`` allows 1,000 requests an hour per repository,
    shared with the deploy job that runs after the harvest, and the fetch
    stage gives the read its weighted turn of the stage's deadline (ADR-0044).
    ``sources.yaml``'s ``api.github.com`` comments have the numbers.
    When one runs out all the same, the read **stops cleanly**: it stops
    asking once ``X-RateLimit-Remaining`` is down to the reserve
    (``rate_limit_reserve``), or when GitHub refuses with a primary or
    secondary rate limit, or when its turn's deadline passes. A failure part way,
    such as a 502, stops it the same way. Everything read so far is kept, and
    the source stays reachable unless nothing at all was read. What was not
    read is listed in :attr:`unread`, so the run report says the source was
    read in part (#40), and a ``source_read_incomplete`` notice says how far it
    got. Unauthenticated, GitHub allows 60 requests an hour; set
    ``$GITHUB_TOKEN``.

    The next run picks up where this one stopped. The attributed repositories
    (orgs, named repositories, attributing topics) are read first, every run.
    The repositories only a generic route lists (``generic_routes``,
    ``topic:wind-energy``) follow in repository-id order, oldest first in even
    weeks and newest first in odd ones, so a week that runs out of budget is
    followed by one that starts with what it did not reach.

Source key (ADR-0026 as amended, ``gh-11``)
    What the record shows, and nothing that moves without it::

        "<latest release tag>:<README blob SHA>:<hash(description, topics, licence, name, archived)>"

    ``:`` is illegal in a git ref name, so it is an unambiguous separator.
    The default-branch head SHA is **not** in it: every push moved it, so every
    push wrote an event, although the catalogue shows nothing a push changes
    unless it changes the README. ``pushed_at``, ``updated_at``, ``size``, star
    and fork counts are excluded for the same reason — including any of them
    would turn append-on-change into append-always. The name and the archived
    flag are in it because the record shows them (title, ``lifecycle_state``)
    and an archived repository never pushes again.

Identity
    ``github|<owner>/<repo>``, always. A repository is one artifact and the
    deposit its README's Zenodo badge names is another: the repository is
    living code on a default branch, and the deposit is a fixed snapshot (or the
    concept of all of them) with its own creators, licence, access and files.
    So they are **two records**, and the repository's record cites the deposit
    (#53). Keying the repository on its badge's DOI made the badge, not the
    repository, the identity: two repositories whose READMEs show one badge
    became one record that took turns between them, writing two events every
    run, and a repository that gained a badge left its earlier history on a
    record of its own.

    The badge's DOI is resolved (``gh-02``), and the record the registry
    returns is put through :func:`harvest.identity.canonical_doi`, the rule
    every adapter follows (``zen-02``, #52): the repository's record states
    ``Cites`` the **concept** DOI (``related_identifiers``). The describe step
    then has the deposit described by its own registry, and by Zenodo
    (:mod:`harvest.describe`). The relation is a citation because that is what a
    badge is, "cite this as", and it is how a deposit no other route reaches
    still earns its place: something in the catalogue cites it (ADR-0043). The
    deposit's own registry states its side of the relation itself (Zenodo's
    GitHub integration says ``IsSupplementTo`` the repository).

    **Resolve-or-drop applies to badges too** (``gh-03``): a badge pointing at
    a DOI that no longer resolves is dropped and logged, and the record cites
    nothing.

    **Renames and transfers** (``gh-07``). GitHub 301-redirects the old path,
    so the artifact is never lost — but the redirect resolves to the *new*
    ``full_name``, which would mint a second identity and a second URL. So the
    adapter looks the immutable numeric repository id up in the event log and
    yields the observation under its **first-seen** path. The identity key,
    the slug, the record filename and the citable URL all survive the rename;
    ``source.url`` and ``source.extra.github_full_name`` show the new name.

Exclusions
    * **Forks**, by default (``gh-04``) — otherwise you catalogue fifty copies
      of a reference turbine. ``exclude_forks: false`` turns it off.
    * **Below the content threshold** (``gh-10``): a template repo, a repo
      whose git size is under ``min_content_bytes``, or one with neither a
      description nor a README. ``IEAWindTask37/.github`` is the live example.
      Everything but the README test is decided on the listing, before any
      request of the repository's own.
    * Archived repos are **marked and retained**, never excluded (``gh-05``):
      ``source.archived`` is true and the record materialises with
      ``extras.lifecycle_state: archived``.

Licensing
    ``license: null`` means *no licence stated*, and that is what the record
    says: ``license_id: notspecified`` with no ``license_raw`` (``gh-06``).
    Never inferred, never defaulted to something open. ``NOASSERTION`` — a
    licence GitHub detected but could not name — maps to ``notspecified`` with
    ``license_mapped: false``, so the run report flags it.

Access
    **From the licence, never from being public** (#55). The adapter states no
    ``access_status``: a public repository can be read, but being readable is
    not a licence to use, and every repository the harvest can see is public.
    :mod:`harvest.access` reads the licence when the record is materialised: a
    licence ``harvest.licenses`` marks open makes the record "open", with the
    licence as its basis, and no licence (or one that is not open) leaves it
    "Not stated" (``gh-05``, ``gh-06``).

Granularity
    **One record per repository** (``gh-09``). A monorepo holding several
    distinct artifacts becomes one record. That is a documented v1 limitation,
    not a bug: splitting it needs a per-artifact identity the repository does
    not provide.

Payload envelope
    A GitHub "record" is three endpoints, so ``RawObservation.payload`` is an
    envelope. ``repository`` (as the listing gave it), ``latest_release`` and
    ``readme`` are the verbatim responses (``null`` where the endpoint 404s,
    or there is no release), or, where GitHub answered 304, what their memos
    keep of them.
    ``_resolved`` is the one adapter-derived block: what the README's badge
    resolved to. The fetch stage reads the badge's candidate DOIs and marks the
    block ``pending``; the describe stage resolves them, and the infer stage
    writes the outcome in (:meth:`GitHubAdapter.complete`, ADR-0044), so
    ``map()`` stays pure.

Fixtures owned
    ``gh-01`` .. ``gh-15``.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, NamedTuple
from urllib.parse import urlsplit

import harvest.http as http_module
from harvest import config as _config
from harvest.adapters.base import (
    Adapter,
    SourceUnreachable,
    is_unchanged,
    payload_hash,
    register,
    stamp,
)
from harvest.describe import BADGE_RELATION
from harvest.doi import DoiDropLog, extract_dois, normalise_doi
from harvest.http import FetchResult, HarvestClient, build_client
from harvest.identity import canonical_doi, identity_key
from harvest.licenses import map_license
from harvest.models import (
    FieldProvenance,
    MappedObservation,
    RawObservation,
    SourceNamespace,
)
from harvest.sanitize import sanitize_html

__all__ = [
    "GitHubAdapter",
    "GITHUB_API",
    "BADGE_MARKER",
    "IMAGE_SUFFIXES",
    "PAGE_SIZE",
    "SEARCH_RESULT_LIMIT",
    "DEFAULT_RATE_LIMIT_RESERVE",
    "ReadLimitReached",
    "readme_text",
    "badge_doi_candidates",
    "source_key_for",
    "content_bytes",
    "listing_exclusion",
    "exclusion_reason",
    "known_repository_paths",
]

log = logging.getLogger(__name__)

GITHUB_API = "https://api.github.com"

#: The substring that scopes DOI extraction to an actual Zenodo badge. A
#: README may cite half a dozen unrelated DOIs; only the badge is a claim about
#: *this* repository.
BADGE_MARKER = "zenodo.org/badge"

#: A Zenodo badge's image URL is the DOI with an image extension glued on
#: (``.../10.5281/zenodo.15191297.svg``). Stripping it is not a second DOI
#: regex — it is one suffix removal before ``harvest.doi`` sees the candidate.
IMAGE_SUFFIXES = (".svg", ".png", ".jpg", ".jpeg", ".gif")

#: Markdown and reStructuredText wrap a badge in brackets and parentheses, and
#: the DOI character set legitimately contains all of them — so
#: ``[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.10944127.svg)](https://doi.org/10.5281/zenodo.10944127)``
#: matches as *one* long malformed DOI. Splitting the line on markup
#: punctuation first fixes that. It is a delimiter, not a second DOI regex:
#: ``harvest.doi.extract_dois`` still does all the matching.
_MARKUP_DELIMITERS = re.compile(r"[\s()\[\]<>\"'`|,]+")

#: Repositories per page, for org listings and the topic search alike: the
#: most either endpoint serves.
PAGE_SIZE = 100

#: "Only the first 1000 search results are available" (GitHub's search API).
#: Page 11 of 100 is refused, so a topic past this has to be split to be read.
SEARCH_RESULT_LIMIT = 1000

#: A guard on an org listing, not a limit anyone should reach: 100 pages of
#: 100. The largest configured org held 13 public repositories in December 2026.
MAX_LISTING_PAGES = 100

#: Requests left unspent from the token's hourly allowance. The Actions
#: ``GITHUB_TOKEN``'s 1,000 an hour are per repository, and the deploy job
#: that runs after the harvest spends from the same allowance, so the harvest
#: stops short of it. Never more than a tenth of the allowance, so an
#: unauthenticated run (60 an hour) still reads something.
#: ``sources.yaml -> github.rate_limit_reserve`` sets it.
DEFAULT_RATE_LIMIT_RESERVE = 100

_ACCEPT = "application/vnd.github+json"
_API_VERSION = "2022-11-28"

#: Repository names that are GitHub machinery rather than artifacts.
_META_REPO_NAMES = frozenset({".github", ".github-private"})


class ReadLimitReached(SourceUnreachable):
    """GitHub's allowance for this run is spent: the rate limit or the time budget.

    Raised inside :meth:`GitHubAdapter.harvest`, which stops reading and keeps
    what it read. It is a :class:`SourceUnreachable` so that, if nothing at all
    could be read, it reaches the run report as exactly that.
    """


# ---------------------------------------------------------------------------
# Pure helpers — importable, testable offline, used by both harvest() and map()
# ---------------------------------------------------------------------------


def readme_text(payload: dict[str, Any]) -> str:
    """Decode the README out of the payload envelope. ``""`` when there is none."""
    readme = payload.get("readme") or {}
    content = readme.get("content")
    if not content:
        return ""
    encoding = (readme.get("encoding") or "base64").lower()
    if encoding != "base64":
        return str(content)
    try:
        return base64.b64decode(content).decode("utf-8", "replace")
    except Exception:  # a malformed README costs the badge, not the record
        log.info("could not decode README content (%s)", readme.get("path"))
        return ""


def _strip_image_suffix(doi: str) -> str:
    lowered = doi.lower()
    for suffix in IMAGE_SUFFIXES:
        if lowered.endswith(suffix):
            return doi[: -len(suffix)]
    return doi


def badge_doi_candidates(text: str) -> list[str]:
    """DOIs claimed by a Zenodo badge in ``text``, in order of appearance.

    Scoped to lines mentioning :data:`BADGE_MARKER` so that a DOI merely
    *cited* in the README — ``IEAWindSystems/windIO`` cites ``10.2172/1868328``
    — never becomes this repository's identity. Extraction itself is
    :func:`harvest.doi.extract_dois`; there is no second DOI regex in this
    module.
    """
    candidates: list[str] = []
    for line in (text or "").splitlines():
        if BADGE_MARKER not in line.lower():
            continue
        for token in _MARKUP_DELIMITERS.split(line):
            for doi in extract_dois(token):
                normalised = normalise_doi(_strip_image_suffix(doi))
                if normalised and normalised not in candidates:
                    candidates.append(normalised)
    return candidates


#: Bumped when ``map()`` or ``harvest()`` starts recording something they did
#: not record before, and folded into the change token so the improvement
#: reaches records already harvested (ADR-0041). Without it a change here only
#: ever applies to records harvested after it ships.
#:
#: 2 — record the discovery route as ``discovered_via`` (ADR-0043).
#: 3 — key on what the record shows (ADR-0026 as amended, #30): no head SHA,
#:     so a push that changes nothing shown writes no event; record the README
#:     blob SHA as ``github_readme_sha``, and no longer ``github_head_sha``.
#: 4 — the badge's version DOI is one of the record's ``alias_dois`` (#52),
#:     not a ``HasVersion`` related identifier.
#: 5 — keyed on the repository whatever its README's badge says; the record
#:     cites the badge's concept DOI instead of taking it as its own (#53).
#: (H1 put the badge's resolved DOI in the key without a bump: a repository
#: with no resolved badge keeps its key, and one with a badge is re-keyed by
#: the DOI itself, so no record needs re-reading to reach the new rule.)
MAPPING_VERSION = 5

#: The drop reasons that mean no registry answered: the badge is not known
#: not to resolve, so its last resolution stands (H1).


def source_key_for(payload: dict[str, Any]) -> str:
    """The composite change token (ADR-0026 as amended).

    ``<latest release tag>:<README blob SHA>:<hash(description, topics,
    licence, name, archived)>``. Pure and deterministic: the offline fixture
    tests recompute it from the raw payload and compare it against the
    recorded expectation.
    """
    repository = payload.get("repository") or {}
    tag = (payload.get("latest_release") or {}).get("tag_name") or ""
    readme_sha = (payload.get("readme") or {}).get("sha") or ""
    shown: dict[str, Any] = {
        "description": repository.get("description"),
        "topics": sorted(repository.get("topics") or []),
        "license": (repository.get("license") or {}).get("spdx_id"),
        "full_name": repository.get("full_name"),
        "archived": bool(repository.get("archived")),
    }
    # The deposit the README's badge resolved to, which the record cites: a
    # badge that resolves later, or stops resolving, moves the key though the
    # README has not changed (H1). Only where there is one, so a repository
    # with no resolved badge keeps the key it had.
    badge = normalise_doi((payload.get("_resolved") or {}).get("doi"))
    if badge:
        shown["badge_doi"] = badge
    return stamp(f"{tag}:{readme_sha}:{payload_hash(shown)}", MAPPING_VERSION)


def content_bytes(repository: dict[str, Any]) -> int:
    """The repository's git size in bytes. GitHub reports ``size`` in KiB."""
    try:
        return int(repository.get("size") or 0) * 1024
    except (TypeError, ValueError):
        return 0


def listing_exclusion(
    repository: dict[str, Any],
    exclude_forks: bool = True,
    min_content_bytes: int = 2048,
) -> str | None:
    """Why a repository is noise, from what a listing says about it alone.

    Forks (``gh-04``) and sub-threshold repos (``gh-10``) are excluded before
    the harvest asks for anything of their own. Archived repos are **not** —
    they are marked and retained (``gh-05``).
    """
    if exclude_forks and repository.get("fork"):
        return "fork"
    if repository.get("is_template"):
        return "template repository"
    if str(repository.get("name") or "") in _META_REPO_NAMES:
        return "GitHub meta-repository, not an artifact"
    size = content_bytes(repository)
    if size < min_content_bytes:
        return f"below the content threshold ({size} < {min_content_bytes} bytes)"
    return None


def exclusion_reason(
    payload: dict[str, Any],
    exclude_forks: bool = True,
    min_content_bytes: int = 2048,
) -> str | None:
    """Why this repository is noise, or ``None`` if it belongs in the catalogue."""
    repository = payload.get("repository") or {}
    reason = listing_exclusion(repository, exclude_forks, min_content_bytes)
    if reason is not None:
        return reason
    # A README served from its memo (#67) has no content, and says whether it had text.
    has_readme = bool(readme_text(payload)) or bool((payload.get("readme") or {}).get("has_text"))
    if not (repository.get("description") or "").strip() and not has_readme:
        return "no description and no README"
    return None


def known_repository_paths(events_directory: Path | None = None) -> dict[str, str]:
    """``{github repository id: first-seen "owner/repo"}`` from the event log.

    The numeric repository id is immutable across renames and transfers, so
    this is what lets a renamed repository keep its identity key, its slug and
    its citable URL (``gh-07``). Read defensively: a damaged event file costs
    the rename-following, never the run.
    """
    directory = events_directory or _config.events_dir()
    paths: dict[str, str] = {}
    if not directory.exists():
        return paths
    for path in sorted(directory.glob("*.jsonl")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:  # pragma: no cover - defensive
            continue
        for line in lines:
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except ValueError:  # pragma: no cover - defensive
                continue
            if event.get("source_system") != "github" or event.get("event_type") != "scraped":
                continue
            repo_id = ((event.get("source") or {}).get("extra") or {}).get("github_repo_id")
            source_id = event.get("source_id")
            if repo_id is None or not source_id:
                continue
            paths.setdefault(str(repo_id), str(source_id))  # first-seen wins
    return paths


def _parsed(result: FetchResult) -> Any:
    try:
        return result.json()
    except Exception as exc:
        raise SourceUnreachable(f"unparseable response from {result.url}: {exc}") from exc


# -- memos: what stands in for a body when GitHub answers 304 (#67) ----------
#
# The fetch state is committed every week, so a memo holds only what the key
# and ``map()`` read, and the ``_resolved`` block the badge became.


def readme_memo(readme: dict[str, Any], badge: dict[str, Any]) -> dict[str, Any]:
    """What a README's 304 is served from: its blob SHA, whether it has any
    text (a repository with neither a description nor a README is excluded),
    and what its badge resolved to (``gh-02``), so a README that has not
    changed is not resolved again."""
    return {
        "sha": readme.get("sha"),
        "has_text": bool(readme_text({"readme": readme})),
        "badge": badge,
    }


def pending_badge(envelope: dict[str, Any]) -> dict[str, Any]:
    """The README's badge as the fetch stage reads it: candidate DOIs, concept
    first (gh-02, gh-03), for the describe stage to resolve."""
    candidates = badge_doi_candidates(readme_text(envelope))
    outcome: dict[str, Any] = {"doi": None, "dropped_dois": [], "badge_candidates": candidates}
    if candidates:
        outcome["pending"] = True
    return outcome


def _is_readme_memo(memo: Any) -> bool:
    return (
        isinstance(memo, dict)
        and isinstance(memo.get("sha"), (str, type(None)))
        and isinstance(memo.get("has_text"), bool)
        and isinstance(memo.get("badge"), dict)
        and isinstance(memo["badge"].get("dropped_dois"), list)
    )


def release_summary(release: dict[str, Any] | None) -> dict[str, Any] | None:
    """What the record shows of the latest release: its tag, its date and its page."""
    if not release:
        return None
    return {key: release.get(key) for key in ("tag_name", "published_at", "html_url")}


def _newest_marker(releases: Any) -> list[Any] | None:
    """The newest release the release list gives, as far as which one is latest
    turns on: a release published, deleted, retagged or taken out of
    pre-release moves it; a download count or a reaction does not."""
    if not isinstance(releases, list) or not releases or not isinstance(releases[0], dict):
        return None
    newest = releases[0]
    return [newest.get(key) for key in ("id", "tag_name", "draft", "prerelease", "published_at")]


def _is_release_memo(memo: Any) -> bool:
    return (
        isinstance(memo, dict)
        and isinstance(memo.get("newest"), (list, type(None)))
        and isinstance(memo.get("latest"), (dict, type(None)))
    )


class _Candidate(NamedTuple):
    path: str
    #: The repository object a listing gave, or ``None`` for a named repository.
    listed: dict[str, Any] | None
    routes: list[str]


# ---------------------------------------------------------------------------
# The adapter
# ---------------------------------------------------------------------------


@register
class GitHubAdapter(Adapter):
    source_name = "github"
    tier = 1
    source_key_semantics = (
        "latest release tag + README blob SHA + hash(description, topics, licence, name, archived)"
    )

    def __init__(
        self,
        config: Any = None,
        client: Any = None,
        doi_client: Any = None,
        events_directory: Path | None = None,
    ) -> None:
        super().__init__(config=config, client=client)
        self._doi_client = doi_client
        self._owned_client: HarvestClient | None = None
        self._owned_doi_client: Any = None
        self._events_directory = events_directory
        #: Populated during :meth:`harvest`; the run report reads it via the
        #: logged warnings, and the reconciler never sees an unresolved DOI.
        self.drop_log = DoiDropLog()
        #: Run-report notices: a read the limits cut short (``gh-13``).
        self.notices: list[dict[str, Any]] = []
        #: ``{"core" | "search": {"remaining", "limit", "reset"}}``, from the
        #: ``X-RateLimit-*`` headers of the last answer from each.
        self._allowance: dict[str, dict[str, Any]] = {}
        #: Today's date, for the order the generic routes are read in. A
        #: function so the tests can fix the week.
        self.today: Callable[[], date] = lambda: datetime.now(timezone.utc).date()

    # -- plumbing ----------------------------------------------------------

    def _api(self) -> str:
        return str(self.config.get("api") or GITHUB_API).rstrip("/")

    def _token(self) -> str | None:
        return os.environ.get(str(self.config.get("token_env") or "GITHUB_TOKEN")) or None

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": _ACCEPT, "X-GitHub-Api-Version": _API_VERSION}
        token = self._token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _http(self) -> Any:
        if self.client is not None:
            return self.client
        if self._owned_client is None:
            self._owned_client = HarvestClient(
                min_interval=float(self.config.get("min_request_interval_seconds", 0.2) or 0.2),
                fetch_state=self.fetch_state,
            )
        return self._owned_client

    def registry_client(self) -> Any:
        """For :func:`run_adapter` without a registry: the DOI client, injected or not."""
        return self._resolver()

    def _resolver(self) -> Any:
        if self._doi_client is not None:
            return self._doi_client
        if self._owned_doi_client is None:
            self._owned_doi_client = build_client()
        return self._owned_doi_client

    def close(self) -> None:
        for client in (self._owned_client, self._owned_doi_client):
            if client is None:
                continue
            try:
                client.close()
            except Exception:  # pragma: no cover - defensive
                log.debug("closing a github client failed", exc_info=True)
        self._owned_client = None
        self._owned_doi_client = None

    def _reserve(self, limit: int | None) -> int:
        reserve = int(self.config.get("rate_limit_reserve", DEFAULT_RATE_LIMIT_RESERVE) or 0)
        return min(reserve, limit // 10) if limit else reserve

    def _check_allowance(self, resource: str) -> None:
        """Stop before a request the allowance cannot spare (``gh-13``)."""
        allowance = self._allowance.get(resource)
        if not allowance or allowance.get("remaining") is None:
            return
        remaining, limit, reset = allowance["remaining"], allowance.get("limit"), allowance.get("reset")
        if resource != "core":
            if remaining <= 0:  # the search's own allowance, 30 a minute
                raise ReadLimitReached(f"GitHub's {resource} allowance is spent (resets at epoch {reset})")
            return
        floor = self._reserve(limit)
        if remaining == 0:
            raise ReadLimitReached(self._exhausted(reset))
        if remaining <= floor:
            raise ReadLimitReached(
                f"GitHub's hourly allowance is down to {remaining} requests, the {floor} "
                f"kept for the deploy job (resets at epoch {reset or 'unknown'})" + self._hint()
            )

    def _exhausted(self, reset: Any) -> str:
        return f"GitHub rate limit exhausted (resets at epoch {reset or 'unknown'})" + self._hint()

    def _hint(self) -> str:
        if self._token():
            return ""
        return "; unauthenticated, GitHub allows 60 requests an hour: set $GITHUB_TOKEN"

    def _note_allowance(self, headers: dict[str, Any]) -> None:
        try:
            remaining = int(str(headers.get("x-ratelimit-remaining", "")).strip())
        except ValueError:
            return
        resource = str(headers.get("x-ratelimit-resource") or "core")
        try:
            limit: int | None = int(str(headers.get("x-ratelimit-limit", "")).strip())
        except ValueError:
            limit = None
        self._allowance[resource] = {
            "remaining": remaining,
            "limit": limit,
            "reset": headers.get("x-ratelimit-reset"),
        }

    @staticmethod
    def _past_deadline() -> bool:
        """Has the fetch stage's deadline for this source passed (ADR-0044)?"""
        return http_module.PACER.past_deadline()

    def _request(self, url: str) -> Any:
        """One unconditional GitHub GET: the parsed body, or ``None`` for a 404."""
        result = self._get(url, conditional=False)
        return None if result.status_code == 404 else _parsed(result)

    def _conditional(
        self, url: str, servable: Callable[[Any], bool]
    ) -> tuple[FetchResult | None, Any, Any]:
        """A GET asked with the validator the last committed run kept (#67).

        ``(result, body, memo)``: on a 304, ``memo`` is what was kept with the
        validator and stands in for the body, which is ``None``. On a 200,
        ``body`` is the parsed answer and ``memo`` is ``None``. On a 404 all
        three are ``None``: a 404 carries no validator, so there is nothing to
        keep. A 304 whose memo is not one ``servable`` recognises is asked
        again in full.
        """
        result = self._get(url)
        if result.status_code == 304:
            if servable(result.memo):
                return result, None, result.memo
            result = self._get(url, conditional=False)
        if result.status_code == 404:
            return None, None, None
        return result, _parsed(result), None

    def _get(self, url: str, conditional: bool = True) -> FetchResult:
        """One GitHub GET that answered 200, 404, or 304 to a conditional request.

        Conditional only for a URL the source's fetch state kept (#29), and
        never when ``conditional`` is false. A limit — the rate limit's
        reserve, a primary or secondary rate-limit refusal, the host's spent
        time — raises :class:`ReadLimitReached`. Anything else that is not an
        answer raises :class:`SourceUnreachable`.
        """
        resource = "search" if "/search/" in url else "core"
        self._check_allowance(resource)
        if conditional:
            result = self._http().get(url, headers=self._headers())
        else:
            result = self._http().get(url, conditional=False, headers=self._headers())
        headers = {str(k).lower(): v for k, v in (result.headers or {}).items()}
        self._note_allowance(headers)
        status = result.status_code

        if status is None:
            if self._past_deadline():
                raise ReadLimitReached(
                    f"the deadline for reading {urlsplit(url).hostname} passed this run"
                )
            raise SourceUnreachable(result.error or f"no answer from {url}")
        if status in (403, 429):
            remaining = str(headers.get("x-ratelimit-remaining", "")).strip()
            if remaining == "0":
                raise ReadLimitReached(self._exhausted(headers.get("x-ratelimit-reset")))
            text = (result.text or "").lower()
            if status == 429 or "retry-after" in headers or "secondary rate limit" in text:
                raise ReadLimitReached(
                    f"GitHub's secondary rate limit refused {url} "
                    f"(retry after {headers.get('retry-after', 'a minute')} s)"
                )
            raise SourceUnreachable(f"HTTP {status} from {url}")
        if status == 404:
            return result
        # A 304 stands for a body only when it answers a conditional request:
        # then the caller has the memo kept with the validator.
        if status == 304 and conditional and result.ok:
            return result
        if status != 200 or not result.ok:
            raise SourceUnreachable(result.error or f"HTTP {status} from {url}")
        return result

    # -- discovery ---------------------------------------------------------

    def _pages(self, first: str, route: str, search: bool) -> Iterator[dict]:
        """Every repository one listing gives, page by page (``gh-12``).

        Ends at a short page, at the stated ``total_count`` (the search's
        1,000 at most), or at a page of repositories this listing already
        gave, so a server that ignores the page number cannot loop the run. A
        failed later page keeps the pages already read, and is listed in
        :attr:`unread`.
        """
        listed: set[Any] = set()
        last_page = MAX_LISTING_PAGES if not search else SEARCH_RESULT_LIMIT // PAGE_SIZE
        for page in range(1, last_page + 1):
            url = first if page == 1 else f"{first}&page={page}"
            try:
                body = self._request(url)
            except ReadLimitReached:
                raise  # the caller says where the listings stopped
            except SourceUnreachable as exc:
                if page == 1:
                    raise
                self.unread.append(f"{route} page {page} could not be read ({exc})")
                log.warning("github: page %d of %s failed (%s); keeping the pages read",
                            page, route, exc)
                return
            if body is None:
                if page == 1:
                    # A configured org that is gone or renamed: every run says so.
                    self.unread.append(f"{route} answered HTTP 404, so nothing it holds was read")
                    log.warning("github: %s lists nothing (HTTP 404)", route)
                return
            items = body.get("items") if search and isinstance(body, dict) else body
            items = [item for item in (items or []) if isinstance(item, dict)]
            total = body.get("total_count") if search and isinstance(body, dict) else None
            if search and page == 1:
                if body.get("incomplete_results"):
                    log.warning("github: the search for %s timed out upstream; its results "
                                "may be incomplete", route)
                if isinstance(total, int) and total > SEARCH_RESULT_LIMIT:
                    self.unread.append(
                        f"{route} lists {total} repositories and the search serves the first "
                        f"{SEARCH_RESULT_LIMIT}; split the query to read the rest"
                    )
            yield from items
            ids = {item.get("id") or item.get("full_name") for item in items}
            if (
                len(items) < PAGE_SIZE
                or ids <= listed  # a page this listing already gave: stop, never loop
                or (isinstance(total, int) and page * PAGE_SIZE >= min(total, SEARCH_RESULT_LIMIT))
            ):
                return
            listed |= ids

    def _candidates(self) -> tuple[list[_Candidate], ReadLimitReached | None]:
        """Every repository the configured routes list, and the limit that cut them short.

        From orgs, then explicit repos, then topics. Deduplicates by path so a
        repo reachable two ways is harvested once.

        **The route matters here more than anywhere else in the harvest**
        (ADR-0043). An IEA Wind GitHub organisation is an attribution: whatever
        it publishes is IEA Wind's. A topic search is not — ``wind-energy`` is a
        topic anyone can put on anything, and it is what put a company API
        directory and a wind-farm video game in an IEA Wind catalogue. The
        record has to carry which of the two found it, because nothing in a
        repository's own metadata distinguishes them afterwards.

        A repo reachable two ways keeps the FIRST route, and the order is
        deliberate: orgs, then named repos, then topics. The strongest claim
        wins, and a repo in an IEA Wind org that also carries the
        ``wind-energy`` topic is in scope because of the org.

        One listing that fails costs that listing, not the others, and is
        listed in :attr:`unread`; the source is unreachable only if none could
        be read at all.
        """
        api = self._api()
        seen: set[str] = set()
        found: list[_Candidate] = []
        failures: list[str] = []
        reached = False

        def offer(path: str, listed: dict | None, route: str) -> None:
            key = path.lower()
            if not path or key in seen:
                return
            seen.add(key)
            found.append(_Candidate(path, listed, [route]))

        # (route, first page, is a search), orgs first, then the topics;
        # the named repositories are offered between the two, needing no listing.
        orgs: list[tuple[str, str, bool]] = []
        for org in self.config.get("orgs") or []:
            login = str(org.get("login") or "").strip()
            if login:
                orgs.append((
                    f"org:{login}",
                    f"{api}/orgs/{login}/repos?per_page={PAGE_SIZE}&type=public"
                    "&sort=full_name&direction=asc",
                    False,
                ))
        topics = [
            (f"topic:{topic}",
             f"{api}/search/repositories?q=topic:{topic}&per_page={PAGE_SIZE}"
             "&sort=updated&order=desc",
             True)
            for topic in (str(t).strip() for t in self.config.get("topics") or [])
            if topic
        ]

        def read_listing(route: str, first: str, search: bool) -> None:
            nonlocal reached
            try:
                for item in self._pages(first, route, search):
                    offer(str(item.get("full_name") or ""), item, route)
                reached = True
            except ReadLimitReached:
                raise
            except SourceUnreachable as exc:
                failures.append(f"{route}: {exc}")
                self.unread.append(f"{route} could not be read ({exc})")
                log.warning("github: %s could not be read: %s", route, exc)

        current = ""
        try:
            for route, first, search in orgs:
                current = route
                read_listing(route, first, search)
            for entry in self.config.get("repos") or []:
                path = entry if isinstance(entry, str) else str(entry.get("path") or "")
                offer(path, None, f"repo:{path}")
                reached = reached or bool(path)
            for route, first, search in topics:
                current = route
                read_listing(route, first, search)
        except ReadLimitReached as limit:
            self.unread.append(f"listing stopped at {current} ({limit})")
            return found, limit

        if not reached and failures:
            raise SourceUnreachable("; ".join(failures))
        return found, None

    def _reading_order(self, candidates: list[_Candidate]) -> list[_Candidate]:
        """Attributed repositories first; then a generic route's, alternating ends.

        A generic route (``generic_routes``) is the one a run can fail to
        finish: it lists hundreds of repositories, none of them listed in the
        catalogue unless a citation qualifies it. So it is read last, in
        repository-id order, oldest first in even weeks and newest first in odd
        ones. A run the limits stop is followed by one that starts with what it
        did not reach (``gh-13``).
        """
        generic = {str(route) for route in self.config.get("generic_routes") or []}
        attributed = [c for c in candidates if not set(c.routes) <= generic]
        rest = [c for c in candidates if set(c.routes) <= generic]

        def repository_id(candidate: _Candidate) -> tuple[int, str]:
            try:
                return int((candidate.listed or {}).get("id")), candidate.path.lower()
            except (TypeError, ValueError):
                return 0, candidate.path.lower()

        week = (self.today().toordinal() - 1) // 7
        rest.sort(key=repository_id, reverse=bool(week % 2))
        return attributed + rest

    # -- the two contract methods -----------------------------------------

    def harvest(self) -> Iterable[RawObservation]:
        self.notices = []
        self._allowance = {}
        exclude_forks = bool(self.config.get("exclude_forks", True))
        min_content = int(self.config.get("min_content_bytes", 2048) or 0)
        directory = self._events_directory or self.events_dir
        # Nothing to look up when nobody said where the log is (ADR-0041 §2).
        known = known_repository_paths(directory) if directory is not None else {}

        # A limit met while listing still leaves what was listed to read, if the
        # allowance it spent was the search's own.
        candidates, listing_stop = self._candidates()
        order = self._reading_order(candidates)

        # A limit, or a failure such as a 502, stops the read; what was read is
        # kept, and the source was unreachable only if nothing was (as #28).
        read, stop = 0, None
        for candidate in order:
            try:
                observation, keep = self._observe(candidate, known, exclude_forks, min_content)
            except SourceUnreachable as reason:
                stop = reason
                break
            read += 1
            if observation is not None:
                yield observation
            # Only now: the observation has been dealt with (#29).
            for result, memo in keep:
                self.fetch_state.keep(result, memo)

        if read == 0 and (stop or listing_stop):
            raise stop or listing_stop  # nothing could be read at all: not reached
        if stop is not None:
            self.unread.insert(0, (
                f"stopped after {read} of the {len(order)} repositories its routes listed "
                f"({stop}); the rest wait for the next run"
            ))
        if not self.unread:
            return
        # What was not read makes the source read in part (#40); the notice is
        # the curator's summary of the same lines, with the counts.
        detail = "; ".join(self.unread)
        log.warning("github: %s", detail)
        self.notices.append({
            "type": "source_read_incomplete",
            "source": self.source_name,
            "detail": detail,
            "read": read,
            "listed": len(order),
        })

    def _observe(
        self,
        candidate: _Candidate,
        known: dict[str, str],
        exclude_forks: bool,
        min_content: int,
    ) -> tuple[RawObservation | None, list[tuple[FetchResult, Any]]]:
        """Read one repository: the listing's object, its README, its latest release.

        Returns the observation, or ``None``, and the ``(response, memo)``
        pairs to keep once it has been dealt with (#67). A repository whose
        README and release list both answer 304 is built from their memos; if
        that writes nothing, because the key has not moved and every route is
        recorded, it is not yielded at all and counts as ``not_modified``.
        """
        api = self._api()
        repository = candidate.listed if (candidate.listed or {}).get("id") is not None else None
        if repository is None:
            # A named repository: /repos/{owner}/{repo} follows the rename/transfer 301 (gh-07).
            repository = self._request(f"{api}/repos/{candidate.path}")
            if not repository:
                log.info("github repository %s is gone or private; skipping", candidate.path)
                return None, []

        full_name = str(repository.get("full_name") or candidate.path)
        reason = listing_exclusion(repository, exclude_forks, min_content)
        if reason is not None:
            log.info("excluding github repository %s: %s", full_name, reason)
            return None, []

        # The README first: a repository with no description and no README is
        # excluded without its release being asked for.
        keep: list[tuple[FetchResult, Any]] = []
        readme_result, readme, readme_kept = self._conditional(
            f"{api}/repos/{full_name}/readme", _is_readme_memo
        )
        envelope: dict[str, Any] = {
            "repository": repository,
            "readme": (
                {"sha": readme_kept["sha"], "has_text": readme_kept["has_text"]}
                if readme_kept is not None else readme
            ),
        }
        # A README with no text has no badge. Its candidates are resolved by
        # the describe stage, never here (cites(), complete(), ADR-0044).
        badge = (dict(readme_kept["badge"]) if readme_kept is not None
                 else pending_badge(envelope))
        if readme_result is not None:
            keep.append((readme_result, readme_kept or readme_memo(readme, dict(badge))))
        reason = exclusion_reason(envelope, exclude_forks, min_content)
        if reason is not None:
            log.info("excluding github repository %s: %s", full_name, reason)
            return None, keep
        envelope["_resolved"] = badge

        release_result, envelope["latest_release"], release_kept = self._latest_release(full_name)
        if release_result is not None:
            keep.append((release_result, release_kept))

        # gh-07: the first-seen path owns the identity for this repo id.
        repo_id = repository.get("id")
        source_id = known.get(str(repo_id), full_name) if repo_id is not None else full_name
        if source_id != full_name:
            log.info(
                "github repository %s was renamed from %s; keeping the original identity",
                full_name, source_id,
            )
        if (badge.get("pending") or badge.get("unanswered")) and not badge.get("doi"):
            # Until the infer stage resolves it, the badge stands at what the
            # last read resolved, so an unchanged repository keeps its key (H1).
            badge["doi"] = self._badge_last_resolved(source_id)

        observation = RawObservation(
            source_system=self.source_name,
            source_id=source_id,
            source_key=source_key_for(envelope),
            url=repository.get("html_url"),
            payload=envelope,
            discovered_via=list(candidate.routes),
        )
        directory = self._events_directory or self.events_dir
        unresolved = bool(badge.get("pending") and badge.get("badge_candidates")
                          and not badge.get("doi"))
        if (
            not unresolved  # a badge no read has resolved is tried again (H1)
            and readme_kept is not None  # the README answered 304
            and release_result is not None and release_result.status_code == 304
            and directory is not None
            and is_unchanged(identity_key(source_system=self.source_name, source_id=source_id),
                             self.source_name, observation.source_key, candidate.routes, directory)
        ):
            # Served from its memos: nothing GitHub said about it has moved,
            # and this run's routes are recorded (#29), so it would write nothing.
            self.fetch_state.not_modified += 1
            return None, keep
        return observation, keep

    def _latest_release(
        self, full_name: str
    ) -> tuple[FetchResult | None, dict[str, Any] | None, dict[str, Any] | None]:
        """The latest release, asked through the one-item release list (#67).

        ``(list response, latest release, memo)``. ``/releases/latest`` answers
        404 for a repository with no release, most of them, and a 404 has no
        validator, so asking it every run would cost a counted request every
        run. The release list answers ``[]`` with an ``ETag`` instead. So the
        list is asked, conditionally, and ``/releases/latest`` only when the
        newest release on it has moved since the memo; on a 304 the memo
        (the latest release's tag, date and page) stands in for both. The
        release is the verbatim answer when it was asked, and the memo's
        summary otherwise.
        """
        api = self._api()
        url = f"{api}/repos/{full_name}/releases?per_page=1"
        result, releases, kept = self._conditional(url, _is_release_memo)
        if kept is not None:
            return result, kept["latest"], kept
        newest = _newest_marker(releases)
        if newest is None:
            latest = None  # no release, or no such list
        else:
            # A list whose newest release has not moved (only a download count
            # or a reaction did) leaves the latest release where it was.
            before = (self.fetch_state.previous.get(url) or {}).get("memo")
            if _is_release_memo(before) and before["newest"] == newest:
                latest = before["latest"]
            else:
                latest = self._request(f"{api}/repos/{full_name}/releases/latest")
        return result, latest, {"newest": newest, "latest": release_summary(latest)}

    # -- the infer stage: the badge (ADR-0044) ------------------------------
    def cites(self, raw: RawObservation) -> list[str]:
        """The README badge's candidate DOIs, while they are still to be resolved."""
        badge = raw.payload.get("_resolved") or {}
        return list(badge.get("badge_candidates") or []) if badge.get("pending") else []

    def recorded(self, raw: RawObservation, events_dir: Any) -> bool:
        """As every adapter's, except that a badge no read has resolved yet is
        tried again whenever the repository is read (H1)."""
        badge = raw.payload.get("_resolved") or {}
        if badge.get("pending") and badge.get("badge_candidates") and not badge.get("doi"):
            return False
        return super().recorded(raw, events_dir)

    def complete(self, raw: RawObservation, registry: Any) -> Iterator[Any]:
        """Resolve the README's badge, concept DOI first (gh-02, gh-03), and key on it.

        The first candidate whose registry describes it is the badge, keyed on
        the concept its record names (#52). One its registry does not know is
        dropped, loudly. If none was reached this run, the badge stays what the
        last read resolved (H1); with no such read, the repository waits for
        the next run rather than be written without the deposit it cites.
        """
        from harvest.adapters.base import Deferral

        envelope = dict(raw.payload)
        badge = dict(envelope.get("_resolved") or {})
        if not badge.get("pending"):
            yield raw
            return
        outcome: dict[str, Any] = {"doi": None, "dropped_dois": [],
                                   "badge_candidates": list(badge.get("badge_candidates") or [])}
        waiting: list[str] = []
        for candidate in outcome["badge_candidates"]:
            resolution = registry.resolve(candidate)
            if resolution is None:
                waiting.append(candidate)
                continue
            if not resolution.resolved:
                self.drop_log.record(resolution.doi or candidate,
                                     resolution.reason or "did-not-resolve", raw.source_id)
                outcome["dropped_dois"].append(candidate)
                continue
            # The record the registry returned says whether the badge DOI is a
            # version, and of which concept (#52): no second request needed.
            outcome["doi"] = canonical_doi(resolution.doi, resolution.payload).doi
            break
        if outcome["doi"] is None and waiting:
            if not badge.get("doi"):
                yield Deferral(raw.source_id, "awaiting description", waiting)
                return
            outcome["doi"] = badge["doi"]  # the last read's (H1)
            outcome["unanswered"] = True
        envelope["_resolved"] = outcome
        yield raw.model_copy(update={"payload": envelope, "source_key": source_key_for(envelope)})

    def _badge_last_resolved(self, source_id: str) -> str | None:
        """The badge DOI the repository's last scrape cited, or ``None``."""
        from harvest.events import last_event

        directory = self._events_directory or self.events_dir
        if directory is None:
            return None
        event = last_event(identity_key(source_system=self.source_name, source_id=source_id),
                           directory, "scraped", self.source_name)
        for related in ((event.source if event else {}) or {}).get("related_identifiers") or []:
            if isinstance(related, dict) and related.get("relation") == BADGE_RELATION:
                return normalise_doi(related.get("identifier"))
        return None

    def map(self, raw: RawObservation) -> MappedObservation:
        payload = raw.payload
        repository = payload.get("repository") or {}
        resolved = payload.get("_resolved") or {}
        release = payload.get("latest_release") or {}

        doi = normalise_doi(resolved.get("doi"))
        license_raw = (repository.get("license") or {}).get("spdx_id")
        license_id, _ = map_license(license_raw)

        html_url = repository.get("html_url")
        source_urls = [url for url in (html_url,) if url]

        resources: list[dict[str, Any]] = []
        if html_url:
            resources.append(
                {"url": html_url, "name": "Source repository", "format": "git"}
            )
        if release.get("html_url") and release.get("tag_name"):
            resources.append(
                {
                    "url": release["html_url"],
                    "name": f"Release {release['tag_name']}",
                    "format": "release",
                }
            )

        archived = bool(repository.get("archived"))
        description = (repository.get("description") or "").strip()
        extra: dict[str, Any] = {
            "github_repo_id": repository.get("id"),
            "github_full_name": repository.get("full_name"),
            "github_owner": (repository.get("owner") or {}).get("login"),
            "github_default_branch": repository.get("default_branch"),
            # The README this record was read from, as the source key has it (#30).
            "github_readme_sha": (payload.get("readme") or {}).get("sha"),
            "github_archived": archived,
            "github_fork": bool(repository.get("fork")),
            "github_size_kb": repository.get("size"),
        }
        if repository.get("language"):
            extra["github_language"] = repository["language"]
        if repository.get("homepage"):
            extra["github_homepage"] = repository["homepage"]
        if resolved.get("dropped_dois"):
            extra["github_dropped_badge_dois"] = list(resolved["dropped_dois"])
        extra = {key: value for key, value in extra.items() if value is not None}

        # LIFECYCLE_STATES already names "archived"; materialize maps this onto
        # extras.lifecycle_state. Retained and marked, never deleted (gh-05).
        archived_field = {"archived": True} if archived else {}

        source = SourceNamespace(
            title=str(repository.get("full_name") or raw.source_id),
            # An absent description stays absent: on a record page "no
            # description" and "an empty description" say different things.
            notes=sanitize_html(description) if description else None,
            url=html_url,
            source_urls=source_urls,
            publisher="GitHub",
            published_date=_iso_date(release.get("published_at") or repository.get("created_at")),
            version=release.get("tag_name"),
            license_raw=license_raw,
            license_id=license_id,
            resource_kind="software",
            keywords=list(repository.get("topics") or []),
            resources=resources,
            # #53: the deposit the README's badge names is another record, cited.
            related_identifiers=(
                [{"relation": BADGE_RELATION, "identifier": doi, "identifier_type": "DOI"}]
                if doi else []
            ),
            # No Task: which Task an org or a named repository stands for is
            # sources.yaml's word, read from the routes at materialise time
            # (harvest.claims, H4), so editing it needs no re-harvest.
            withdrawn=False,
            extra=extra,
            **archived_field,
        )

        provenance = {
            "title": FieldProvenance(extraction_method="api"),
            "license_id": FieldProvenance(extraction_method="pattern"),
            "resource_kind": FieldProvenance(extraction_method="pattern"),
            "published_date": FieldProvenance(extraction_method="api"),
        }
        if description:
            provenance["notes"] = FieldProvenance(extraction_method="api")
        if repository.get("topics"):
            provenance["keywords"] = FieldProvenance(extraction_method="api")
        if release.get("tag_name"):
            provenance["version"] = FieldProvenance(extraction_method="api")
        if doi:
            provenance["related_identifiers"] = FieldProvenance(extraction_method="pattern")
        return MappedObservation(
            identity_key=identity_key(source_system=self.source_name, source_id=raw.source_id),
            source_system=self.source_name,
            source_id=raw.source_id,
            source_key=raw.source_key,
            source=source,
            provenance=provenance,
            fetched_at=raw.fetched_at,
        )


def _iso_date(timestamp: str | None) -> str | None:
    """``2025-06-16T19:37:46Z`` -> ``2025-06-16``. Never fabricates a date."""
    if not timestamp:
        return None
    text = str(timestamp).strip()
    return text[:10] if len(text) >= 10 else None
