#!/usr/bin/env node
/**
 * Build small, committed test fixtures from a real run (synthetic fixture suite only).
 *   node scripts/make-fixtures.mjs ../.kestrel/runs/ui-demo
 * Keeps one dev and one held-out case, every designer, and one artifact.
 * (Targets kestrel.bench_run/v3; re-run after backend run.json changes.)
 */
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const runDir = process.argv[2];
if (!runDir) throw new Error('usage: make-fixtures.mjs <run dir>');
const CASES = ['dev-expdesign-controls', 'heldout-tooluse-gene'];
const run = JSON.parse(readFileSync(join(runDir, 'run.json'), 'utf8'));
if (run.suite.provenance !== 'synthetic_fixture') throw new Error('only synthetic runs');

const pick = obj => Object.fromEntries(Object.entries(obj).filter(([k]) => CASES.includes(k)));
run.run_id = 'fixture-run';
run.suite.cases = pick(run.suite.cases);
run.config.case_ids = CASES;
run.outcomes = run.outcomes.filter(o => CASES.includes(o.case_id));
run.metrics = pick(run.metrics);
run.detections = pick(run.detections);
run.aggregates = pick(run.aggregates);
run.environment.platform = 'fixture';
if (run.inputs) {
  run.inputs.cases = pick(run.inputs.cases);
}

const out = join(import.meta.dirname, '..', 'src', 'test', 'fixtures');
writeFileSync(join(out, 'run.json'), JSON.stringify(run, null, 1) + '\n');
const art = readFileSync(join(runDir, 'artifacts', CASES[0], 'kestrel-composer-v0.json'), 'utf8');
writeFileSync(join(out, 'artifact.v2.json'), art);
console.log('fixtures written to', out);
