/**
 * Who said each value on a record page, and where to check and correct it
 * (#60, #10; ADR-0028 as amended). `Origin.astro` renders what this returns.
 *
 * An origin names the authority as well as the method: "DataCite" when a
 * system stated the value, "inferred by rule" when a catalogue rule worked it
 * out, "inferred by AI" when a model read it from a page, "curator" when a person
 * annotated it. Each label is defined in `vocabulary.yaml` (ADR-0040).
 */
import {
  authorityLabel,
  bareDoi,
  claimsOf,
  extra,
  formatDate,
  provenanceOf,
  reportIssueUrl,
  sourceSystemsOf,
  statedAt,
  systemOfUrl,
  tasksOf,
  CATALOGUE_REPOSITORY,
  type Claim,
  type CkanPackage,
  type Provenance,
} from './record';
import { termLabel } from './vocabulary';
import { routeLabel, type RouteClaim } from './notIncluded';
import { recordPath } from './url';

export type OriginKind = 'stated' | 'derived' | 'inferred' | 'curator' | 'unknown';

export interface OriginLink {
  href: string;
  label: string;
}

export interface Origin {
  kind: OriginKind;
  /** The quiet label: an authority's name, or the term for a method. */
  label: string;
  /** What the label does not say: when it was read, or what it was worked out
   *  from. Absent when the label and the links say it all. */
  sentence?: string;
  /** Where the value can be checked. */
  see?: OriginLink;
  /** Where a fix sticks: one place, or one per authority when several made the claims (ux-06). */
  correct?: OriginLink | OriginLink[];
}

/**
 * The fields the record page shows, each with an origin. `tests/test_origins.py`
 * reads this list and holds every committed record to it: a field shown here
 * with no provenance on some record fails the suite.
 */
export const ORIGIN_FIELDS = [
  'title',
  'authors',
  'notes',
  'doi',
  'alias_dois',
  'resource_type',
  'published_date',
  'publisher',
  'container',
  'report_number',
  'version',
  'license_id',
  'license_raw',
  'access_status',
  'embargo_date',
  'owner_org',
  'related_identifiers',
  'resources',
] as const;

export type OriginField = (typeof ORIGIN_FIELDS)[number];

/** When the catalogue last recorded each system's account of the work: `{system: ISO time}`. */
export type ReadDates = Record<string, string>;

/** The latest scrape by each system, from the record's event log. */
export function readDatesOf(events: { event_type: string; source_system?: string; observed_at: string }[]): ReadDates {
  const dates: ReadDates = {};
  for (const event of events) {
    if (event.event_type !== 'scraped' || !event.source_system) continue;
    if (!dates[event.source_system] || event.observed_at > dates[event.source_system]) {
      dates[event.source_system] = event.observed_at;
    }
  }
  return dates;
}

/** A term's label as the quiet origin label reads it, mid-sentence: "inferred by rule", "inferred by AI". */
const term = (name: string): string => {
  const label = termLabel(name);
  return /^[A-Z][A-Z]/.test(label) ? label : label.charAt(0).toLowerCase() + label.slice(1);
};
const DERIVED = () => term('derived');
const INFERRED = () => term('ai-inferred');
const CURATOR = () => term('curator');
const NOT_RECORDED = () => term('not-recorded');

const english = (values: string[]): string =>
  values.length <= 1 ? values.join('') : `${values.slice(0, -1).join(', ')} and ${values.at(-1)}`;

const dateOf = (system: string, dates: ReadDates): string | undefined =>
  dates[system] ? formatDate(dates[system].slice(0, 10)) : undefined;

/**
 * When the catalogue read each system's account: "Read 8 September 2026.", or
 * for several, "Read from DataCite on 8 September and from Zenodo on …". The
 * label already names who stated it, so the note opens with what is new.
 */
const readSentence = (systems: string[], dates: ReadDates): string | undefined => {
  const read = systems.filter((system) => dateOf(system, dates));
  if (!read.length) return undefined;
  if (systems.length === 1) return `Read ${dateOf(read[0], dates)}.`;
  return `Read ${english(read.map((system) => `from ${authorityLabel(system)} on ${dateOf(system, dates)}`))}.`;
};

const seeAt = (pkg: CkanPackage, system: string): OriginLink | undefined => {
  const href = statedAt(pkg, system);
  return href ? { href, label: `See it at ${authorityLabel(system)}` } : undefined;
};

/** "Correct it at GitHub", or "Correct it" when the link beside it already names GitHub. */
const correctAt = (link?: { href: string; label: string }, see?: OriginLink): OriginLink | undefined =>
  link
    ? { href: link.href, label: see?.label === `See it at ${link.label}` ? 'Correct it' : `Correct it at ${link.label}` }
    : undefined;

const reportToCatalogue = (pkg: CkanPackage, field: string, label = 'Report a wrong value'): OriginLink | undefined => {
  const link = reportIssueUrl(pkg, { kind: 'classification', field });
  return link ? { href: link.href, label } : undefined;
};

const systemsOf = (provenance: Provenance): string[] =>
  provenance.source_systems?.length
    ? provenance.source_systems
    : provenance.source_system
      ? [provenance.source_system]
      : [];

/** A value with no recorded origin: the fallback, which the suite keeps off every committed record. */
export const unknownOrigin = (pkg: CkanPackage, field: string): Origin => ({
  kind: 'unknown',
  label: NOT_RECORDED(),
  correct: reportToCatalogue(pkg, field),
});

/** An origin from one field's provenance entry. */
export function fromProvenance(
  pkg: CkanPackage,
  field: string,
  provenance: Provenance,
  dates: ReadDates = {}
): Origin {
  const systems = systemsOf(provenance);
  const [first] = systems;
  const method = provenance.extraction_method;

  if (method === 'llm') {
    const page = first ? statedAt(pkg, first) : extra(pkg, 'source_url');
    const confidence =
      provenance.confidence !== undefined ? `, ${Math.round(provenance.confidence * 100)}% confident` : '';
    const by = provenance.model ? `by ${provenance.model}${confidence}` : `by a model${confidence}`;
    const see = page ? { href: page, label: 'See the page it read' } : undefined;
    if (provenance.pinned) {
      return {
        kind: 'curator',
        label: CURATOR(),
        sentence: `Read from the page ${by}, and pinned by a curator: it holds when the page changes.`,
        see,
        correct: reportToCatalogue(pkg, field),
      };
    }
    return {
      kind: 'inferred',
      label: INFERRED(),
      sentence: `Inferred from the page ${by}.`,
      see,
      correct: reportToCatalogue(pkg, field),
    };
  }

  if (method === 'curator') {
    return {
      kind: 'curator',
      label: CURATOR(),
      see: { href: `${CATALOGUE_REPOSITORY}/blob/main/data/annotations/${pkg.name}.yaml`, label: 'See the annotation' },
      correct: reportToCatalogue(pkg, field),
    };
  }

  if (!first) {
    return {
      kind: 'derived',
      label: DERIVED(),
      sentence: field === 'alias_dois' ? 'Other versions of this deposit that the catalogue has seen.' : undefined,
      correct: reportToCatalogue(pkg, field),
    };
  }

  const names = systems.map(authorityLabel);
  if (method === 'pattern') {
    const read = systems.length === 1 && dateOf(first, dates) ? `, read ${dateOf(first, dates)}` : '';
    return {
      kind: 'derived',
      label: DERIVED(),
      sentence: `From what ${english(names)} ${systems.length === 1 ? 'states' : 'state'}${read}.`,
      see: seeAt(pkg, first),
      correct: reportToCatalogue(pkg, field),
    };
  }

  const see = seeAt(pkg, first);
  return {
    kind: 'stated',
    label: names.join(', '),
    sentence: readSentence(systems, dates),
    see,
    correct: correctAt(reportIssueUrl(pkg, { kind: 'description', system: first }), see),
  };
}

/** The origin of a field the record page shows. */
export function originOf(pkg: CkanPackage, field: OriginField, dates: ReadDates = {}): Origin {
  const provenance = provenanceOf(pkg)[field];
  if (field === 'access_status') return accessOrigin(pkg, provenance, dates);
  if (field === 'resource_type') return typeOrigin(pkg, provenance, dates);
  if (field === 'owner_org') return institutionOrigin(pkg, provenance, dates);
  if (field === 'license_id' && provenance) return licenceOrigin(pkg, provenance, dates);
  // The licence as stated is the licence's own statement, before the mapping.
  if (field === 'license_raw' && !provenance) {
    const licence = provenanceOf(pkg).license_id;
    if (licence) return fromProvenance(pkg, field, { ...licence, extraction_method: 'api' }, dates);
  }
  return provenance ? fromProvenance(pkg, field, provenance, dates) : unknownOrigin(pkg, field);
}

/**
 * A mapped licence: the note quotes the source's own wording, which then needs
 * no row of its own. Only the wording of the system whose licence is shown:
 * another system's wording (OSTI's, where DataCite's licence won) would put
 * words in the shown system's mouth.
 */
function licenceOrigin(pkg: CkanPackage, provenance: Provenance, dates: ReadDates): Origin {
  const origin = fromProvenance(pkg, 'license_id', provenance, dates);
  const raw = extra(pkg, 'license_raw');
  const [system] = systemsOf(provenance);
  const rawSystems = systemsOf(provenanceOf(pkg).license_raw ?? provenance);
  if (!raw || !system || origin.kind !== 'derived' || extra(pkg, 'license_mapped') === 'false') return origin;
  if (rawSystems[0] !== system) return origin;
  const read = dateOf(system, dates);
  return { ...origin, sentence: `${authorityLabel(system)} states it as “${raw}”${read ? `, read ${read}` : ''}.` };
}

/** Access: the sentence `harvest/access.py` wrote is the note (#55). */
function accessOrigin(pkg: CkanPackage, provenance: Provenance | undefined, dates: ReadDates): Origin {
  const basis = extra(pkg, 'access_basis');
  if (!provenance) {
    return {
      kind: 'derived',
      label: DERIVED(),
      sentence: basis ?? 'Nothing the catalogue reads states the access conditions.',
      correct: reportToCatalogue(pkg, 'access_status'),
    };
  }
  const origin = fromProvenance(pkg, 'access_status', provenance, dates);
  return basis ? { ...origin, sentence: basis } : origin;
}

/** The type: IEA Wind's listing (#56), a source's own type, or the catalogue's rules. */
function typeOrigin(pkg: CkanPackage, provenance: Provenance | undefined, dates: ReadDates): Origin {
  if (provenance?.listing) {
    const read = dateOf('ieawind', dates);
    return {
      kind: 'stated',
      label: authorityLabel('ieawind'),
      sentence: `Listed as “${provenance.listed_as}”${read ? `, read ${read}` : ''}.`,
      see: { href: provenance.listing, label: 'See the listing' },
      correct: correctAt(reportIssueUrl(pkg, { kind: 'listing', url: provenance.listing, label: 'IEA Wind' })),
    };
  }
  if (provenance && provenance.extraction_method !== 'api' && provenance.extraction_method !== 'pattern') {
    return fromProvenance(pkg, 'resource_type', provenance, dates);
  }
  const stated = provenanceOf(pkg).resource_kind?.source_system;
  return {
    kind: 'derived',
    label: DERIVED(),
    sentence:
      provenance?.extraction_method === 'api' && stated
        ? `From the type ${authorityLabel(stated)} states.`
        : SOFTWARE_TYPES.has(extra(pkg, 'resource_type') ?? '')
          ? softwareSentence(pkg)
          : "From the work's title and the types its sources state.",
    see: stated ? seeAt(pkg, stated) : undefined,
    correct: reportToCatalogue(pkg, 'resource_type'),
  };
}

const SOFTWARE_TYPES = new Set(['research-software', 'other-software']);
const CODE_HOSTS = new Set(['github', 'ieawind', 'wdh']);

/**
 * Software is research software or not by `harvest/resource_types.py`
 * `research_software_type`, never by its title: a DOI, an IEA Wind Task, an
 * IEA Wind route or a research repository, in that order. The note names the
 * first that holds, or says none does.
 */
function softwareSentence(pkg: CkanPackage): string {
  if (extra(pkg, 'doi')) return 'Research software, because it has a DOI.';
  if (tasksOf(pkg).length) return 'Research software, because it is attributed to an IEA Wind Task.';
  if (extra(pkg, 'inclusion_basis') === 'direct') return 'Research software, because an IEA Wind route found it.';
  const repository = sourceSystemsOf(pkg).find((system) => !CODE_HOSTS.has(system));
  if (repository) return `Research software, because ${authorityLabel(repository)}, a research repository, holds it.`;
  return 'Other software: it has no DOI and no IEA Wind Task, no IEA Wind route found it, and no research repository holds it.';
}

/** What `harvest/institutions.py` matched the institution from. */
const INSTITUTION_BASIS: Record<string, string> = {
  'github-owner': "the repository's owner",
  'first-author-affiliation': "the first author's affiliation",
  'author-affiliation': "an author's affiliation",
  publisher: 'the publisher',
  container: 'the journal or series',
};

function institutionOrigin(pkg: CkanPackage, provenance: Provenance | undefined, dates: ReadDates): Origin {
  if (provenance && provenance.extraction_method !== 'pattern') {
    return fromProvenance(pkg, 'owner_org', provenance, dates);
  }
  const basis = provenance?.basis ?? '';
  // `extra.osti_research_orgs`: the research organisation a system records.
  const system = basis.match(/^extra\.([a-z]+)_/)?.[1];
  const from = basis.startsWith('extra.')
    ? `the research organisation ${system ? authorityLabel(system) : 'its source'} records`
    : INSTITUTION_BASIS[basis];
  return {
    kind: 'derived',
    label: DERIVED(),
    sentence: from ? `Matched from ${from}.` : 'No source names a known organisation, so this is the default.',
    correct: reportToCatalogue(pkg, 'owner_org'),
  };
}

/** A row the catalogue wrote by joining two records into one work (ADR-0042). */
export const mergeOrigin = (pkg: CkanPackage): Origin => ({
  kind: 'derived',
  label: DERIVED(),
  sentence: 'Both records describe one work.',
  correct: reportToCatalogue(pkg, 'merged_into'),
});

/**
 * "Published at" (#61): the harvest names each host from the landing page and
 * the links the systems it reads give for the work (harvest/published.py).
 */
export const publishedAtOrigin = (pkg: CkanPackage): Origin => ({
  kind: 'derived',
  label: DERIVED(),
  sentence: "From the work's links at each system the catalogue reads.",
  correct: reportToCatalogue(pkg, 'published_at'),
});

/** A curator's note on the record. */
export const curatorOrigin = (pkg: CkanPackage): Origin => fromProvenance(pkg, 'curator_notes', { extraction_method: 'curator' });

/** A route that lists the work: a community, an organisation, a topic or a Task page. */
const LISTING_ROUTE = /^(?:community|org|task-page|topic):/;

/** Who made a claim: the system its route names, or the one its URL is at. */
const claimSystem = (claim: Claim): string | undefined => claim.system ?? systemOfUrl(claim.url);

/**
 * The origin of a group of claims: one Task's evidence, or the other grounds
 * (ADR-0043 §3 as amended). The claims are on the page as links, so the label
 * names who made them and the note links where a wrong one is corrected, once
 * for each authority (CONTRACT §11): a listing — a Zenodo community, a GitHub
 * organisation, an IEA Wind Task page — on the page that lists it, and what a
 * system's record of the work says, in that record.
 */
export function claimsOrigin(pkg: CkanPackage, claims: Claim[]): Origin {
  const cites = (claim: Claim) => claim.basis === 'cites' || claim.basis === 'cited-by';
  const derived = (claim: Claim) => claim.provenance === 'pattern' || cites(claim);
  const stated = claims.filter((claim) => claim.provenance === 'api' && !derived(claim));
  const systems = [...new Set(stated.map(claimSystem).filter((system): system is string => Boolean(system)))];
  const labels = [
    ...systems.map(authorityLabel),
    ...(stated.length && !systems.length ? ['the sources it reads'] : []),
    ...(claims.some(derived) ? [DERIVED()] : []),
    ...(claims.some((claim) => claim.provenance === 'curator') ? [CURATOR()] : []),
  ];
  const corrections = systems.flatMap((system) => {
    const listing = stated.find((claim) => claimSystem(claim) === system && claim.url && LISTING_ROUTE.test(claim.route ?? ''));
    const link = correctAt(
      listing
        ? reportIssueUrl(pkg, { kind: 'listing', url: listing.url, label: authorityLabel(system) })
        : reportIssueUrl(pkg, { kind: 'description', system })
    );
    return link ? [link] : [];
  });
  const unique = corrections.filter((link, index) => corrections.findIndex((other) => other.href === link.href) === index);
  return {
    kind: stated.length ? 'stated' : claims.some(derived) ? 'derived' : 'curator',
    label: [...new Set(labels)].join(', ') || NOT_RECORDED(),
    sentence: claims.some(cites) ? 'From the references and related identifiers its sources state.' : undefined,
    correct: unique.length
      ? unique
      : reportToCatalogue(pkg, claims.some((claim) => claim.task) ? 'iea_task' : 'claims'),
  };
}

/**
 * A claim as it reads under its Task's chip, which already names the Task:
 * "In its Zenodo community", "Named in its title". Anywhere else, the claim's
 * own label stands, Task and all.
 */
export function underChip(label: string, task: string): string {
  const name = `Task ${task.startsWith('task-') ? task.slice(5) : task}`.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const rules: [RegExp, string][] = [
    [new RegExp(`^(In|On) the ${name} `), '$1 its '],
    [new RegExp(`^In a ${name} Zenodo community$`), 'In one of its Zenodo communities'],
    [new RegExp(`^Its (.+?) names? ${name}$`), 'Named in its $1'],
    [new RegExp(`^Stated as ${name} by (.+)$`), 'Stated by $1'],
    [new RegExp(`^A curator attributes it to ${name}$`), 'Attributed by a curator'],
  ];
  const rule = rules.find(([pattern]) => pattern.test(label));
  return rule ? label.replace(rule[0], rule[1]) : label;
}

/** One row of "Why it's here", as `MetadataList` renders it. */
export interface ClaimRow {
  label: string;
  task?: string;
  items: { value: string; href?: string; external: boolean }[];
  origin?: Origin;
}

/** A DOI's record page here, if a record holds it. */
export type PageOfDoi = (doi: string) => string | undefined;

/** The DOI a citation claim names. */
export const citedDoi = (claim: Claim): string | undefined => {
  if (claim.basis !== 'cites' && claim.basis !== 'cited-by') return undefined;
  const doi = bareDoi(claim.url ?? claim.label.replace(/^(?:Cites|Cited by) /, ''));
  return doi.startsWith('10.') ? doi : undefined;
};

const linked = (
  claims: Claim[],
  label: (claim: Claim) => string = (claim) => claim.label,
  pageOf: PageOfDoi = () => undefined
) =>
  claims.map((claim) => {
    // A citation of a work this catalogue holds links to its page here: that
    // it is in the catalogue is the fact the claim stands on (ux-07).
    const page = citedDoi(claim) && pageOf(citedDoi(claim) as string);
    return page
      ? { value: label(claim), href: recordPath(page), external: false as const }
      : { value: label(claim), href: claim.url, external: true as const };
  });

/**
 * "Why it's here" (ADR-0043 §3 as amended): each Task's chip with the claims
 * behind it, as links to where each was made (#10), then the other grounds.
 */
export function whyRows(pkg: CkanPackage, pageOf?: PageOfDoi): ClaimRow[] {
  const claims = claimsOf(pkg);
  const tasks = [...new Set([...tasksOf(pkg), ...claims.map((claim) => claim.task ?? '')])].filter(
    (task) => task && claims.some((claim) => claim.task === task)
  );
  const grounds = claims.filter((claim) => !claim.task && claim.basis !== 'none');
  return [
    ...tasks.map((task) => {
      const own = claims.filter((claim) => claim.task === task);
      return { label: task, task, items: linked(own, (claim) => underChip(claim.label, task), pageOf), origin: claimsOrigin(pkg, own) };
    }),
    ...(grounds.length ? [{ label: 'Other grounds', items: linked(grounds, undefined, pageOf), origin: claimsOrigin(pkg, grounds) }] : []),
  ];
}

/**
 * The routes that found the work but do not attribute it (a generic search, a
 * retired route). Not a reason it is here, so it stands in Technical details,
 * under a label that already says they do not count.
 */
export function notCountedRow(pkg: CkanPackage): ClaimRow | undefined {
  const claims = claimsOf(pkg).filter((claim) => !claim.task && claim.basis === 'none');
  return claims.length
    ? { label: 'Not counted', items: linked(claims, (claim) => routeLabel(claim as RouteClaim)) }
    : undefined;
}

const keyOf = (origin: Origin): string =>
  JSON.stringify([origin.kind, origin.label, origin.sentence, origin.see?.href, [origin.correct ?? []].flat().map((link) => link.href)]);

/** Two origins that read the same: one label, one note, the same links. */
export const sameOrigin = (a?: Origin, b?: Origin): boolean => Boolean(a && b && keyOf(a) === keyOf(b));

/**
 * The record's header origin: the title's, said once beside it, which the
 * authors and the values below inherit where theirs is the same (ux-03;
 * ADR-0028 as amended). An AI-inferred title is marked where it stands and
 * scopes nothing, as no section's origin is ever an inferred one.
 */
export const headerOrigin = (title: Origin): Origin | undefined =>
  title.kind === 'inferred' || title.kind === 'unknown' ? undefined : title;

/**
 * "What it is" under the header: its own origin beside its heading where most
 * of its values share one the header does not, and otherwise none, its values
 * then inheriting the header's where theirs is the same. Either way an
 * unmarked value has the nearest origin above it.
 */
export function underHeader<T extends { origin?: Origin }>(header: Origin | undefined, rows: T[]): { origin?: Origin; rows: T[] } {
  const own = sectionOrigin(rows);
  if (own.origin && !sameOrigin(own.origin, header)) return own;
  return { rows: rows.map((row) => (sameOrigin(row.origin, header) ? { ...row, origin: undefined } : row)) };
}

/**
 * A section's own origin: the one most of its values share, said once under
 * its heading. Each value then names its origin only where it differs, so an
 * unmarked value inherits the heading's and every value keeps one. A section
 * where no origin repeats has none.
 */
export function sectionOrigin<T extends { origin?: Origin }>(rows: T[]): { origin?: Origin; rows: T[] } {
  const counts = new Map<string, { origin: Origin; count: number }>();
  for (const { origin } of rows) {
    // An AI-inferred value is always marked where it stands (ADR-0028), and
    // a missing origin is a fault to see, so neither is ever a section's.
    if (!origin || origin.kind === 'inferred' || origin.kind === 'unknown') continue;
    const entry = counts.get(keyOf(origin)) ?? { origin, count: 0 };
    entry.count += 1;
    counts.set(keyOf(origin), entry);
  }
  const common = [...counts.values()].sort((a, b) => b.count - a.count)[0];
  if (!common || common.count < 2) return { rows };
  const key = keyOf(common.origin);
  return {
    origin: common.origin,
    rows: rows.map((row) => (row.origin && keyOf(row.origin) === key ? { ...row, origin: undefined } : row)),
  };
}
