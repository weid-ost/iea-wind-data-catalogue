/**
 * Facet values, computed at build time from the record set so the filter list
 * exists in the built HTML. The search island recounts them as filters change,
 * from the `data-*` attributes it puts on each listed record under the same
 * names.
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
  ACCESS_LABELS,
} from './record';
import { kindLabel, typeLabel, typeEntry } from './vocabulary';
import { organizationTitle, taskShort } from './registers';

export interface FacetValue {
  value: string;
  label: string;
  count: number;
  /** A kind's types, in a grouped facet. Checking the kind checks them all. */
  values?: FacetValue[];
  /** A generic type's full label, when `label` is its short one under its kind. */
  fullLabel?: string;
  /** A kind that lists no types: the one type its box stands for. */
  alias?: string;
}

export interface Facet {
  name: string;
  legend: string;
  values: FacetValue[];
  /** In a grouped facet, the query parameter the group headings set (`kind`). */
  groupName?: string;
  /** A record can carry several values (its Tasks, its sources). */
  multi?: boolean;
}

/**
 * The catalogue's facets: Task, Type (grouped by kind), year, licence, source,
 * institution and availability (ADR-0040 §2, as amended by #57).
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
      multi: true,
      values: tally((e) => tasksOf(e.pkg), taskShort, byTaskNumber),
    },
    // One classification (#57): each kind heads its types, and checking it
    // checks them all, so "every report" and "the Recommended Practices" are
    // asked in the same list.
    { name: 'type', legend: 'Type', groupName: 'kind', values: typesByKind(entries) },
    { name: 'year', legend: 'Year', values: tally((e) => [yearOf(e.pkg)], (v) => v) },
    {
      name: 'licence',
      legend: 'Licence',
      values: tally((e) => [e.pkg.license_id], (v) => licenseTitleOf({ license_id: v } as never)),
    },
    {
      name: 'source',
      legend: 'Source',
      multi: true,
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

/**
 * Kinds, each with the types under it, both largest first. Whatever types the
 * records carry are grouped, so a type added to `vocabulary.yaml` needs no
 * change here. A kind with one type that every record of the kind carries
 * ("Dataset", "Software" when all of it is research software) lists no types:
 * the heading selects the same records. Under its kind's heading, a generic
 * type is labelled by its `short_label` ("Unspecified"), not "Report
 * (unspecified)" again.
 */
export function typesByKind(entries: CatalogueEntry[]): FacetValue[] {
  const kinds = new Map<string, { count: number; types: Map<string, number> }>();
  for (const entry of entries) {
    const kind = resourceKindOf(entry.pkg);
    if (!kind) continue;
    const group = kinds.get(kind) ?? { count: 0, types: new Map<string, number>() };
    group.count += 1;
    const type = resourceTypeOf(entry.pkg);
    if (type) group.types.set(type, (group.types.get(type) ?? 0) + 1);
    kinds.set(kind, group);
  }
  return [...kinds.entries()]
    .map(([kind, group]) => {
      const label = kindLabel(kind);
      const types = [...group.types.entries()]
        .map(([value, count]) => {
          const short = typeEntry(value)?.short_label;
          return short
            ? { value, label: short, fullLabel: typeLabel(value), count }
            : { value, label: typeLabel(value), count };
        })
        .sort(byCount);
      if (types.length === 1 && types[0].count === group.count)
        return { value: kind, label, count: group.count, values: [], alias: types[0].value };
      return { value: kind, label, count: group.count, values: types };
    })
    .sort(byCount);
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
