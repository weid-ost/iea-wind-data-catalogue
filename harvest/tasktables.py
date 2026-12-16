"""Task publication tables, reconciled against the catalogue on every run (#41).

A Task's publications page on iea-wind.org may list its work as a table. Task
43's has 37 rows, 32 of them with a DOI. The iea-wind.org adapter already reads
that page for its DOI sweep: :func:`read_tables` takes the table's rows from the
same text, and :func:`reconcile` checks each row against the records the run has
just materialised. The run report then says, per table, how many rows the
catalogue lists, which it lists under another DOI, and which it does not hold,
each named. A publication that drops out of the catalogue shows up that week.

**Matching, most certain first.** Tables are edited by hand, so nothing about a
row's position or wording is relied on.

1. **The row's DOI.** A listed record with that DOI holds the row, and so does
   a listed record that has it among its ``alias_dois``: a version DOI is held
   by the record keyed on its concept (ADR-0042 as amended by #52 and #63). A
   record merged into another holds it under the record it was merged into.
2. **The row's title**, normalised, when its DOI leads nowhere or it gives none.
   Exactly one listed record must carry that title: two is a guess.

**A DOI is not trusted against its title.** A DOI that leads to a record whose
title shares little with the row's is another work's DOI. In the 31 August 2026
capture of the Task 43 table (fixture ``iea-01``), six of the 32 DOIs belonged to
other works. Such a row is matched by its title, or reported.

A row nothing matches is reported, never guessed. It is **missing** when it gives
a DOI the catalogue does not list, with the cause where the run knows it, and
**unmatched** when nothing places it: it gives no DOI and no listed record has its
title, two listed records have its title, or its DOI is listed under another
title.

Pages that list publications in prose are not reconciled. Their rows cannot be
told apart without the model (ADR-0024).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

from harvest.doi import extract_dois, normalise_doi
from harvest.identity import normalise_title

__all__ = ["read_tables", "reconcile", "load_records", "same_work"]

#: ``[text](url)``, the form ``main_text`` keeps a link in. A cell reads as its text.
_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")

#: Two titles name the same work when they share at least half the words of the
#: shorter one, counting words of two or more letters (``O&M`` would otherwise
#: be two words, ``o`` and ``m``). A version suffix or a subtitle keeps them
#: together: ``…: 1.3.0-2024.03`` and ``…: 1.4.0-2025.01`` share two thirds, and
#: ``OpenOA`` is all of its subtitled form. Of the six rows in ``iea-01`` that
#: carried another work's DOI, none shares more than 0.4.
_SAME_WORK = 0.5


# ---------------------------------------------------------------------------
# Reading a table from a page
# ---------------------------------------------------------------------------


def _cells(line: str) -> list[str]:
    body = line.strip().removeprefix("|").removesuffix("|")
    return [cell.strip() for cell in body.split("|")]


def _column(headers: list[str], word: str) -> int | None:
    for index, header in enumerate(headers):
        if word in normalise_title(header).split():
            return index
    return None


def _cell(cells: list[str], index: int | None) -> str:
    return cells[index] if index is not None and index < len(cells) else ""


#: A year in a date cell: ``2024``, ``2024-03-12``, ``12.03.2024``, ``March 2024``.
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")


def _citation_rows(block: list[str]) -> list[dict[str, str]]:
    headers = _cells(block[0])
    title_at, doi_at = _column(headers, "title"), _column(headers, "doi")
    date_at = _column(headers, "date")
    if date_at is None:
        date_at = _column(headers, "year")
    type_at = _column(headers, "type")
    if title_at is None and doi_at is None:
        return []  # a member list or a work plan, not citations
    rows: list[dict[str, str]] = []
    for line in block[1:]:
        if not line.replace("|", "").strip(" :-"):
            continue  # the |---|---| rule under the header
        cells = _cells(line)
        title = " ".join(_LINK_RE.sub(r"\1", _cell(cells, title_at)).split())
        # The DOI cell first; a row without one may still link its DOI elsewhere.
        dois = extract_dois(_cell(cells, doi_at)) or extract_dois(line)
        if not title and not dois:
            continue
        year = _YEAR_RE.search(_cell(cells, date_at))
        kind = " ".join(_LINK_RE.sub(r"\1", _cell(cells, type_at)).split())
        rows.append({
            "title": title,
            **({"doi": dois[0]} if dois else {}),
            **({"year": year.group(0)} if year else {}),
            **({"type": kind} if kind else {}),
        })
    return rows


def read_tables(text: str) -> list[dict[str, str]]:
    """Every row of every citation table in a page's main text, in page order.

    ``main_text`` keeps a table as markdown. A table is a citation table when its
    header names a title or a DOI column, as Task 43's ``Publication Title |
    Authors | Publication Type | URL | DOI | Date of publication`` does. Each row
    is ``{"title", "doi", "year", "type"}``: the DOI normalised, the year from
    the row's date, and the type in the Task's own words for what the work is
    (its "Publication Type" cell, #56); each is absent when the row has none.
    """
    rows: list[dict[str, str]] = []
    block: list[str] = []
    for line in [*(text or "").splitlines(), ""]:
        if line.lstrip().startswith("|"):
            block.append(line)
        elif block:
            rows.extend(_citation_rows(block))
            block = []
    return rows


# ---------------------------------------------------------------------------
# Reconciling it against the catalogue
# ---------------------------------------------------------------------------


def _extras(record: Mapping[str, Any]) -> dict[str, str]:
    return {e.get("key"): e.get("value") for e in record.get("extras") or [] if e.get("key")}


def _listed(extras: Mapping[str, str]) -> bool:
    """What ``catalogue()`` lists: neither suppressed nor out of scope."""
    return extras.get("suppressed") != "true" and extras.get("inclusion_basis") != "none"


def _words(title: str) -> set[str]:
    return {word for word in normalise_title(title).split() if len(word) > 1}


def same_work(a: str, b: str) -> bool:
    """Whether two titles name the same work: half the shorter one's words shared."""
    words_a, words_b = _words(a), _words(b)
    if not words_a or not words_b:
        return True  # nothing to contradict the DOI
    return len(words_a & words_b) >= _SAME_WORK * min(len(words_a), len(words_b))


class _Catalogue:
    """The materialised records, indexed for matching rows."""

    def __init__(self, records: Iterable[Mapping[str, Any]]) -> None:
        self.by_key: dict[str, tuple[str, dict[str, str]]] = {}
        for record in records:
            extras = _extras(record)
            key = extras.get("identity_key") or str(record.get("name") or "")
            self.by_key[key] = (str(record.get("title") or ""), extras)

        # A DOI finds the record it is the identity of, before any record that
        # merely displays it, or names it as one of its aliases.
        self.by_doi: dict[str, str] = {
            normalise_doi(key): key for key in self.by_key if normalise_doi(key)
        }
        for key, (_, extras) in sorted(self.by_key.items()):
            doi = normalise_doi(extras.get("doi"))
            if doi:
                self.by_doi.setdefault(doi, key)

        self.by_title: dict[str, list[str]] = {}
        #: A version DOI of a listed record: one of its ``alias_dois``.
        self.versions: dict[str, str] = {}
        for key, (title, extras) in sorted(self.by_key.items()):
            if not _listed(extras):
                continue
            if normalise_title(title):
                self.by_title.setdefault(normalise_title(title), []).append(key)
            for alias in _decoded(extras.get("alias_dois")):
                doi = normalise_doi(alias)
                if doi and doi != key:
                    self.versions.setdefault(doi, key)

    def listed_under(self, key: str) -> str | None:
        """The listed record that holds ``key``: itself, or what it was merged into."""
        seen: set[str] = set()
        while key in self.by_key and key not in seen:
            seen.add(key)
            extras = self.by_key[key][1]
            if _listed(extras):
                return key
            if extras.get("suppressed") != "true" or not extras.get("merged_into"):
                return None
            key = extras["merged_into"]
        return None

    def answering(self, doi: str) -> Iterator[tuple[str, str]]:
        """``(listed record, how)`` for every listed record that answers to ``doi``."""
        seen: set[str] = set()
        own = self.by_doi.get(doi)
        held = self.listed_under(own) if own else None
        if held:
            seen.add(held)
            yield held, "doi" if held == own else "merge"
        if self.versions.get(doi) and self.versions[doi] not in seen:
            yield self.versions[doi], "version"

    def cause(self, doi: str, dropped: Mapping[str, str], deferred: set[str]) -> str:
        """Why no listed record holds ``doi``, as far as this run can tell."""
        key = self.by_doi.get(doi)
        if key is not None:
            extras = self.by_key[key][1]
            if extras.get("merged_into"):
                return f"merged into {extras['merged_into']}, which is not listed"
            if extras.get("suppressed") == "true":
                reason = extras.get("suppressed_reason")
                return "suppressed by a curator" + (f": {reason}" if reason else "")
            return "not listed: " + (extras.get("inclusion_evidence") or "out of scope")
        if doi in dropped:
            return f"dropped this run: {dropped[doi]}"
        if doi in deferred:
            return "deferred: over this run's cap on writes, so the next run writes it"
        return "not in the catalogue"

    def match(
        self, row: Mapping[str, str], dropped: Mapping[str, str], deferred: set[str]
    ) -> tuple[str, dict[str, str]]:
        """``(outcome, entry)`` for one row; the outcome names the report's list."""
        title, doi = str(row.get("title") or ""), row.get("doi")
        entry = {"title": title, **({"doi": doi} if doi else {})}
        elsewhere = None  # the title the catalogue lists the row's DOI under
        for key, how in self.answering(doi) if doi else ():
            if same_work(title, self.by_key[key][0]):
                if how == "doi":
                    return "held", entry
                return "held_under_another_doi", {**entry, "held_as": key, "matched_by": how}
            elsewhere = elsewhere or self.by_key[key][0]

        named = self.by_title.get(normalise_title(title), []) if title else []
        if len(named) == 1:
            return "held_under_another_doi", {**entry, "held_as": named[0], "matched_by": "title"}
        if named:
            return "unmatched", {
                **entry, "reason": f"{len(named)} listed records have this title: {', '.join(named)}",
            }
        if elsewhere is not None:
            return "unmatched", {**entry, "reason": f"the catalogue lists {doi} as “{elsewhere}”"}
        if doi:
            return "missing", {**entry, "cause": self.cause(doi, dropped, deferred)}
        return "unmatched", {**entry, "reason": "no DOI, and no listed record has this title"}


def _decoded(value: Any) -> list[str]:
    """A JSON-encoded list extra, as its string members."""
    try:
        decoded = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return []
    return [item for item in decoded or [] if isinstance(item, str)]


def reconcile(
    tables: Iterable[Mapping[str, Any]],
    records: Iterable[Mapping[str, Any]],
    dropped: Iterable[Mapping[str, Any]] = (),
    deferred: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Each table's coverage: what the catalogue lists of it, and what it does not.

    ``tables`` are ``{"url", "iea_task", "rows"}``, as the iea-wind.org adapter
    records them; ``records`` are the materialised CKAN packages. ``dropped``
    (the run report's ``dropped_dois``) and ``deferred`` (identity keys a source
    read but did not write) name the cause of a row this run failed to add.

    ``rows_with_doi_held`` over ``rows_with_doi`` is the table's figure. Rows the
    catalogue lists under their own DOI are only counted, as ``held``; every other
    row is named, under ``held_under_another_doi``, ``missing`` or ``unmatched``.
    """
    catalogue = _Catalogue(records)
    reasons = {
        normalise_doi(drop.get("doi")): str(drop.get("reason") or "did-not-resolve")
        for drop in dropped
        if normalise_doi(drop.get("doi"))
    }
    waiting = {str(key).lower() for key in deferred}
    results: list[dict[str, Any]] = []
    for table in tables:
        rows = list(table.get("rows") or [])
        result: dict[str, Any] = {
            "url": table.get("url"),
            "iea_task": list(table.get("iea_task") or []),
            "rows": len(rows),
            "rows_with_doi": sum(1 for row in rows if row.get("doi")),
            "rows_with_doi_held": 0,
            "held": 0,
            "held_under_another_doi": [],
            "missing": [],
            "unmatched": [],
        }
        for row in rows:
            outcome, entry = catalogue.match(row, reasons, waiting)
            if outcome == "held":
                result["held"] += 1
            else:
                result[outcome].append(entry)
            if row.get("doi") and outcome in ("held", "held_under_another_doi"):
                result["rows_with_doi_held"] += 1
        results.append(result)
    return results


def load_records(directory: Path) -> list[dict[str, Any]]:
    """The materialised records in ``directory``, as CKAN package dicts."""
    if not directory.exists():
        return []
    return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(directory.glob("*.json"))]
