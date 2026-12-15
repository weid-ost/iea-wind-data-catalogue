/**
 * Who said each value on a record page, and where to check and correct it
 * (#60, #10; ADR-0028 as amended). `Origin.astro` renders what this returns.
 *
 * An origin names the authority as well as the method: "DataCite" when a
 * system stated the value, "derived" when a catalogue rule worked it out,
 * "AI-inferred" when a model read it from a page, "curator" when a person
 * annotated it. Each label is defined in `vocabulary.yaml` (ADR-0040).
 */
import {
  authorityLabel,
  claimsOf,
  extra,
  formatDate,
  provenanceOf,
  reportIssueUrl,
  statedAt,
  tasksOf,
  CATALOGUE_REPOSITORY,
  type Claim,
  type CkanPackage,
  type Provenance,
} from './record';
import { taskShort } from './registers';
import { termLabel } from './vocabulary';

export type OriginKind = 'stated' | 'derived' | 'inferred' | 'curator' | 'unknown';

export interface OriginLink {
  href: string;
  label: string;
}

export interface Origin {
  kind: OriginKind;
  /** The quiet label: an authority's name, or the term for a method. */
  label: string;
  /** One sentence: who said it and when, or the rule that worked it out. */
  sentence: string;
  /** Where the value can be checked. */
  see?: OriginLink;
  /** Where a fix sticks. */
  correct?: OriginLink;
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

/** A term's label as the quiet origin label reads it: "derived", but "AI-inferred". */
const term = (name: string): string => {
  const label = termLabel(name);
  return /^[A-Z][A-Z]/.test(label) ? label : label.charAt(0).toLowerCase() + label.slice(1);
};
const DERIVED = () => term('derived');
const INFERRED = () => term('ai-inferred');
const CURATOR = () => term('curator');
const NOT_RECORDED = () => term('not-recorded');

/** "this DOI's metadata", as each system holds its account of a work. */
const WHERE: Record<string, string> = {
  datacite: "in this DOI's metadata",
  crossref: "in this DOI's metadata",
  zenodo: "in this deposit's metadata",
  github: "in this repository's metadata",
  osti: 'in its OSTI record',
  wdh: 'in its Wind Data Hub record',
  ieawind: 'on iea-wind.org',
};

const english = (values: string[]): string =>
  values.length <= 1 ? values.join('') : `${values.slice(0, -1).join(', ')} and ${values.at(-1)}`;

const readOn = (system: string, dates: ReadDates): string =>
  dates[system] ? `, read ${formatDate(dates[system].slice(0, 10))}` : '';

const seeAt = (pkg: CkanPackage, system: string): OriginLink | undefined => {
  const href = statedAt(pkg, system);
  return href ? { href, label: `See it at ${authorityLabel(system)}` } : undefined;
};

const correctAt = (link?: { href: string; label: string }): OriginLink | undefined =>
  link ? { href: link.href, label: `Correct it at ${link.label}` } : undefined;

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
  sentence: 'The catalogue kept no record of who stated this value.',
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
    const how = [
      provenance.model,
      provenance.prompt_version && `prompt ${provenance.prompt_version}`,
      provenance.confidence !== undefined && `${Math.round(provenance.confidence * 100)}% confident`,
    ]
      .filter(Boolean)
      .join(', ');
    if (provenance.pinned) {
      return {
        kind: 'curator',
        label: CURATOR(),
        sentence: `Read from the page by a model${how ? ` (${how})` : ''}, and pinned by a curator: it holds when the page changes.`,
        see: page ? { href: page, label: 'See the page it read' } : undefined,
        correct: reportToCatalogue(pkg, field),
      };
    }
    return {
      kind: 'inferred',
      label: INFERRED(),
      sentence: `Inferred from the page by a model${how ? ` (${how})` : ''}.`,
      see: page ? { href: page, label: 'See the page it read' } : undefined,
      correct: reportToCatalogue(pkg, field),
    };
  }

  if (method === 'curator') {
    return {
      kind: 'curator',
      label: CURATOR(),
      sentence: 'Set by a curator of this catalogue, where no source states it.',
      see: { href: `${CATALOGUE_REPOSITORY}/blob/main/data/annotations/${pkg.name}.yaml`, label: 'See the annotation' },
      correct: reportToCatalogue(pkg, field),
    };
  }

  if (!first) {
    return {
      kind: 'derived',
      label: DERIVED(),
      sentence: 'Derived by the catalogue from what its sources state.',
      correct: reportToCatalogue(pkg, field),
    };
  }

  const names = systems.map(authorityLabel);
  if (method === 'pattern') {
    return {
      kind: 'derived',
      label: DERIVED(),
      sentence:
        systems.length === 1
          ? `Derived by the catalogue from what ${names[0]} states ${WHERE[first] ?? ''}${readOn(first, dates)}.`.replace(' .', '.')
          : `Derived by the catalogue from what ${english(names)} state.`,
      see: seeAt(pkg, first),
      correct: reportToCatalogue(pkg, field),
    };
  }

  return {
    kind: 'stated',
    label: names.join(', '),
    sentence:
      systems.length === 1
        ? `Stated by ${names[0]} ${WHERE[first] ?? ''}${readOn(first, dates)}.`.replace(' .', '.')
        : `Stated by ${english(names)}.`,
    see: seeAt(pkg, first),
    correct: correctAt(reportIssueUrl(pkg, { kind: 'description', system: first })),
  };
}

/** The origin of a field the record page shows. */
export function originOf(pkg: CkanPackage, field: OriginField, dates: ReadDates = {}): Origin {
  const provenance = provenanceOf(pkg)[field];
  if (field === 'access_status') return accessOrigin(pkg, provenance, dates);
  if (field === 'resource_type') return typeOrigin(pkg, provenance, dates);
  if (field === 'owner_org') return institutionOrigin(pkg, provenance, dates);
  // The licence as stated is the licence's own statement, before the mapping.
  if (field === 'license_raw' && !provenance) {
    const licence = provenanceOf(pkg).license_id;
    if (licence) return fromProvenance(pkg, field, { ...licence, extraction_method: 'api' }, dates);
  }
  return provenance ? fromProvenance(pkg, field, provenance, dates) : unknownOrigin(pkg, field);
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
    return {
      kind: 'stated',
      label: authorityLabel('ieawind'),
      sentence: `Listed by IEA Wind as “${provenance.listed_as}”${readOn('ieawind', dates)}.`,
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
        ? `Derived by the catalogue from the type ${authorityLabel(stated)} states, in the catalogue's own words.`
        : "Derived by the catalogue's classification rules, from the work's title and the types its sources state.",
    see: stated ? seeAt(pkg, stated) : undefined,
    correct: reportToCatalogue(pkg, 'resource_type'),
  };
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
  const from = basis.startsWith('extra.') ? 'the research organisation its source records' : INSTITUTION_BASIS[basis];
  return {
    kind: 'derived',
    label: DERIVED(),
    sentence: from
      ? `Derived by the catalogue: ${from} names this organisation in its register.`
      : "Derived by the catalogue: nothing its sources state names an organisation in its register, so this is the catalogue's default.",
    correct: reportToCatalogue(pkg, 'owner_org'),
  };
}

/** A row the catalogue wrote by joining two records into one work (ADR-0042). */
export const mergeOrigin = (pkg: CkanPackage): Origin => ({
  kind: 'derived',
  label: DERIVED(),
  sentence: 'Derived by the catalogue, which found that both records describe one work.',
  correct: reportToCatalogue(pkg, 'merged_into'),
});

/** A curator's note on the record. */
export const curatorOrigin = (pkg: CkanPackage): Origin => fromProvenance(pkg, 'curator_notes', { extraction_method: 'curator' });

const CLAIM_HOSTS: [RegExp, string][] = [
  [/^https?:\/\/(?:sandbox\.)?zenodo\.org\//, 'zenodo'],
  [/^https?:\/\/(?:www\.)?iea-wind\.org\//, 'ieawind'],
  [/^https?:\/\/github\.com\//, 'github'],
  [/^https?:\/\/commons\.datacite\.org\//, 'datacite'],
  [/^https?:\/\/(?:api|search)\.crossref\.org\//, 'crossref'],
  [/^https?:\/\/(?:www\.)?osti\.gov\//, 'osti'],
  [/^https?:\/\/(?:wdh|a2e)\.energy\.gov\//, 'wdh'],
];

const claimSystem = (claim: Claim): string | undefined =>
  CLAIM_HOSTS.find(([pattern]) => pattern.test(claim.url ?? ''))?.[1];

/**
 * The origin of a group of claims: one Task's evidence, or the other grounds
 * (ADR-0043 §3 as amended). The claims are on the page as links, so the note
 * names who made them; a wrong listing is corrected where it was made.
 */
export function claimsOrigin(pkg: CkanPackage, claims: Claim[], task?: string): Origin {
  const derived = (claim: Claim) => claim.provenance === 'pattern' || claim.basis === 'cites' || claim.basis === 'cited-by';
  const stated = claims.filter((claim) => claim.provenance === 'api' && !derived(claim));
  const systems = [...new Set(stated.map(claimSystem).filter((system): system is string => Boolean(system)))];
  const sentences: string[] = [];
  const labels: string[] = [];
  if (stated.length) {
    const names = systems.map(authorityLabel);
    labels.push(...names);
    sentences.push(
      names.length
        ? `Stated by ${english(names)}; a wrong listing is corrected there, and the catalogue follows on its next run.`
        : 'Stated by the sources the catalogue reads.'
    );
  }
  if (claims.some(derived)) {
    labels.push(DERIVED());
    sentences.push(
      claims.some((claim) => claim.basis === 'cites' || claim.basis === 'cited-by')
        ? 'Derived by the catalogue from the references and related identifiers its sources state.'
        : `Derived by the catalogue: the work's own metadata names ${task ? taskShort(task) : 'it'}.`
    );
  }
  if (claims.some((claim) => claim.provenance === 'curator')) {
    labels.push(CURATOR());
    sentences.push('Attributed by a curator of this catalogue.');
  }
  const kind: OriginKind = stated.length ? 'stated' : claims.some(derived) ? 'derived' : 'curator';
  return {
    kind,
    label: [...new Set(labels)].join(', ') || NOT_RECORDED(),
    sentence: sentences.join(' ') || 'The catalogue kept no record of who stated this.',
    correct: stated.length ? undefined : reportToCatalogue(pkg, task ? 'iea_task' : 'claims'),
  };
}

/** The claims grouped as "Why it's here" shows them: each Task, then the other grounds. */
export function claimGroups(pkg: CkanPackage) {
  const claims = claimsOf(pkg);
  const tasks = [...new Set([...tasksOf(pkg), ...claims.map((claim) => claim.task ?? '')])].filter(
    (task) => task && claims.some((claim) => claim.task === task)
  );
  return {
    tasks: tasks.map((task) => ({ task, claims: claims.filter((claim) => claim.task === task) })),
    grounds: claims.filter((claim) => !claim.task && claim.basis !== 'none'),
    notCounted: claims.filter((claim) => !claim.task && claim.basis === 'none'),
  };
}
