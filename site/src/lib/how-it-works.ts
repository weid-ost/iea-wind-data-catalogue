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

export const HOW_IT_WORKS: Step[] = [
  {
    name: 'Find',
    line: [
      'The Task pages, Zenodo communities, GitHub organisations and searches that ',
      { text: 'list IEA Wind work', href: about('def-listed-by') },
      '.',
    ],
  },
  {
    name: 'Describe',
    line: [
      "Each work's ",
      { text: 'description', href: about('def-described-by') },
      ' comes from its ',
      { text: 'DOI registry', href: about('def-doi-registry') },
      ' or the ',
      { text: 'repository', href: about('def-repository') },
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
      { text: 'type', href: about('definitions-type') },
      " for each, in IEA Wind's own words where IEA Wind has listed it.",
    ],
  },
  {
    name: 'Show',
    line: [
      'A page for each, with its ',
      { text: 'availability', href: about('definitions-availability') },
      ' and a link to every place it is ',
      { text: 'published', href: about('def-published-at') },
      '.',
    ],
  },
];
