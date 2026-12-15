/**
 * Facet values, computed at build time from the record set so the filter list
 * exists in the built HTML. Pagefind then supplies live counts at runtime from
 * the `data-pagefind-filter` attributes on the record pages — the two must use
 * the same facet names, which is why they are declared here once.
 */
import type { CatalogueEntry } from './catalogue';
import {
  extra,
  sourceLabel,
  tasksOf,
  licenseTitleOf,
  yearOf,
  availabilityOf,
  resourceKindOf,
  resourceTypeOf,
  RESOURCE_KIND_LABELS,
  ACCESS_LABELS,
} from './record';
import { typeLabel } from './vocabulary';
import { organizationTitle, taskShort } from './registers';

export interface FacetValue {
  value: string;
  label: string;
  count: number;
}

export interface Facet {
  name: string;
  legend: string;
  values: FacetValue[];
}

/**
 * The facets ADR-0023 names — task, resource kind, year, licence, source,
 * institution — plus the specific resource type (ADR-0040) and availability,
 * which the catalogue page also filters on (the shared filter vocabulary:
 * `availability=open|restricted|embargoed|…`).
 */
export function facetsFor(entries: CatalogueEntry[]): Facet[] {
  const tally = (
    pick: (entry: CatalogueEntry) => string[],
    label: (value: string) => string,
    order: (a: FacetValue, b: FacetValue) => number = byCount
  ): FacetValue[] => {
    const counts = new Map<string, number>();
    for (const entry of entries)
      for (const value of pick(entry)) if (value) counts.set(value, (counts.get(value) ?? 0) + 1);
    return [...counts.entries()]
      .map(([value, count]) => ({ value, label: label(value), count }))
      .sort(order);
  };

  return [
    // Tasks are listed by number, not by size: a reader looks for "Task 43" where
    // Task 43 should be. FacetGroup still picks the most-populated ones to show
    // when the list is collapsed.
    {
      name: 'task',
      legend: 'IEA Wind Task',
      values: tally((e) => tasksOf(e.pkg), taskShort, byTaskNumber),
    },
    {
      name: 'kind',
      legend: 'Kind',
      values: tally((e) => [resourceKindOf(e.pkg) ?? ''], (v) => RESOURCE_KIND_LABELS[v] ?? v),
    },
    // The specific value below `kind` (ADR-0040). A separate facet rather than a
    // nested one: Pagefind filters are flat, and the two are genuinely
    // independent questions — "all the reports" and "the Recommended Practices"
    // are both things a reader asks for.
    {
      name: 'type',
      legend: 'Type',
      values: tally((e) => [resourceTypeOf(e.pkg) ?? ''], typeLabel),
    },
    { name: 'year', legend: 'Year', values: tally((e) => [yearOf(e.pkg)], (v) => v) },
    {
      name: 'licence',
      legend: 'Licence',
      values: tally((e) => [e.pkg.license_id], (v) => licenseTitleOf({ license_id: v } as never)),
    },
    {
      name: 'source',
      legend: 'Source',
      values: tally((e) => sourceSystems(e), sourceLabel),
    },
    {
      name: 'institution',
      legend: 'Institution',
      values: tally((e) => [e.pkg.owner_org ?? ''], (v) => organizationTitle(v) ?? v),
    },
    {
      name: 'availability',
      legend: 'Availability',
      values: tally((e) => [availabilityOf(e.pkg)], (v) => ACCESS_LABELS[v] ?? v),
    },
  ].filter((facet) => facet.values.length > 0);
}

const byCount = (a: FacetValue, b: FacetValue): number =>
  b.count - a.count || a.label.localeCompare(b.label);

const natural = new Intl.Collator('en', { numeric: true });

/**
 * Natural order on the short label ("Task 9" < "Task 25/63" < "Task 66"), never
 * on the group name, which is not guaranteed to carry the number. Anything that
 * is not a "Task N" label sorts after the Tasks.
 */
export const byTaskNumber = (a: FacetValue, b: FacetValue): number => {
  const aTask = /^Task \d/.test(a.label);
  const bTask = /^Task \d/.test(b.label);
  if (aTask !== bTask) return aTask ? -1 : 1;
  return natural.compare(a.label, b.label);
};

function sourceSystems(entry: CatalogueEntry): string[] {
  const raw = (entry.pkg.extras ?? []).find((e) => e.key === 'source_systems')?.value;
  if (raw) {
    try {
      return JSON.parse(raw) as string[];
    } catch {
      /* fall through to the single-system extra */
    }
  }
  const single = extra(entry.pkg, 'source_system');
  return single ? [single] : [];
}
