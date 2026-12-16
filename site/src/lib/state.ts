/**
 * `data/state/last-run.json` — the heartbeat the harvest writes on every run
 * (ADR-0029), and the only reason anyone finds out the catalogue has gone
 * quiet. Plan §3.3.3: "Nobody checks a CI dashboard for a dormant project; a
 * stale banner on the front page is seen by whoever next visits."
 *
 * Past 45 days the banner is a warning (fixture r-08). It doubles as honest
 * provenance: this is when the catalogue last looked.
 *
 * It also names each source a run had read and the latest could not, with the
 * date a run last read it, and each source read in part (#40): iea-wind.org
 * went unread for seven weeks in 2026, and this file was the only place that
 * said so.
 */
import { readFileSync, existsSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { repoRoot } from '../repo-root.mjs';

export const STALE_AFTER_DAYS = 45;

/** How completely a run read one source — terms in `vocabulary.yaml` (#40). */
export const READ_STATES = ['read-in-full', 'read-in-part', 'not-read'] as const;
export type ReadState = (typeof READ_STATES)[number];

/** One source's entry in the run report (`harvest.adapters.base.SourceResult`). */
export interface SourceReport {
  enabled?: boolean;
  reachable?: boolean;
  implemented?: boolean;
  seen?: number;
  changed?: number;
  /** Absent from a report written before #40; see `readState`. */
  read?: ReadState | null;
  /** What the run could not read from a source it reached. */
  unread?: string[];
  [key: string]: unknown;
}

export interface LastRun {
  ok?: boolean;
  started_at?: string;
  finished_at?: string;
  harvest_version?: string;
  max_records?: number;
  events_appended?: number;
  pending_extraction?: number;
  unreachable_sources?: string[];
  dropped_dois?: string[];
  unmapped_licenses?: { identity_key?: string; name?: string; license_raw?: string }[];
  notices?: Record<string, unknown>[];
  cache?: { hits?: number; misses?: number; hit_rate?: number };
  /** Per-host pacing and its counts (x-27); see `sources.yaml -> hosts`. */
  hosts?: Record<string, Record<string, unknown>>;
  records?: { total?: number; written?: number; unchanged?: number; pruned?: number };
  sources?: Record<string, SourceReport>;
  /** `{source: when a run last read it}`; a source no run has read is absent (#40). */
  last_read?: Record<string, string>;
  /** The GitHub Actions run that wrote the report, when one did. */
  run_url?: string | null;
}

/** How the latest run read one source, and when a run last read it. */
export interface SourceStatus {
  source: string;
  read: ReadState;
  /** When a run last read it. Absent when none has, or when the report cannot say. */
  lastRead?: string;
  /** True when the report keeps the dates and no run has read it. */
  neverRead: boolean;
}

export interface Freshness {
  lastRun?: LastRun;
  finishedAt?: string;
  /** UTC calendar days from `finishedAt` to now: the date `formatDate` prints. */
  ageDays?: number;
  stale: boolean;
  /**
   * True when `now` is the build's own clock. The site is rebuilt only after a
   * harvest, so the reader's browser counts the days again (FreshnessBanner);
   * false for a fixture rendered at the moment it names.
   */
  live: boolean;
  pending: number;
  /** The sources to name, in order: see `unreadSources`. */
  unread: SourceStatus[];
  /**
   * True when a source a run had read could not be read this time, so the
   * catalogue is falling behind on it. A source never read is not in `unread`,
   * so it does not count: a warning that is always on is one nobody reads.
   */
  lapsed: boolean;
  /** The Actions run that wrote the report, when it records one (the About page links it). */
  runUrl?: string;
  /** True when there is no run report at all — a fresh checkout, not a stale one. */
  neverRun: boolean;
}

export function readLastRun(): LastRun | undefined {
  const path = join(repoRoot, 'data', 'state', 'last-run.json');
  if (!existsSync(path)) return undefined;
  try {
    return JSON.parse(readFileSync(path, 'utf8')) as LastRun;
  } catch {
    return undefined;
  }
}

/**
 * How completely the run read one source; `undefined` for a source
 * `sources.yaml` disables, which it did not ask. The harvest says so in `read`
 * (`harvest.runreport.read_state`); a report written before that is read the
 * same way from `reachable`, and cannot know about a source read in part.
 */
export function readState(source: SourceReport): ReadState | undefined {
  if (source.enabled === false) return undefined;
  if (source.read) return source.read;
  return source.implemented === false || source.reachable === false ? 'not-read' : 'read-in-full';
}

/**
 * Every source the run asked, in the report's order. `last_read` gives the
 * dates (#40); a report written before it can still say that its own run read
 * a source, but not when an unread one was last read.
 */
export function sourceStatuses(lastRun: LastRun): SourceStatus[] {
  const dates = lastRun.last_read;
  return Object.entries(lastRun.sources ?? {}).flatMap(([source, report]) => {
    const read = readState(report);
    if (read === undefined) return [];
    const lastRead = dates
      ? dates[source]
      : read !== 'not-read' && lastRun.ok !== false
        ? lastRun.finished_at
        : undefined;
    return [{ source, read, lastRead, neverRead: !!dates && !dates[source] }];
  });
}

/**
 * The sources the home page names: each a run had read and the latest could
 * not, longest unread first, then each read in part. A source no run has read
 * is not news, and naming it would put the Wind Data Hub on every page view for
 * good; the About page's status table says "never". Nor is one the report gives
 * no date for, which only a report written before #40 does.
 */
export function unreadSources(lastRun: LastRun): SourceStatus[] {
  return sourceStatuses(lastRun)
    .filter(
      (status) =>
        status.read === 'read-in-part' ||
        (status.read === 'not-read' && status.lastRead !== undefined)
    )
    .sort(
      (a, b) =>
        Number(a.read === 'read-in-part') - Number(b.read === 'read-in-part') ||
        (a.lastRead ?? '').localeCompare(b.lastRead ?? '') ||
        a.source.localeCompare(b.source)
    );
}

/** Days since the epoch, by the UTC calendar. */
const utcDay = (date: Date) => Math.floor(date.getTime() / 86_400_000);

/** Freshness derived from a run report; `now` is injectable so the gallery can
 *  render the stale state from fixture r-08 without waiting 45 days. */
export function freshness(lastRun = readLastRun(), now?: Date): Freshness {
  const live = now === undefined;
  if (!lastRun?.finished_at)
    return { lastRun, stale: false, live, pending: 0, unread: [], lapsed: false, neverRun: true };
  const ageDays = utcDay(now ?? new Date()) - utcDay(new Date(lastRun.finished_at));
  const unread = unreadSources(lastRun);
  return {
    lastRun,
    finishedAt: lastRun.finished_at,
    ageDays,
    stale: ageDays >= STALE_AFTER_DAYS,
    live,
    pending: lastRun.pending_extraction ?? 0,
    unread,
    lapsed: unread.some((entry) => entry.read === 'not-read'),
    runUrl: lastRun.run_url ?? undefined,
    neverRun: false,
  };
}

/**
 * `data/state/link-check.json` — what `harvest linkcheck` last found.
 *
 * Link rot is the failure mode a catalogue exists to fight, so the result is
 * rendered on the record it belongs to rather than left in a state file nobody
 * opens (product-e2e-05, harvest/report_schema.py LinkCheck). Absent or unreadable means
 * "not checked", never "fine".
 */
export interface DeadLink {
  url: string;
  status_code?: number | null;
  reason?: string;
  checked_at?: string;
}

export interface LinkCheck {
  started_at?: string;
  finished_at?: string;
  checked?: number;
  dead?: DeadLink[];
  dead_by_record?: Record<string, string[]>;
  unreachable_hosts?: string[];
}

export function readLinkCheck(): LinkCheck | undefined {
  const path = join(repoRoot, 'data', 'state', 'link-check.json');
  if (!existsSync(path)) return undefined;
  try {
    return JSON.parse(readFileSync(path, 'utf8')) as LinkCheck;
  } catch {
    return undefined;
  }
}

/** The dead links recorded against one record slug, with what came back. */
export function deadLinksFor(name: string, check = readLinkCheck()): DeadLink[] {
  const urls = check?.dead_by_record?.[name] ?? [];
  if (urls.length === 0) return [];
  const byUrl = new Map((check?.dead ?? []).map((link) => [link.url, link]));
  return urls.map((url) => byUrl.get(url) ?? { url });
}

/** The event log for one record, if `data/events/` has been populated. */
export function readEvents(slug: string): Record<string, unknown>[] {
  const path = join(repoRoot, 'data', 'events', `${slug}.jsonl`);
  if (!existsSync(path)) return [];
  return readFileSync(path, 'utf8')
    .split('\n')
    .filter((line) => line.trim())
    .map((line) => {
      try {
        return JSON.parse(line) as Record<string, unknown>;
      } catch {
        return { event_type: 'unreadable', observed_at: '', note: line.slice(0, 80) };
      }
    });
}

/** A rendering fixture from `data/fixtures/rendering/ui/` (r-07, r-08). */
export function uiFixture<T>(id: string): T {
  return JSON.parse(
    readFileSync(join(repoRoot, 'data', 'fixtures', 'rendering', 'ui', `${id}.json`), 'utf8')
  ) as T;
}

export function hasRecords(): boolean {
  const dir = join(repoRoot, 'data', 'records');
  return existsSync(dir) && readdirSync(dir).some((f) => f.endsWith('.json'));
}
