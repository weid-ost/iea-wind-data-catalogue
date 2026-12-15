/**
 * What the harvest found but the catalogue does not list, how each was found,
 * and why it is left out (#39).
 *
 * `allEntries()` is every record; `catalogue()` is what is listed. A record in
 * the first and not the second is not included, for one of the reasons below.
 * The routes are read from each record's claims: a claim a discovery route made
 * names the route, the source that ran it and when it first found the work
 * (harvest/claims.py), so nothing here re-derives the harvest's decisions.
 */
import type { CatalogueEntry } from './catalogue';
import {
  claimsOf,
  extra,
  isCuratorSuppressed,
  isMergedAway,
  isOutOfScope,
  isSuppressed,
  type CkanPackage,
  type Claim,
} from './record';
import type { Facet, FacetValue } from './facets';
import { termLabel } from './vocabulary';

/** A claim a discovery route made. */
export interface RouteClaim extends Claim {
  route: string;
  system?: string;
  first_seen?: string;
  discounted?: 'generic' | 'retired';
}

/** One route that found a record: the first claim it made for it. */
export interface Route {
  /** A token for the URL and the facet: no spaces, no quotes. */
  id: string;
  /** The route as the harvest records it: `community:jam`. */
  route: string;
  label: string;
  url?: string;
  firstSeen?: string;
  discounted?: 'generic' | 'retired';
}

/**
 * Why a record is not listed: each is a term in `vocabulary.yaml`. Out of scope
 * under the inclusion rule (ADR-0043): every route that found it is generic or
 * retired — each route says which — and it cites nothing in the catalogue, nor
 * is cited by anything in it. Or a curator removed it, or it was merged into
 * another record. #16's relevance verdict joins these as one more reason.
 */
export const REASONS = ['out-of-scope', 'suppressed-record', 'merged-record'] as const;
export type Reason = (typeof REASONS)[number];

/** The vocabulary term a discounted route carries as its tag. */
export const DISCOUNT_TERMS = { generic: 'generic-route', retired: 'retired-route' } as const;

const routeClaimsOf = (pkg: CkanPackage): RouteClaim[] =>
  claimsOf(pkg).filter((claim): claim is RouteClaim => Boolean((claim as RouteClaim).route));

export const routeId = (claim: Pick<RouteClaim, 'route' | 'system'>): string =>
  `${claim.system ?? ''} ${claim.route}`
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-|-$/g, '');

/**
 * A search's query in words, where the query itself is syntax or a slug. A
 * plain phrase ("IEA Wind Task") reads as it is. origin-notes (#60) gives
 * routes reader-facing labels in `sources.yaml`; this table goes when it does.
 */
const QUERY_WORDS: Record<string, string> = {
  'subjects.subject:"IEA Wind Task"': '"IEA Wind Task" in subjects',
  'creators.affiliation.name:"IEA Wind" OR descriptions.description:"IEA Wind"':
    '"IEA Wind" in affiliations or descriptions',
  'iea-wind-task-by-title': '"IEA Wind Task" in titles',
  'wind-energy-science-iea-wind': 'Wind Energy Science',
};

/**
 * A route's name for a reader, and the one place it is made. The claim's own
 * label (harvest/claims.py) is written to stand alone, as a record's inclusion
 * evidence: "Found by the OSTI search "IEA Wind", which no longer counts".
 * Under a Route heading, beside a Retired search tag, a search is just "OSTI
 * search for "IEA Wind"".
 */
export const routeLabel = (claim: RouteClaim): string => {
  const search = /^Found by the (.*\bsearch)\b/.exec(claim.label);
  if (!search || !claim.route.startsWith('query:')) return claim.label;
  const query = claim.route.slice('query:'.length);
  const name = search[1].charAt(0).toUpperCase() + search[1].slice(1);
  return `${name} for ${QUERY_WORDS[query] ?? query}`;
};

/** Each route that found the record, once, earliest first. */
export function routesOf(pkg: CkanPackage): Route[] {
  const routes = new Map<string, Route>();
  for (const claim of routeClaimsOf(pkg)) {
    const id = routeId(claim);
    if (routes.has(id)) continue;
    routes.set(id, {
      id,
      route: claim.route,
      label: routeLabel(claim),
      url: claim.url,
      firstSeen: claim.first_seen,
      discounted: claim.discounted,
    });
  }
  return [...routes.values()].sort((a, b) => (a.firstSeen ?? '').localeCompare(b.firstSeen ?? ''));
}

/**
 * Two routes a reader would otherwise see under one name ("In the Task 52
 * Zenodo community", for two communities that serve Task 52) are told apart
 * by what each names: `In the Task 52 Zenodo community (lidar_ontology)`.
 */
function distinct<T extends { route: Route }>(items: T[]): T[] {
  const named = new Map<string, number>();
  for (const { route } of items) named.set(route.label, (named.get(route.label) ?? 0) + 1);
  return items.map((item) =>
    (named.get(item.route.label) ?? 0) > 1
      ? { ...item, route: { ...item.route, label: `${item.route.label} (${item.route.route.split(':').slice(1).join(':')})` } }
      : item
  );
}

/** Why the record is not listed; empty when it is listed. */
export function reasonsOf(pkg: CkanPackage): Reason[] {
  const reasons: Reason[] = [];
  if (isMergedAway(pkg)) reasons.push('merged-record');
  if (isCuratorSuppressed(pkg)) reasons.push('suppressed-record');
  if (isOutOfScope(pkg)) reasons.push('out-of-scope');
  return reasons;
}

export const isListed = (pkg: CkanPackage): boolean => !isSuppressed(pkg) && !isOutOfScope(pkg);

export const reasonLabel = (reason: Reason): string => termLabel(reason);

/** The curator's own words, for a record a curator removed. */
export const curatorReasonOf = (pkg: CkanPackage): string | undefined =>
  isCuratorSuppressed(pkg) ? extra(pkg, 'suppressed_reason') : undefined;

export interface RouteYield {
  route: Route;
  found: number;
  listed: number;
  notListed: number;
}

/**
 * Per route: the records it found, and how many of them are listed. A record
 * several routes found counts under each; `total` counts every record once,
 * and is the catalogue's own count. A record harvested before routes were
 * recorded has none, and counts under `unrouted`.
 */
export function routeYield(entries: CatalogueEntry[]): {
  rows: RouteYield[];
  unrouted: Omit<RouteYield, 'route'>;
  total: Omit<RouteYield, 'route'>;
} {
  const rows = new Map<string, RouteYield>();
  const urls = new Map<string, Set<string | undefined>>();
  const unrouted = { found: 0, listed: 0, notListed: 0 };
  const total = { found: 0, listed: 0, notListed: 0 };
  const tally = (row: Omit<RouteYield, 'route'>, listed: boolean) => {
    row.found += 1;
    if (listed) row.listed += 1;
    else row.notListed += 1;
  };

  for (const { pkg } of entries) {
    const listed = isListed(pkg);
    tally(total, listed);
    const routes = routesOf(pkg);
    if (routes.length === 0) tally(unrouted, listed);
    for (const route of routes) {
      const row = rows.get(route.id) ?? { route, found: 0, listed: 0, notListed: 0 };
      tally(row, listed);
      rows.set(route.id, row);
      urls.set(route.id, (urls.get(route.id) ?? new Set()).add(route.url));
    }
  }
  // A route's own page (a community, an organisation, a topic) is the link
  // every record's claim gives; a search's claims each link the record found.
  for (const row of rows.values()) {
    const seen = urls.get(row.route.id);
    row.route = { ...row.route, url: seen?.size === 1 ? [...seen][0] : undefined };
  }
  return {
    rows: distinct([...rows.values()]).sort((a, b) => b.found - a.found || a.route.label.localeCompare(b.route.label)),
    unrouted,
    total,
  };
}

/** The Not included page's facets: why, and by which route. */
export function notIncludedFacets(entries: CatalogueEntry[]): Facet[] {
  const reasons = new Map<string, number>();
  const routes = new Map<string, { route: Route; count: number }>();
  for (const { pkg } of entries) {
    for (const reason of reasonsOf(pkg)) reasons.set(reason, (reasons.get(reason) ?? 0) + 1);
    for (const route of routesOf(pkg)) {
      const value = routes.get(route.id) ?? { route, count: 0 };
      value.count += 1;
      routes.set(route.id, value);
    }
  }
  const routeValues = distinct([...routes.values()]).map(({ route, count }) => ({
    value: route.id,
    label: route.label,
    count,
  }));
  const byCount = (a: FacetValue, b: FacetValue) => b.count - a.count || a.label.localeCompare(b.label);
  return [
    {
      name: 'reason',
      legend: 'Why not listed',
      multi: true,
      values: REASONS.filter((reason) => reasons.has(reason)).map((reason) => ({
        value: reason,
        label: reasonLabel(reason),
        count: reasons.get(reason) ?? 0,
      })),
    },
    { name: 'route', legend: termLabel('discovery-route'), multi: true, values: routeValues.sort(byCount) },
  ].filter((facet) => facet.values.length > 0);
}

/** The `data-*` values the search island filters this page's records on. */
export const notIncludedFields = (pkg: CkanPackage): Record<string, string> => ({
  reason: reasonsOf(pkg).join(' '),
  route: routesOf(pkg)
    .map((route) => route.id)
    .join(' '),
});
