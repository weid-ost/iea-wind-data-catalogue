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
  put a work there, ``sources.yaml -> generic_routes``), ``retired`` (the
  source no longer runs it, ``retired_routes``) or ``contradicted`` (a Zenodo
  community that listed the work, which the work's own Zenodo record does not
  name, #89).

Claims are **derived at materialise time from what the event log already
holds** (ADR-0040): the routes each source recorded, each source's own account
of the work, and the annotations. Nothing here is re-harvested, so a change to
this file reaches every record on the next materialise.

**Tasks from the work's own metadata.** A Task named in a work's title, keywords
(subjects) or publisher is a claim with ``pattern`` provenance, whichever source
described it. :func:`named_tasks` is the one Task-name matcher: the DataCite,
Crossref and OSTI adapters each had their own, and wrote what they found into
the log for a reconciler to promote. They no longer match at all. A work's
description counts too, but only where it says the work was done in or for
the Task (:func:`contributed_tasks`, #66): descriptions name the Tasks whose
results a work uses as often as the Task it came from.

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
from urllib.parse import quote, urlsplit

from harvest import config
from harvest.access import source_name
from harvest.doi import normalise_doi

__all__ = ["named_tasks", "contributed_tasks", "task_number", "known_tasks", "collect", "tasks_of", "render_evidence"]


#: Systems whose stated ``iea_task`` in the log is not read, because the Task
#: is derived here from what the log holds. OSTI's is an old adapter's
#: description match, re-read from the same block by today's rule (HM-1).
#: GitHub's is the Task its routes' orgs (and named repositories) stand for in
#: ``sources.yaml``, frozen in at harvest time; the routes' claims derive it
#: from the register as it stands now (H4).
_MATCHED_NOT_STATED = frozenset({"osti", "github"})

#: Where the catalogue's own files are, for a curator's annotation.
_REPOSITORY = "https://github.com/weid-ost/iea-wind-data-catalogue/blob/main"

_SEP = r"[\s_\-‐-―]"

# A Task number: "43", never a subtask's "2.1"; or, as IEA Wind wrote them until
# the 2000s, a Roman numeral in capitals, "XXIII" (Task 23), up to LXXXIX. The
# numeral is case-sensitive, so "Task iv" in running text is not read as one.
_ROMAN = r"(?-i:(?=[IVXL])(?:XL|L?X{0,3})(?:IX|IV|V?I{0,3}))(?![A-Za-z0-9])"
_NUMBER = r"(\d{1,3}(?!\d|\.\d)|" + _ROMAN + r")"
# What may not follow a second Task number: a unit, so "Task 37 and 15 MW" is
# one Task and a number of megawatts.
_NO_UNIT = r"(?!\s*(?:[kMG]Wh?|m|km|%|years?|turbines?)(?![A-Za-z]))"

# "IEA Wind Task 43", "IEA Wind TCP Task 43", "IEA-Wind Task 43", "(IEA) Wind
# Task 30", "IEA Wind TCT Task 25/63", "IEA Task 32", "iea-task-43",
# "IEAWindTask52", "IEA TCP Wind Task 53", "(IEA Wind) Task 49", "IEA Wind Task
# XXIII", "IEA Wind Task 44/Task 52", "IEA Wind Tasks 51 and 63". A second
# number joined by "and" is never one followed by a unit: "IEA Wind Task 37 and
# 15 MW turbines" names one Task. Up to three whole words may stand between
# "Wind" and "Task", never a number, so "IEA Wind 15 MW Reference Wind Turbine"
# is not read as a Task. "IEA" must be followed by "Wind" or directly by
# "Task": "IEA PVPS Task 13" is another Technology Collaboration Programme's.
_TASK_NAME_RE = re.compile(
    r"\(?\bIEA\)?" + _SEP + r"*"
    r"(?:(?:TCP" + _SEP + r"+)?Wind(?:" + _SEP + r"+[A-Za-z]+){0,3}?\)?" + _SEP + r"*)?"
    r"Tasks?" + _SEP + r"*" + _NUMBER +
    r"(?:\s*(?:[/&]\s*(?:Tasks?" + _SEP + r"*)?|,\s*Tasks?" + _SEP + r"*|\s+and\s+(?:Tasks?" + _SEP + r"*)?)"
    + _NUMBER + _NO_UNIT + r")?",
    re.IGNORECASE,
)

# Once a text names an IEA Wind Task, a bare "Task 37" in the same text is one
# too: "IEA Wind Task 32 and Task 37". So is a bare "Task 25" in the title of a
# work whose own metadata names IEA Wind: "Task 25 Summary Report". Only an
# Arabic number: a bare "Task I" is too often something else.
_BARE_TASK_RE = re.compile(r"\bTasks?" + _SEP + r"*(\d{1,3})(?!\d|\.\d)", re.IGNORECASE)
_IEA_WIND_RE = re.compile(r"\(?\bIEA\)?" + _SEP + r"*Wind", re.IGNORECASE)

_ROMAN_VALUES = {"I": 1, "V": 5, "X": 10, "L": 50}


def task_number(text: str) -> int:
    """``43`` for "43", ``23`` for "XXIII": a number the matcher captured."""
    if text.isdigit():
        return int(text)
    total = 0
    for here, after in zip(text, [*text[1:], ""]):
        value = _ROMAN_VALUES[here]
        total += -value if after and _ROMAN_VALUES[after] > value else value
    return total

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
            task = f"task-{task_number(number)}"
            if task not in found:
                found.append(task)
    return found


#: The words that say a work was done in or for a Task, as they stand right
#: before its name: "a contribution to IEA Wind Task 52", "prepared within Work
#: Package 1 of IEA Wind Task 49", "run under the International Energy Agency
#: (IEA) Wind Task 30". Each is a phrase found in the committed descriptions.
_CONTRIBUTION = (
    r"contribution\s+to|contributes?\s+to|contributing\s+to"
    r"|as\s+part\s+of|(?:with)?in\s+the\s+frame(?:work)?\s+of"
    r"|in\s+the\s+context\s+of|under\s+the\s+umbrella\s+of|in\s+support\s+of"
    r"|within|(?<=\w\s)under|falls\s+under"
    r"|deliverable\s+(?:for|of|from|to)"
    r"|(?:carried\s+out|developed|prepared|produced|created|conducted|performed|done|undertaken|generated)"
    r"\s+(?:in|for)"
)
# Between the phrase and the name: a part of the Task ("Work Package 1 of",
# "Working Group 1 of the", "the second work package of") and the programme's
# long name ("the International Energy Agency Wind Technology Collaboration
# Programme"), each optional.
_PART_OF = (
    r"(?:(?:the\s+)?(?:[A-Za-z]+\s+){0,2}?"
    r"(?:work\s*packages?|working\s+groups?|WG|WP|phase|sub-?tasks?|sub-?groups?)"
    r"[^.;:]{0,20}?\s+(?:of|for)\s+)?"
)
_LEAD_IN = r"(?:the\s+)?(?:International\s+Energy\s+Agency(?:\s*[A-Za-z]+){0,4}\s*)?"
_CONTRIBUTION_RE = re.compile(
    r"(?:^|[^\w])(" + _CONTRIBUTION + r")\s+" + _PART_OF + _LEAD_IN + r"$",
    re.IGNORECASE,
)
#: How much text before a Task's name is read for the phrase.
_REACH = 160


def contributed_tasks(text: str | None) -> list[tuple[str, str]]:
    """``(task-N, quote)`` for each Task the text says the work was done in or for.

    A description names a Task in two ways. "A contribution to IEA Wind Task
    52", "prepared within Work Package 1 of IEA Wind Task 49", "carried out in
    the framework of IEA Wind Task 32" say where the work was done, and count.
    "Uses the IEA Wind Task 37 reference turbine", "IEA Wind Task 52 was formed
    to ..." mention a Task the work did not come from, and do not. The quote is
    the phrase and the name, for the claim's label. A sentence that opens with
    "Under" sets a scene ("Under ... Task 11, researchers started ..."), so
    "under" counts only after another word ("run under", "an initiative under").
    """
    found: list[tuple[str, str]] = []
    if not text:
        return found
    text = _plain(str(text))
    for match in _TASK_NAME_RE.finditer(text):
        before = text[max(0, match.start() - _REACH):match.start()]
        phrase = _CONTRIBUTION_RE.search(before)
        if phrase is None:
            continue
        start = match.start() - len(before) + phrase.start(1)
        quote = _shorten(text[start:match.end()])
        for number in match.groups():
            if number:
                task = f"task-{task_number(number)}"
                if task not in [seen for seen, _ in found]:
                    found.append((task, quote))
    return found


_TAG_RE = re.compile(r"<[^>]+>")


def _plain(text: str) -> str:
    """Markup out, entities decoded, whitespace single: a description as read."""
    import html

    return re.sub(r"\s+", " ", html.unescape(_TAG_RE.sub(" ", text))).strip()


def _shorten(quote: str) -> str:
    """The phrase as the label quotes it: its first words and the Task's name."""
    quote = re.sub(r"\s+", " ", quote).strip()
    words = quote.split(" ")
    return quote if len(words) <= 9 else " ".join([*words[:3], "…", *words[-5:]])


def known_tasks(tasks: Iterable[str], root: Path | None = None) -> list[str]:
    """The canonical group of each Task ``groups.yaml`` knows; the rest are dropped.

    A Task the register does not know (Task 10, or a stranger's "Task 777") is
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
        #: ``{repository path (lower case): its Tasks}``, from ``github.repos``.
        self.repos = {
            str(entry.get("path")).lower(): list(entry.get("iea_task") or [])
            for entry in (sources.get("github") or {}).get("repos") or []
            if isinstance(entry, dict) and entry.get("path")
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
    contradicted: bool = False,
) -> list[dict[str, Any]]:
    """The claims one route makes: one per Task it supports, or one with none."""
    kind, _, value = route.partition(":")
    name = source_name(system)
    the_name = source_name(system, article=True)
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
        if contradicted:
            # #89: no Task. The listing was wrong, and the work is not the Task's.
            community = " and ".join(f"the {_task_label(task)}" for task in tasks) or f"the {value}"
            return [{"label": f"Listed by Zenodo under {community} community, "
                              "which its Zenodo record does not name",
                     "url": url, "provenance": "api", "basis": basis}]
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
        return [{"label": f"Looked up at {the_name or 'its repository'} by its DOI", "url": here,
                 "provenance": "api", "basis": basis}]

    if kind == "listing":
        return [{"label": f"Listed by {the_name or value}", "url": here, "provenance": "api", "basis": basis}]

    if kind == "repo":
        tasks = known_tasks(register.repos.get(value.lower()) or [], register.root)
        if tasks:
            return [{"label": f"Named as {_task_label(task)}'s in the catalogue's register of repositories",
                     "url": here, "task": task, "provenance": "curator", "basis": basis}
                    for task in tasks]
        return [{"label": "Named in the catalogue's register of repositories", "url": here,
                 "provenance": "curator", "basis": basis}]

    return [{"label": f"Found through {route}" + (f" at {the_name}" if name else ""), "url": here,
             "provenance": "api", "basis": basis}]


def _page_of(task: str, cited: list[str], register: _Register) -> str | None:
    """The page a Task-page claim links: the one of the pages citing the work that is the Task's.

    The register's page for the Task, or a cited page whose path names the
    Task's number; one cited page is the page; none, the register's (HM-9).
    """
    configured = register.task_pages.get(task)
    if not cited:
        return configured
    if len(cited) == 1 or configured in cited:
        return configured if configured in cited else cited[0]
    number = task.removeprefix("task-")
    for url in cited:
        if number.isdigit() and re.search(rf"task[-_]?0*{int(number)}(?!\d)", urlsplit(url).path, re.I):
            return url
    return configured or cited[0]


def _task_page_claim(task: str, block: Mapping[str, Any], register: _Register, basis: str) -> dict[str, Any]:
    """"On the Task 43 publications page", linked to the page that lists the work."""
    extra = (block.get("source") or {}).get("extra") or {}
    url = _page_of(task, [str(u) for u in extra.get("cited_on") or [] if u], register)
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
    if system == "ieawind":
        extra = (block.get("source") or {}).get("extra") or {}
        listed_on = [str(url) for url in extra.get("listed_on") or [] if url]
        if listed_on and not extra.get("cited_on"):
            # #91: IEA Wind's publications library tags the entry with the
            # Task; no Task page lists it, so it is the library entry that says so.
            return {"label": f"Tagged {_task_label(task)} in IEA Wind's publications",
                    "url": listed_on[0], "task": task, "provenance": "api", "basis": "direct"}
        return _task_page_claim(task, block, register, "direct")
    return {"label": f"Stated as {_task_label(task)} by {source_name(system, article=True)}",
            "url": registry_url(system, block, resolved), "task": task,
            "provenance": "api", "basis": "direct"}


def _annotation_claim(annotation: Mapping[str, Any], task: str, resolved: Any) -> dict[str, Any]:
    """A curator's Task: the annotation file is the evidence."""
    return {"label": f"A curator attributes it to {_task_label(task)}",
            "url": f"{_REPOSITORY}/data/annotations/{resolved.slug}.yaml", "task": task,
            "provenance": "curator", "basis": "direct"}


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


def _stated_communities(block: Mapping[str, Any] | None) -> list[str] | None:
    """The Zenodo communities the work's newest Zenodo record names, or ``None``.

    ``None`` when no Zenodo record has described it, or only one from before
    the adapter kept the communities (``MAPPING_VERSION`` 5): then nothing
    contradicts a community route.
    """
    if not block:
        return None
    communities = ((block.get("source") or {}).get("extra") or {}).get("zenodo_communities")
    return None if communities is None else [str(slug) for slug in communities]


def _contradicted(route: str, stated: list[str] | None) -> bool:
    """A community route the work's own Zenodo record says it is not in (#89).

    A listing is Zenodo's word that the community holds the record, and the
    record's ``metadata.communities`` is Zenodo's word about the record. On 17
    December 2026 two community listings served records from all of Zenodo,
    and the route was all the claim rested on. The adapter now refuses such a
    listing; this keeps one it missed, or one already in the log, from ever
    placing a work in a Task.
    """
    kind, _, slug = route.partition(":")
    return kind == "community" and stated is not None and slug not in stated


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
    stated_communities = _stated_communities(blocks.get("zenodo"))
    for system in systems:
        for route in by_source.get(system) or []:
            is_retired = route in retired.get(system, ())
            is_contradicted = _contradicted(route, stated_communities)
            counts = route not in generic and not is_retired and not is_contradicted
            # Which route, by which source, since when, and, when it does not
            # count, why: what the Not included page lists and tallies (#39).
            found = {
                "route": route,
                "system": system or None,
                "first_seen": (first_seen.get(system) or {}).get(route),
                "discounted": None if counts else (
                    "retired" if is_retired else "contradicted" if is_contradicted else "generic"
                ),
            }
            claims.extend(
                {**claim, **found}
                for claim in _route_claims(
                    system, route, blocks.get(system) or {}, resolved, register, counts, is_retired,
                    is_contradicted,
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
        # The description, only where it says the work was done in the Task
        # (#66): "a contribution to IEA Wind Task 52", never "uses the IEA Wind
        # Task 37 reference turbine".
        for text in _texts(source.get("notes")):
            for task, quote in contributed_tasks(text):
                if task in known_tasks([task], root):
                    claims.append({"label": f"Its description says “{quote}”",
                                   "url": registry_url(system, block, resolved), "task": task,
                                   "provenance": "pattern", "basis": "direct"})

    # The Zenodo communities a record is in, as Zenodo states them: each
    # community's Task, by sources.yaml as it stands now (H4). Zenodo's
    # scrapes before MAPPING_VERSION 5 stated the Tasks instead, read below.
    for system, block in ranked:
        communities = ((block.get("source") or {}).get("extra") or {}).get("zenodo_communities")
        if system != "zenodo" or communities is None:
            continue
        for slug in communities:
            for task in register.community_tasks(str(slug)):
                claims.append({"label": f"In the {_task_label(task)} Zenodo community",
                               "url": f"https://zenodo.org/communities/{slug}", "task": task,
                               "provenance": "api", "basis": "direct", "system": "zenodo"})

    # A Task a source stated with no route of its to explain it. OSTI's
    # stated Tasks are not among them: its adapter matched Task names anywhere
    # in a title or a description until #59, and what it wrote is still in the
    # log. Today's matcher has read that same metadata above, so a Task OSTI's
    # record really names already has its claim, and a bare mention has none.
    supported = {claim.get("task") for claim in claims}
    for system, block in ranked:
        extra = (block.get("source") or {}).get("extra") or {}
        if system in _MATCHED_NOT_STATED or (system == "zenodo" and "zenodo_communities" in extra):
            continue
        for task in known_tasks((block.get("source") or {}).get("iea_task") or [], root):
            if task not in supported:
                claims.append(_stated_task_claim(system, task, block, resolved, register))
                supported.add(task)

    # A curator's Task always counts. The reconciler's promotions do not: it
    # promoted Tasks the DataCite and Crossref adapters matched anywhere in a
    # description before #59, and those matches are re-read above by today's
    # rule (#66: no bare mention counts).
    for annotation in getattr(resolved, "task_annotations", None) or []:
        if not str(annotation.get("actor") or "").startswith("curator"):
            continue
        for task in known_tasks(annotation.get("iea_task") or [], root):
            claims.append(_annotation_claim(annotation, task, resolved))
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
