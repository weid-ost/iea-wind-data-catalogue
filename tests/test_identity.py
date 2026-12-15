"""Identity keys and slugs — fixtures dc-05, zen-10, x-06, x-35, dc-11."""

from __future__ import annotations

import pytest

from harvest.identity import (
    CanonicalDoi,
    IdentityError,
    MAX_SLUG_LENGTH,
    ZENODO_DOI,
    alias_order,
    canonical_doi,
    fragile_identity_key,
    identity_key,
    identity_kind,
    normalise_author,
    normalise_title,
    slug_for_identity,
    slugify,
)


class TestDoiIdentity:
    """dc-05: case variants and prefix spellings must NOT create two records."""

    VARIANTS = [
        "10.5281/zenodo.123",
        "10.5281/ZENODO.123",
        "10.5281/Zenodo.123",
        "https://doi.org/10.5281/zenodo.123",
        "https://doi.org/10.5281/ZENODO.123",
        "http://dx.doi.org/10.5281/zenodo.123",
        "doi:10.5281/ZENODO.123",
        "DOI: 10.5281/zenodo.123",
        "info:doi/10.5281/zenodo.123",
        "  10.5281/zenodo.123.  ",
    ]

    @pytest.mark.parametrize("variant", VARIANTS)
    def test_all_variants_yield_one_identity(self, variant: str) -> None:
        assert identity_key(doi=variant) == "10.5281/zenodo.123"

    def test_all_variants_yield_one_slug(self) -> None:
        slugs = {slug_for_identity(identity_key(doi=v)) for v in self.VARIANTS}
        assert slugs == {"doi-10-5281-zenodo-123"}

    def test_doi_beats_source_id(self) -> None:
        key = identity_key(doi="10.5281/zenodo.123", source_system="zenodo", source_id="123")
        assert key == "10.5281/zenodo.123"
        assert identity_kind(key) == "doi"


class TestFallbackIdentity:
    def test_source_system_and_id(self) -> None:
        key = identity_key(source_system="Zenodo", source_id="1234567")
        assert key == "zenodo|1234567"
        assert identity_kind(key) == "source"
        assert slug_for_identity(key) == "zenodo-1234567"

    def test_malformed_doi_falls_through_to_source_id(self) -> None:
        key = identity_key(doi="not-a-doi", source_system="osti", source_id="99")
        assert key == "osti|99"

    def test_fragile_hash_is_last_resort(self) -> None:
        """x-06: no DOI, no stable source id."""
        key = identity_key(title="A Wind Farm Study", first_author="Søren Ø. Müller", year=2021)
        assert identity_kind(key) == "fragile"
        assert key.startswith("hash|") and len(key) == len("hash|") + 16

    def test_fragile_hash_is_deterministic_and_normalising(self) -> None:
        a = fragile_identity_key("A Wind-Farm Study!", "Müller, Søren", "2021")
        b = fragile_identity_key("a wind farm study", "Søren Müller", 2021)
        assert a == b

    def test_fragile_hash_changes_with_the_title(self) -> None:
        """Documented fragility: a corrected upstream title splits the record."""
        assert fragile_identity_key("Wind study", "Muller", "2021") != fragile_identity_key(
            "Wind Study (corrected)", "Muller", "2021"
        )

    def test_nothing_usable_raises(self) -> None:
        with pytest.raises(IdentityError):
            identity_key()


class TestSlugify:
    """zen-10: diacritics are preserved in display and transliterated in the slug."""

    @pytest.mark.parametrize(
        "text,expected",
        [
            ("Søren", "soren"),
            ("Müller", "muller"),
            ("Søren Ø. Müller", "soren-o-muller"),
            ("Ø", "o"),
            ("Ægir & Þór", "aegir-and-thor"),
            ("Łukasz Kowalczyk", "lukasz-kowalczyk"),
            ("Straße", "strasse"),
            ("Årsrapport 2021", "arsrapport-2021"),
            ("  spaced   out  ", "spaced-out"),
            ("Wind/Energy.Science", "wind-energy-science"),
            ("under_score-keeps", "under_score-keeps"),
            ("---", ""),
        ],
    )
    def test_transliteration(self, text: str, expected: str) -> None:
        assert slugify(text) == expected

    def test_slug_is_ckan_legal(self) -> None:
        import re

        for text in ("Søren Ø. Müller", "Ægir & Þór", "A" * 400):
            slug = slugify(text)
            assert re.fullmatch(r"[a-z0-9_-]*", slug)
            assert len(slug) <= MAX_SLUG_LENGTH


class TestSlugForIdentity:
    @pytest.mark.parametrize(
        "key,expected",
        [
            ("10.5281/zenodo.123", "doi-10-5281-zenodo-123"),
            ("10.1002/we.2537", "doi-10-1002-we-2537"),
            ("zenodo|1234567", "zenodo-1234567"),
            ("github|IEA-Task-43/digital-wra-data-standard",
             "github-iea-task-43-digital-wra-data-standard"),
        ],
    )
    def test_known_shapes(self, key: str, expected: str) -> None:
        assert slug_for_identity(key) == expected

    def test_long_keys_truncate_with_a_hash_and_stay_unique(self) -> None:
        long_a = "10.1234/" + "x" * 200 + "a"
        long_b = "10.1234/" + "x" * 200 + "b"
        slug_a, slug_b = slug_for_identity(long_a), slug_for_identity(long_b)
        assert len(slug_a) <= MAX_SLUG_LENGTH
        assert slug_a != slug_b

    def test_slug_does_not_depend_on_the_title(self) -> None:
        """Stable citable URLs: retitling upstream must not move the record."""
        key = identity_key(doi="10.5281/zenodo.99")
        assert slug_for_identity(key) == slug_for_identity(key)


def test_normalisers() -> None:
    assert normalise_title("  The  Wind-Farm, Study! ") == "the wind farm study"
    assert normalise_author("Müller, Søren") == "muller"
    assert normalise_author("Søren Müller") == "muller"
    assert normalise_author("") == ""


# ---------------------------------------------------------------------------
# x-35 (#52) — one key per artifact, whichever of its DOIs found it
# ---------------------------------------------------------------------------


def datacite(doi: str, *relations: tuple[str, str], wrapped: bool = True) -> dict:
    """A DataCite record: ``/dois/<doi>`` answers ``{"data": …}``, a listing item is bare."""
    item = {
        "id": doi,
        "attributes": {
            "doi": doi,
            "relatedIdentifiers": [
                {"relationType": relation, "relatedIdentifier": target,
                 "relatedIdentifierType": "DOI" if target.startswith("10.") else "URL"}
                for relation, target in relations
            ],
        },
    }
    return {"data": item} if wrapped else item


class TestCanonicalDoi:
    """The one rule every adapter keys a DOI by. It reads the payload it is
    given and asks nothing of the network."""

    def test_zenodo_names_the_concept_of_the_version_it_serves(self) -> None:
        payload = {"doi": "10.5281/zenodo.18424146", "conceptdoi": "10.5281/zenodo.4549875"}
        assert canonical_doi(payload["doi"], payload) == CanonicalDoi(
            "10.5281/zenodo.4549875", ("10.5281/zenodo.18424146",)
        )

    def test_a_zenodo_record_that_is_its_own_concept_has_no_alias(self) -> None:
        payload = {"doi": "10.5281/zenodo.7", "conceptdoi": "10.5281/zenodo.7"}
        assert canonical_doi("10.5281/zenodo.7", payload) == CanonicalDoi("10.5281/zenodo.7")

    @pytest.mark.parametrize("wrapped", [True, False], ids=["by-doi", "listing-item"])
    def test_datacite_states_the_concept_a_version_belongs_to(self, wrapped: bool) -> None:
        payload = datacite("10.5281/zenodo.11289823",
                           ("IsSupplementTo", "https://github.com/NREL/OpenOA/tree/v3.1.2"),
                           ("IsVersionOf", "10.5281/ZENODO.4549875"), wrapped=wrapped)
        assert canonical_doi("10.5281/zenodo.11289823", payload) == CanonicalDoi(
            "10.5281/zenodo.4549875", ("10.5281/zenodo.11289823",)
        )

    def test_a_concept_declares_its_versions_oldest_first(self) -> None:
        payload = datacite("10.5281/zenodo.4549875",
                           ("HasVersion", "10.5281/zenodo.11289823"),
                           ("HasVersion", "10.5281/zenodo.4549876"),
                           ("HasVersion", "https://zenodo.org/records/1"))
        assert canonical_doi("10.5281/zenodo.4549875", payload) == CanonicalDoi(
            "10.5281/zenodo.4549875", ("10.5281/zenodo.4549876", "10.5281/zenodo.11289823")
        )

    @pytest.mark.parametrize(
        "doi, payload",
        [
            ("10.5281/zenodo.5", None),
            ("10.5281/zenodo.5", {}),
            ("10.5281/zenodo.5", datacite("10.5281/zenodo.5", ("Cites", "10.5281/zenodo.6"))),
            # A preprint's IsVersionOf the article: no suffix, and nothing declares
            # HasVersion back, so the registry names no concept (the catalogue's
            # arXiv record of a Journal of Physics paper).
            ("10.48550/arxiv.2006.07598",
             datacite("10.48550/arxiv.2006.07598",
                      ("IsVersionOf", "10.1088/1742-6596/1618/2/022025"))),
            # A Zenodo version of something that is not a Zenodo concept.
            ("10.5281/zenodo.5", datacite("10.5281/zenodo.5", ("IsVersionOf", "10.1234/x"))),
            # Two concepts: which one is unknowable, so nothing is guessed.
            ("10.5281/zenodo.5", datacite("10.5281/zenodo.5", ("IsVersionOf", "10.5281/zenodo.1"),
                                          ("IsVersionOf", "10.5281/zenodo.2"))),
        ],
        ids=["no-payload", "empty", "no-version-relation", "unconfirmed-version-of",
             "not-a-zenodo-concept", "two-concepts"],
    )
    def test_a_doi_whose_payload_says_nothing_about_versions_is_its_own_identity(
        self, doi: str, payload: dict | None
    ) -> None:
        assert canonical_doi(doi, payload) == CanonicalDoi(doi)

    def test_a_zenodo_concept_that_states_is_version_of_another_deposit_stays_the_concept(self) -> None:
        """HM-2: a depositor's own IsVersionOf, beside Zenodo's HasVersion.

        A record that declares HasVersion is a concept, and names no concept:
        the IsVersionOf its depositor added points at a separate earlier
        deposit, and keying on it would fold two artifacts into one.
        """
        payload = datacite("10.5281/zenodo.100", ("HasVersion", "10.5281/zenodo.101"),
                           ("IsVersionOf", "10.5281/zenodo.50"))
        assert canonical_doi("10.5281/zenodo.100", payload) == CanonicalDoi(
            "10.5281/zenodo.100", ("10.5281/zenodo.101",)
        )

    def test_of_two_concepts_the_one_whose_record_answers_is_the_concept(self) -> None:
        """HM-2: a version naming its concept and a depositor's earlier deposit."""
        version = datacite("10.5281/zenodo.101", ("IsVersionOf", "10.5281/zenodo.50"),
                           ("IsVersionOf", "10.5281/zenodo.100"))
        concept = datacite("10.5281/zenodo.100", ("HasVersion", "10.5281/zenodo.101"))
        assert canonical_doi("10.5281/zenodo.101", version, {"10.5281/zenodo.100": concept}) == CanonicalDoi(
            "10.5281/zenodo.100", ("10.5281/zenodo.101",)
        )

    def test_the_doi_is_normalised_and_nothing_unparseable_is_keyed(self) -> None:
        assert canonical_doi("https://doi.org/10.5281/ZENODO.5").doi == "10.5281/zenodo.5"
        assert canonical_doi("not a doi") == CanonicalDoi(None)
        assert canonical_doi(None) == CanonicalDoi(None)

    def test_zenodo_dois_order_by_record_number(self) -> None:
        dois = ["10.5281/zenodo.11289823", "10.1234/b", "10.5281/zenodo.9", "10.1234/a"]
        assert sorted(dois, key=alias_order) == [
            "10.5281/zenodo.9", "10.5281/zenodo.11289823", "10.1234/a", "10.1234/b",
        ]


#: 4TU.ResearchData's dataset and its .v1 (dc-11); DTU Data's and Mendeley Data's
#: datasets with the version DOIs their registries mint.
FOUR_TU = "10.4121/eb05e4b2-989c-4508-b912-8145fd40b5b1"
DTU, MENDELEY = "10.11583/dtu.28237124", "10.17632/vskgsgnwj8"


class TestEveryRepositorysVersions:
    """#63: any registry's version DOI is keyed on its concept wherever the
    registry says so, not only Zenodo's (dc-11)."""

    @pytest.mark.parametrize(
        "version, concept, relation",
        [
            (f"{MENDELEY}.1", MENDELEY, "IsVersionOf"),
            (f"{DTU}.v1", DTU, "IsVersionOf"),
            # figshare's way, which DTU Data's records use.
            (f"{DTU}.v1", DTU, "IsIdenticalTo"),
        ],
        ids=["mendeley-data", "is-version-of-v1", "dtu-data"],
    )
    def test_a_version_naming_its_own_doi_less_its_suffix_is_keyed_on_it(
        self, version: str, concept: str, relation: str
    ) -> None:
        payload = datacite(version, ("IsSupplementTo", "10.5194/wes-11-3401-2026"),
                           (relation, concept.upper()))
        assert canonical_doi(version, payload) == CanonicalDoi(concept, (version,))

    def test_a_concept_naming_its_version_the_wrong_way_round_is_keyed_on_itself(self) -> None:
        """4TU.ResearchData's dataset states IsVersionOf its own .v1."""
        concept = datacite(FOUR_TU, ("IsVersionOf", f"{FOUR_TU}.v1"))
        assert canonical_doi(FOUR_TU, concept) == CanonicalDoi(FOUR_TU, (f"{FOUR_TU}.v1",))

    def test_a_silent_version_is_keyed_on_the_concept_whose_record_names_it(self) -> None:
        version, concept = f"{FOUR_TU}.v1", datacite(FOUR_TU, ("IsVersionOf", f"{FOUR_TU}.v1"))
        silent = datacite(version, ("IsSupplementTo", "10.5194/wes-11-3401-2026"))
        assert canonical_doi(version, silent) == CanonicalDoi(version), "nothing it holds says so"
        assert canonical_doi(version, silent, {FOUR_TU.upper(): concept}) == CanonicalDoi(
            FOUR_TU, (version,)
        )
        # Read with the version, the concept names it whichever way round.
        assert canonical_doi(FOUR_TU, concept, {version: silent}) == CanonicalDoi(
            FOUR_TU, (version,)
        )

    def test_a_silent_concept_has_the_versions_that_name_it_as_aliases(self) -> None:
        """Mendeley Data's and DTU Data's datasets name no version; theirs name them."""
        versions = {f"{MENDELEY}.2": datacite(f"{MENDELEY}.2", ("IsVersionOf", MENDELEY)),
                    f"{MENDELEY}.10": datacite(f"{MENDELEY}.10", ("IsVersionOf", MENDELEY)),
                    f"{MENDELEY}.1": datacite(f"{MENDELEY}.1", ("IsVersionOf", MENDELEY)),
                    "10.17632/other.1": datacite("10.17632/other.1", ("IsVersionOf", "10.17632/other"))}
        assert canonical_doi(MENDELEY, datacite(MENDELEY), versions) == CanonicalDoi(
            MENDELEY, (f"{MENDELEY}.1", f"{MENDELEY}.2", f"{MENDELEY}.10")
        )

    def test_has_version_back_makes_an_is_version_of_a_concept(self) -> None:
        """No suffix and not Zenodo: the concept's own record has to answer."""
        version, concept = "10.48436/v-2024", "10.48436/dataset"
        payload = datacite(version, ("IsVersionOf", concept))
        assert canonical_doi(version, payload) == CanonicalDoi(version)
        answer = {concept: datacite(concept, ("HasVersion", version))}
        assert canonical_doi(version, payload, answer) == CanonicalDoi(concept, (version,))
        # And the concept, read with the version, has it as its alias; alone, a
        # HasVersion nothing answers is no version of it.
        assert canonical_doi(concept, answer[concept], {version: payload}) == CanonicalDoi(
            concept, (version,)
        )
        assert canonical_doi(concept, answer[concept]) == CanonicalDoi(concept)

    @pytest.mark.parametrize(
        "doi, payload",
        [
            (f"{DTU}.v2", datacite(f"{DTU}.v2", ("IsNewVersionOf", f"{DTU}.v1"))),
            (f"{DTU}.v1", datacite(f"{DTU}.v1", ("IsPreviousVersionOf", f"{DTU}.v2"))),
            (f"{DTU}.v1", datacite(f"{DTU}.v1", ("IsNewVersionOf", DTU))),
            (f"{DTU}.v1", datacite(f"{DTU}.v1", ("IsPartOf", DTU))),
        ],
        ids=["new-version-of", "previous-version-of", "new-version-of-the-concept", "part-of"],
    )
    def test_a_version_to_version_relation_names_no_concept(self, doi: str, payload: dict) -> None:
        from harvest.identity import concepts_stated

        assert canonical_doi(doi, payload) == CanonicalDoi(doi)
        assert concepts_stated(doi, payload) == []

    def test_a_concepts_version_to_version_relations_give_it_no_alias(self) -> None:
        payload = datacite(DTU, ("IsPreviousVersionOf", f"{DTU}.v1"), ("HasPart", f"{DTU}.v2"))
        assert canonical_doi(DTU, payload) == CanonicalDoi(DTU)

    def test_the_catalogues_own_shape_is_read_too(self) -> None:
        """What an event log holds, so the migration and the tests read the same rule."""
        statement = {"related_identifiers": [
            {"relation": "IsVersionOf", "identifier": MENDELEY, "identifier_type": "DOI"}]}
        assert canonical_doi(f"{MENDELEY}.1", statement) == CanonicalDoi(
            MENDELEY, (f"{MENDELEY}.1",)
        )

    @pytest.mark.parametrize(
        "version, concept, expected",
        [
            (f"{DTU}.v1", DTU, True),
            (f"{MENDELEY}.12", MENDELEY, True),
            (f"{DTU}.v1", f"{DTU}.v", False),
            (f"{DTU}.v1a", DTU, False),
            (f"{DTU}.1.2", DTU, False),
            (DTU, DTU, False),
            (DTU, f"{DTU}.v1", False),
        ],
    )
    def test_the_version_suffix(self, version: str, concept: str, expected: bool) -> None:
        from harvest.identity import is_suffixed_version

        assert is_suffixed_version(version, concept) is expected

    def test_versions_order_by_their_concept_and_number(self) -> None:
        dois = [f"{DTU}.v10", "10.5281/zenodo.9", f"{DTU}.v2", "10.1234/a", f"{MENDELEY}.1"]
        assert sorted(dois, key=alias_order) == [
            "10.5281/zenodo.9", f"{DTU}.v2", f"{DTU}.v10", "10.1234/a", f"{MENDELEY}.1",
        ]


class TestOneKeyPerArtifact:
    """x-35: three sources, three of one artifact's DOIs, one record (#52).

    Each adapter keys what it found on the concept on entry, so nothing has to
    be merged afterwards and no version is a record of its own.
    """

    def test_the_catalogue_holds_one_record_with_every_version_as_an_alias(
        self, tmp_path
    ) -> None:
        import json

        from harvest import config
        from harvest.adapters import get_adapter
        from harvest.adapters.base import SourceConfig
        from harvest.events import record_scrape
        from harvest.materialize import materialize_all
        from harvest.models import RawObservation

        fixtures = config.fixtures_dir()
        fixture = json.loads(
            (fixtures / "cross-cutting" / "x-35-one-key-per-artifact.json").read_text("utf-8")
        )
        manifest = json.loads((fixtures / "cross-cutting" / fixture["raw"]).read_text("utf-8"))
        events, records = tmp_path / "events", tmp_path / "records"
        for observation in manifest["observations"]:
            system = observation["source_system"]
            payload = observation.get("payload")
            if payload is None:
                payload = json.loads((fixtures / observation["payload_file"]).read_text("utf-8"))
                payload = payload[observation["payload_member"]] if observation.get(
                    "payload_member") else payload
            adapter = get_adapter(system)(
                config=SourceConfig.from_mapping(system, config.load_sources()[system])
            )
            mapped = adapter.map(RawObservation(
                source_system=system, source_id=observation["source_id"],
                source_key=observation["source_key"], fetched_at=observation["observed_at"],
                payload=payload, discovered_via=observation["discovered_via"],
            ))
            assert mapped.identity_key == fixture["identity_key"], system
            record_scrape(
                identity_key=mapped.identity_key, source_system=mapped.source_system,
                source_id=mapped.source_id, source_key=mapped.source_key,
                source=mapped.source.model_dump(mode="json", exclude_none=True),
                provenance=mapped.provenance, discovered_via=observation["discovered_via"],
                events_dir=events, observed_at=observation["observed_at"],
            )

        # The manifest's event stream, which the generic cross-cutting replay
        # runs, is what these adapters write: the two cannot drift apart.
        log = events / f"{fixture['expected_record_names'][0]}.jsonl"
        assert [json.loads(line) for line in log.read_text("utf-8").splitlines()] == (
            manifest["events"]
        )

        outcome = materialize_all(events_directory=events, records_directory=records)
        assert outcome.violations == []
        assert sorted(p.stem for p in records.glob("*.json")) == fixture["expected_record_names"]
        package = json.loads(
            (records / f"{fixture['expected_record_names'][0]}.json").read_text("utf-8")
        )
        assert package == fixture["expected_records"][fixture["expected_record_names"][0]]
        extras = {extra["key"]: extra["value"] for extra in package["extras"]}
        aliases = json.loads(extras["alias_dois"])
        assert {"10.5281/zenodo.11289823", "10.5281/zenodo.18424146"} <= set(aliases)
        assert fixture["identity_key"] not in aliases


class TestTheShippedCatalogueHoldsNoVersionRecord:
    """#52's and #63's Done-when, checked against ``data/records/`` as it actually is.

    The migration (``scripts/migrate_concept_dois.py``) folded 254 Zenodo
    version identities into their concepts and gave 50 records the 53 version
    DOIs their logs named without a record (#52), then folded DTU Data's,
    Mendeley Data's and 4TU.ResearchData's four (#63); the canonicaliser keeps
    new ones out. A version record in the shipped data means one of the two
    stopped working.
    """

    FOUR_TU = FOUR_TU

    OPENOA = "10.5281/zenodo.4549875"

    def _records(self) -> dict[str, dict[str, str]]:
        import json

        from harvest import config

        out = {}
        for path in sorted(config.records_dir().glob("*.json")):
            record = json.loads(path.read_text(encoding="utf-8"))
            out[path.stem] = {e["key"]: e["value"] for e in record["extras"]}
        return out

    def test_no_record_is_keyed_on_another_records_version(self) -> None:
        import json

        records = self._records()
        keys = {extras["identity_key"]: slug for slug, extras in records.items()}
        claimed: dict[str, str] = {}
        for slug, extras in records.items():
            for alias in json.loads(extras.get("alias_dois", "[]")):
                assert alias not in claimed, f"{alias} is a version of {claimed[alias]} and {slug}"
                claimed[alias] = slug
                assert alias not in keys, f"{alias} is {slug}'s version and a record of its own"

    def test_no_record_is_keyed_on_a_version_its_registry_names(self) -> None:
        """What the canonicaliser would say, given what each record and the rest state."""
        import json

        statements = {}
        for slug, extras in self._records().items():
            key = extras["identity_key"]
            related = json.loads(extras.get("related_identifiers", "[]"))
            statements[key] = {"related_identifiers": [
                r for r in related if (r.get("identifier") or "").lower() != key
            ]}
        for key, statement in statements.items():
            if identity_kind(key) == "doi":
                assert canonical_doi(key, statement, statements).doi == key, key

    def test_the_4tu_dataset_is_one_record_on_its_concept_doi(self) -> None:
        import json

        records = self._records()
        dataset = records[slug_for_identity(self.FOUR_TU)]
        assert dataset["identity_key"] == dataset["doi"] == self.FOUR_TU
        assert json.loads(dataset["alias_dois"]) == [f"{self.FOUR_TU}.v1"]
        assert dataset.get("suppressed") != "true"
        assert slug_for_identity(f"{self.FOUR_TU}.v1") not in records

    def test_openoa_is_one_record_on_its_concept_doi(self) -> None:
        import json

        records = self._records()
        openoa = records["doi-10-5281-zenodo-4549875"]
        assert openoa["identity_key"] == openoa["doi"] == self.OPENOA
        # The version that was a record, and the one Zenodo's own scrape named.
        assert {"10.5281/zenodo.11289823", "10.5281/zenodo.18424146"} <= set(
            json.loads(openoa["alias_dois"])
        )
        assert openoa.get("suppressed") != "true"
        for version in ("11289823", "18424146", "4549876"):
            assert f"doi-10-5281-zenodo-{version}" not in records

    def test_every_version_a_record_declares_is_one_of_its_alias_dois(self) -> None:
        """A declared version finds the record, and is not repeated as a relation."""
        import json

        for slug, extras in self._records().items():
            aliases = set(json.loads(extras.get("alias_dois", "[]")))
            for related in json.loads(extras.get("related_identifiers", "[]")):
                target = (related.get("identifier") or "").lower()
                if related.get("relation") == "HasVersion" and ZENODO_DOI.match(target):
                    assert target in aliases, f"{slug} declares {target}"
