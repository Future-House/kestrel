import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import {
  Artifact,
  parseWithDrift,
  Run,
  type Artifact as ArtifactT,
  type Run as RunT,
} from '@/data';

const dir = join(import.meta.dirname, 'fixtures');

/** Fresh copies of the committed fixtures (built from a real synthetic-fixture run). */
export function rawRun(): Record<string, unknown> {
  return JSON.parse(readFileSync(join(dir, 'run.json'), 'utf8')) as Record<string, unknown>;
}
export function rawArtifact(): Record<string, unknown> {
  return JSON.parse(readFileSync(join(dir, 'artifact.v2.json'), 'utf8')) as Record<string, unknown>;
}
export function fixtureRun(): RunT {
  return parseWithDrift(Run, rawRun(), { what: 'run.json' }).value;
}
export function fixtureArtifact(): ArtifactT {
  return parseWithDrift(Artifact, rawArtifact(), { what: 'artifact' }).value;
}
