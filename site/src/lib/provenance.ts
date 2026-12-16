/**
 * Where each value on a record page comes from (#60, #10; ADR-0028 as amended).
 * It reads a record and its event log into one shape the page draws:
 *
 * - `places`: each place the catalogue read about the work, once — the record
 *   that describes it, a community or a Task page that lists it, the
 *   catalogue's own rules, a model, a curator — with its one link.
 * - `rows`: each value the page shows, with how it is known (stated, inferred
 *   by rule, inferred by AI, curator) and the places it rests on.
 * - `placements`: each Task, with the evidence that puts the work in it.
 *
 * `footnotes.ts` turns this into the page's numbered notes. Each label is
 * defined in `vocabulary.yaml` (ADR-0040).
 */
import {
  ACCESS_LABELS,
  aliasDoisOf,
  authorityLabel,
  bareDoi,
  claimsOf,
  curatorNotesOf,
  extra,
  jsonExtra,
  filesOf,
  isWithdrawn,
  localLinksOf,
  otherRelatedIdentifiersOf,
  formatDate,
  licenseTitleOf,
  plainText,
  provenanceOf,
  publishedAtOf,
  resourceKindOf,
  resourceTypeOf,
  retractionOf,
  statedAt,
  systemOfUrl,
  tasksOf,
  CATALOGUE_REPOSITORY,
  type Claim,
  type CkanPackage,
  type CuratorNote,
  type Host,
  type Provenance,
} from './record';
import { organizationTitle, taskShort } from './registers';
import { classificationLabel } from './vocabulary';
import { recordPath, withBase } from './url';
import { safeLinks } from '../safety.mjs';

/**
 * The fields the record page shows, each of which must have an entry in
 * `extras.provenance` on every committed record (tests/test_origins.py).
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

/** The latest scrape by each system, from the record's event log: `{system: ISO time}`. */
export function readDatesOf(events: { event_type: string; source_system?: string; observed_at: string }[]): Record<string, string> {
  const dates: Record<string, string> = {};
  for (const event of events) {
    if (event.event_type !== 'scraped' || !event.source_system) continue;
    if (!dates[event.source_system] || event.observed_at > dates[event.source_system]) {
      dates[event.source_system] = event.observed_at;
    }
  }
  return dates;
}

/**
 * A claim as it reads beside its Task, which already names the Task: "In its
 * Zenodo community", "Named in its title". Anywhere else, the claim's own
 * label stands, Task and all.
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

/** The DOI a citation claim names. */
export const citedDoi = (claim: Claim): string | undefined => {
  if (claim.basis !== 'cites' && claim.basis !== 'cited-by') return undefined;
  const doi = bareDoi(claim.url ?? claim.label.replace(/^(?:Cites|Cited by) /, ''));
  return doi.startsWith('10.') ? doi : undefined;
};

/** "a, b and c". */
export const english = (values: string[]): string =>
  values.length <= 1 ? values.join('') : `${values.slice(0, -1).join(', ')} and ${values.at(-1)}`;

/** A place's name in running prose, with its article: "the Crossref DOI record",
 *  "Task 43's Zenodo community", "a curator's annotation". */
export const prose = (label: string): string =>
  /^(A|The) /.test(label) ? label.charAt(0).toLowerCase() + label.slice(1) : /'s /.test(label) ? label : `the ${label}`;

/** A relation in a reader's words: "IsSupplementTo" → "is supplement to". */
const relationWords = (relation: string): string => relation.replace(/([a-z])([A-Z])/g, '$1 $2').toLowerCase();

export type How = 'stated' | 'rule' | 'ai' | 'curator';
export type Role = 'describes' | 'lists' | 'catalogue' | 'model' | 'curator';

export interface Place {
  id: string;
  system?: string;
  /** Who: "Zenodo", "IEA Wind", "The catalogue". */
  name: string;
  /** Which of its pages: "record 18424146", "Task 43 community". */
  what: string;
  /** Its name in a sentence: "Zenodo record 18424146", "Task 43's Zenodo community". */
  label: string;
  role: Role;
  url?: string;
  /** When the catalogue last read this system's account of the work. */
  read?: string;
  /** What it gave, as nouns ("title", "licence", "Task 43"): only what it stated, for a
   *  record or a listing; what it worked out, read or set, for the catalogue, a model or a curator. */
  gave: string[];
}

export interface Row {
  key: string;
  label: string;
  /** The value's name mid-sentence: "publication date", "version DOIs". */
  noun: string;
  value: string;
  mono?: boolean;
  how: How;
  /** The places it rests on, best first. */
  places: string[];
  /** For a value not simply stated: what it was worked out from. */
  reason?: string;
  /** For a stated value: what else the statement says ("Zenodo serves its file"). */
  detail?: string;
  /** For a value a model inferred: how sure it was, from 0 to 1. */
  confidence?: number;
  /** For a value that is a list: each item, with its link if it has one. */
  items?: { text: string; url?: string }[];
}

export interface Evidence {
  text: string;
  /** Where the evidence itself can be opened: a cited work's record here, say. */
  url?: string;
  place?: string;
  how: How;
  confidence?: number;
}

export interface Placement {
  task: string;
  label: string;
  evidence: Evidence[];
}

export interface Model {
  name: string;
  title: string;
  titleHow: How;
  titlePlaces: string[];
  /** The description, as plain text, when there is one. */
  summary?: string;
  summaryHow: How;
  summaryPlaces: string[];
  summaryReason?: string;
  doi?: string;
  /** The place that describes the work: the title's. */
  primary: string;
  places: Place[];
  rows: Row[];
  placements: Placement[];
  /** Grounds that place it in IEA Wind work but in no one Task. */
  grounds: Evidence[];
  /** A curator's notes, each on the value it annotates or on the record. */
  curatorNotes: CuratorNote[];
  hosts: Host[];
  /** How the catalogue found the work: each route that led to it. */
  found: Evidence[];
  /** Where the work lives: its landing page, else the record that describes it, else its DOI. */
  home?: { url: string; label: string };
  titleConfidence?: number;
  summaryConfidence?: number;
  /** Where a reader reports what the catalogue inferred wrongly. */
  report: string;
  /** The file a curator's annotations of this record are in. */
  annotation: string;
}

/** What else the page knows that the record alone does not say. */
export interface Context {
  /** The record this one was merged into, when it was merged away (ADR-0042). */
  target?: CkanPackage;
  /** The records merged into this one. */
  mergedIn?: CkanPackage[];
  /** The record here that holds a DOI, for a citation to link to. */
  pageOf?: (doi: string) => string | undefined;
}

const clean = (url: string) => url.replace(/[?#].*$/, '').replace(/\/+$/, '');
const sameUrl = (a?: string, b?: string) => Boolean(a && b && clean(a) === clean(b));

/** "Task 43 publications page" from https://iea-wind.org/task43/t43-publications/. */
function ieaWindPage(url: string): string {
  const match = clean(url).match(/iea-wind\.org\/task(\d+)(?:\/(.+))?$/);
  if (!match) return 'page';
  const rest = (match[2] ?? '')
    .replace(/^t\d+-/, '')
    .replace(/[-_/]+/g, ' ')
    .trim();
  return `Task ${match[1]} ${rest ? `${rest} page` : 'page'}`;
}

/** Which of a system's pages a URL is, in a reader's words. */
function pageName(system: string, url: string, doi?: string): string {
  switch (system) {
    case 'zenodo':
      return url.match(/records\/(\d+)/) ? `record ${url.match(/records\/(\d+)/)![1]}` : 'deposit';
    case 'osti':
      return url.match(/biblio\/(\d+)/) ? `record ${url.match(/biblio\/(\d+)/)![1]}` : 'record';
    case 'github':
      return url.match(/github\.com\/([^/]+\/[^/]+)/) ? `repository ${url.match(/github\.com\/([^/]+\/[^/?#]+)/)![1]}` : 'repository';
    case 'arxiv':
      return url.match(/abs\/([^/?#]+)/) ? `record ${url.match(/abs\/([^/?#]+)/)![1]}` : 'record';
    case 'datacite':
    case 'crossref':
      return doi ? 'DOI record' : 'record';
    case 'ieawind':
      return ieaWindPage(url);
    default:
      return 'record';
  }
}

/** A listing route's page: "Task 43 community", "organisation IEAWindSystems". */
function listingName(claim: Claim): string {
  const route = claim.route ?? '';
  const short = claim.task ? taskShort(claim.task) : undefined;
  if (route.startsWith('community:')) return short ? `${short} community` : `community ${route.slice(10)}`;
  if (route.startsWith('org:')) return `organisation ${claim.url?.match(/github\.com\/([^/?#]+)/)?.[1] ?? route.slice(4)}`;
  if (route.startsWith('topic:')) return `topic ${route.slice(6)}`;
  if (claim.url && systemOfUrl(claim.url) === 'ieawind') return ieaWindPage(claim.url);
  return 'listing';
}

const LISTING_ROUTE = /^(?:community|org|task-page|topic):/;

const INSTITUTION_REASON: Record<string, string> = {
  'github-owner': "from the repository's owner",
  'first-author-affiliation': "from the first author's affiliation",
  'author-affiliation': "from an author's affiliation",
  publisher: 'from the publisher',
  container: 'from the journal',
};

/** The access basis `harvest/access.py` wrote, cut to the evidence. */
function accessEvidence(basis?: string): string | undefined {
  if (!basis) return undefined;
  let match = basis.match(/^Stated by (.+?), the repository that holds the work, which serves its (?:(\d+) files|(file)|(full text))/);
  if (match) return `${match[1]} serves its ${match[2] ? `${match[2]} files` : match[3] ? 'file' : 'full text'}`;
  match = basis.match(/^Stated by (.+?), the repository that holds the work\./);
  if (match) return `${match[1]} states it`;
  match = basis.match(/^Stated by (.+?), the DOI registry: its record for this DOI gives the access as “(.+?)”/);
  if (match) return `${match[1]} gives “${match[2]}”`;
  match = basis.match(/gives the (?:repository's|work's) licence as (.+?), which is an open licence/);
  if (match) return `because its licence, ${match[1]}, is open`;
  if (/states no licence for this repository/.test(basis)) return 'because no licence is stated';
  if (/finds a licence file it cannot identify/.test(basis)) return 'because its licence file is not recognised';
  if (/^No repository or DOI registry states the access conditions/.test(basis)) return 'because no source states it';
  return basis;
}

export function buildModel(
  pkg: CkanPackage,
  events: { event_type: string; source_system?: string; observed_at: string }[] = [],
  context: Context = {}
): Model {
  const { target, mergedIn = [], pageOf = () => undefined } = context;
  const annotation = `${CATALOGUE_REPOSITORY}/blob/main/data/annotations/${pkg.name}.yaml`;
  const provenance = provenanceOf(pkg);
  const dates = readDatesOf(events);
  const doi = extra(pkg, 'doi');
  const readOf = (system?: string) => (system && dates[system] ? formatDate(dates[system].slice(0, 10)) : undefined);
  const places: Place[] = [];

  const add = (place: Omit<Place, 'gave' | 'label'>): string => {
    const found = places.find((other) => (place.url && sameUrl(other.url, place.url)) || other.id === place.id);
    if (found) {
      // One page that both lists the work and describes it: it describes it.
      if (place.role === 'describes') found.role = 'describes';
      return found.id;
    }
    places.push({ ...place, gave: [], label: '' });
    return place.id;
  };

  /** The page at `system` that describes the work. */
  const describing = (system?: string): string | undefined => {
    if (!system) return undefined;
    const url = statedAt(pkg, system);
    return add({
      id: url ?? system,
      system,
      name: authorityLabel(system),
      what: url ? pageName(system, url, doi) : 'record',
      role: system === 'ieawind' ? 'lists' : 'describes',
      url,
      read: readOf(system),
    });
  };
  const catalogue = () => add({ id: 'catalogue', name: 'The catalogue', what: 'its own rules', role: 'catalogue' });

  const systemsOf = (p?: Provenance): string[] =>
    p ? (p.source_systems?.length ? p.source_systems : p.source_system ? [p.source_system] : []) : [];

  /** A recorded provenance entry's account of a value; none for a value with no entry. */
  const recorded = (p?: Provenance) => (p ? knownBy(p) : undefined);

  /** How a provenance entry says a value is known, and the places it rests on. */
  const knownBy = (p?: Provenance): { how: How; places: string[]; reason?: string; confidence?: number } => {
    const systems = systemsOf(p);
    if (!p) return { how: 'rule', places: [catalogue()] };
    if (p.extraction_method === 'llm') {
      const page = describing(systems[0]) ?? add({ id: 'page', name: 'IEA Wind', what: 'page', role: 'lists', url: extra(pkg, 'source_url') });
      const model = add({ id: 'model', name: p.model ?? 'A model', what: 'reading the page', role: 'model' });
      const confidence = p.confidence !== undefined ? `, ${Math.round(p.confidence * 100)}% confident` : '';
      if (p.pinned) {
        const curator = add({ id: 'curator', name: 'A curator', what: 'annotation', role: 'curator', url: annotation });
        return { how: 'curator', places: [page, model, curator], reason: `read from the page${confidence}, then pinned by a curator`, confidence: p.confidence };
      }
      return { how: 'ai', places: [page, model], reason: `read from the page${confidence}`, confidence: p.confidence };
    }
    if (p.extraction_method === 'curator') {
      return {
        how: 'curator',
        places: [add({ id: 'curator', name: 'A curator', what: 'annotation', role: 'curator', url: annotation })],
      };
    }
    const stated = systems.map(describing).filter((id): id is string => Boolean(id));
    if (p.extraction_method === 'pattern') return { how: 'rule', places: [...stated, catalogue()] };
    return { how: 'stated', places: stated.length ? stated : [catalogue()] };
  };

  // The title's place is the record's primary one, so it is added first.
  const title = knownBy(provenance.title);
  const authorsKnown = knownBy(provenance.authors);
  const notes = plainText(pkg.notes);
  const summaryKnown = knownBy(provenance.notes);

  const rows: Row[] = [];
  const NOUNS: Record<string, string> = {
    doi: 'DOI',
    alias_dois: 'version DOIs',
    resource_type: 'type',
    published_date: 'publication date',
    container: 'journal',
    publisher: 'publisher',
    license_id: 'licence',
    access_status: 'access',
    owner_org: 'institution',
  };
  const row = (key: string, label: string, value: string | undefined, known: { how: How; places: string[]; reason?: string; confidence?: number } | undefined, extras: Partial<Row> = {}) => {
    if (!value || !known) return;
    rows.push({ key, label, noun: NOUNS[key] ?? label.toLowerCase(), value, how: known.how, places: known.places, reason: known.reason, confidence: known.confidence, ...extras });
  };

  if (doi) {
    const known = recorded(provenance.doi);
    row('doi', 'DOI', doi, known, {
      mono: true,
      reason: known?.how === 'rule' && known.places.some((id) => places.find((p) => p.id === id)?.system === 'ieawind')
        ? "from IEA Wind's page, confirmed by its registry"
        : known?.reason,
    });
  }
  const aliases = aliasDoisOf(pkg);
  if (aliases.length) {
    row('alias_dois', aliases.length === 1 ? 'Version DOI' : 'Version DOIs', aliases.join(', '), { how: 'rule', places: [catalogue()] }, {
      mono: true,
      reason: aliases.length === 1 ? 'because it is a version of this work, kept as one record' : 'because they are versions of this work, kept as one record',
      items: aliases.map((alias) => ({ text: alias })),
    });
  }

  // Either side of a merge (ADR-0042): the record a merged-away one is listed
  // as, or the records merged into this one, each by its DOI, linked to its page here.
  const pageItem = (other: CkanPackage) => ({ text: extra(other, 'doi') ?? other.title, url: recordPath(other.name) });
  if (mergedIn.length) {
    row('also_catalogued', 'Also catalogued as', mergedIn.map((other) => pageItem(other).text).join(', '), { how: 'rule', places: [catalogue()] }, {
      mono: mergedIn.every((other) => extra(other, 'doi')),
      reason: mergedIn.length === 1 ? 'because it describes the same work, and is not listed' : 'because they describe the same work, and are not listed',
      items: mergedIn.map(pageItem),
    });
  }
  if (target) {
    row('listed_as', 'Listed as', pageItem(target).text, { how: 'rule', places: [catalogue()] }, {
      mono: Boolean(extra(target, 'doi')),
      reason: 'because it describes the same work',
      items: [pageItem(target)],
    });
  } else if (extra(pkg, 'merged_into')) {
    // Merged into a record the catalogue holds no page for: still not listed.
    row('listed_as', 'Listed as', 'Not listed', { how: 'rule', places: [catalogue()] }, {
      reason: 'because it describes the same work as a record the catalogue does not hold',
      items: [{ text: 'Not listed', url: withBase('/not-included/?reason=merged-record') }],
    });
  }

  // The type: IEA Wind's listing, a model's reading, a source's type, or the catalogue's rules.
  const typeName = resourceTypeOf(pkg);
  const kindName = resourceKindOf(pkg);
  const typeProv = provenance.resource_type;
  const kindProv = provenance.resource_kind;
  if (!typeName && kindName) {
    // A record with a kind and no finer type: the kind is the classification.
    row('resource_type', 'Type', classificationLabel(undefined, kindName), recorded(kindProv));
  }
  if (typeName && (typeProv || kindProv)) {
    if (typeProv?.listing) {
      const listing = add({ id: typeProv.listing, system: 'ieawind', name: 'IEA Wind', what: ieaWindPage(typeProv.listing), role: 'lists', url: typeProv.listing, read: readOf('ieawind') });
      row('resource_type', 'Type', classificationLabel(typeName, kindName), { how: 'stated', places: [listing] }, { detail: typeProv.listed_as ? `IEA Wind lists it as “${typeProv.listed_as}”` : undefined });
    } else if (typeProv?.extraction_method === 'llm' || (!typeProv && kindProv?.extraction_method === 'llm')) {
      row('resource_type', 'Type', classificationLabel(typeName, kindName), knownBy(typeProv ?? kindProv));
    } else {
      const kindSystem = systemsOf(kindProv)[0];
      const software = typeName === 'research-software' || typeName === 'other-software';
      const repository = places.find((p) => p.role === 'describes' && p.system && !['github', 'ieawind'].includes(p.system));
      const reason = software
        ? doi
          ? 'because it is software with a DOI'
          : tasksOf(pkg).length
            ? 'because it is software in an IEA Wind Task'
            : repository
              ? `because ${repository.name}, a research repository, holds it`
              : 'because it has no DOI, Task or research repository'
        : kindSystem
          ? `from the type ${authorityLabel(kindSystem)} gives`
          : "from its title and its sources' types";
      row('resource_type', 'Type', classificationLabel(typeName, kindName), { how: 'rule', places: [...(kindSystem ? [describing(kindSystem)!] : []), catalogue()] }, { reason });
    }
  }

  row('published_date', 'Publication date', formatDate(extra(pkg, 'published_date')), recorded(provenance.published_date));
  row('container', 'Published in', extra(pkg, 'container'), recorded(provenance.container));
  row('publisher', 'Publisher', extra(pkg, 'publisher'), recorded(provenance.publisher));
  row('report_number', 'Report number', extra(pkg, 'report_number'), recorded(provenance.report_number), { mono: true });
  row('version', 'Version', pkg.version, recorded(provenance.version), { mono: true });

  // The licence: the source's statement, in the catalogue's register's words.
  if (pkg.license_id && pkg.license_id !== 'notspecified' && provenance.license_id) {
    const p = provenance.license_id;
    const known = knownBy(p);
    // Its wording, where the system that stated the licence wrote it otherwise.
    const written = extra(pkg, 'license_raw');
    const wroteIt = systemsOf(provenance.license_raw ?? p)[0];
    const quoted = written && written !== licenseTitleOf(pkg) && wroteIt && systemsOf(p).includes(wroteIt);
    row('license_id', 'Licence', licenseTitleOf(pkg), { ...known, how: known.how === 'rule' && systemsOf(p).length ? 'stated' : known.how, places: known.places.filter((id) => id !== 'catalogue' || !systemsOf(p).length) }, {
      detail: quoted ? `${authorityLabel(wroteIt)} writes it “${written}”` : undefined,
    });
  } else if (extra(pkg, 'license_mapped') === 'false' && extra(pkg, 'license_raw')) {
    // Not in the catalogue's register: its wording as stated, never assumed open.
    row('license_id', 'Licence', extra(pkg, 'license_raw'), knownBy(provenance.license_raw ?? provenance.license_id));
  }

  // Access: the statement `harvest/access.py` read, or what it worked out.
  const access = extra(pkg, 'access_status');
  if (access) {
    const p = provenance.access_status;
    const evidence = accessEvidence(extra(pkg, 'access_basis'));
    const known = p ? knownBy(p) : { how: 'rule' as How, places: [catalogue()] };
    // A statement says more than its citation only where it says what the
    // repository serves, or quotes the registry's words.
    const more = evidence && !/ states it$/.test(evidence) ? evidence : undefined;
    row('access_status', 'Availability', ACCESS_LABELS[access] ?? access, known, known.how === 'stated' ? { detail: more } : { reason: evidence });
  }
  const embargo = extra(pkg, 'embargo_date');
  if (embargo && access === 'embargoed') row('embargo_date', 'Embargoed until', formatDate(embargo), recorded(provenance.access_status));

  // The institution, matched from the publisher, an affiliation or an owner.
  const institution = organizationTitle(pkg.owner_org) ?? pkg.owner_org;
  if (institution && provenance.owner_org) {
    const p = provenance.owner_org;
    if (p && p.extraction_method !== 'pattern') row('owner_org', 'Institution', institution, knownBy(p));
    else {
      const basis = p?.basis ?? '';
      const research = basis.match(/^extra\.([a-z]+)_/)?.[1];
      const reason = research ? `from the research organisation ${authorityLabel(research)} names` : INSTITUTION_REASON[basis] ?? 'because no source names a known organisation';
      const input = research ? describing(research) : basis === 'publisher' || basis === 'github-owner' ? title.places[0] : undefined;
      row('owner_org', 'Institution', institution, { how: 'rule', places: [...(input ? [input] : []), catalogue()] }, { reason });
    }
  }

  // The work's own files, its other homes and the works it relates to. A
  // withdrawn work's files are history: named, never offered as downloads.
  const files = safeLinks(filesOf(pkg)) as { url: string; name?: string; format?: string }[];
  if (files.length) {
    const withdrawn = isWithdrawn(pkg);
    row('resources', withdrawn ? 'Files as last seen' : files.length === 1 ? 'File' : 'Files', files.map((file) => file.name ?? file.url).join(', '), recorded(provenance.resources), {
      items: files.map((file) => ({ text: file.name ?? file.url, url: withdrawn ? undefined : file.url })),
    });
  }
  const hosts = publishedAtOf(pkg);
  if (hosts.length > 1) {
    row('published_at', 'Also at', hosts.slice(1).map((host) => host.label).join(', '), recorded(provenance.source_urls ?? provenance.url), {
      items: hosts.slice(1).map((host) => ({ text: host.label, url: host.url })),
    });
  }
  // A curator's links, less the cross-links a merge wrote: the rows above name those records.
  const mergeLinks = new Set([
    ...(target ? [`Catalogued as ${extra(pkg, 'merged_into')}`] : []),
    ...mergedIn.map((other) => `Also catalogued as ${extra(other, 'identity_key')}`),
  ]);
  const links = (safeLinks(localLinksOf(pkg)) as { url: string; label?: string }[]).filter((link) => !mergeLinks.has(link.label ?? ''));
  if (links.length) {
    row('local_links', links.length === 1 ? 'Link' : 'Links', links.map((link) => link.label ?? link.url).join(', '), knownBy({ extraction_method: 'curator' } as Provenance), {
      items: links.map((link) => ({ text: link.label ?? link.url, url: link.url })),
    });
  }
  const pages = [...hosts.map((host) => host.url), ...jsonExtra<string[]>(pkg, 'source_urls', []), extra(pkg, 'source_url') ?? '']
    .filter(Boolean)
    .map((url) => url.replace(/\/+$/, ''));
  const ownIdentifier = (identifier: string) =>
    identifier === extra(pkg, 'report_number') ||
    pages.some((url) => url === identifier.replace(/\/+$/, '') || url.endsWith(`/${identifier}`));
  // Not the other side of a merge, which its own row names; not the retraction,
  // which has its flag; not a citation that places the work, which its row gives.
  const otherSide = [target, ...mergedIn].map((other) => (other && extra(other, 'doi')) || '');
  const retraction = retractionOf(pkg);
  const cited = new Set(claimsOf(pkg).map(citedDoi).filter(Boolean));
  const related = otherRelatedIdentifiersOf(pkg, otherSide).filter(
    (item) =>
      !ownIdentifier(item.identifier) &&
      !(retraction && item.relation === retraction.relation && item.identifier === retraction.identifier) &&
      !cited.has(bareDoi(item.identifier))
  );
  const relatedKnown = recorded(provenance.related_identifiers);
  if (relatedKnown?.how === 'rule' && systemsOf(provenance.related_identifiers).includes('github')) relatedKnown.reason = 'from a DOI in its README';
  if (related.length) {
    row('related_identifiers', 'Related', related.map((item) => item.identifier).join(', '), relatedKnown, {
      items: related.map((item) => ({ text: `${item.relation ? `${relationWords(item.relation)} ` : ''}${item.identifier}` })),
    });
  }

  // Each Task, with the evidence for it: a listing, or the work's own metadata.
  const claims = claimsOf(pkg);
  const evidenceOf = (claim: Claim, label: string): Evidence => {
    const how: How = claim.provenance === 'curator' ? 'curator' : claim.provenance === 'pattern' ? 'rule' : 'stated';
    if (claim.basis === 'cites' || claim.basis === 'cited-by') {
      const doi = citedDoi(claim);
      const here = doi ? pageOf(doi) : undefined;
      return { text: label, how: 'rule', url: here ? recordPath(here) : claim.url };
    }
    if (LISTING_ROUTE.test(claim.route ?? '') && claim.url) {
      const system = claim.system ?? systemOfUrl(claim.url);
      return { text: label, how, place: add({ id: claim.url, system, name: system ? authorityLabel(system) : 'A listing', what: listingName(claim), role: 'lists', url: claim.url, read: readOf(system) }) };
    }
    // The work's own metadata names it: the place is the record that says so.
    const system = claim.system ?? systemOfUrl(claim.url);
    return { text: label, how, place: describing(system) };
  };
  const tasks = [...new Set([...claims.map((claim) => claim.task ?? ''), ...tasksOf(pkg)])].filter(Boolean);
  const placements: Placement[] = tasks.map((task) => {
    const own = claims.filter((claim) => claim.task === task);
    const evidence = own.map((claim) => evidenceOf(claim, underChip(claim.label, task)));
    if (!evidence.length) {
      const known = knownBy(provenance.iea_task);
      evidence.push({ text: known.reason ? known.reason.charAt(0).toUpperCase() + known.reason.slice(1) : 'Named by its sources', how: known.how, place: known.places[0], confidence: known.confidence });
    }
    return { task, label: taskShort(task), evidence };
  });
  const grounds = claims
    .filter((claim) => !claim.task && claim.basis !== 'none')
    .map((claim) => evidenceOf(claim, claim.label));
  const leads = claims.filter((claim) => claim.route || claim.basis === 'cites' || claim.basis === 'cited-by');
  const counting = leads.filter((claim) => claim.basis !== 'none');
  const found = (counting.length ? counting : leads).map((claim) => ({ ...evidenceOf(claim, claim.label), text: claim.label }));

  // What each place gave, for the catalogue entry: a record or a
  // listing what it stated; the catalogue, a model or a curator what they supplied.
  const giver = (how: How, ids: string[]): string[] =>
    how === 'stated' ? ids : how === 'rule' ? ['catalogue'] : how === 'ai' ? ['model'] : places.some((p) => p.id === 'curator') ? ['curator'] : ['catalogue'];
  for (const r of rows) for (const id of giver(r.how, r.places)) places.find((p) => p.id === id)?.gave.push(r.noun);
  if (notes && summaryKnown.how !== 'stated') for (const id of giver(summaryKnown.how, summaryKnown.places)) places.find((p) => p.id === id)?.gave.push('summary');
  for (const placement of placements)
    for (const e of placement.evidence)
      for (const id of giver(e.how, e.place ? [e.place] : [])) {
        const place = places.find((p) => p.id === id);
        if (place && !place.gave.includes(placement.label)) place.gave.push(placement.label);
      }
  for (const id of title.places) places.find((p) => p.id === id)?.gave.unshift('title', 'authors');

  // Primary first, then the other records, the listings, and last the
  // catalogue, a model and a curator.
  const order: Role[] = ['describes', 'lists', 'curator', 'model', 'catalogue'];
  const primary = title.places[0];
  places.sort((a, b) => (a.id === primary ? -1 : b.id === primary ? 1 : order.indexOf(a.role) - order.indexOf(b.role)));
  places.forEach((place) => {
    place.label = labelOf(place);
    place.gave = [...new Set(place.gave)];
  });

  const primaryPlace = places.find((place) => place.id === primary);
  const home = hosts[0]
    ? { url: hosts[0].url, label: hosts[0].label }
    : primaryPlace?.url && primaryPlace.role === 'describes' && !['datacite', 'crossref'].includes(primaryPlace.system ?? '')
      ? { url: primaryPlace.url, label: primaryPlace.name }
      : doi
        ? { url: `https://doi.org/${bareDoi(doi)}`, label: 'its DOI' }
        : primaryPlace?.url
          ? { url: primaryPlace.url, label: primaryPlace.name }
          : undefined;

  const query = new URLSearchParams({ template: 'classification.yml', title: `Classification: ${pkg.title}`.slice(0, 200), record: pkg.name });
  return {
    name: pkg.name,
    title: pkg.title,
    titleHow: title.how,
    titlePlaces: title.places,
    summary: notes || undefined,
    summaryHow: summaryKnown.how,
    summaryPlaces: summaryKnown.places,
    summaryReason: summaryKnown.reason,
    doi: doi ? bareDoi(doi) : undefined,
    primary,
    places,
    rows,
    placements,
    grounds,
    curatorNotes: curatorNotesOf(pkg),
    hosts,
    found,
    home,
    titleConfidence: title.confidence,
    summaryConfidence: summaryKnown.confidence,
    report: `${CATALOGUE_REPOSITORY}/issues/new?${query}`,
    annotation,
  };
}

export const placeOf = (model: Model, id?: string): Place | undefined => model.places.find((place) => place.id === id);

/** "Zenodo record 18424146", "Task 43's Zenodo community", "The catalogue's rules". */
function labelOf(place: Place): string {
  if (place.role === 'catalogue') return "The catalogue's rules";
  if (place.role === 'model') return `AI model ${place.name.replace(/^[a-z]+\//, '')}`;
  if (place.role === 'curator') return "A curator's annotation";
  if (place.system === 'zenodo' && place.what.endsWith(' community')) return `${place.what.replace(/ community$/, '')}'s Zenodo community`;
  if (place.system === 'ieawind') return `IEA Wind ${place.what}`;
  return `${place.name} ${place.what}`;
}
