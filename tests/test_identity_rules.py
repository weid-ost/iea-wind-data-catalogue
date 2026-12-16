"""Identity and slugs: the rules ``tests/test_identity.py`` does not already hold.

The committed log's identities (canonical form, DOI-first, a repository keyed
on itself) are held line by line by ``harvest.schemas.ScrapedLine`` in
``tests/test_event_log_shape.py``; this file holds the functions.
"""

from __future__ import annotations

import hashlib
import inspect
import sys
from pathlib import Path

import pytest

from harvest.identity import (
    MAX_SLUG_LENGTH,
    CanonicalDoi,
    canonical_doi,
    identity_kind,
    slug_for_identity,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_identity import datacite  # noqa: E402


class TestSlugs:
    @pytest.mark.parametrize(
        "key, slug",
        [
            ("10.5072/zenodo.1234566", "doi-10-5072-zenodo-1234566"),
            ("hash|ab12cd34ef567890", "hash-ab12cd34ef567890"),
            ("osti|1854723", "osti-1854723"),
        ],
    )
    def test_the_documented_shapes(self, key: str, slug: str) -> None:
        assert slug_for_identity(key) == slug

    def test_the_slug_can_depend_on_nothing_but_the_identity_key(self) -> None:
        """Never on the title: a retitled dataset keeps its citable URL (ADR-0023)."""
        assert list(inspect.signature(slug_for_identity).parameters) == ["key"]

    def test_an_over_long_key_keeps_91_characters_and_a_digest_of_the_whole_key(self) -> None:
        key = "10.1234/" + "segment." * 30
        slug = slug_for_identity(key)
        body, _, digest = slug.rpartition("-")
        assert len(slug) <= MAX_SLUG_LENGTH
        assert len(body) <= MAX_SLUG_LENGTH - 9
        assert digest == hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]

    def test_a_key_that_fits_has_no_digest(self) -> None:
        assert slug_for_identity("zenodo|1234567") == "zenodo-1234567"


class TestIdentityKinds:
    @pytest.mark.parametrize(
        "key, kind",
        [("10.5281/zenodo.1", "doi"), ("osti|1", "source"), ("github|a/b", "source"),
         ("hash|ab12cd34ef567890", "fragile")],
    )
    def test_each_rule_is_recognisable_from_its_key(self, key: str, kind: str) -> None:
        assert identity_kind(key) == kind


class TestAVersionNamingTwoConcepts:
    """HM-2: two concepts named, and only one held that declares ``HasVersion``
    back, makes that one the concept; anything less is no evidence."""

    VERSION = datacite("10.5281/zenodo.101", ("IsVersionOf", "10.5281/zenodo.50"),
                       ("IsVersionOf", "10.5281/zenodo.100"))

    def test_with_neither_held_it_is_its_own_identity(self) -> None:
        assert canonical_doi("10.5281/zenodo.101", self.VERSION) == CanonicalDoi("10.5281/zenodo.101")

    def test_with_both_answering_it_is_its_own_identity(self) -> None:
        held = {doi: datacite(doi, ("HasVersion", "10.5281/zenodo.101"))
                for doi in ("10.5281/zenodo.50", "10.5281/zenodo.100")}
        assert canonical_doi("10.5281/zenodo.101", self.VERSION, held) == CanonicalDoi("10.5281/zenodo.101")

    def test_with_one_held_that_does_not_answer_it_is_its_own_identity(self) -> None:
        held = {"10.5281/zenodo.100": datacite("10.5281/zenodo.100")}
        assert canonical_doi("10.5281/zenodo.101", self.VERSION, held) == CanonicalDoi("10.5281/zenodo.101")
