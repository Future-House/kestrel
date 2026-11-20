import { describe, expect, it } from 'vitest';
import { rawArtifact, rawRun } from '@/test/fixtures';
import { Artifact, ARTIFACT_SCHEMA_VERSIONS, Run, RUN_SCHEMA_VERSIONS } from './schemas';
import { DriftError, parseWithDrift, summarizeUnknownFields } from './validate';

const opts = { what: 'run.json', file: 'x/run.json', expectedVersions: RUN_SCHEMA_VERSIONS };

describe('parseWithDrift', () => {
  it('accepts a real run and artifact', () => {
    const run = parseWithDrift(Run, rawRun(), opts);
    expect(run.unknownFields).toEqual([]);
    const withCache = rawRun();
    (withCache.config as Record<string, unknown>).hf_cache_dir = null;
    expect(parseWithDrift(Run, withCache, opts).unknownFields).toEqual([]);
    expect(run.value.suite.provenance).toBe('synthetic_fixture');
    const art = parseWithDrift(Artifact, rawArtifact(), {
      what: 'artifact',
      expectedVersions: ARTIFACT_SCHEMA_VERSIONS,
    });
    expect(art.value.tasks.length).toBeGreaterThan(0);
  });

  it('strips and reports unknown fields at any depth instead of failing', () => {
    const raw = rawRun();
    raw.new_top = 1;
    (raw.suite as Record<string, unknown>).recipe_hash = 'abc';
    const metrics = raw.metrics as Record<string, Record<string, Record<string, unknown>[]>>;
    const first = Object.values(Object.values(metrics)[0]!)[0]![0]!;
    first.confidence = 0.5;
    const parsed = parseWithDrift(Run, raw, opts);
    expect(parsed.unknownFields).toEqual(
      expect.arrayContaining(['new_top', 'suite.recipe_hash', expect.stringMatching(/confidence$/)])
    );
    expect('new_top' in parsed.value).toBe(false);
  });

  it('fails loudly on an unknown metric status (never guesses)', () => {
    const raw = rawRun();
    const metrics = raw.metrics as Record<string, Record<string, Record<string, unknown>[]>>;
    Object.values(Object.values(metrics)[0]!)[0]![0]!.status = 'skipped';
    expect(() => parseWithDrift(Run, raw, opts)).toThrow(DriftError);
    try {
      parseWithDrift(Run, raw, opts);
    } catch (e) {
      const err = e as DriftError;
      expect(err.issues.join('\n')).toMatch(/metrics\..*\.status/);
      expect(err.opts.file).toBe('x/run.json');
    }
  });

  it('fails on a removed required field', () => {
    const raw = rawRun();
    delete (raw.suite as Record<string, unknown>).provenance;
    expect(() => parseWithDrift(Run, raw, opts)).toThrow(/schema issue/);
  });

  it('rejects unsupported schema versions with the expected list', () => {
    const raw = { ...rawRun(), schema_version: 'kestrel.bench_run/v4' };
    try {
      parseWithDrift(Run, raw, opts);
      expect.unreachable();
    } catch (e) {
      const err = e as DriftError;
      expect(err.opts.foundVersion).toBe('kestrel.bench_run/v4');
      expect(err.opts.expectedVersions).toEqual(RUN_SCHEMA_VERSIONS);
    }
  });
});

describe('summarizeUnknownFields', () => {
  it('collapses array indices and limits output', () => {
    const paths = Array.from({ length: 20 }, (_, i) => `a.${i}.x`).concat(['b']);
    expect(summarizeUnknownFields(paths)).toEqual(['a[].x', 'b']);
    const many = Array.from({ length: 30 }, (_, i) => `f${i}`);
    expect(summarizeUnknownFields(many, 5)).toHaveLength(6);
  });
});
