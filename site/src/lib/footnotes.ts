/**
 * A record page's notes: each source the catalogue read, once, numbered, then
 * a note for each value a rule, a model or a curator supplied, and for each
 * value a curator annotated. Every value cites its notes, and each citation
 * carries the integrity of the value it stands beside:
 *
 * - `stated`: the record that describes the work states it, or a listing
 *   places the work in a Task (green);
 * - `secondary`: another source states it, or a curator set it (blue);
 * - `rule`: a rule in the harvest inferred it (blue);
 * - `ai`: a model inferred it (violet, reserved for AI by ADR-0028);
 * - `uncertain`: a model inferred it with less than LOW_CONFIDENCE (amber);
 * - `conflict`: sources disagree (red). The catalogue does not record
 *   disagreements yet, so nothing produces it.
 */
import { formatDate, type CuratorNote } from './record';
import { placeOf, prose, type Evidence, type How, type Model, type Place } from './provenance';

export type Integrity = 'stated' | 'secondary' | 'rule' | 'ai' | 'uncertain' | 'conflict';

/** Below this, a model's value is low certainty. */
export const LOW_CONFIDENCE = 0.5;

/** The integrities in the order a key lists them, with the key's words. */
export const INTEGRITY: { integrity: Integrity; words: string; glyph: string }[] = [
  { integrity: 'stated', words: 'Stated by its source', glyph: '■' },
  { integrity: 'secondary', words: 'From a secondary source, or inferred by rule', glyph: '●' },
  { integrity: 'ai', words: 'Inferred by AI', glyph: '◆' },
  { integrity: 'uncertain', words: 'Low certainty', glyph: '▲' },
  { integrity: 'conflict', words: 'Sources disagree', glyph: '✕' },
];

/** A rule's value is marked as a secondary source's is: blue, a circle. */
const keyOf = (integrity: Integrity): Integrity => (integrity === 'rule' ? 'secondary' : integrity);

/** The mark a value's row carries: the key's line for its integrity. */
export type Mark = (typeof INTEGRITY)[number];

/**
 * A row's mark, from the notes its value cites: "sources disagree" whenever
 * one note says so, otherwise the best-supported of them. A value two notes
 * support is as sound as the sounder note.
 */
export function markOf(refs: Ref[]): Mark | undefined {
  if (!refs.length) return undefined;
  const order: Integrity[] = ['conflict', 'stated', 'secondary', 'ai', 'uncertain'];
  const integrities = new Set(refs.map((ref) => keyOf(ref.integrity)));
  const best = order.find((integrity) => integrities.has(integrity));
  return INTEGRITY.find((line) => line.integrity === best);
}

export interface Ref {
  n: number;
  integrity: Integrity;
}

/** A piece of a note: words, a link, or a citation of another note. */
export type Part = { text: string } | { text: string; link: string } | { ref: Ref };

export interface Note {
  n: number;
  integrity: Integrity;
  /** The note in words, as its citation's tooltip reads it. */
  text: string;
  /** The note as its line reads it. */
  parts: Part[];
}

const percent = (confidence?: number) => (confidence === undefined ? '' : `, ${Math.round(confidence * 100)}% confident`);
const sameUrl = (a: string, b: string) =>
  a.replace(/^https?:\/\//, '').replace(/\/+$/, '') === b.replace(/^https?:\/\//, '').replace(/\/+$/, '');
const dedupe = (refs: Ref[]) => [...new Map(refs.map((ref) => [ref.n, ref])).values()].sort((a, b) => a.n - b.n);
/** "inferred by rule: named in its title" reads "inferred by rule, named in its title". */
const tidy = (text: string) => text.replace(/inferred by rule ?: /, 'inferred by rule, ');

export function buildNotes(model: Model) {
  const sources = model.places.filter((place) => place.role === 'describes' || place.role === 'lists');
  const ofPlace = (place: Place): Integrity => (place.id === model.primary || place.role === 'lists' ? 'stated' : 'secondary');
  const numberOf = new Map(sources.map((place, index) => [place.id, index + 1]));
  const refOf = (place: Place): Ref => ({ n: numberOf.get(place.id)!, integrity: ofPlace(place) });
  const annotation = model.annotation;

  const notes: Note[] = sources.map((place, index) => {
    const read = place.read ? `, read ${place.read}.` : '.';
    return {
      n: index + 1,
      integrity: ofPlace(place),
      text: `${place.label}${read}`,
      parts: [place.url ? { text: place.label, link: place.url } : { text: place.label }, { text: read }],
    };
  });

  /** "… then pinned by a curator.": the words "a curator" link the annotation. */
  const withCurator = (text: string): Part[] => {
    const at = text.indexOf('a curator');
    if (at < 0 || !annotation) return [{ text }];
    return [{ text: text.slice(0, at) }, { text: 'a curator', link: annotation }, { text: text.slice(at + 'a curator'.length) }];
  };

  const note = (integrity: Integrity, text: string, parts: Part[] = [{ text }]): Ref => {
    const n = notes.length + 1;
    notes.push({ n, integrity, text: tidy(text), parts: parts.map((part) => ('ref' in part || 'link' in part ? part : { text: tidy(part.text) })) });
    return { n, integrity };
  };

  /** A note for a value a model read from a page: it cites the page, which the sources link. */
  const aiNote = (integrity: Integrity, label: string, places: string[], tail: string): Ref => {
    const page = places.map((id) => placeOf(model, id)).find((place): place is Place => Boolean(place && numberOf.has(place.id)));
    const lead = `${label}: inferred by AI${page ? ` from ${prose(page.label)}` : ''}`;
    return note(integrity, `${lead}${tail}`, [{ text: page ? `${lead} ` : lead }, ...(page ? [{ ref: refOf(page) }] : []), ...withCurator(tail)]);
  };

  /** The citations for one value: its sources if stated, else a note saying how it was inferred. */
  const refsOf = (label: string, how: How, places: string[], reason?: string, confidence?: number): Ref[] => {
    if (how === 'stated') {
      return dedupe(
        places
          .map((id) => placeOf(model, id))
          .filter((place): place is Place => Boolean(place && numberOf.has(place.id)))
          .map(refOf)
      );
    }
    if (how === 'rule') {
      return [note('rule', reason === 'because no source states it' ? `${label}: no source states it.` : `${label}: inferred by rule${reason ? ` ${reason}` : ''}.`)];
    }
    if (how === 'ai') {
      return [aiNote(confidence !== undefined && confidence < LOW_CONFIDENCE ? 'uncertain' : 'ai', label, places, `${percent(confidence)}.`)];
    }
    // A curator: a model's value they pinned, or a value they set.
    if (confidence !== undefined || places.some((id) => placeOf(model, id)?.role === 'model')) {
      return [aiNote('secondary', label, places, `${percent(confidence)}, then pinned by a curator.`)];
    }
    return [note('secondary', `${label}: set by a curator.`, withCurator(`${label}: set by a curator.`))];
  };

  /** The citations for evidence that places the work: a listing is a source; anything else is a note. */
  const evidenceRefs = (label: string, evidence: Evidence[]): Ref[] =>
    dedupe(
      evidence.flatMap((e) => {
        const place = e.place ? placeOf(model, e.place) : undefined;
        if (place && numberOf.has(place.id) && e.how === 'stated') return [refOf(place)];
        const reason = e.how === 'rule' ? `: ${e.text.charAt(0).toLowerCase()}${e.text.slice(1)}` : undefined;
        return refsOf(label, e.how, e.place ? [e.place] : [], reason, e.confidence);
      })
    );

  const title = refsOf('Title', model.titleHow, model.titlePlaces, undefined, model.titleConfidence);
  const summary = model.summary ? refsOf('Summary', model.summaryHow, model.summaryPlaces, model.summaryReason, model.summaryConfidence) : [];
  const rows = model.rows.map((row) => {
    // Another home that is also a source the notes link: name it, and cite the note.
    if (row.key === 'published_at' && row.items) {
      const cited: Ref[] = [];
      const items = row.items.map((item) => {
        const place = item.url ? sources.find((source) => source.url && sameUrl(source.url, item.url!)) : undefined;
        if (!place) return item;
        cited.push(refOf(place));
        return { text: item.text };
      });
      return { ...row, items, refs: cited.length ? dedupe(cited) : refsOf(row.label, row.how, row.places, row.reason, row.confidence) };
    }
    const refs = refsOf(row.label, row.how, row.places, row.reason, row.confidence);
    // A statement that says more than who made it ("OSTI serves its full
    // text", "Zenodo writes it “BSD-3-Clause”") is a note of its own, citing
    // the source that made it.
    const source = row.places.map((id) => placeOf(model, id)).find((place): place is Place => Boolean(place && numberOf.has(place.id)));
    if (row.how === 'stated' && row.detail && source) {
      const lead = `${row.label}: ${row.detail}`;
      refs.push(note(ofPlace(source), `${lead}.`, [{ text: `${lead} ` }, { ref: refOf(source) }, { text: '.' }]));
    }
    return { ...row, refs };
  });
  const tasks = model.placements.map((placement) => ({ ...placement, refs: evidenceRefs(placement.label, placement.evidence) }));
  // A work in no Task is here for another reason, which its row gives.
  const grounds = tasks.length ? [] : model.grounds.map((ground) => ({ ...ground, refs: evidenceRefs('Included because', [ground]) }));

  // A curator's note on a value is a note of its own, cited beside the value;
  // a note on the record as a whole, or on a value the page does not show,
  // stands on its own under the values.
  const onRecord: CuratorNote[] = [];
  for (const entry of model.curatorNotes) {
    const row = rows.find((candidate) => candidate.key === entry.field);
    const refs = entry.field === 'title' ? title : entry.field === 'notes' ? summary : row?.refs;
    if (!refs) {
      onRecord.push(entry);
      continue;
    }
    const label = entry.field === 'title' ? 'Title' : entry.field === 'notes' ? 'Summary' : row!.label;
    const date = entry.added_at ? `, ${formatDate(entry.added_at)}` : '';
    const text = `${label}: a curator notes “${entry.note}”${date}.`;
    refs.push(note('secondary', text, withCurator(text)));
  }

  const used = new Set(notes.map((entry) => keyOf(entry.integrity)));
  return {
    notes,
    title,
    summary,
    rows,
    tasks,
    grounds,
    /** A curator's notes on the record as a whole. */
    curatorNotes: onRecord,
    /** The key's lines: only the integrities this record shows. */
    key: INTEGRITY.filter((line) => used.has(line.integrity)),
    /** A note's words, for its citation's tooltip. */
    textOf: (n: number) => notes.find((entry) => entry.n === n)?.text ?? '',
    /** A source's citation, for a place named elsewhere on the page. */
    refOfPlace: (id: string): Ref | undefined => {
      const place = placeOf(model, id);
      return place && numberOf.has(place.id) ? refOf(place) : undefined;
    },
  };
}
