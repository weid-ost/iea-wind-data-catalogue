// The render-safety gate.
//
// Two halves, and both are needed:
//
//   A. **The helpers, exercised.** `src/safety.mjs` is the only thing standing
//      between a hostile upstream string and the deployed page, so this feeds
//      it the attack it was written for — the fixture `rep-09-hostile-markup`,
//      whose title really does contain `</script><img src=x onerror=…>` — and
//      fails if the output could break out. A gate nobody has watched fail is
//      a gate you are guessing about (same reasoning as check-ckan-gate).
//
//   B. **The built output, re-read.** Escaping helps nobody if a template
//      forgets to call it, so `dist/` is checked for what must never appear:
//      a JSON-LD block that does not parse, a `javascript:` href, a script tag
//      inside a record description. Plus the promises the ADRs make about the
//      output — the facets and one classification (ADR-0040 as amended by #57),
//      every dataset typed `Dataset` (ADR-0023's discovery requirement), no
//      invented DCAT licence, no download list on a withdrawn record — and the
//      one the home page makes: a source the harvest could not read is named,
//      and the gallery's status cards say what their fixtures say they do.
//
// Findings: scrape-01, site-01, site-02, site-03, product-e2e-02/site-04,
// product-e2e-04, compliance-03, F7.
import { readdirSync, readFileSync, existsSync, statSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { jsonForHtml, safeHref, safeHtml } from '../src/safety.mjs';
import { DATASET_KINDS, schemaTypeFor } from '../src/schema-types.mjs';
import { repoRoot } from '../src/repo-root.mjs';

const site = join(dirname(fileURLToPath(import.meta.url)), '..');
const dist = join(site, 'dist');
const failures = [];
const fail = (message) => failures.push(message);

const read = (path) => readFileSync(path, 'utf8');
const walk = (dir) =>
  readdirSync(dir).flatMap((entry) => {
    const path = join(dir, entry);
    return statSync(path).isDirectory() ? walk(path) : [path];
  });

// ============================================================ A. the helpers

const HOSTILE_FIXTURE = join(repoRoot, 'data', 'fixtures', 'rendering', 'rep-09-hostile-markup.json');
if (!existsSync(HOSTILE_FIXTURE)) {
  fail(
    'data/fixtures/rendering/rep-09-hostile-markup.json is missing — it is the input this gate ' +
      'exists to prove is neutralised (scrape-01). Never delete it to make the gate pass.'
  );
}

if (existsSync(HOSTILE_FIXTURE)) {
  const fixture = JSON.parse(read(HOSTILE_FIXTURE));
  const record = fixture.record;

  // The fixture must actually carry the attack, or this whole file is theatre.
  if (!record.title.includes('</script>')) {
    fail('rep-09-hostile-markup: the title no longer contains `</script>` — the fixture has been defanged');
  }
  if (!/<script/i.test(record.notes ?? '')) {
    fail('rep-09-hostile-markup: the notes no longer contain a <script> tag — the fixture has been defanged');
  }

  // A.1 — JSON-LD cannot break out of its <script> element.
  const serialised = jsonForHtml({ '@type': 'Dataset', name: record.title, description: record.notes });
  if (/<\/script/i.test(serialised) || serialised.includes('<')) {
    fail('jsonForHtml left a raw `<` in the JSON-LD — a title containing </script> would break out (scrape-01)');
  }
  if (JSON.parse(serialised).name !== record.title) {
    fail('jsonForHtml changed the data it escaped — the JSON-LD no longer says what the record says');
  }

  // A.2 — a description cannot ship script or an event handler.
  const sanitised = safeHtml(record.notes ?? '');
  for (const [pattern, what] of [
    [/<script/i, 'a <script> tag'],
    [/\son[a-z]+\s*=/i, 'an on* event handler'],
    [/javascript:/i, 'a javascript: URL'],
    [/<img/i, 'an <img> tag (outside the allow-list)'],
  ]) {
    if (pattern.test(sanitised)) fail(`safeHtml left ${what} in a harvested description (site-02)`);
  }
  if (!sanitised.includes('<p>')) {
    fail('safeHtml dropped the ordinary markup too — a description is prose and links, and must survive');
  }

  // A.3 — a curator link with a hostile scheme is not linkable.
  const localLinks = JSON.parse(
    (record.extras ?? []).find((extra) => extra.key === 'local_links')?.value ?? '[]'
  );
  if (!localLinks.some((link) => /^\s*javascript:/i.test(link.url))) {
    fail('rep-09-hostile-markup: local_links no longer carries a javascript: URL — the fixture has been defanged');
  }
  for (const link of localLinks) {
    const href = safeHref(link.url);
    if (href !== undefined && !/^(https?|mailto|ftps?):/i.test(href)) {
      fail(`safeHref admitted a link it should have refused: ${link.url} (site-01)`);
    }
  }
}

// Vectors that are not in the fixture but must stay refused.
for (const hostile of [
  'javascript:alert(1)',
  'JaVaScript:alert(1)',
  ' javascript:alert(1)',
  'java\tscript:alert(1)',
  '\u0001javascript:alert(1)',
  'data:text/html,<script>alert(1)</script>',
  'vbscript:msgbox(1)',
  '//evil.example/x',
]) {
  if (safeHref(hostile) !== undefined) fail(`safeHref admitted ${JSON.stringify(hostile)}`);
}
for (const safe of ['https://zenodo.org/records/1', 'mailto:data@example.org', 'ftp://ftp.example.org/x']) {
  if (safeHref(safe) !== safe) fail(`safeHref refused a legitimate link: ${safe}`);
}
if (safeHtml('<a href="java&#115;cript:alert(1)">x</a>').includes('href')) {
  fail('safeHtml kept an entity-encoded javascript: href');
}

// ============================================================ B. the output

if (!existsSync(join(dist, 'index.html'))) {
  console.error('check-render: dist/ is missing — run `npm run build` first.');
  process.exit(1);
}

const htmlFiles = walk(dist).filter((path) => path.endsWith('.html'));
const rel = (path) => relative(dist, path).split('\\').join('/');

// B.1 — every embedded JSON-LD block parses, and contains no raw markup.
const SCRIPT_RE = /<script type="application\/ld\+json">([\s\S]*?)<\/script>/g;
let jsonLdBlocks = 0;
const typesByPage = new Map();
for (const path of htmlFiles) {
  const text = read(path);
  SCRIPT_RE.lastIndex = 0;
  let match;
  while ((match = SCRIPT_RE.exec(text)) !== null) {
    jsonLdBlocks += 1;
    const body = match[1];
    if (/[<>]/.test(body)) {
      fail(`${rel(path)}: JSON-LD contains a raw < or > — it can break out of its <script> element (scrape-01)`);
      continue;
    }
    try {
      const parsed = JSON.parse(body);
      typesByPage.set(rel(path), parsed['@type']);
    } catch (error) {
      fail(`${rel(path)}: JSON-LD does not parse (${error.message})`);
    }
  }
}
if (jsonLdBlocks === 0) fail('no JSON-LD found anywhere in dist/ — record pages must carry it (ADR-0023)');

// B.2 — no hostile href, no script or handler inside a rendered description.
for (const path of htmlFiles) {
  const text = read(path);
  for (const [pattern, what] of [
    [/href\s*=\s*["']?\s*(javascript|data|vbscript|file)\s*:/i, 'a non-linkable URL scheme in an href (site-01)'],
    [/<div class="record__notes[^"]*"[^>]*>(?:(?!<\/div>)[\s\S])*?<script/i, 'a <script> inside a record description (site-02)'],
    [/<div class="record__notes[^"]*"[^>]*>(?:(?!<\/div>)[\s\S])*?\son(?:error|load|click|mouseover)\s*=/i, 'an event handler inside a record description (site-02)'],
  ]) {
    if (pattern.test(text)) fail(`${rel(path)}: ${what}`);
  }
}

// B.3 — the DCAT export: a licence is an IRI or it is absent (site-03).
const catalogPath = join(dist, 'catalog.jsonld');
if (!existsSync(catalogPath)) {
  fail('dist/catalog.jsonld is missing — the DCAT export is what harvesters consume (docs/motivation.md §4)');
} else {
  const raw = read(catalogPath);
  if (/[<>]/.test(raw)) {
    fail('catalog.jsonld contains a raw < or > — escape them as the inline JSON-LD does (scrape-01)');
  }
  const catalogue = JSON.parse(raw);
  for (const dataset of catalogue['dcat:dataset'] ?? []) {
    const licence = dataset['dct:license'];
    if (licence !== undefined && !/^https?:\/\//.test(licence)) {
      fail(
        `catalog.jsonld: ${dataset['@id']} states dct:license "${licence}" — DCAT expects an IRI, ` +
          'so omit it when the licence is unmapped (site-03)'
      );
    }
  }
}

// B.4 — the facets (ADR-0040 §2 as amended by #57), in the built HTML of the
// index (`/`), where the filter sidebar lives. One classification: Type, with
// the kinds as its group headings, and no Kind facet or Kind row beside it.
const EXPECTED_FACETS = ['task', 'type', 'year', 'licence', 'host', 'institution'];
const cataloguePage = join(dist, 'index.html');
if (!existsSync(cataloguePage)) {
  fail('dist/index.html is missing');
} else {
  const rendered = new Set(
    [...read(cataloguePage).matchAll(/data-facet="([a-z-]+)"/g)].map((match) => match[1])
  );
  const missing = EXPECTED_FACETS.filter((facet) => !rendered.has(facet));
  if (missing.length) {
    fail(
      `/ renders ${rendered.size} facets, missing ${missing.join(', ')}. ` +
        'ADR-0040 §2, as amended by #57 and #61, names task, type, year, licence, ' +
        'Published at (host) and institution.'
    );
  }
  const html = read(cataloguePage);
  if (rendered.has('kind')) fail('/ renders a Kind facet beside Type: one classification (#57)');
  const typeFacet = html.match(/data-facet="type"[\s\S]*?<\/fieldset>/)?.[0] ?? '';
  if (!/name="kind"/.test(typeFacet)) fail('the Type facet has no kind headings (#57)');
  // Under its kind's heading a generic type is "Unspecified", and the toggle
  // uses the other facets' words rather than naming kinds nowhere else named.
  if (/class="facet__text"[^>]*>[^<]*\(unspecified\)</.test(typeFacet))
    fail('the Type facet repeats its kind in a generic type ("Report (unspecified)" under Report)');
  if (html.includes('Kinds only')) fail('the Type facet toggle reads "Kinds only", a term the facet uses nowhere else');
  // Published at (#61): every listed record counts once under each of its
  // hosts, so the facet's counts are the records' hosts, tallied.
  const hostsListed = [...html.matchAll(/<li[^>]*\sdata-host="([^"]*)"/g)].map((match) => match[1].split(/\s+/).filter(Boolean));
  const expected = new Map();
  for (const hosts of hostsListed) for (const host of hosts) expected.set(host, (expected.get(host) ?? 0) + 1);
  const shown = new Map(
    [...html.matchAll(/data-facet-count="host:([^"]+)"[^>]*>\s*(\d+)/g)].map((match) => [match[1], Number(match[2])])
  );
  const wrong = [...new Set([...expected.keys(), ...shown.keys()])].filter((host) => expected.get(host) !== shown.get(host));
  if (wrong.length) fail(`the Published at facet's counts differ from the listed records' hosts for ${wrong.join(', ')} (#61)`);
  if (!hostsListed.length) fail('no listed record carries data-host: the Published at facet filters nothing (#61)');
}
const twoRows = htmlFiles.filter((path) => /<dt class="dl__label"[^>]*>Kind<\/dt>/.test(read(path)));
if (twoRows.length) fail(`${twoRows.length} page(s) show a Kind row beside Type, e.g. ${rel(twoRows[0])} (#57)`);
// r-15: a type this build's vocabulary does not define keeps its raw value
// under its stored kind, rather than rendering an empty chip or row.
const galleryHtml = join(dist, 'dev', 'components', 'index.html');
if (existsSync(galleryHtml) && !read(galleryHtml).includes('board-briefing (Report)')) {
  fail('the gallery does not show r-15 as "board-briefing (Report)" (#57)');
}

// B.5 — every record that holds data is typed `Dataset` (compliance-03), and
//        a withdrawn record offers no downloads (product-e2e-04).
const recordsDir = join(repoRoot, 'data', 'records');
const fixturesDir = join(repoRoot, 'data', 'fixtures', 'rendering');
const recordFiles = existsSync(recordsDir)
  ? readdirSync(recordsDir).filter((f) => f.endsWith('.json')).map((f) => join(recordsDir, f))
  : [];
const extraOf = (pkg, key) => (pkg.extras ?? []).find((e) => e.key === key)?.value;
const isWithdrawn = (pkg) =>
  extraOf(pkg, 'lifecycle_state') === 'withdrawn' || extraOf(pkg, 'withdrawn') === 'true';

let datasetsChecked = 0;
for (const path of recordFiles) {
  const pkg = JSON.parse(read(path));
  const page = `record/${pkg.name}/index.html`;
  if (!typesByPage.has(page)) {
    fail(`${page}: no parsed JSON-LD — every record page carries it (ADR-0023)`);
    continue;
  }
  const kind = extraOf(pkg, 'resource_kind') ?? 'dataset';
  const declared = [typesByPage.get(page)].flat();
  if (DATASET_KINDS.includes(kind)) {
    datasetsChecked += 1;
    if (!declared.includes('Dataset')) {
      fail(
        `${page}: resource_kind is "${kind}" but the JSON-LD says @type ${declared.join('+')} — ` +
          'a record that holds data must be typed Dataset or Google Dataset Search cannot index it'
      );
    }
  } else if (!declared.includes(schemaTypeFor(kind))) {
    fail(`${page}: @type ${declared.join('+')} does not match resource_kind "${kind}"`);
  }
}

// The withdrawn case is exercised by the gallery, which renders every fixture's
// record body: a files section is `<uid>-files-heading`, and `uid` is the
// record's slug, so its absence is checkable without parsing the page.
const withdrawnFixtures = existsSync(fixturesDir)
  ? readdirSync(fixturesDir)
      .filter((f) => f.endsWith('.json'))
      .map((f) => JSON.parse(read(join(fixturesDir, f))))
      .filter((fixture) => fixture.fixture_kind === 'record' && isWithdrawn(fixture.record))
  : [];
if (withdrawnFixtures.length === 0) {
  fail('no withdrawn rendering fixture exists — the withdrawn record page is then never rendered anywhere');
}
const allHtml = htmlFiles.map(read).join('\n');
for (const fixture of withdrawnFixtures) {
  const pkg = fixture.record;
  if ((pkg.resources ?? []).length === 0) {
    fail(
      `${fixture.fixture_id}: a withdrawn fixture with no resources cannot prove the files section is ` +
        'suppressed — give it one (product-e2e-04)'
    );
  }
  if (allHtml.includes(`${pkg.name}-files-heading`)) {
    fail(
      `${fixture.fixture_id}: a withdrawn record still renders its "Files" — the runbook says ` +
        'never imply the artifact is downloadable (product-e2e-04)'
    );
  }
}
for (const pkg of recordFiles.map((path) => JSON.parse(read(path)))) {
  if (isWithdrawn(pkg) && allHtml.includes(`${pkg.name}-files-heading`)) {
    fail(`record/${pkg.name}/: withdrawn, but still renders a live file list (product-e2e-04)`);
  }
}

// B.6 — link rot reaches a human (product-e2e-05). The gallery renders the
//        note from fixture r-09; if the fixture's dead URL is not on the page,
//        `data/state/link-check.json` is being written and read by nobody.
const rotFixture = join(repoRoot, 'data', 'fixtures', 'rendering', 'ui', 'r-09-dead-link.json');
if (!existsSync(rotFixture)) {
  fail('data/fixtures/rendering/ui/r-09-dead-link.json is missing — the link-rot note is then rendered nowhere');
} else {
  const { link_check: check } = JSON.parse(read(rotFixture));
  const urls = Object.values(check.dead_by_record ?? {}).flat();
  if (urls.length === 0) {
    fail('r-09-dead-link declares no dead link — the fixture proves nothing');
  }
  const gallery = join(dist, 'dev', 'components', 'index.html');
  const rendered = existsSync(gallery) ? read(gallery) : '';
  for (const url of urls) {
    if (!rendered.includes(url)) {
      fail(`/dev/components/ does not render the dead link ${url} — data/state/link-check.json reaches no reader (product-e2e-05)`);
    }
  }
}

// B.7 — the home page names each source a harvest had read and the latest
//        could not, with the date it was last read, and each source read in
//        part — and no other (#40). iea-wind.org went unread for seven weeks in
//        2026 and no page said so (F7): the home page drew a status card of its
//        own, and the banner that named unread sources was left in the
//        gallery. A source no harvest has read is not news, and would be on
//        every page view for good (the Wind Data Hub): the About page says it.
//        Each name's phrase links to its definition there (ADR-0040).
const statusCard = (html) =>
  new Map(
    [...html.matchAll(/<li[^>]*\bdata-unread="([a-z0-9-]+)"[^>]*>([\s\S]*?)<\/li>/g)].map((match) => [
      match[1],
      match[2],
    ])
  );
// `read` is the harvest's word, and `last_read` its dates; a report written
// before #40 has neither, so nothing in it is named.
const toName = (lastRun) =>
  Object.entries(lastRun.sources ?? {})
    .filter(([name, source]) =>
      source?.read === 'read-in-part' || (source?.read === 'not-read' && lastRun.last_read?.[name])
    )
    .map(([name]) => name);
const checkCard = (where, html, lastRun, expected) => {
  const items = statusCard(html);
  for (const name of expected) {
    const item = items.get(name);
    const lastRead = lastRun.last_read?.[name];
    if (item === undefined) {
      fail(`${where} does not name ${name}, which the latest harvest did not read in full (#40)`);
    } else if (lastRun.sources?.[name]?.read === 'not-read' && !item.includes(`datetime="${lastRead}"`)) {
      fail(`${where} names ${name} without the date a harvest last read it, ${lastRead} (#40)`);
    } else if (!item.includes('/about/#definitions-status"')) {
      fail(`${where} names ${name}, but its phrase does not link to its definition on /about/ (ADR-0040)`);
    }
  }
  for (const name of items.keys()) {
    if (!expected.includes(name)) {
      fail(`${where} names ${name}, which the latest harvest read in full or no harvest has read (#40)`);
    }
  }
  return expected.length;
};
const aboutPage = join(dist, 'about', 'index.html');
if (!existsSync(aboutPage) || !read(aboutPage).includes('id="definitions-status"')) {
  fail('/about/ has no #definitions-status: the status card links each phrase to it (ADR-0040)');
}
const lastRunPath = join(repoRoot, 'data', 'state', 'last-run.json');
let unreadNamed = 0;
if (existsSync(lastRunPath) && existsSync(cataloguePage)) {
  const lastRun = JSON.parse(read(lastRunPath));
  unreadNamed = checkCard('/', read(cataloguePage), lastRun, toName(lastRun));
}

// B.8 — the gallery's status cards say what each fixture says they say: the
//        sources named (`expected_named`), and the age line, which is there
//        only past 45 days (`expected_age`, r-08). An age under that is a
//        number beside the date that says it already. The fixtures are rendered
//        at their own `now`; the live card's age is the reader's clock's.
const galleryPage = join(dist, 'dev', 'components', 'index.html');
const cards = new Map(
  [...(existsSync(galleryPage) ? read(galleryPage) : '').matchAll(
    /<figure[^>]*\bdata-fixture="([^"]+)"[^>]*>([\s\S]*?)<\/figure>/g
  )].map((match) => [match[1], match[2]])
);
for (const id of [
  'r-08-stale-banner',
  'r-10-every-source-read',
  'r-11-source-not-read',
  'r-12-source-never-read',
  'r-13-source-read-in-part',
]) {
  const fixture = JSON.parse(read(join(repoRoot, 'data', 'fixtures', 'rendering', 'ui', `${id}.json`)));
  const card = cards.get(id);
  if (card === undefined) {
    fail(`/dev/components/ does not render the status card for ${id}`);
    continue;
  }
  if (fixture.expected_named) checkCard(`/dev/components/ (${id})`, card, fixture.last_run, fixture.expected_named);
  const age = /<p class="freshness__age[^"]*"[^>]*>([^<]*)<\/p>/.exec(card)?.[1].trim() ?? '';
  if (age !== (fixture.expected_age ?? '')) {
    fail(`/dev/components/ (${id}): the age line says "${age}", not "${fixture.expected_age ?? ''}"`);
  }
}

// B.9 — a Zenodo deposit is one record (#52). Each version DOI a record holds
//        stands on its page as a value exactly once — under Version DOIs, not
//        again as a related identifier — and none of them has a page of its own. A
//        value is an element whose whole text is the DOI: a source key or a
//        history note that mentions one is not showing it. The gallery renders
//        r-14's forty-eight, which must all be there.
const ZENODO_DOI = /^10\.(?:5281|5072)\/zenodo\.\d+$/i;
const slugOf = (doi) => `doi-${doi.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '')}`;
let versionsChecked = 0;
for (const pkg of recordFiles.map((path) => JSON.parse(read(path)))) {
  let versions = [];
  try {
    versions = JSON.parse(extraOf(pkg, 'alias_dois') ?? '[]');
  } catch {
    fail(`record/${pkg.name}/: alias_dois is not a JSON list`);
  }
  if (versions.length === 0) continue;
  const path = join(dist, 'record', pkg.name, 'index.html');
  if (!existsSync(path)) continue;
  const page = read(path);
  for (const version of versions) {
    versionsChecked += 1;
    const escaped = version.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const shown = page.match(new RegExp(`>\\s*${escaped}\\s*<`, 'gi'))?.length ?? 0;
    if (shown !== 1) {
      fail(`record/${pkg.name}/: the version DOI ${version} appears ${shown} times on the page, not once (#52)`);
    }
    // Another repository's version whose concept only dedupe could tell (its own
    // record names none, and its concept's was not read beside it, x-41) may be a
    // merged-away record of its own until the migration folds it (ADR-0042, #63);
    // a Zenodo version never is.
    if (ZENODO_DOI.test(version) && existsSync(join(dist, 'record', slugOf(version)))) {
      fail(`record/${slugOf(version)}/ exists: the version DOI ${version} is ${pkg.name}'s, not a record (#52)`);
    }
  }
}
const manyVersions = join(fixturesDir, 'r-14-many-versions.json');
if (!existsSync(manyVersions)) {
  fail('data/fixtures/rendering/r-14-many-versions.json is missing — a folded Version DOIs row is then rendered nowhere');
} else {
  const pkg = JSON.parse(read(manyVersions)).record;
  const gallery = join(dist, 'dev', 'components', 'index.html');
  const rendered = existsSync(gallery) ? read(gallery) : '';
  for (const version of JSON.parse(extraOf(pkg, 'alias_dois') ?? '[]')) {
    if (!rendered.includes(version)) {
      fail(`/dev/components/ does not render r-14's version DOI ${version}`);
    }
  }
}

// B.10 — the two sides of a merge name each other once (ADR-0042). A merged-away
//         record's "Listed as" row names the record listed, by its DOI, as a
//         link to its page here, and that record's "Also catalogued as" row
//         names it back. Neither DOI is shown again, as a related identifier,
//         and the link the merge wrote to the other's landing page is not
//         listed beside the source badges.
const allRecords = recordFiles.map((path) => JSON.parse(read(path)));
const byKey = new Map(allRecords.map((pkg) => [extraOf(pkg, 'identity_key'), pkg]));
const literally = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
let mergesChecked = 0;
for (const pkg of allRecords) {
  if (extraOf(pkg, 'suppressed') !== 'true' || !extraOf(pkg, 'merged_into')) continue;
  // The record listed, following a chain as the page does (mergedTarget).
  let target;
  const seen = new Set();
  for (let key = extraOf(pkg, 'merged_into'); key && !seen.has(key) && byKey.has(key); ) {
    seen.add(key);
    target = byKey.get(key);
    key = extraOf(target, 'merged_into');
  }
  if (!target) continue;
  mergesChecked += 1;
  for (const [here, other, row, mergeLink] of [
    [pkg, target, 'Listed as', `Catalogued as ${extraOf(pkg, 'merged_into')}`],
    [target, pkg, 'Also catalogued as', `Also catalogued as ${extraOf(pkg, 'identity_key')}`],
  ]) {
    const path = join(dist, 'record', here.name, 'index.html');
    if (!existsSync(path)) {
      fail(`record/${here.name}/ was not built, so its "${row}" row is nowhere`);
      continue;
    }
    const page = read(path);
    const doi = extraOf(other, 'doi');
    if (doi) {
      const shown = page.match(new RegExp(`>\\s*${literally(doi)}\\s*<`, 'gi'))?.length ?? 0;
      const linked = new RegExp(
        `<a[^>]*href="[^"]*/record/${literally(other.name)}/"[^>]*>\\s*${literally(doi)}\\s*</a>`,
        'i'
      );
      if (shown !== 1 || !linked.test(page)) {
        fail(
          `record/${here.name}/: ${doi} appears ${shown} times; it should stand once, in the "${row}" row, ` +
            `linked to record/${other.name}/ (ADR-0042)`
        );
      }
    }
    if (new RegExp(`>\\s*${literally(mergeLink)}\\s*<`).test(page)) {
      fail(`record/${here.name}/: "${mergeLink}" is listed again beside the source badges`);
    }
  }
}

// B.11 — each origin is said once (#60). A section names the origin most of
// its values share beside its heading; a value whose origin is that one shows
// no label of its own, and an AI-inferred value is always marked where it
// stands (ADR-0028). "Why it's here" holds the reasons only: the routes that
// do not count stand in Technical details, and a claim under a Task's chip
// does not name that Task again (ADR-0043 §3 as amended).
const SECTION_PREFIX = 'Origin of the values below, unless one names its own: ';
const noteText = (note) =>
  note
    .replace(/<span class="visually-hidden">[^<]*<\/span>/g, '')
    .replace(/<[^>]+>/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
let sectionsChecked = 0;
for (const path of htmlFiles.filter((file) => /(^|\/)record\/[^/]+\/index\.html$/.test(rel(file)))) {
  const page = read(path);
  for (const [, section] of page.matchAll(/<section aria-labelledby="[^"]*-(?:what|why)-heading"[^>]*>([\s\S]*?)<\/section>/g)) {
    const notes = [...section.matchAll(/<details class="origin__note"[^>]*>([\s\S]*?)<\/details>/g)].map((match) => match[1]);
    const own = notes.find((note) => note.includes(SECTION_PREFIX));
    if (!own) continue;
    sectionsChecked += 1;
    if (/>AI-inferred</.test(own.split('</summary>')[0])) {
      fail(`${rel(path)}: a section's origin is AI-inferred — each inferred value must carry its own label (ADR-0028)`);
    }
    const repeated = notes.filter((note) => note !== own && noteText(note) === noteText(own));
    if (repeated.length) {
      fail(`${rel(path)}: ${repeated.length} value(s) repeat their section's origin, "${noteText(own).slice(0, 60)}…" (#60)`);
    }
  }
  const why = page.match(/<section aria-labelledby="[^"]*-why-heading"[^>]*>([\s\S]*?)<\/section>/)?.[1] ?? '';
  if (/<dt class="dl__label"[^>]*>Not counted<\/dt>/.test(why)) {
    fail(`${rel(path)}: "Not counted" stands under "Why it's here" — a route that does not count is not a reason`);
  }
  if (/>(?:In|On) the Task [\d/]+ |>Its [^<]+ names? Task [\d/]+</.test(why)) {
    fail(`${rel(path)}: a claim under a Task's chip names that Task again`);
  }
}
if (!sectionsChecked) fail('no record page states a section origin — the origins are repeated on every value (#60)');

// B.12 — Not included (#39). The page lists every record the catalogue does
//         not, and no other: each out-of-scope record (inclusion_basis `none`)
//         and each suppressed one, with its routes and reason. The GitHub
//         topic route's records are there under that route, by rule. The yield
//         table's last row is the catalogue's own count, and each unlisted
//         record's page links back here.
let unlistedChecked = 0;
const notIncludedPath = join(dist, 'not-included', 'index.html');
if (recordFiles.length && !existsSync(notIncludedPath)) {
  fail('not-included/ was not built (#39)');
} else if (recordFiles.length) {
  const page = read(notIncludedPath);
  // A route reads as words under a Route heading: no "Found by" before it and
  // no "which no longer counts" after it, which its tag says (#39).
  for (const phrase of ['Found by the ', 'which no longer counts']) {
    if (page.includes(phrase)) fail(`not-included/ names a route with "${phrase.trim()}" (#39)`);
  }
  const listedOnPage = new Map();
  // Attribute values may hold a `>` (data-text is the record's own words).
  const ROW_RE = /<li\b(?=(?:[^>"]|"[^"]*")*\bdata-reason=")((?:[^>"]|"[^"]*")*)>[\s\S]*?\/record\/([^/"]+)\//g;
  for (const match of page.matchAll(ROW_RE)) {
    const attr = (name) => (match[1].match(new RegExp(`\\bdata-${name}="([^"]*)"`)) ?? [])[1] ?? '';
    listedOnPage.set(match[2], { reason: attr('reason').split(' '), route: attr('route').split(' ') });
  }
  const unlisted = allRecords.filter(
    (pkg) => extraOf(pkg, 'suppressed') === 'true' || extraOf(pkg, 'inclusion_basis') === 'none'
  );
  for (const pkg of unlisted) {
    unlistedChecked += 1;
    const row = listedOnPage.get(pkg.name);
    if (!row || !row.reason.filter(Boolean).length) {
      fail(`not-included/ does not list ${pkg.name} with a reason (#39)`);
      continue;
    }
    const claims = JSON.parse(extraOf(pkg, 'claims') ?? '[]');
    if (claims.some((claim) => claim.route && !row.route.filter(Boolean).length)) {
      fail(`not-included/ lists ${pkg.name} with no route, though its claims name one`);
    }
    if (claims.some((claim) => claim.system === 'github' && claim.route === 'topic:wind-energy') &&
        extraOf(pkg, 'inclusion_basis') === 'none' &&
        !(row.route.includes('github-topic-wind-energy') && row.reason.includes('out-of-scope'))) {
      fail(`not-included/ lists ${pkg.name} without the GitHub topic route and the out-of-scope reason`);
    }
    const own = join(dist, 'record', pkg.name, 'index.html');
    if (existsSync(own) && !/href="[^"]*\/not-included\/[^"]*"/.test(read(own))) {
      fail(`record/${pkg.name}/ is not listed and does not link to not-included/ (#39)`);
    }
  }
  if (listedOnPage.size !== unlisted.length) {
    fail(`not-included/ lists ${listedOnPage.size} records; ${unlisted.length} are not listed (#39)`);
  }
  const total = (name) => Number((page.match(new RegExp(`data-yield-total="${name}"[^>]*>(\\d+)<`)) ?? [])[1]);
  const listed = allRecords.length - unlisted.length;
  if (total('found') !== allRecords.length || total('listed') !== listed || total('not-listed') !== unlisted.length) {
    fail(
      `not-included/: the yield table's totals (${total('found')}, ${total('listed')}, ${total('not-listed')}) ` +
        `are not the catalogue's (${allRecords.length}, ${listed}, ${unlisted.length})`
    );
  }
}

// ============================================================ verdict

if (failures.length) {
  console.error(`check-render: FAIL — ${failures.length} problem(s)`);
  for (const failure of failures) console.error(`  - ${failure}`);
  process.exit(1);
}
console.log(
  `check-render: OK — ${jsonLdBlocks} JSON-LD block(s) parse and cannot break out, ` +
    `${datasetsChecked} dataset(s) typed Dataset, ${EXPECTED_FACETS.length} facets rendered, ` +
    `${unreadNamed} source(s) not read in full named on /, ` +
    `${versionsChecked} version DOI(s) shown once on their record's page, ` +
    `${mergesChecked} merge(s) named once from each side, ` +
    `${sectionsChecked} section origin(s) said once, ` +
    `${unlistedChecked} record(s) not listed each on not-included/ with route and reason, no unlinkable href`
);
