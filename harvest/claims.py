"""The claims that place a work: why it is here, and in which Task (ADR-0043 §3).

A **claim** is one piece of evidence, in the reader's words, with a link the
reader can open to check it::

    {"label": "In the Task 43 Zenodo community",
     "url": "https://zenodo.org/communities/iea_wind_task_43",
     "task": "task-43", "provenance": "api", "basis": "direct"}

* ``label`` — a sentence fragment a reader understands without this file.
* ``url`` — where to check it: the community, the organisation, the Task page,
  the record at its registry, the cited record.
* ``task`` — the Task the claim supports, when it supports one.
* ``provenance`` — ``api`` when a source stated it (a community's membership, a
  search's match, a Task page's listing), ``pattern`` when the catalogue matched
  it in the work's own metadata, ``curator`` when a person annotated it.
* ``basis`` — the inclusion limb it counts towards (``direct``, ``cites``,
  ``cited-by``), or ``none`` for a route that is not an attribution: a generic
  route, or one its source retired.

A claim a discovery route made also says which route it was (#39)::

    {"label": "Tagged wind-energy on GitHub", ..., "basis": "none",
     "route": "topic:wind-energy", "system": "github",
     "first_seen": "2026-12-14T20:57:07Z", "discounted": "generic"}

* ``route`` and ``system`` — the route, and the source that reported it: two
  sources can run the same query, and only one may have retired it.
* ``first_seen`` — when that source first reported the route for this work.
* ``discounted`` — on a route that does not count, why: ``generic`` (anyone can
  put a work there, ``sources.yaml -> generic_routes``) or ``retired`` (the
  source no longer runs it, ``retired_routes``).

Claims are **derived at materialise time from what the event log already
holds** (ADR-0040): the routes each source recorded, each source's own account
of the work, and the annotations. Nothing here is re-harvested, so a change to
this file reaches every record on the next materialise.

**Tasks from the work's own metadata.** A Task named in a work's title, keywords
(subjects) or publisher is a claim with ``pattern`` provenance, whichever source
described it. :func:`named_tasks` is the one Task-name matcher: the DataCite,
Crossref and OSTI adapters each had their own, and wrote what they found into
the log for a reconciler to promote. They no longer match at all.

**Every Task on a record has a claim.** A Task a source stated with no route
that explains it — a Zenodo record in a Task community reached through a
search — gets the claim its source implies (the community, the organisation,
the Task page). A Task with no claim at all is a bug, and
``tests/test_claims.py`` holds the shipped catalogue to it.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import quote

from harvest import config
from harvest.doi import normalise_doi

__all__ = ["named_tasks", "known_tasks", "collect", "tasks_of", "render_evidence", "SYSTEM_NAMES"]

#: How the reader knows each source system.
SYSTEM_NAMES = {
    "arxiv": "arXiv",
    "crossref": "Crossref",
    "datacite": "DataCite",
    "github": "GitHub",
    "ieawind": "IEA Wind",
    "osti": "OSTI",
    "wdh": "the Wind Data Hub",
    "zenodo": "Zenodo",
}

#: Where the catalogue's own files are, for a curator's annotation.
_REPOSITORY = "https://github.com/weid-ost/iea-wind-data-catalogue/blob/main"

_SEP = r"[\s_\-‐-―]"

# "IEA Wind Task 43", "IEA Wind TCP Task 43", "IEA-Wind Task 43", "(IEA) Wind
# Task 30", "IEA Wind TCT Task 25/63", "IEA Task 32", "iea-task-43",
# "IEAWindTask52". Up to three whole words may stand between "Wind" and "Task",
# never a number, so "IEA Wind 15 MW Reference Wind Turbine" is not read as a
# Task. "IEA" must be followed by "Wind" or directly by "Task": "IEA PVPS Task
# 13" is another Technology Collaboration Programme's Task.
_TASK_NAME_RE = re.compile(
    r"\(?\bIEA\)?" + _SEP + r"*"
    r"(?:Wind(?:" + _SEP + r"+[A-Za-z]+){0,3}?" + _SEP + r"*)?"
    r"Tasks?" + _SEP + r"*(\d{1,3})(?!\d)"
    r"(?:\s*[/&,]\s*(\d{1,3})(?!\d))?",
    re.IGNORECASE,
)

# Once a text names an IEA Wind Task, a bare "Task 37" in the same text is one
# too: "IEA Wind Task 32 and Task 37". So is a bare "Task 25" in the title of a
# work whose own metadata names IEA Wind: "Task 25 Summary Report".
_BARE_TASK_RE = re.compile(r"\bTasks?" + _SEP + r"*(\d{1,3})(?!\d)", re.IGNORECASE)
_IEA_WIND_RE = re.compile(r"\(?\bIEA\)?" + _SEP + r"*Wind", re.IGNORECASE)

#: The fields of a work's own metadata a Task name is read from, and how the
#: claim names each.
_METADATA_FIELDS = (
    ("title", "Its title names"),
    ("keywords", "Its keywords name"),
    ("publisher", "Its publisher names"),
)


def named_tasks(*texts: str | None, about_iea_wind: bool = False) -> list[str]:
    """``task-N`` for every IEA Wind Task the texts name, in order of first mention.

    Pure, and not checked against ``groups.yaml``: :func:`known_tasks` does that.
    Each text is read on its own, so a bare "Task 37" counts only beside a
    named one in the same text, or when the caller knows the work names IEA
    Wind (``about_iea_wind``).
    """
    found: list[str] = []
    for text in texts:
        if not text:
            continue
        text = str(text)
        numbers = [number for match in _TASK_NAME_RE.finditer(text) for number in match.groups() if number]
        if numbers or about_iea_wind:
            numbers += [match.group(1) for match in _BARE_TASK_RE.finditer(text)]
        for number in numbers:
            task = f"task-{int(number)}"
            if task not in found:
                found.append(task)
    return found


def known_tasks(tasks: Iterable[str], root: Path | None = None) -> list[str]:
    """The canonical group of each Task ``groups.yaml`` knows; the rest are dropped.

    A Task the register does not know (Task 23, or a stranger's "Task 777") is
    not a group the CKAN gate accepts, so it is dropped rather than guessed at
    (scrape-02). Adding it to ``groups.yaml`` brings it in on the next
    materialise.
    """
    known = config.group_names(root)
    out: list[str] = []
    for task in tasks:
        group = config.canonical_group(str(task), root)
        if (not known or group in known) and group not in out:
            out.append(group)
    return out


def _task_label(task: str) -> str:
    return "Task " + task.split("-", 1)[-1] if task.startswith("task-") else task


def _texts(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if item]
    return [str(value)] if value else []


def registry_url(system: str, block: Mapping[str, Any], resolved: Any) -> str | None:
    """Where a reader can see what ``system`` says about the work."""
    source = block.get("source") or {}
    doi = normalise_doi(source.get("doi")) or normalise_doi(resolved.effective.get("doi"))
    if system == "datacite" and doi:
        return f"https://commons.datacite.org/doi.org/{doi}"
    if system == "crossref" and doi:
        return f"https://api.crossref.org/works/{quote(doi, safe='/')}"
    if system == "osti" and block.get("source_id"):
        return f"https://www.osti.gov/biblio/{block['source_id']}"
    if system == "ieawind":
        cited_on = (source.get("extra") or {}).get("cited_on") or []
        if cited_on:
            return str(cited_on[0])
    for url in [source.get("url"), *(source.get("source_urls") or [])]:
        if url:
            return str(url)
    return f"https://doi.org/{doi}" if doi else None


class _Register:
    """What ``sources.yaml`` says about each route: its title and its Tasks."""

    def __init__(self, root: Path | None) -> None:
        sources = config.load_sources(root)
        self.communities = {
            str(entry.get("slug")): entry for entry in (sources.get("zenodo") or {}).get("communities") or []
        }
        self.orgs = {
            str(entry.get("login")): entry for entry in (sources.get("github") or {}).get("orgs") or []
        }
        #: ``{former login: the login it is now}``, from each org's ``renamed_from``
        #: (#31). A repository found under the former login keeps that login's
        #: Tasks, so its route still claims them; the link is the org's current
        #: page, because the former one no longer answers.
        self.renamed: dict[str, str] = {}
        for login, entry in list(self.orgs.items()):
            former = entry.get("renamed_from") if isinstance(entry, dict) else None
            if isinstance(former, dict) and former.get("login"):
                self.renamed[str(former["login"])] = login
                self.orgs.setdefault(
                    str(former["login"]),
                    {"login": former["login"], "iea_task": list(former.get("iea_task") or [])},
                )
        #: ``{system: {route: label}}``: each query's and route's words for a
        #: reader, from ``sources.yaml`` ``route_labels`` (#60).
        self.route_labels = {
            str(system): {str(route): str(label) for route, label in (entry.get("route_labels") or {}).items()}
            for system, entry in sources.items()
            if isinstance(entry, dict)
        }
        self.publications_url = str(
            ((sources.get("ieawind") or {}).get("wordpress") or {}).get("listing_url") or ""
        ) or None
        self.task_pages = {
            config.canonical_group(str(entry.get("iea_task")), root): str(entry.get("url"))
            for entry in (sources.get("ieawind") or {}).get("task_pages") or []
            if entry.get("iea_task") and entry.get("url")
        }
        self.root = root

    def community_tasks(self, slug: str) -> list[str]:
        from harvest.adapters.zenodo import tasks_for_community

        declared = {slug: list(entry.get("iea_task") or []) for slug, entry in self.communities.items()}
        return known_tasks(tasks_for_community(slug, declared), self.root)

    def org_tasks(self, login: str) -> list[str]:
        return known_tasks((self.orgs.get(login) or {}).get("iea_task") or [], self.root)

    def org_page(self, login: str) -> tuple[str, str]:
        """The org's page and how to name it: a renamed org by both its logins."""
        now = self.renamed.get(login)
        return f"https://github.com/{now or login}", f"{login} (now {now})" if now else login


def _route_claims(
    system: str,
    route: str,
    block: Mapping[str, Any],
    resolved: Any,
    register: _Register,
    counts: bool,
    retired: bool,
) -> list[dict[str, Any]]:
    """The claims one route makes: one per Task it supports, or one with none."""
    kind, _, value = route.partition(":")
    name = SYSTEM_NAMES.get(system, system)
    search = f"the {name} search" if name else "the search"
    basis = "direct" if counts else "none"
    here = registry_url(system, block, resolved)

    named = register.route_labels.get(system, {}).get(route)
    if named:
        return [{"label": named + (", which no longer counts" if retired else ""), "url": here,
                 "provenance": "api", "basis": basis}]

    if kind == "community":
        url = f"https://zenodo.org/communities/{value}"
        tasks = register.community_tasks(value)
        if tasks:
            return [
                {"label": f"In the {_task_label(task)} Zenodo community", "url": url, "task": task,
                 "provenance": "api", "basis": basis}
                for task in tasks
            ]
        return [{"label": f"In the {value} Zenodo community", "url": url, "provenance": "api", "basis": basis}]

    if kind == "org":
        url, name = register.org_page(value)
        tasks = register.org_tasks(value)
        if tasks:
            return [
                {"label": f"In the {_task_label(task)} GitHub organisation {name}", "url": url, "task": task,
                 "provenance": "api", "basis": basis}
                for task in tasks
            ]
        return [{"label": f"In the {name} GitHub organisation", "url": url, "provenance": "api", "basis": basis}]

    if kind == "task-page":
        task = config.canonical_group(value, register.root)
        if not known_tasks([task], register.root):
            return [{"label": "On a page at iea-wind.org", "url": here, "provenance": "api", "basis": basis}]
        return [_task_page_claim(task, block, register, basis)]

    if kind == "publications":
        section = "" if value in ("", "iea-wind.org") else value.replace("-", " ").capitalize()
        return [{"label": "In IEA Wind's publications" + (f", under {section}" if section else ""),
                 "url": register.publications_url or here, "provenance": "api", "basis": basis}]

    if kind == "subject":
        return [{"label": f"Its {name} keywords name “{value}”", "url": here,
                 "provenance": "api", "basis": basis}]

    if kind == "topic":
        return [{"label": f"Tagged {value} on GitHub", "url": f"https://github.com/topics/{value}",
                 "provenance": "api", "basis": basis}]

    if kind == "query" and value == "no-match":
        return [{"label": f"Not matched by any {name or 'source'} search for IEA Wind", "url": here,
                 "provenance": "api", "basis": basis}]

    if kind == "query":
        label = f"Found by {search} {value}"
        if retired:
            label += ", which no longer counts"
        return [{"label": label, "url": here, "provenance": "api", "basis": basis}]

    if kind in ("backfill", "describe"):
        return [{"label": f"Looked up at {name or 'its repository'} by its DOI", "url": here,
                 "provenance": "api", "basis": basis}]

    if kind == "listing":
        return [{"label": f"Listed by {name or value}", "url": here, "provenance": "api", "basis": basis}]

    if kind == "repo":
        return [{"label": "Named in the catalogue's register of repositories", "url": here,
                 "provenance": "curator", "basis": basis}]

    return [{"label": f"Found through {route}" + (f" at {name}" if name else ""), "url": here,
             "provenance": "api", "basis": basis}]


def _task_page_claim(task: str, block: Mapping[str, Any], register: _Register, basis: str) -> dict[str, Any]:
    """"On the Task 43 publications page", linked to the page that lists the work."""
    extra = (block.get("source") or {}).get("extra") or {}
    url = next(iter(extra.get("cited_on") or []), None) or register.task_pages.get(task)
    listing = any(
        entry.get("classified_as") == "publication-list" and (url is None or entry.get("url") == url)
        for entry in extra.get("page_classification") or []
        if isinstance(entry, Mapping)
    )
    page = "publications page" if listing else "page at iea-wind.org"
    return {"label": f"On the {_task_label(task)} {page}", "url": url, "task": task,
            "provenance": "api", "basis": basis}


def _stated_task_claim(
    system: str, task: str, block: Mapping[str, Any], resolved: Any, register: _Register
) -> dict[str, Any]:
    """The claim a source's stated Task implies, when no route of its explains it."""
    if system == "zenodo":
        slugs = [slug for slug in register.communities if task in register.community_tasks(slug)]
        if len(slugs) == 1:
            return {"label": f"In the {_task_label(task)} Zenodo community",
                    "url": f"https://zenodo.org/communities/{slugs[0]}", "task": task,
                    "provenance": "api", "basis": "direct"}
        return {"label": f"In a {_task_label(task)} Zenodo community",
                "url": registry_url(system, block, resolved), "task": task,
                "provenance": "api", "basis": "direct"}
    if system == "github":
        owner = str(block.get("source_id") or "").split("/", 1)[0]
        logins = [login for login in register.orgs if task in register.org_tasks(login)]
        login = next((login for login in logins if login.lower() == owner.lower()), None)
        if login is None and len(logins) == 1:
            login = logins[0]
        if login:
            url, name = register.org_page(login)
            return {"label": f"In the {_task_label(task)} GitHub organisation {name}",
                    "url": url, "task": task,
                    "provenance": "api", "basis": "direct"}
    if system == "ieawind":
        return _task_page_claim(task, block, register, "direct")
    if system == "osti":
        # OSTI's adapter matched Task names in the title and description until
        # #59; what it wrote is still in the log.
        return {"label": f"Its OSTI record names {_task_label(task)}",
                "url": registry_url(system, block, resolved), "task": task,
                "provenance": "pattern", "basis": "direct"}
    return {"label": f"Stated as {_task_label(task)} by {SYSTEM_NAMES.get(system, system)}",
            "url": registry_url(system, block, resolved), "task": task,
            "provenance": "api", "basis": "direct"}


def _annotation_claim(
    annotation: Mapping[str, Any], task: str, resolved: Any, register: _Register
) -> dict[str, Any]:
    actor = str(annotation.get("actor") or "")
    if actor.startswith("curator"):
        return {"label": f"A curator attributes it to {_task_label(task)}",
                "url": f"{_REPOSITORY}/data/annotations/{resolved.slug}.yaml", "task": task,
                "provenance": "curator", "basis": "direct"}
    # The reconciler's promotion of a Task an adapter matched in a description
    # or an abstract, before #59 moved the matching here. The adapter's
    # candidates are still in its block, which says whose metadata it was.
    for system, block in _ranked(resolved, register.root):
        extra = (block.get("source") or {}).get("extra") or {}
        if task in known_tasks(extra.get("iea_task_candidates") or [], register.root):
            return {"label": f"Its {SYSTEM_NAMES.get(system, system)} record names {_task_label(task)}",
                    "url": registry_url(system, block, resolved), "task": task,
                    "provenance": "pattern", "basis": "direct"}
    return {"label": f"Its metadata names {_task_label(task)}",
            "url": f"{_REPOSITORY}/data/events/{resolved.slug}.jsonl", "task": task,
            "provenance": annotation.get("method") or "pattern", "basis": "direct"}


def _ranked(resolved: Any, root: Path | None) -> list[tuple[str, Mapping[str, Any]]]:
    """Each system's block, the best-placed source first (``sources.yaml`` precedence)."""
    sources = config.load_sources(root)
    systems = getattr(resolved, "systems", None) or {}
    return sorted(
        systems.items(),
        key=lambda item: (int((sources.get(item[0]) or {}).get("precedence") or 500), item[0]),
    )


def _citation_claims(
    identity_key: str,
    cites: Mapping[str, Iterable[str]],
    cited_by: Mapping[str, Iterable[str]],
    records: Mapping[str, Any],
) -> list[dict[str, Any]]:
    claims: list[dict[str, Any]] = []
    for basis, verb, edges in (("cites", "Cites", cites), ("cited-by", "Cited by", cited_by)):
        for other in sorted(edges.get(identity_key) or ()):
            record = records.get(other)
            effective = record.effective if record is not None else {}
            doi = normalise_doi(effective.get("doi")) or normalise_doi(other)
            url = f"https://doi.org/{doi}" if doi else effective.get("url")
            claims.append({"label": f"{verb} {doi or _named(other)}", "url": url, "provenance": "api", "basis": basis})
    return claims


def _named(identity_key: str) -> str:
    """A record with no DOI, as a reader knows it: ``github|o/r`` is "the GitHub repository o/r"."""
    system, _, rest = identity_key.partition("|")
    if system == "github" and rest:
        return f"the GitHub repository {rest}"
    return identity_key


def collect(
    identity_key: str,
    resolved: Any,
    cites: Mapping[str, Iterable[str]] | None = None,
    cited_by: Mapping[str, Iterable[str]] | None = None,
    generic: set[str] | None = None,
    retired: Mapping[str, set[str]] | None = None,
    records: Mapping[str, Any] | None = None,
    root: Path | None = None,
) -> list[dict[str, Any]]:
    """Every claim that places this work, strongest first, each once.

    The claims that support a Task come first, then the rest, each in the
    order: routes, the work's own metadata, Tasks its sources stated with no
    route to explain them, annotations, citations. Two claims with the same
    label and Task are one.
    """
    generic = generic or set()
    retired = retired or {}
    register = _Register(root)
    ranked = _ranked(resolved, root)
    blocks = dict(ranked)
    claims: list[dict[str, Any]] = []

    # Each route, by the source that reported it: a route is retired per
    # source (#28). A route no source is named for (a log written before
    # routes were kept per source) is judged on its own.
    by_source = dict(getattr(resolved, "routes_by_source", None) or {})
    reported = {route for routes in by_source.values() for route in routes}
    unclaimed = [route for route in getattr(resolved, "discovered_via", None) or [] if route not in reported]
    if unclaimed:
        by_source[""] = unclaimed
    systems = [system for system, _ in ranked] + [system for system in by_source if system not in blocks]
    first_seen = getattr(resolved, "route_first_seen", None) or {}
    for system in systems:
        for route in by_source.get(system) or []:
            is_retired = route in retired.get(system, ())
            counts = route not in generic and not is_retired
            # Which route, by which source, since when, and, when it does not
            # count, why: what the Not included page lists and tallies (#39).
            found = {
                "route": route,
                "system": system or None,
                "first_seen": (first_seen.get(system) or {}).get(route),
                "discounted": None if counts else ("retired" if is_retired else "generic"),
            }
            claims.extend(
                {**claim, **found}
                for claim in _route_claims(
                    system, route, blocks.get(system) or {}, resolved, register, counts, is_retired
                )
            )

    for system, block in ranked:
        source = block.get("source") or {}
        about = any(
            _IEA_WIND_RE.search(text)
            for field in ("title", "keywords", "publisher", "notes")
            for text in _texts(source.get(field))
        )
        for field, phrase in _METADATA_FIELDS:
            texts = _texts(source.get(field))
            for task in known_tasks(named_tasks(*texts, about_iea_wind=about and field == "title"), root):
                claims.append({"label": f"{phrase} {_task_label(task)}",
                               "url": registry_url(system, block, resolved), "task": task,
                               "provenance": "pattern", "basis": "direct"})

    supported = {claim.get("task") for claim in claims}
    for system, block in ranked:
        for task in known_tasks((block.get("source") or {}).get("iea_task") or [], root):
            if task not in supported:
                claims.append(_stated_task_claim(system, task, block, resolved, register))
                supported.add(task)

    for annotation in getattr(resolved, "task_annotations", None) or []:
        for task in known_tasks(annotation.get("iea_task") or [], root):
            if task not in supported or str(annotation.get("actor") or "").startswith("curator"):
                claims.append(_annotation_claim(annotation, task, resolved, register))
                supported.add(task)

    claims.extend(_citation_claims(identity_key, cites or {}, cited_by or {}, records or {}))

    # The claims that place the work in a Task first: they say the most.
    claims.sort(key=lambda claim: not claim.get("task"))
    unique: list[dict[str, Any]] = []
    seen: set[tuple[str, str | None]] = set()
    for claim in claims:
        token = (claim["label"], claim.get("task"))
        if token in seen:
            continue
        seen.add(token)
        unique.append({key: value for key, value in claim.items() if value is not None})
    return unique


def tasks_of(claims: Iterable[Mapping[str, Any]]) -> list[str]:
    """The Tasks the claims support, sorted."""
    return sorted({str(claim["task"]) for claim in claims if claim.get("task")})


def render_evidence(claims: Iterable[Mapping[str, Any]], basis: str) -> str | None:
    """``inclusion_evidence``: the claims for one inclusion basis, as one sentence.

    "In the Task 43 Zenodo community; on the Task 43 publications page."
    "Cites 10.5281/zenodo.1 and 10.5281/zenodo.2, which the catalogue holds."
    ``None`` when no claim counts towards the basis.
    """
    labels = [str(claim["label"]) for claim in claims if claim.get("basis") == basis]
    if not labels:
        return None
    if basis in ("cites", "cited-by"):
        verb = "Cites" if basis == "cites" else "Cited by"
        targets = [label[len(verb):].strip() for label in labels]
        if len(targets) > 3:
            targets = [*targets[:3], f"{len(targets) - 3} more"]
        return f"{verb} {_english(targets)}, which the catalogue holds."
    # A list of clauses rather than one clause: "In the Task 43 Zenodo
    # community" and "Found by the DataCite search" do not share a grammar.
    return "; ".join([labels[0], *(label[:1].lower() + label[1:] for label in labels[1:])]) + "."


def _english(values: list[str]) -> str:
    """``"a"``, ``"a and b"``, ``"a, b and c"``: evidence is read by people."""
    if len(values) <= 1:
        return "".join(values)
    return f"{', '.join(values[:-1])} and {values[-1]}"
