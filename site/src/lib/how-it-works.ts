/**
 * The catalogue's process in the reader's words, for About's step diagram:
 * find → describe → decide → classify → show. docs/architecture.md holds the
 * same flow as mermaid, against the code; change both together.
 */
import { withBase } from './url';

/** A run of a step's line: text, or text linking to the definition it uses. */
export interface StepPart {
  text: string;
  href?: string;
}
export interface Step {
  name: string;
  line: (string | StepPart)[];
}

const about = (anchor: string) => withBase(`/about/#${anchor}`);
const definition = (anchor: string) => withBase(`/definitions/#${anchor}`);

export const HOW_IT_WORKS: Step[] = [
  {
    name: 'Find',
    line: [
      'The Task pages, Zenodo communities, GitHub organisations and searches that ',
      { text: 'list IEA Wind work', href: definition('def-listed-by') },
      '.',
    ],
  },
  {
    name: 'Describe',
    line: [
      "Each work's ",
      { text: 'description', href: definition('def-described-by') },
      ' comes from its ',
      { text: 'DOI registry', href: definition('def-doi-registry') },
      ' or the ',
      { text: 'repository', href: definition('def-repository') },
      ' that holds it.',
    ],
  },
  {
    name: 'Decide',
    line: [
      'A work is listed if it is ',
      { text: 'attributed to IEA Wind', href: about('inclusion') },
      ', or cites or is cited by one that is.',
    ],
  },
  {
    name: 'Classify',
    line: [
      'One ',
      { text: 'type', href: definition('type') },
      " for each, in IEA Wind's own words where IEA Wind has listed it.",
    ],
  },
  {
    name: 'Show',
    line: [
      'A page for each, with its ',
      { text: 'availability', href: definition('availability') },
      ' and a link to every place it is ',
      { text: 'published', href: definition('def-published-at') },
      '.',
    ],
  },
];
