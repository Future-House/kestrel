/** Exercise MySTRA's public directive and transform, without acquiring a site theme. */
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const root = resolve(process.argv[2]);
const { default: plugin } = await import(pathToFileURL(resolve(root, 'mystra.mjs')));
process.chdir(root);
const markdown = await readFile('index.md', 'utf8');
const record = JSON.parse(await readFile('astra.yaml', 'utf8'));
const directive = plugin.directives.find(({ name }) => name === 'astra');
const paths = [...markdown.matchAll(/^:::\{astra\} (findings\.\w+)$/gm)].map((match) => match[1]);
assert.deepEqual([...paths].sort(), Object.keys(record.findings).sort().map((key) => 'findings.' + key));
const tree = {
  type: 'root',
  children: paths.flatMap((arg) => directive.run({ arg, options: {}, body: '' })),
};
const file = {
  path: resolve('index.md'),
  data: {},
  message(message) { throw Error(message); },
};
await plugin.transforms[0].plugin()(tree, file);

const cards = tree.children.filter((node) => node.data?.astra?.kind === 'finding');
assert.deepEqual(cards.map((card) => card.data.astra.ref), paths);
for (const card of cards) {
  const finding = record.findings[card.data.astra.id];
  const serialized = JSON.stringify(card);
  assert.ok(serialized.includes(finding.claim), card.data.astra.ref);
  for (const evidence of finding.evidence) {
    assert.ok(serialized.includes(evidence.artifact.split('#')[0]), evidence.artifact);
    if (evidence.quote) assert.ok(serialized.includes(evidence.quote.exact), evidence.artifact);
  }
}
console.log(JSON.stringify(cards, null, 2));
