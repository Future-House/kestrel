#!/usr/bin/env node
/**
 * Snapshot the backend's JSON Schemas (`kestrel schema <kind>`) into src/data/schemas/.
 * The zod schemas in src/data/schemas.ts are checked against these snapshots by
 * src/data/schemas.parity.test.ts, so backend drift fails a UI test instead of a screen.
 *
 *   KESTREL_BIN=../.venv/bin/kestrel npm run schema:sync
 */
import { execFileSync } from 'node:child_process';
import { writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const UI = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const BIN = process.env.KESTREL_BIN ?? join(UI, '..', '.venv', 'bin', 'kestrel');
// File shapes (artifact, variant-set, agent-spec) and the wire protocols kestrel.chat/v1
// (chat-events) and kestrel.api_events/v1 (api-events).
const KINDS = {
  artifact: 'evaluation_artifact',
  'variant-set': 'variant_set',
  'agent-spec': 'agent_spec',
  'chat-events': 'chat_events',
  'api-events': 'api_events',
};

for (const [kind, name] of Object.entries(KINDS)) {
  const out = execFileSync(BIN, ['schema', kind], { encoding: 'utf8' });
  const schema = JSON.parse(out);
  writeFileSync(
    join(UI, 'src', 'data', 'schemas', `${name}.schema.json`),
    JSON.stringify(schema, null, 2) + '\n'
  );
  console.log(`wrote ${name}.schema.json (${Object.keys(schema.$defs ?? {}).length} defs)`);
}
