/** Small wording helpers the concepts share. Concepts only (/dev/provenance). */
import type { How, Model, Place } from './model';

export const sentence = (text?: string): string | undefined =>
  text ? text.charAt(0).toUpperCase() + text.slice(1) : undefined;

export const english = (values: string[]): string =>
  values.length <= 1 ? values.join('') : `${values.slice(0, -1).join(', ')} and ${values.at(-1)}`;

/** A label as it reads mid-sentence: "version DOIs", but "DOI" and "Task 43". */
export const lower = (label: string): string => (/^(DOI|Task|IEA)/.test(label) ? label : label.charAt(0).toLowerCase() + label.slice(1));

/** Evidence texts as one clause: "In its Zenodo community and on its publications page". */
export const clause = (texts: string[]): string =>
  sentence(english(texts.map((text, index) => (index ? text.charAt(0).toLowerCase() + text.slice(1) : text)))) ?? '';

/** How a value is known, as a tag reads it. */
export const howWord = (how: How): string =>
  how === 'rule' ? 'inferred by rule' : how === 'ai' ? 'inferred by AI' : how === 'curator' ? 'curator' : 'stated';

/** What a place gave, as a phrase: "the title, authors, DOI and licence". */
export const gaveText = (place: Place): string => `the ${english(place.gave)}`;

/** The places other than the primary one that a reader can open. */
export const otherLinked = (model: Model): Place[] =>
  model.places.filter((place) => place.url && place.id !== model.primary);

/** A place's name mid-sentence: "a curator's annotation", but "Zenodo record 18424146". */
export const inSentence = (label: string): string => (/^(A|The) /.test(label) ? label.charAt(0).toLowerCase() + label.slice(1) : label);

/** A place's name in running prose, with its article: "the Crossref DOI record",
 *  "Task 43's Zenodo community", "a curator's annotation". */
export const prose = (label: string): string =>
  /^(A|The) /.test(label) ? label.charAt(0).toLowerCase() + label.slice(1) : /'s /.test(label) ? label : `the ${label}`;
