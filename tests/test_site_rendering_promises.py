"""What the built site promises, checked without building it.

The heavy end of this lives in ``site/scripts/check-render.mjs``, which reads
``dist/`` after a build and is wired into ``npm run build`` and ``npm run
gates``. These are the cheap half: the promises are *in the source*, so a
Python-only checkout still fails when one is quietly dropped. Each maps to a
finding the site shipped with:

* **product-e2e-02 / site-04** — the facets (ADR-0040 §2 as amended), in
  their order. Institution and licence are no longer facets (#75): the search
  text holds them.
* **#57** — one classification: a Type facet grouped by kind, one Type row.
* **#58** — the search island filters the embedded listing; the search index
  that was built on every deploy and never called is gone, with ADR-0023.
* **compliance-03** — ADR-0023 wants Google Dataset Search to index the
  catalogue, so a record that holds data must be typed ``Dataset``.
* **site-03** — DCAT expects a licence IRI, and a human label is not one.
* **product-e2e-05** — link rot is the failure mode the catalogue exists to
  fight, and ``data/state/link-check.json`` was rendered nowhere.
* **product-e2e-06** — "5 softwares · 2 others": slugs are not English.
* **#52** — a Zenodo deposit is one record. Its version DOIs stand once, under
  its DOI, rather than on pages of their own behind a merge banner.
* **product-e2e-07 / site-08** — the sitemap declares the catalogue's real
  locations. Search and browse were merged into the index (``/``), whose
  pagination is a ``?page=N`` query the island applies over the embedded set, so
  there is one indexable catalogue location rather than a paginated path chain.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from harvest import config

SITE = config.repo_root() / "site"

pytestmark = pytest.mark.skipif(not SITE.exists(), reason="site/ is not in this checkout")

#: ADR-0040 §2, as amended by #57, #61 and #75, in the sidebar's order (the set
#: was ADR-0023 §3's, now superseded).
FACETS = ("task", "availability", "type", "year", "host")


def read(*parts: str) -> str:
    return SITE.joinpath(*parts).read_text(encoding="utf-8")


class TestTheFacets:
    def test_the_facet_module_declares_every_facet_in_order(self) -> None:
        source = read("src", "lib", "facets.ts")
        declared = re.findall(r"name: '([a-z]+)'", source.split("export function facetsFor", 1)[1].split("\n}\n", 1)[0])
        assert tuple(declared) == FACETS, f"facets.ts declares {declared} (ADR-0040 §2 as amended)"

    def test_the_search_finds_the_institution_and_the_licence(self) -> None:
        """#75: neither is a facet, so the search text must hold them."""
        island = read("src", "components", "SearchIsland.astro")
        assert "organizationNames(pkg.owner_org).join(' ')" in island
        assert "licenseWordsOf(pkg).join(' ')" in island
        assert "data-institution" not in island and "data-licence" not in island
        names = read("src", "lib", "registers.ts")
        assert "[org.title, ...(org.aliases ?? [])]" in names, "an alias such as NREL must find its records"

    def test_every_record_carries_an_owning_organisation(self) -> None:
        """CKAN refuses an unowned dataset, and the search finds a record by its institution."""
        records = sorted(config.records_dir().glob("*.json"))
        if not records:
            pytest.skip("data/records/ is empty in this checkout")
        orgless = [
            path.name
            for path in records
            if not json.loads(path.read_text(encoding="utf-8")).get("owner_org")
        ]
        assert not orgless, f"records with no owner_org: {orgless}"

    def test_the_gate_checks_the_rendered_facets_and_their_order(self) -> None:
        gate = read("scripts", "check-render.mjs")
        block = re.search(r"EXPECTED_FACETS = \[(.*?)\]", gate)
        assert block, "check-render.mjs no longer declares EXPECTED_FACETS"
        assert tuple(re.findall(r"'([a-z]+)'", block.group(1))) == FACETS, (
            "check-render.mjs checks a different facet list from ADR-0040 §2 as amended"
        )
        assert "rendered.join(' ') !== EXPECTED_FACETS.join(' ')" in gate, "the gate must check the order"


class TestOneClassification:
    """#57: kind is derived from type, so a reader sees one classification."""

    def test_there_is_no_kind_facet_beside_type(self) -> None:
        facets = read("src", "lib", "facets.ts")
        assert "name: 'kind'" not in facets
        assert "groupName: 'kind'" in facets, "the Type facet is not grouped by kind"

    def test_the_facet_groups_whatever_types_the_records_carry(self) -> None:
        """A type added to vocabulary.yaml must need no change in the facet code."""
        import yaml

        vocab = yaml.safe_load((config.repo_root() / "vocabulary.yaml").read_text(encoding="utf-8"))
        kinds = {kind["name"] for kind in vocab["resource_kinds"]}
        source = read("src", "lib", "facets.ts") + read("src", "components", "FacetGroup.astro")
        named = [
            entry["name"]
            for entry in vocab["resource_types"]
            if entry["name"] not in kinds and f"'{entry['name']}'" in source
        ]
        assert not named, f"the facet hard-codes types {named}"

    def test_a_kind_heading_selects_its_types(self) -> None:
        group = read("src", "components", "FacetGroup.astro")
        assert "data-facet-parent={value.value}" in group
        assert "indeterminate" in group
        island = read("src", "components", "SearchIsland.astro")
        assert "groupName={facet.groupName}" in island
        # `kind` and `type` filter as one: either checked matches.
        assert "facet === 'kind' || facet === 'type'" in island

    def test_the_record_page_shows_one_type_row(self) -> None:
        provenance = read("src", "lib", "provenance.ts")
        assert "'Kind'" not in provenance and "typeLabel(" not in provenance
        assert "row('resource_type', 'Type', classificationLabel(typeName, kindName)" in provenance

    def test_the_chip_is_one_chip(self) -> None:
        badge = read("src", "components", "ResourceTypeBadge.astro")
        assert "showKind" not in badge
        assert "showKind" not in read("src", "pages", "dev", "components.astro")

    def test_the_label_names_the_kind_in_brackets(self) -> None:
        vocabulary = read("src", "lib", "vocabulary.ts")
        assert "`${label} (${kindLabel(parent)})`" in vocabulary

    def test_the_gate_checks_the_built_pages(self) -> None:
        gate = read("scripts", "check-render.mjs")
        assert "renders a Kind facet beside Type" in gate
        assert "show a Kind row beside Type" in gate
        assert "board-briefing (Report)" in gate

    def test_the_definitions_page_defines_type_in_one_place(self) -> None:
        definitions = read("src", "pages", "definitions.astro")
        assert 'id="type"' in definitions
        assert "typesOfKind(kind.name)" in definitions
        assert "typesOfKind" not in read("src", "pages", "about.astro")


class TestTheTypeFacetSaysEachThingOnce:
    """The verbosity review of #57: no word the facet does not need."""

    def test_the_toggle_names_no_kinds(self) -> None:
        group = read("src", "components", "FacetGroup.astro")
        assert "Kinds only" not in group
        assert "'Show fewer'" in group
        assert "Kinds only" in read("scripts", "check-render.mjs")

    def test_a_generic_type_is_unspecified_under_its_kind(self) -> None:
        import yaml

        vocab = yaml.safe_load((config.repo_root() / "vocabulary.yaml").read_text(encoding="utf-8"))
        kinds = {kind["name"] for kind in vocab["resource_kinds"]}
        generic = {
            entry["name"]: entry.get("short_label")
            for entry in vocab["resource_types"]
            if entry["name"] in kinds and "(unspecified)" in entry["label"]
        }
        assert generic and set(generic.values()) == {"Unspecified"}, generic
        facets = read("src", "lib", "facets.ts")
        assert "short_label" in facets
        # The full label stays in the accessible name.
        assert '<span class="visually-hidden">{child.fullLabel}</span>' in read(
            "src", "components", "FacetGroup.astro"
        )

    def test_a_kind_with_one_type_lists_none(self) -> None:
        """Software with only research software: the kind heading selects the same set."""
        facets = read("src", "lib", "facets.ts")
        assert "types.length === 1 && types[0].count === group.count" in facets
        assert "types[0].value === kind" not in facets
        # A card's ?type= link to that type still checks the kind.
        assert "data-facet-alias={value.alias}" in read("src", "components", "FacetGroup.astro")
        assert "params.getAll('type').includes(alias)" in read("src", "components", "SearchIsland.astro")

    def test_definitions_do_not_define_a_kind_twice(self) -> None:
        definitions = read("src", "pages", "definitions.astro")
        assert "type.name !== kind.name" in definitions
        assert "shown with the" not in definitions

    def test_an_undefined_type_tooltip_states_a_fact(self) -> None:
        tips = read("src", "lib", "tooltips.ts")
        assert "The specific type of thing this record describes." not in tips
        assert "classificationLabel(type, kind)" in tips
        assert "resourceTypeTip(type, kind)" in read("src", "components", "ResourceTypeBadge.astro")

    def test_definitions_speak_to_the_reader(self) -> None:
        text = (config.repo_root() / "vocabulary.yaml").read_text(encoding="utf-8")
        assert "does not say which kind" not in text
        assert "add it here." not in text.split("resource_types:")[1].split("access_statuses:")[0].replace(
            "  # Many of these means the vocabulary needs a new value: add it here.", ""
        )


class TestNoSearchIndex:
    """#58: nothing builds, ships or mentions the search index ADR-0023 chose.

    The superseded ADR keeps its words and the decision history keeps the
    record; a link to the ADR by its file name is a link to the superseded ADR.
    """

    WORD = "page" + "find"
    ALLOWED = {
        "docs/adrs/adr-0023-search-via-pagefind.md",
        "docs/decision-history.md",
    }
    SKIP_DIRS = {"node_modules", "dist", ".astro", ".venv", ".git", "events", "records", "cache"}
    SUFFIXES = {".md", ".py", ".ts", ".mjs", ".astro", ".json", ".yml", ".yaml", ".toml", ""}

    def test_nothing_else_mentions_it(self) -> None:
        root = config.repo_root()
        link = re.compile(r"adr-0023-search-via-" + self.WORD)
        offenders = []
        for directory, subdirs, files in os.walk(root):
            subdirs[:] = [d for d in subdirs if d not in self.SKIP_DIRS]
            for name in files:
                path = Path(directory) / name
                rel = path.relative_to(root).as_posix()
                if rel in self.ALLOWED or path.suffix not in self.SUFFIXES:
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except (UnicodeDecodeError, OSError):
                    continue
                if self.WORD in link.sub("", text).lower():
                    offenders.append(rel)
        assert not offenders, f"still mention the removed search index: {offenders}"

    def test_the_adr_is_marked_superseded(self) -> None:
        adr = (config.repo_root() / "docs" / "adrs" / "adr-0023-search-via-pagefind.md").read_text(
            encoding="utf-8"
        )
        assert "status: superseded" in adr
        assert "Superseded 2026-12-15 (#58)" in adr


class TestSchemaOrgTyping:
    def test_a_record_that_holds_data_is_typed_dataset(self) -> None:
        types = read("src", "schema-types.mjs")
        assert "dataset: 'Dataset'" in types
        assert "model: 'Dataset'" in types

    def test_the_narrowing_is_documented_where_it_bites(self) -> None:
        """ADR-0023 says Dataset on every page; this catalogue is not all data.

        The decision may be argued with — but not silently. Whoever changes it
        should have to read why it is what it is.
        """
        types = read("src", "schema-types.mjs")
        assert "ADR-0023" in types
        assert "Dataset Search" in types
        assert "schema-types.mjs" in read("README.md")

    def test_the_gate_enforces_it(self) -> None:
        assert "DATASET_KINDS" in read("scripts", "check-render.mjs")


class TestTheDcatExport:
    def test_an_unmapped_licence_is_omitted_not_invented(self) -> None:
        jsonld = read("src", "lib", "jsonld.ts")
        assert "'dct:license': licenseUrl(pkg.license_id)," in jsonld
        assert "licenseTitleOf" not in jsonld, (
            "the DCAT export is emitting a human licence label where an IRI belongs (site-03)"
        )


class TestLinkRotIsRendered:
    """product-e2e-05: the checker's output has to reach a human."""

    FIXTURE = config.fixtures_dir() / "rendering" / "ui" / "r-09-dead-link.json"

    def test_the_state_file_is_read(self) -> None:
        state = read("src", "lib", "state.ts")
        assert "link-check.json" in state
        assert "deadLinksFor" in state

    def test_the_record_page_renders_the_note(self) -> None:
        detail = read("src", "components", "RecordDetail.astro")
        assert "LinkRotNote" in detail
        assert "deadLinksFor(pkg.name" in detail

    def test_the_note_never_deletes_anything(self) -> None:
        """ADR-0027: a dead link is a fact about a check, not a reason to hide."""
        note = read("src", "components", "LinkRotNote.astro")
        assert "kept exactly as it was" in note

    def test_the_fixture_exists_and_the_gallery_renders_it(self) -> None:
        assert self.FIXTURE.exists()
        fixture = json.loads(self.FIXTURE.read_text(encoding="utf-8"))
        assert fixture["fixture_kind"] == "ui_state"
        assert fixture["link_check"]["dead_by_record"], "a fixture with no dead link proves nothing"
        assert "r-09-dead-link" in read("src", "pages", "dev", "components.astro")


class TestAnUnreadSourceIsNamed:
    """#40 / F7: iea-wind.org went unread for seven weeks in 2026 and no page
    said so. The banner that named unread sources had been left in the gallery
    while the home page drew a status card of its own; now there is one."""

    READ_FIXTURES = (
        "r-10-every-source-read",
        "r-11-source-not-read",
        "r-12-source-never-read",
        "r-13-source-read-in-part",
    )

    def test_the_home_page_renders_the_banner_and_no_card_of_its_own(self) -> None:
        index = read("src", "pages", "index.astro")
        assert "<FreshnessBanner freshness={fresh} />" in index
        assert "Last updated" not in index, "the status card is the banner's, not the page's"

    def test_the_banner_names_each_source_and_links_the_phrase_to_its_definition(self) -> None:
        """The phrase is a term (ADR-0040), so it links to its own definition;
        the run's log is one click further, from the About page's status
        sentence."""
        banner = read("src", "components", "FreshnessBanner.astro")
        assert "unread.map(" in banner and "data-unread={status.source}" in banner
        assert "sourceLabel(status.source)" in banner
        assert "<ReadState status={status} href={withBase(`/definitions/#def-${status.read}`)} />" in banner
        assert "runUrl" not in banner
        assert 'id={`def-${term.name}`}' in read("src", "pages", "definitions.astro")
        assert "<Finished href={runHref}>" in read("src", "pages", "about.astro")

    def test_the_age_is_counted_by_the_readers_clock_and_only_shown_when_stale(self) -> None:
        """The site is rebuilt only after a harvest, so a count made at build time
        said "today" all week and could never reach 45 days while the harvest
        was stopped, which is the case the warning is for."""
        banner = read("src", "components", "FreshnessBanner.astro")
        assert "customElements.define('freshness-age'" in banner
        assert "hidden={!stale}" in banner
        assert "'today'" not in banner, "the date is the fact; an age under 45 days says it again"
        state = read("src", "lib", "state.ts")
        assert "utcDay(" in state, "count UTC calendar days, the date formatDate prints"

    def test_the_read_state_says_when_it_was_last_read(self) -> None:
        phrase = read("src", "components", "ReadState.astro")
        assert "<time datetime={lastRead}>" in phrase
        assert "'never read'" in phrase

    def test_the_about_page_says_the_run_in_a_readers_words(self) -> None:
        about = read("src", "pages", "about.astro")
        for machine in ("harvest_version", "events_appended", "appended"):
            assert machine not in about, f"the status sentence still renders {machine}"
        assert "formatDate(fresh.finishedAt)" in about
        assert '<th scope="col">Read</th>' in about
        assert "<ReadState status={statuses.get(name)!} compact />" in about

    def test_the_state_module_reads_the_dates_and_the_run(self) -> None:
        state = read("src", "lib", "state.ts")
        assert "last_read" in state and "run_url" in state

    def test_the_site_knows_the_harvests_read_states(self) -> None:
        """The Definitions page lists these terms under "Catalogue
        terminology", by their `group`; a state without it would land among a
        record's terms."""
        import yaml

        from harvest.runreport import READ_STATES

        state = read("src", "lib", "state.ts")
        listed = re.search(r"READ_STATES = \[([^\]]*)\] as const", state)
        assert listed, "state.ts no longer lists READ_STATES"
        assert tuple(re.findall(r"'([a-z-]+)'", listed.group(1))) == READ_STATES
        register = yaml.safe_load((config.repo_root() / "vocabulary.yaml").read_text(encoding="utf-8"))
        groups = {term["name"]: term.get("group") for term in register["terms"]}
        assert all(groups.get(name) == "catalogue" for name in READ_STATES), groups

    def test_the_gallery_shows_every_read_state(self) -> None:
        gallery = read("src", "pages", "dev", "components.astro")
        for fixture_id in self.READ_FIXTURES:
            assert (config.fixtures_dir() / "rendering" / "ui" / f"{fixture_id}.json").exists()
            assert fixture_id in gallery, f"the gallery does not render {fixture_id}"
        assert "data-fixture={id}" in gallery, "check-render finds each card by its fixture"

    def test_each_read_fixture_says_what_its_card_names(self) -> None:
        """A source no harvest has read is not named: it is no news, and the
        Wind Data Hub would be on every page view for good (r-12)."""
        expected = {
            "r-10-every-source-read": [],
            "r-11-source-not-read": ["ieawind"],
            "r-12-source-never-read": [],
            "r-13-source-read-in-part": ["zenodo"],
        }
        for fixture_id, named in expected.items():
            fixture = json.loads(
                (config.fixtures_dir() / "rendering" / "ui" / f"{fixture_id}.json").read_text(
                    encoding="utf-8"
                )
            )
            assert fixture["expected_named"] == named, fixture_id
            assert "expected_age" not in fixture, f"{fixture_id} is not stale"
        stale = json.loads(
            (config.fixtures_dir() / "rendering" / "ui" / "r-08-stale-banner.json").read_text(
                encoding="utf-8"
            )
        )
        assert stale["expected_age"] == "78 days ago · refresh due"

    def test_the_gate_checks_the_built_home_page_and_the_gallery(self) -> None:
        gate = read("scripts", "check-render.mjs")
        assert "data-unread" in gate and "last_read" in gate
        assert "expected_named" in gate and "expected_age" in gate


class TestTheHomepageCounts:
    def test_kind_counts_are_not_slugs_with_an_s(self) -> None:
        # The catalogue page surfaces per-kind counts through the ``kind`` facet
        # (a numeric count beside a ``RESOURCE_KIND_LABELS`` legend), not an
        # inline pluralised noun, so the naive ``${kind}s`` that produced "5
        # softwares" must not reappear on it (product-e2e-06).
        index = read("src", "pages", "index.astro")
        assert "${kind}${n === 1 ? '' : 's'}" not in index

    def test_software_has_no_plural_s(self) -> None:
        """The plurals now live in ``vocabulary.yaml``, which is where they are
        checked. Slugs are not English, and ``${kind}s`` said "5 softwares"
        beside a facet that said "Software" (product-e2e-06)."""
        from harvest import config

        plurals = {
            entry["name"]: entry.get("plural")
            for entry in config.load_vocabulary()["resource_kinds"]
        }
        assert plurals["software"] == "software"
        assert plurals["other"] == "other records"
        # …and every kind states one, rather than falling back to the naive rule.
        assert all(plurals.values()), plurals


class TestTheSitemap:
    def test_the_catalogue_and_records_are_declared(self) -> None:
        # Search and browse merged into ``/``; the sitemap declares the catalogue
        # index, the about page and every record page — and no longer a browse
        # pagination chain or a separate search page (product-e2e-07 / site-08).
        sitemap = read("src", "pages", "sitemap.xml.ts")
        assert "${base}/`" in sitemap
        assert "${base}/about/`" in sitemap
        assert "/record/${entry.pkg.name}/" in sitemap
        assert "browse" not in sitemap
        assert "/search/" not in sitemap

    def test_the_catalogue_page_owns_its_page_size(self) -> None:
        # One page-size constant, imported by the page that paginates, so the two
        # cannot drift (the invariant the old browse route and sitemap shared).
        assert "CATALOGUE_PAGE_SIZE = 20" in read("src", "lib", "paginate.ts")
        index = read("src", "pages", "index.astro")
        assert "CATALOGUE_PAGE_SIZE" in index
        assert "pageSize={CATALOGUE_PAGE_SIZE}" in index

    def test_the_gallery_stays_out_of_it(self) -> None:
        assert "/dev/" not in read("src", "pages", "sitemap.xml.ts").split("APIRoute")[1]


class TestAZenodoDepositIsOneRecord:
    """#52: a version DOI is one of its concept's ``alias_dois``, not a record.

    The page shows the versions once, quietly, under the DOI: no banner on a
    page of their own, and not again as ``HasVersion`` related identifiers. A
    merge another repository's version pair still makes is shown the same way:
    each side names the other once, by its DOI, as a link to its page here. The
    heavy end is check-render's B.9 and B.10, which read every built record page.
    """

    FIXTURE = config.fixtures_dir() / "rendering" / "r-14-many-versions.json"

    @staticmethod
    def fold_after() -> int:
        found = re.search(r"const FOLD_AFTER = (\d+);", read("src", "components", "MetadataList.astro"))
        assert found, "MetadataList.astro no longer says where a list folds"
        return int(found.group(1))

    def test_the_merge_banner_is_gone(self) -> None:
        assert not SITE.joinpath("src", "components", "MergedBanner.astro").exists()
        assert "MergedBanner" not in read("src", "components", "RecordDetail.astro")
        assert "MergedBanner" not in read("src", "pages", "dev", "components.astro")

    def test_the_version_dois_stand_under_the_doi(self) -> None:
        """Labelled apart from the record's Version, which is a version number,
        each its own value, and with the DOI: they are the record's other DOIs."""
        provenance = read("src", "lib", "provenance.ts")
        assert "'Version DOIs'" in provenance
        assert "items: aliases.map((alias) => ({ text: alias }))" in provenance
        assert provenance.index("row('doi', 'DOI'") < provenance.index("row('alias_dois'") < provenance.index("row('resource_type', 'Type'")

    def test_a_real_list_stands_in_full_and_only_a_long_one_folds(self) -> None:
        """No record the catalogue holds has more than four version DOIs."""
        metadata = read("src", "components", "MetadataList.astro")
        assert "<details" in metadata and "<summary" in metadata
        assert self.fold_after() >= 10
        assert "Show all {items.length}" in metadata and ">Hide<" in metadata
        assert "summary?:" not in metadata, "every folded list reads the same, whoever renders it"

    def test_a_version_relation_is_not_shown_twice(self) -> None:
        record = read("src", "lib", "record.ts")
        assert "'HasVersion'" in record and "'IsVersionOf'" in record
        assert "otherRelatedIdentifiersOf(pkg, otherSide)" in read("src", "lib", "provenance.ts")

    def test_each_side_of_a_merge_names_the_other_by_its_doi(self) -> None:
        """The two share a title; the DOI is what tells them apart (ADR-0042)."""
        provenance = read("src", "lib", "provenance.ts")
        assert "'Also catalogued as'" in provenance and "'Listed as'" in provenance
        assert "text: extra(other, 'doi') ?? other.title, url: recordPath(other.name)" in provenance
        assert "export async function mergedSources" in read("src", "lib", "catalogue.ts")
        detail = read("src", "components", "RecordDetail.astro")
        assert "await mergedSources(pkg)" in detail
        assert "target: target?.pkg" in detail and "mergedIn: mergedIn.map((entry) => entry.pkg)" in detail

    def test_neither_side_of_a_merge_is_named_again(self) -> None:
        """Not as a related identifier, and not as the link the merge wrote."""
        assert "'IsIdenticalTo'" in read("src", "lib", "record.ts")
        provenance = read("src", "lib", "provenance.ts")
        assert "`Catalogued as ${extra(pkg, 'merged_into')}`" in provenance
        assert "`Also catalogued as ${extra(other, 'identity_key')}`" in provenance
        # The labels the page drops are the ones the merge writes.
        dedupe = (config.repo_root() / "harvest" / "dedupe.py").read_text(encoding="utf-8")
        assert 'f"Catalogued as {candidate.primary}"' in dedupe
        assert 'f"Also catalogued as {candidate.secondary}"' in dedupe

    def test_the_history_names_the_version_dois_an_annotation_added(self) -> None:
        history = read("src", "components", "EventHistory.astro")
        assert "local.alias_dois" in history
        assert "added: ${dois.join(', ')}" in history

    def test_the_vocabulary_defines_the_row_a_reader_sees(self) -> None:
        import yaml

        register = yaml.safe_load((config.repo_root() / "vocabulary.yaml").read_text(encoding="utf-8"))
        definition = {term["name"]: term["definition"] for term in register["terms"]}["concept-doi"]
        assert "Version DOIs" in definition, "the definition names the row the record page shows"

    def test_the_search_finds_a_record_by_a_version_doi(self) -> None:
        island = read("src", "components", "SearchIsland.astro")
        search_text = island[island.index("const searchText") : island.index("const rows")]
        assert "aliasDoisOf(pkg)" in search_text

    def test_the_gallery_folds_forty_eight_versions(self) -> None:
        fixture = json.loads(self.FIXTURE.read_text(encoding="utf-8"))
        extras = {e["key"]: e["value"] for e in fixture["record"]["extras"]}
        versions = json.loads(extras["alias_dois"])
        related = json.loads(extras["related_identifiers"])
        assert len(versions) > self.fold_after(), "a list no longer than FOLD_AFTER never folds"
        assert {r["identifier"] for r in related if r["relation"] == "HasVersion"} == set(versions), (
            "the fixture must hold its versions twice over, or it cannot show them shown once"
        )
        # The gallery renders every rendering fixture's whole record, r-14 among
        # them; check-render's B.9 counts its forty-eight DOIs in the build.
        assert self.FIXTURE.parent.name == "rendering"
        gallery = read("src", "pages", "dev", "components.astro")
        assert "{fixtureEntries.map((entry) => (" in gallery
        assert "<RecordDetail pkg={entry.pkg} events={entry.events}" in gallery

    def test_the_gate_checks_every_built_record_page(self) -> None:
        gate = read("scripts", "check-render.mjs")
        assert "B.9" in gate
        assert "'alias_dois'" in gate
        assert "r-14-many-versions.json" in gate
        assert "B.10" in gate and "'merged_into'" in gate


class TestPublishedAt:
    """"Source" named the adapter that read a record; the reader asked where the
    work is (#61, #2). The site reads `extras.published_at` and guesses nothing."""

    def test_the_facet_is_published_at_by_host(self) -> None:
        facets = read("src", "lib", "facets.ts")
        assert "legend: 'Published at'" in facets
        assert "publishedAtOf(e.pkg).map((h) => h.host)" in facets
        assert "legend: 'Source'" not in facets
        island = read("src", "components", "SearchIsland.astro")
        assert "data-host={row.host}" in island and "data-source" not in island

    def test_the_record_page_opens_where_it_is_published_and_has_no_source_badge(self) -> None:
        # The work's home is the page's one button; its other hosts, "Also at".
        assert not (SITE / "src" / "components" / "SourceBadge.astro").exists()
        provenance = read("src", "lib", "provenance.ts")
        assert "const hosts = publishedAtOf(pkg);" in provenance
        assert "row('published_at', 'Also at'" in provenance and "home = hosts[0]" in provenance
        detail = read("src", "components", "RecordDetail.astro")
        assert "Harvested from" not in detail and "Source id" not in detail and "Source key" not in detail

    def test_no_host_is_guessed_from_a_url_in_the_site(self) -> None:
        record = read("src", "lib", "record.ts")
        assert "HOST_LABELS" not in record and "hostsOf" not in record
        assert "SOURCE_LABEL" not in read("src", "components", "SourceLink.astro")

    def test_about_shows_the_five_steps_each_linking_a_definition(self) -> None:
        about = read("src", "pages", "about.astro")
        assert "<StepDiagram steps={HOW_IT_WORKS}" in about
        assert 'id={`def-${term.name}`}' in read("src", "pages", "definitions.astro")
        steps = read("src", "lib", "how-it-works.ts")
        names = re.findall(r"name: '(\w+)'", steps)
        assert names == ["Find", "Describe", "Decide", "Classify", "Show"]
        assert steps.count("href: about(") + steps.count("href: definition(") >= 5

    def test_the_run_table_says_read_from(self) -> None:
        about = read("src", "pages", "about.astro")
        assert '<th scope="col">System</th>' in about
        assert '<th scope="col">Source</th>' not in about


class TestTheRecordPageSaysItOnce:
    """The verbosity review of #61: one row instead of a section, bookkeeping
    folded, badges that name the system, and no "the source" left undefined."""

    def test_the_values_are_one_metadata_list(self) -> None:
        # Every value, the work's other hosts and files included, is a row of
        # the one list; there is no "Where it is" section and no PublishedAt.
        detail = read("src", "components", "RecordDetail.astro")
        assert detail.count("<MetadataList ") == 1
        assert "Where it is" not in detail
        assert not (SITE / "src" / "components" / "PublishedAt.astro").exists()

    def test_the_catalogue_bookkeeping_is_gone(self) -> None:
        # The identity key, source ids and change tokens repeated what the notes
        # and the history say; the record page no longer shows them.
        detail = read("src", "components", "RecordDetail.astro")
        assert "Technical details" not in detail and "Its id there" not in detail
        assert "change token" not in read("src", "components", "EventHistory.astro")

    def test_the_files_section_has_no_explainer(self) -> None:
        assert "never mirrors" not in read("src", "components", "RecordDetail.astro")

    def test_a_stated_value_names_its_system(self) -> None:
        # A stated value cites the note of the record that states it, named for
        # its system: "Zenodo record 18424146".
        assert not (SITE / "src" / "components" / "ProvenanceBadge.astro").exists()
        assert not (SITE / "src" / "components" / "Origin.astro").exists()
        provenance = read("src", "lib", "provenance.ts")
        assert "name: authorityLabel(system)" in provenance
        assert "return `${place.name} ${place.what}`;" in provenance

    def test_a_card_link_does_not_repeat_its_host(self) -> None:
        link = read("src", "components", "SourceLink.astro")
        assert "address.replace(/^[^/]+\\/?/, '')" in link

    def test_about_does_not_repeat_the_steps(self) -> None:
        about = read("src", "pages", "about.astro")
        assert "<h2>What it does</h2>" not in about
        assert "in five steps" not in about

    def test_no_definition_leaves_the_source_undefined(self) -> None:
        """Where the work is published, which system describes it and which
        found it are each their own term. "Source" means one thing only, where
        a value came from, and is a term too, so a definition may use it."""
        import yaml

        vocab = yaml.safe_load((config.repo_root() / "vocabulary.yaml").read_text(encoding="utf-8"))
        names = {t["name"] for t in vocab["terms"]}
        assert {"published-at", "described-by", "listed-by", "read-from", "change-token"} <= names
        uses = [
            entry["name"]
            for section in ("resource_types", "access_statuses", "terms")
            for entry in vocab[section]
            if re.search(r"\bsources?\b", entry.get("definition", ""), re.I)
        ]
        assert not uses or "source" in names, f"{uses} say source, which nothing defines"
        for name in ("WithdrawnBanner", "LinkRotNote", "RetractionFlag"):
            assert "the source" not in read("src", "components", f"{name}.astro").split("---")[-1].lower()


class TestNotIncluded:
    """#39: a page lists what was found but not listed, how, and why.

    The built page is held to it by check-render B.12: every record
    ``inclusion_basis: none`` or suppressed is listed there with its routes and
    reason, the yield table's last row is the catalogue's total, and each such
    record's page links back. These hold the source to its shape.
    """

    def test_the_page_reads_every_record_and_leaves_out_the_listed(self) -> None:
        page = read("src", "pages", "not-included.astro")
        assert "allEntries()" in page and "isListed" in page
        assert "<SearchIsland" in page, "the page filters with the catalogue's own island"
        assert "data-yield-total=" in page

    def test_about_links_to_it_and_so_does_every_unlisted_page(self) -> None:
        assert "withBase('/not-included/')" in read("src", "pages", "about.astro")
        assert "/not-included/" in read("src", "components", "OutOfScopeBanner.astro")
        assert "/not-included/" in read("src", "components", "SuppressedBanner.astro")
        assert "/not-included/?reason=merged-record" in read("src", "lib", "provenance.ts")
        assert "/not-included/?reason=suppressed-record" in read("src", "components", "SuppressedBanner.astro")

    def test_the_island_filters_on_whatever_facets_a_page_gives_it(self) -> None:
        island = read("src", "components", "SearchIsland.astro")
        assert "root.dataset.facets" in island and "root.dataset.multi" in island
        assert "const FACETS = ['task'" not in island
        # A card's own list (its routes) is not a result.
        assert "querySelectorAll(':scope > li')" in island

    def test_one_function_names_a_route(self) -> None:
        """origin-notes (#60) gives routes reader-facing labels; one place reads them."""
        source = read("src", "lib", "notIncluded.ts")
        assert source.count("export const routeLabel") == 1
        assert "label: routeLabel(claim)" in source
        for part in (("src", "components", "NotListedNote.astro"), ("src", "pages", "not-included.astro")):
            assert "claim.label" not in read(*part)

    def test_every_reason_and_the_route_are_defined(self) -> None:
        import yaml

        vocab = yaml.safe_load((config.repo_root() / "vocabulary.yaml").read_text(encoding="utf-8"))
        names = {term["name"] for term in vocab["terms"]}
        reasons = re.search(r"REASONS = \[([^\]]*)\]", read("src", "lib", "notIncluded.ts"))
        assert reasons
        for reason in re.findall(r"'([a-z-]+)'", reasons.group(1)):
            assert reason in names, f"{reason} is shown to readers and not defined"
        assert {"not-included", "discovery-route"} <= names

    def test_the_gates_check_it(self) -> None:
        assert '"/not-included/"' in read(".pa11yci")
        assert "${base}/not-included/`" in read("src", "pages", "sitemap.xml.ts")
        assert "not-included/ does not list" in read("scripts", "check-render.mjs")
        assert "which no longer counts" in read("scripts", "check-render.mjs")

    def test_a_route_carries_its_own_discount_and_the_reason_is_the_rule(self) -> None:
        """Generic and retired are facts about a route, tagged on it; the record
        is out of scope. A search is named by its query in words."""
        source = read("src", "lib", "notIncluded.ts")
        assert "REASONS = ['out-of-scope'," in source
        assert "'generic-route'" not in source.split("REASONS =")[1].split("]")[0]
        # A route is named in sources.yaml's words (#60); its tag says it no
        # longer counts, so the name does not.
        assert "QUERY_WORDS" not in source
        assert "claim.label.replace(/, which no longer counts$/, '')" in source
        note = read("src", "components", "NotListedNote.astro")
        assert "DISCOUNT_TERMS[route.discounted]" in note
        assert "No IEA Wind attribution" not in note

    def test_every_unlisted_record_says_which_routes_found_it_and_why_they_do_not_count(self) -> None:
        records = sorted(config.records_dir().glob("*.json"))
        if not records:
            pytest.skip("data/records/ is empty in this checkout")
        unexplained = []
        for path in records:
            extras = {e["key"]: e["value"] for e in json.loads(path.read_text(encoding="utf-8"))["extras"]}
            if extras.get("inclusion_basis") != "none":
                continue
            routes = [c for c in json.loads(extras.get("claims") or "[]") if c.get("route")]
            if not routes or not all(c.get("discounted") and c.get("first_seen") for c in routes):
                unexplained.append(path.stem)
        assert not unexplained, f"out of scope with no discounted, dated route: {unexplained[:5]}"
