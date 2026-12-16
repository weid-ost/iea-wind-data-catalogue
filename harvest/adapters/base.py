"""The adapter contract.

An adapter is the one place that knows a source. It does three things, each in
its own stage of the harvest (ADR-0044, :mod:`harvest.pipeline`), and
deliberately not a fourth:

``harvest() -> Iterable[RawObservation]`` — the **fetch** stage
    Talk to the source, and only the source. Yield what it said, **verbatim**,
    wrapped with the identifiers and the change token. No interpretation, no
    cleaning, and no request to anybody else: a DOI the source names is
    resolved by the describe stage, never here.

``assemble(raws, registry)`` — the **infer** stage
    Turn what was fetched into the observations to record, reading DOIs only
    through the :class:`harvest.registry.Registry` the describe stage filled.
    The default passes each fetched observation through once every DOI it
    :meth:`~Adapter.cites` is resolved, drops it if one is not found, and
    defers it (:class:`Deferral`) if one was not reached. An adapter whose
    records are built from a whole crawl (iea-wind.org) overrides it.

``map(raw) -> MappedObservation`` — the **infer** stage
    Interpret one raw payload into the ``source.*`` namespace plus per-field
    provenance. **Pure** — no network, no clock, no filesystem. This is what
    the fixture tests call, and it is why they can run offline.

It does not write events, materialise records, resolve DOIs against the
network, or decide whether something changed. :mod:`harvest.stages` does all
of that, once, for every adapter, so those rules cannot be implemented
inconsistently seven times. :func:`run_adapter` runs the stages for one
source in memory, for the tests and for a curator's one-off check.

**Three rules an adapter must not break.**

1. **Fetch stops when it is told to.** ``harvest()`` reads its routes in
   order and yields as it goes; the fetch stage stops taking observations
   once the source has ``max_records`` changed ones pending, or its turn's
   deadline passes (:class:`harvest.http.DeadlinePassed` then fails every
   request). Unchanged observations never count, so the next run's first
   changed observations are new ones, and whatever was not fetched is still
   upstream for the next run.
2. **Change detection is the source key** (ADR-0026). The adapter chooses the
   token and owns its semantics; the stages compare it and skip unchanged
   records **writing no event at all**. Where no trustworthy token exists,
   use :func:`payload_hash` — the universal fallback.
3. **It degrades, it does not crash.** Network failure, auth wall, schema
   change, 500 from upstream: log it, let the fetch stage mark the source
   unreachable in the run report, and let the other sources finish (fixtures
   ``wdh-07``, ``iea-12``). Raising out of a stage is a bug. A page that fails
   while the source answers otherwise is not a reason to stop: append it to
   :attr:`Adapter.unread` and carry on, so the run report says the source was
   read in part (#40).

A page that answers 304 is still read, from what the last committed run kept
about it (#29): see :class:`harvest.http.FetchState`.

**Reading a listing.** A listing is read to its last page every run, unless
the cap or the deadline stops it first. A short page, the total the source
states, or a page whose records the listing already returned ends it (the
last, so a server that ignores the page number cannot loop the run). A failed
later page keeps the pages already read, and goes in :attr:`Adapter.unread`.
Withdrawal is read from the payload, never inferred from absence, so stopping
early loses nothing. ``tests/test_adapter_conformance.py`` holds every adapter
to the rules here; each adapter's own tests hold its listing to this.
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import importlib
import json
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Iterable, Iterator

from harvest import DEFAULT_MAX_RECORDS
from harvest import config as _config
from harvest.doi import DoiDropLog
from harvest.events import has_changed, recorded_routes
from harvest.http import FetchState
from harvest.models import MappedObservation, RawObservation

__all__ = [
    "ADAPTERS",
    "AdapterError",
    "Deferral",
    "SourceUnreachable",
    "SourceConfig",
    "stamp",
    "SourceResult",
    "Adapter",
    "register",
    "get_adapter",
    "available_adapters",
    "load_adapters",
    "payload_hash",
    "is_unchanged",
    "run_adapter",
]

log = logging.getLogger(__name__)

#: The adapter registry, keyed by ``source_name`` (= the key in ``sources.yaml``).
ADAPTERS: dict[str, type["Adapter"]] = {}


class AdapterError(Exception):
    """A recoverable adapter failure. Caught by :func:`run_adapter`."""


class SourceUnreachable(AdapterError):
    """The source could not be reached or refused us (network, auth, robots)."""


def payload_hash(payload: Any) -> str:
    """The universal source-key fallback: a hash of the normalised payload.

    Deterministic across runs and interpreters: JSON with sorted keys and no
    insignificant whitespace, SHA-256, first 16 hex characters. Use it when the
    source offers no trustworthy revision or updated-at field (ADR-0026).
    """
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def stamp(key: str, mapping_version: int) -> str:
    """``"<key>~m<n>"`` — the source key with the adapter's mapping version.

    Change detection compares source keys (ADR-0026), so an adapter that starts
    recording something new — a preserved field, a discovery route — would only
    ever apply it to records harvested after the change; everything already in
    the catalogue keeps the old mapping for as long as its upstream sits still.
    Folding the mapping version into the key costs exactly one re-scrape per
    record and closes that gap (ADR-0041).
    """
    return f"{key}~m{mapping_version}"


@dataclass
class SourceConfig:
    """One entry from ``sources.yaml``, as the adapter receives it."""

    name: str
    enabled: bool = True
    tier: int = 1
    precedence: int | None = None
    source_key: str = ""            # human description of the key's semantics
    options: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, name: str, mapping: dict[str, Any] | None) -> "SourceConfig":
        mapping = dict(mapping or {})
        known = {"enabled", "tier", "precedence", "source_key"}
        return cls(
            name=name,
            enabled=bool(mapping.get("enabled", True)),
            tier=int(mapping.get("tier", 1)),
            precedence=mapping.get("precedence"),
            source_key=str(mapping.get("source_key", "")),
            options={k: v for k, v in mapping.items() if k not in known},
        )

    def get(self, key: str, default: Any = None) -> Any:
        return self.options.get(key, default)


@dataclass
class SourceResult:
    """One source's contribution to ``data/state/last-run.json``."""

    source: str
    enabled: bool = True
    reachable: bool = True
    implemented: bool = True
    seen: int = 0
    changed: int = 0
    skipped_unchanged: int = 0
    #: Observations the run could not finish (awaiting a description, over
    #: ``max_records``): still pending, so a later run records them.
    deferred: int = 0
    #: Records on pages that answered 304 (#29): unchanged since the last
    #: committed run read them, so not read again. Counted in ``seen`` and
    #: ``skipped_unchanged`` too.
    not_modified: int = 0
    errors: list[str] = field(default_factory=list)
    #: What the run meant to read from a source it reached, and could not: a
    #: failed page, or requests a host's spent time budget stopped. Non-empty
    #: means the source was read in part (#40).
    unread: list[str] = field(default_factory=list)
    identity_keys: list[str] = field(default_factory=list)
    #: The identities of the deferred records, so a Task table row this run
    #: found but did not write can say why it is missing (#41).
    deferred_keys: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "reachable": self.reachable,
            "implemented": self.implemented,
            "seen": self.seen,
            "changed": self.changed,
            "skipped_unchanged": self.skipped_unchanged,
            "not_modified": self.not_modified,
            "deferred": self.deferred,
            "errors": self.errors,
            "unread": self.unread,
        }

    @property
    def wrote_everything(self) -> bool:
        """Did the run write every change it found? Only then is its fetch state kept (#29)."""
        return (
            self.enabled and self.implemented and self.reachable
            and not self.errors and not self.deferred
        )


@dataclass
class Deferral:
    """An observation the infer stage could not finish this run, and why.

    It is not written and not dropped: what it was assembled from stays
    pending in the work directory, and counts against the source's
    ``max_records`` until a later run records it.
    """

    source_id: str
    reason: str
    dois: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"source_id": self.source_id, "reason": self.reason, "dois": list(self.dois)}


class Adapter(ABC):
    """Base class for every source adapter."""

    #: Must equal the module name and the ``sources.yaml`` key.
    source_name: ClassVar[str] = ""
    #: 1 = structured API (deterministic, never LLM). 3 = HTML + extraction.
    tier: ClassVar[int] = 1
    #: One line describing the change token, for the run report and the docs.
    source_key_semantics: ClassVar[str] = "normalised payload hash"

    #: Where the catalogue's event log lives, set by :func:`run_adapter` before
    #: ``harvest()`` is called. It is ``None`` for an adapter constructed
    #: directly — a ``map()`` unit test, a fixture replay — and an adapter must
    #: treat that as "I have not been told what the catalogue holds" and skip
    #: any backfill phase entirely, rather than reaching for the default
    #: directory and reading the live repository from inside a test.
    events_dir: Path | None = None

    #: The source's conditional-GET state (#29), set by :func:`run_adapter` from
    #: ``data/state/fetch-state.json`` before ``harvest()`` is called. A call
    #: site that can serve a 304 passes it to its ``HarvestClient`` and keeps
    #: each URL once it has dealt with the response (``harvest/http.py``). An
    #: adapter constructed directly gets an empty one, so nothing it asks is
    #: conditional.
    fetch_state: FetchState

    #: Each page or listing this run could not read while the source otherwise
    #: answered, as one line saying which and why. ``harvest()`` appends to it
    #: and goes on to the next page; :func:`run_adapter` empties it before the
    #: run and reports it after, which makes the source read in part (#40).
    #: A link followed from a page is content, not a route: one that fails is a
    #: ``page_unreachable`` notice (iea-wind.org's link rot), not a line here.
    unread: list[str]

    #: ``"record"``: each fetched observation is one record, and the fetch stage
    #: counts it against ``max_records``. ``"crawl"``: the source's records are
    #: built from everything one crawl read (iea-wind.org), so the crawl is
    #: fetched whole and its records are counted when they are assembled.
    fetch_unit: ClassVar[str] = "record"

    #: False for a source whose observation of a DOI record says only that a
    #: page cites it (its Task, its link), not what the work is: iea-wind.org.
    #: The infer stage records such an observation only once an authority
    #: (DataCite, Crossref, Zenodo, arXiv) has described the record, so a
    #: record can never be all page and no description (#78, ADR-0044).
    describes_work: ClassVar[bool] = True

    #: The DOIs an authority has described in an earlier run, which the infer
    #: stage sets: a DOI among them resolves, whether or not this run asked.
    described_before: frozenset[str] | set[str] = frozenset()

    def __init__(self, config: SourceConfig | None = None, client: Any = None) -> None:
        self.config = config or SourceConfig(name=self.source_name)
        self.client = client
        self.events_dir = None
        self.fetch_state = FetchState()
        self.unread = []
        if not hasattr(self, "drop_log"):
            #: Every DOI dropped because its registry has no such DOI, for
            #: ``data/state/last-run.json -> dropped_dois`` (ADR-0024 rule 3).
            self.drop_log = DoiDropLog()

    # -- the two methods every adapter implements --------------------------
    @abstractmethod
    def harvest(self) -> Iterable[RawObservation]:
        """Yield every raw observation the configured routes list."""

    @abstractmethod
    def map(self, raw: RawObservation) -> MappedObservation:
        """Map one raw payload to the source namespace. Pure; offline; total.

        It states only what the source states. An absent licence is
        ``notspecified`` and an unrecognised one ``notspecified`` too, never a
        guess. A Task is stated only by a source that names it (an iea-wind.org
        Task page); one a title, keyword, community or org implies is derived
        at materialise time (ADR-0040), so editing the register needs no
        re-harvest.
        """

    # -- the infer stage (ADR-0044) ----------------------------------------
    def cites(self, raw: RawObservation) -> list[str]:
        """The DOIs ``raw`` names that must resolve before it can be recorded.

        The describe stage asks their registries; :meth:`assemble` reads the
        answers. Default: none.
        """
        return []

    def title_queries(self, raw: RawObservation) -> list[str]:
        """Citations ``raw`` names by title alone, for Crossref's title search. Default: none."""
        return []

    def assemble(
        self, raws: Iterable[RawObservation], registry: Any
    ) -> Iterator["RawObservation | Deferral"]:
        """The observations to record, from what the fetch stage wrote.

        Default: each fetched observation, once every DOI it :meth:`cites` has
        resolved (:meth:`complete`).
        """
        for raw in raws:
            yield from self.complete(raw, registry)

    def complete(self, raw: RawObservation, registry: Any) -> Iterator["RawObservation | Deferral"]:
        """``raw``, if every DOI it cites resolves; nothing if one does not; a
        :class:`Deferral` if one was not reached.

        A DOI its registry does not know drops the record, loudly: resolve or
        drop (fixture ``iea-05``). One the describe stage did not get to says
        nothing about the record, which waits for the next run, unless an
        authority described it in an earlier run (:attr:`described_before`).
        """
        waiting: list[str] = []
        for doi in self.cites(raw):
            resolution = registry.resolve(doi)
            if resolution is None and doi in self.described_before:
                continue  # an authority described it in an earlier run: it resolves
            if resolution is None:
                waiting.append(doi)
            elif not resolution.resolved:
                self.drop_log.record(doi, resolution.reason or "did-not-resolve",
                                     f"{self.source_name}:{raw.source_id}")
                return
        if waiting:
            yield Deferral(raw.source_id, "awaiting description", waiting)
            return
        yield raw

    def recorded(self, raw: RawObservation, events_dir: Path | None) -> bool:
        """Would recording ``raw`` write nothing? The fetch stage asks, so that an
        unchanged observation is neither fetched again nor counted."""
        try:
            mapped = self.map(raw)
        except Exception:
            return False
        routes = mapped.discovered_via or raw.discovered_via
        return is_unchanged(mapped.identity_key, mapped.source_system, mapped.source_key,
                            routes, events_dir)

    def registry_client(self) -> Any:
        """The client :func:`run_adapter` asks DOI registries with, when it is not
        given a registry. The scheduled harvest never uses it."""
        from harvest.http import build_client

        return build_client()

    # -- optional hooks ----------------------------------------------------
    def close(self) -> None:
        """Release any client the adapter opened. Default: nothing."""

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<{type(self).__name__} source={self.source_name!r} tier={self.tier}>"


def register(cls: type[Adapter]) -> type[Adapter]:
    """Class decorator that adds an adapter to :data:`ADAPTERS`."""
    if not cls.source_name:
        raise ValueError(f"{cls.__name__} must set source_name")
    existing = ADAPTERS.get(cls.source_name)
    if existing is not None and existing is not cls:
        raise ValueError(
            f"two adapters claim source_name {cls.source_name!r}: "
            f"{existing.__module__}.{existing.__name__} and {cls.__module__}.{cls.__name__}"
        )
    ADAPTERS[cls.source_name] = cls
    return cls


def load_adapters(names: Iterable[str] | None = None, root: Path | None = None) -> dict[str, type[Adapter]]:
    """Import the adapter module for every source in ``sources.yaml``.

    A module that fails to import is logged and skipped — one broken adapter
    must not stop the other six.
    """
    wanted = list(names) if names is not None else list(_config.load_sources(root))
    for name in wanted:
        try:
            importlib.import_module(f"harvest.adapters.{name}")
        except Exception as exc:  # pragma: no cover - defensive
            log.error("adapter module harvest.adapters.%s failed to import: %s", name, exc)
    return dict(ADAPTERS)


def get_adapter(name: str) -> type[Adapter]:
    """Look an adapter up by source name, importing its module if needed."""
    if name not in ADAPTERS:
        load_adapters([name])
    try:
        return ADAPTERS[name]
    except KeyError:
        raise AdapterError(
            f"no adapter registered for source {name!r}; "
            f"known sources: {sorted(ADAPTERS) or '(none)'}"
        ) from None


def available_adapters() -> dict[str, type[Adapter]]:
    return dict(ADAPTERS)


def is_unchanged(
    identity_key: str,
    source_system: str,
    source_key: str,
    routes: Iterable[str],
    events_dir: Path | None,
) -> bool:
    """Would this observation write nothing? Its source key has not moved (ADR-0026),
    and every route it carries is one its source has recorded for it (``x-30``).

    The stages ask it of every observation (the fetch stage, to skip what is
    recorded; infer and record, to write only what changed); an adapter that can tell
    from 304s alone that a record is unchanged asks it before serving the
    record from its memos instead of yielding it (#29, #67).
    """
    if has_changed(identity_key, source_system, source_key, events_dir):
        return False
    routes = set(map(str, routes or []))
    return not routes or routes <= recorded_routes(identity_key, source_system, events_dir)


#: The harvester's own package, ``harvest/``: the code that reads the pages.
HARVEST_PACKAGE = Path(__file__).resolve().parent.parent


def _module_file(package: Path, dotted: str) -> list[Path]:
    """The files ``import <dotted>`` runs inside ``package``: each package's ``__init__.py`` and the module."""
    parts = dotted.split(".")
    if parts[0] != package.name:
        return []
    files: list[Path] = []
    here = package
    for part in parts[1:]:
        if (here / "__init__.py").exists():
            files.append(here / "__init__.py")
        if (here / part).is_dir():
            here = here / part
        elif (here / f"{part}.py").exists():
            return [*files, here / f"{part}.py"]
        else:
            return files  # a name the package defines, not a module
    return [*files, here / "__init__.py"] if (here / "__init__.py").exists() else files


#: Modules a harvest never runs, though an import inside a function names
#: them: ``events.replay`` shapes a record by way of the materialiser, which
#: reads the claims, the inclusion rule and the rest of the derivation. What
#: they derive is re-derived at every materialise, so a change to them needs
#: no page read again (ADR-0040). The inclusion rule, and the claims it reads,
#: is that derivation too, though the vocabulary gate names its bases.
MATERIALISE_SIDE = frozenset({"materialize.py", "inclusion.py"})


def imported_modules(package: Path, entry: Path) -> set[Path]:
    """``entry`` and every module of ``package`` it imports, transitively.

    Read statically with :mod:`ast`, an import inside a function included, so
    the set is what the module could run, whichever path a run takes. The
    materialiser (:data:`MATERIALISE_SIDE`) is not followed.
    """
    import ast

    package = package.resolve()
    skip = {package / name for name in MATERIALISE_SIDE}
    seen: set[Path] = set()
    todo = [entry.resolve()]
    while todo:
        path = todo.pop()
        if path in seen or path in skip or not path.exists():
            continue
        seen.add(path)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        if path.is_relative_to(package):
            own = [package.name, *path.relative_to(package).with_suffix("").parts]
            if own[-1] == "__init__":
                own.pop()
            here = own if path.name == "__init__.py" else own[:-1]
        else:
            here = []
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = ".".join(here[: len(here) - node.level + 1]) if node.level else ""
                module = ".".join(part for part in (base, node.module or "") if part)
                # `from harvest import config` imports a module when there is one.
                names = [module, *(f"{module}.{alias.name}" for alias in node.names)]
            for name in names:
                todo.extend(_module_file(package, name))
    return seen


@functools.lru_cache(maxsize=None)
def code_fingerprint(package: Path = HARVEST_PACKAGE, entry: Path | None = None) -> str:
    """A hash of the harvester's code, names and bytes.

    With ``entry``, only that module and the modules of ``package`` it imports,
    transitively: the code that shapes what one adapter's fetch state and
    memos hold. Without it, every ``.py`` file in the package.
    """
    package = package.resolve()
    files = sorted(imported_modules(package, entry)) if entry is not None else sorted(package.rglob("*.py"))
    digest = hashlib.sha256()
    for path in files:
        name = path.relative_to(package).as_posix() if path.is_relative_to(package) else path.name
        digest.update(name.encode("utf-8") + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return digest.hexdigest()[:16]


def fetch_state_scope(adapter: Adapter) -> dict[str, Any]:
    """What a source's fetch state was kept by: the adapter's code and the source's configuration.

    A 304 says the page is what it was, not that the code reading it is. A page
    that answers 304 yields nothing, so a change to what ``harvest()`` yields
    for a page (a route, a DOI's spelling) or to what ``map()`` makes of it (a
    ``MAPPING_VERSION`` bump, ADR-0041) would reach only the pages that
    happened to move. So a change to the adapter's module or to any harvest
    module it imports, transitively, or to the source's ``sources.yaml``
    entry, discards the source's fetch state, and the next run reads every
    page in full. Nobody has to remember to. A change elsewhere in
    ``harvest/`` (the claims, the materialiser) keeps it: GitHub's cold read
    costs more requests than the Actions token leaves.
    """
    import inspect

    try:
        entry: Path | None = Path(inspect.getfile(type(adapter)))
    except (TypeError, OSError):
        entry = None
    return {
        "code": code_fingerprint(HARVEST_PACKAGE, entry),
        "config": payload_hash(dataclasses.asdict(adapter.config)),
    }


def run_adapter(
    adapter: Adapter,
    max_records: int = DEFAULT_MAX_RECORDS,
    events_dir: Path | None = None,
    dry_run: bool = False,
    fetch_states: dict[str, Any] | None = None,
    registry: Any = None,
) -> SourceResult:
    """Run every stage for one source, in memory: fetch, infer, record. Never raises.

    The tests' and a curator's way to harvest one source. The scheduled harvest
    runs the stages as separate steps (:mod:`harvest.stages`); this composes
    the same functions, over a work directory that lives only as long as the
    call. ``registry`` answers for the describe stage; when it is not given,
    the adapter's own :meth:`~Adapter.registry_client` asks the registries
    directly (:class:`harvest.registry.LiveRegistry`).

    ``max_records`` caps the changed observations fetched, as in the fetch
    stage; when it stops the fetch, ``deferred`` counts one more.
    """
    from harvest.stages import run_one

    return run_one(adapter, max_records=max_records, events_dir=events_dir, dry_run=dry_run,
                   fetch_states=fetch_states, registry=registry)
