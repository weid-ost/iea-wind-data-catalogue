"""The adapter contract.

An adapter does exactly two things, and deliberately not a third:

``harvest() -> Iterable[RawObservation]``
    Talk to the source. Yield what it said, **verbatim**, wrapped with the
    identifiers and the change token. No interpretation, no cleaning.

``map(raw) -> MappedObservation``
    Interpret one raw payload into the ``source.*`` namespace plus per-field
    provenance. **Pure** — no network, no clock, no filesystem. This is what
    the fixture tests call, and it is why they can run offline.

It does not write events, materialise records, resolve DOIs against the
network, or decide whether something changed. :func:`run_adapter` does all of
that, once, for every adapter, so those rules cannot be implemented
inconsistently seven times.

**Three rules an adapter must not break.**

1. **Read every route, every run.** ``harvest()`` yields everything its
   configured routes list, unchanged records included. It never stops early to
   save a budget: the only cap is on what :func:`run_adapter` *writes*
   (:data:`harvest.DEFAULT_MAX_CHANGES`), and unchanged records never count
   against it, so a cap on reads would re-read the same first rows every week.
2. **Change detection is the source key** (ADR-0026). The adapter chooses the
   token and owns its semantics; ``run_adapter`` compares it and skips
   unchanged records **writing no event at all**. Where no trustworthy token
   exists, use :func:`payload_hash` — the universal fallback.
3. **It degrades, it does not crash.** Network failure, auth wall, schema
   change, 500 from upstream: log it, let :func:`run_adapter` mark the source
   unreachable in the run report, and let the other six sources finish
   (fixtures ``wdh-07``, ``iea-12``). Raising out of ``run_adapter`` is a bug.
   A page that fails while the source answers otherwise is not a reason to
   stop: append it to :attr:`Adapter.unread` and carry on, so the run report
   says the source was read in part (#40).

A page that answers 304 is still read, from what the last committed run kept
about it (#29, ``harvest/CONTRACT.md`` §2): see :class:`harvest.http.FetchState`.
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
from typing import Any, ClassVar, Iterable

from harvest import DEFAULT_MAX_CHANGES
from harvest import config as _config
from harvest import http as _http
from harvest.events import has_changed, record_scrape, recorded_routes
from harvest.http import FetchState
from harvest.models import MappedObservation, RawObservation

__all__ = [
    "ADAPTERS",
    "AdapterError",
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
    #: Changed records found over the run's ``max_changes`` and not written.
    #: They are still changed next run, so the next run writes them.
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
    #: each URL once it has dealt with the response (``CONTRACT.md`` §2). An
    #: adapter constructed directly gets an empty one, so nothing it asks is
    #: conditional.
    fetch_state: FetchState

    #: Each page or listing this run could not read while the source otherwise
    #: answered, as one line saying which and why. ``harvest()`` appends to it
    #: and goes on to the next page; :func:`run_adapter` empties it before the
    #: run and reports it after, which makes the source read in part (#40).
    unread: list[str]

    #: What a human has to look at (#89): a source that answered, but answered
    #: something the catalogue refused to believe, such as a community listing
    #: the size of all of Zenodo. Each is a dict with ``type``, ``source``,
    #: ``detail`` (what was seen and why it was refused) and ``action`` (what to
    #: do). The run report carries them in ``alarms``, ``harvest run`` exits 3,
    #: and the workflow commits and deploys the run, then fails its ``alarm``
    #: job. An unreachable source is never an alarm: it is reported, not fatal
    #: (ADR-0031).
    alarms: list[dict[str, Any]]

    def __init__(self, config: SourceConfig | None = None, client: Any = None) -> None:
        self.config = config or SourceConfig(name=self.source_name)
        self.client = client
        self.events_dir = None
        self.fetch_state = FetchState()
        self.unread = []
        self.alarms = []

    # -- the two methods every adapter implements --------------------------
    @abstractmethod
    def harvest(self) -> Iterable[RawObservation]:
        """Yield every raw observation the configured routes list."""

    @abstractmethod
    def map(self, raw: RawObservation) -> MappedObservation:
        """Map one raw payload to the source namespace. Pure; offline; total."""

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

    :func:`run_adapter` asks it of every observation; an adapter that can tell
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
    max_changes: int = DEFAULT_MAX_CHANGES,
    events_dir: Path | None = None,
    dry_run: bool = False,
    fetch_states: dict[str, Any] | None = None,
) -> SourceResult:
    """Harvest one source: map, detect change, append events. Never raises.

    Every failure mode becomes a line in the returned :class:`SourceResult`,
    which becomes a line in ``data/state/last-run.json``. That is the whole
    degradation story (fixture ``wdh-07``).

    **The cap is on writes, not reads** (fixture ``x-26``). Everything the
    adapter yields is read and compared; at most ``max_changes`` changed
    records are written, and the changed records over that are counted as
    ``deferred``. An unchanged record costs nothing, so nothing has to remember
    where a run stopped: the records written this run are unchanged next run,
    and the deferred ones are next in line.

    **A new route is a change** (fixture ``x-30``). A record reached by a
    discovery route its source has never recorded for it gets an event even
    when its source key has not moved, because the route is the evidence the
    scope rule decides on (ADR-0043). Without this, a record already held
    when a route is added (a new query, a new Task org) would never carry it.

    **A page that answers 304 is not read again** (#29). ``fetch_states`` holds
    ``data/state/fetch-state.json``. This source's entry in it is replaced by
    what the run kept only if the run wrote every change it found. After a
    deferral, an error or a dry run the entry stays as it was: the next run
    sends the older validators, so every page whose changes are still unwritten
    has changed since them, and is read in full. The records a call site
    served from 304s count as seen and unchanged.

    **What could not be read is said** (#40). The pages ``harvest()`` lists in
    :attr:`Adapter.unread`, and every request a host's spent time budget
    stopped while this source was being read (x-28), whichever part of the
    source asked, become ``unread``: the source was read in part.
    """
    result = SourceResult(source=adapter.source_name, enabled=adapter.config.enabled)

    if not adapter.config.enabled:
        log.info("source %s disabled in sources.yaml; skipping", adapter.source_name)
        return result

    # An adapter that backfills needs to know what the catalogue already holds;
    # nothing else may assume a default (see Adapter.events_dir).
    adapter.events_dir = events_dir if events_dir is not None else _config.events_dir()
    adapter.unread = []
    adapter.alarms = []
    # The harvest is one thread and reads one source at a time, so a request
    # the pacer refuses to send while this source is read is this source's.
    skipped_before = {host: pace.skipped for host, pace in _http.PACER.hosts.items()}

    scope = fetch_state_scope(adapter)
    if fetch_states is not None:
        saved = fetch_states.get(adapter.source_name)
        current = isinstance(saved, dict) and all(saved.get(k) == v for k, v in scope.items())
        adapter.fetch_state = FetchState(previous=dict(saved.get("urls") or {}) if current else {})

    try:
        for raw in adapter.harvest():
            result.seen += 1
            try:
                mapped = adapter.map(raw)
            except NotImplementedError:
                raise
            except Exception as exc:
                log.exception("map() failed for %s:%s", raw.source_system, raw.source_id)
                result.errors.append(f"map failed for {raw.source_system}:{raw.source_id}: {exc}")
                continue

            routes = mapped.discovered_via or raw.discovered_via
            if is_unchanged(
                mapped.identity_key, mapped.source_system, mapped.source_key, routes, events_dir
            ):
                result.skipped_unchanged += 1
                continue  # ADR-0026: unchanged writes NO event

            if result.changed >= max_changes:
                result.deferred += 1
                result.deferred_keys.append(mapped.identity_key)
                continue

            if not dry_run:
                try:
                    record_scrape(
                        identity_key=mapped.identity_key,
                        source_system=mapped.source_system,
                        source_id=mapped.source_id,
                        source_key=mapped.source_key,
                        source=mapped.source.model_dump(mode="json", exclude_none=True),
                        provenance=mapped.provenance,
                        # The route travels on the RAW observation, because
                        # `harvest()` is what knows it and `map()` is pure — no
                        # adapter's map() has to remember to copy it across, and
                        # the one that did forget wrote 574 routeless events.
                        discovered_via=routes,
                        events_dir=events_dir,
                    )
                except ValueError as exc:
                    # e.g. a slug collision. One record's problem, not the run's.
                    log.error("could not record %s: %s", mapped.identity_key, exc)
                    result.errors.append(f"{mapped.identity_key}: {exc}")
                    continue
            result.changed += 1
            result.identity_keys.append(mapped.identity_key)

    except NotImplementedError as exc:
        result.implemented = False
        result.errors.append(f"not implemented: {exc}")
        log.warning("adapter %s is a stub: %s", adapter.source_name, exc)
    except SourceUnreachable as exc:
        result.reachable = False
        result.errors.append(str(exc))
        log.warning("source %s unreachable: %s", adapter.source_name, exc)
    except Exception as exc:  # the run must survive anything an adapter does
        result.reachable = False
        result.errors.append(f"{type(exc).__name__}: {exc}")
        log.exception("adapter %s failed", adapter.source_name)
    finally:
        try:
            adapter.close()
        except Exception:  # pragma: no cover - defensive
            log.debug("adapter %s close() failed", adapter.source_name, exc_info=True)

    result.not_modified = adapter.fetch_state.not_modified
    result.seen += result.not_modified
    result.skipped_unchanged += result.not_modified
    if result.not_modified:
        log.info(
            "source %s: %s unchanged record(s) on pages that answered 304 were not read again",
            adapter.source_name, result.not_modified,
        )
    if fetch_states is not None and not dry_run and result.wrote_everything:
        fetch_states[adapter.source_name] = {**scope, "urls": adapter.fetch_state.kept}

    result.unread = list(adapter.unread)
    for host, pace in sorted(_http.PACER.hosts.items()):
        skipped = pace.skipped - skipped_before.get(host, 0)
        if skipped:
            result.unread.append(
                f"{host}: {skipped} request(s) not sent, because the host's time budget "
                "for the run was spent"
            )
    if result.reachable and result.unread:
        log.warning("source %s read in part: %s", adapter.source_name, "; ".join(result.unread))

    if result.deferred:
        log.warning(
            "source %s: %s changed record(s) over max_changes=%s wait for the next run",
            adapter.source_name, result.deferred, max_changes,
        )
    return result
