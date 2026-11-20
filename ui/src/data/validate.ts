import type { z } from 'zod';

/** A file or API payload did not match what this UI understands. Never rendered as blank. */
export class DriftError extends Error {
  readonly kind = 'drift' as const;
  constructor(
    readonly what: string,
    readonly issues: string[],
    readonly opts: {
      file?: string;
      foundVersion?: string | null;
      expectedVersions?: readonly string[];
      /** 'ui': this UI's schemas rejected it; 'api': the backend's validation did. */
      detectedBy: 'ui' | 'api';
    }
  ) {
    super(`${what}: ${issues.length} schema issue(s)`);
    this.name = 'DriftError';
  }
}

export interface Parsed<T> {
  value: T;
  /** Dotted paths of fields this UI does not know (stripped before rendering). */
  unknownFields: string[];
}

type Path = readonly PropertyKey[];

function fmtPath(path: Path): string {
  return path.length ? path.map(String).join('.') : '<root>';
}

function getAt(root: unknown, path: Path): unknown {
  let cur: unknown = root;
  for (const key of path) {
    if (cur === null || typeof cur !== 'object') return undefined;
    cur = (cur as Record<PropertyKey, unknown>)[key];
  }
  return cur;
}

/**
 * Parse `data` with a strict schema. Unknown keys are stripped (and reported) so additive
 * backend changes still render; any other mismatch throws a DriftError listing every issue.
 */
export function parseWithDrift<S extends z.ZodType>(
  schema: S,
  data: unknown,
  ctx: { what: string; file?: string; expectedVersions?: readonly string[] }
): Parsed<z.infer<S>> {
  const found =
    data !== null && typeof data === 'object' && 'schema_version' in data
      ? String((data as { schema_version: unknown }).schema_version)
      : undefined;
  if (ctx.expectedVersions && found !== undefined && !ctx.expectedVersions.includes(found)) {
    throw new DriftError(
      ctx.what,
      [`schema_version ${found} is not supported (expected ${ctx.expectedVersions.join(', ')})`],
      {
        file: ctx.file,
        foundVersion: found,
        expectedVersions: ctx.expectedVersions,
        detectedBy: 'ui',
      }
    );
  }
  const unknownFields: string[] = [];
  let current: unknown = data;
  let cloned = false;
  // Each pass strips one nesting level of unknown keys; strict nested objects report inner
  // unknown keys only once their parent parses, so a few passes are needed at most.
  for (let pass = 0; pass < 8; pass++) {
    const result = schema.safeParse(current);
    if (result.success) return { value: result.data, unknownFields };
    const issues = result.error.issues;
    const unknown = issues.filter(i => i.code === 'unrecognized_keys');
    const other = issues.filter(i => i.code !== 'unrecognized_keys');
    if (other.length > 0 || unknown.length === 0) {
      throw new DriftError(
        ctx.what,
        other.map(i => `${fmtPath(i.path)}: ${i.message}`),
        {
          file: ctx.file,
          foundVersion: found ?? null,
          expectedVersions: ctx.expectedVersions,
          detectedBy: 'ui',
        }
      );
    }
    if (!cloned) {
      current = structuredClone(current);
      cloned = true;
    }
    for (const issue of unknown) {
      const target = getAt(current, issue.path);
      if (target === null || typeof target !== 'object') continue;
      for (const key of issue.keys) {
        delete (target as Record<string, unknown>)[key];
        unknownFields.push(fmtPath([...issue.path, key]));
      }
    }
  }
  throw new DriftError(ctx.what, ['too many nested unknown fields'], { detectedBy: 'ui' });
}

/** Collapse `metrics.case-a.des-a.3.foo` style paths into a short, deduplicated list. */
export function summarizeUnknownFields(paths: string[], limit = 12): string[] {
  const generic = paths.map(p => p.replace(/\.\d+(?=\.|$)/g, '[]'));
  const uniq = [...new Set(generic)];
  return uniq.length > limit
    ? [...uniq.slice(0, limit), `… and ${uniq.length - limit} more`]
    : uniq;
}
