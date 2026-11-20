/**
 * Parity between the UI's zod schemas and the backend's JSON Schema snapshots
 * (`npm run schema:sync`). A failure here means the backend changed a file shape.
 */
import { describe, expect, it } from 'vitest';
import type { z } from 'zod';
import artifactSchema from './schemas/evaluation_artifact.schema.json';
import variantSetSchema from './schemas/variant_set.schema.json';
import * as S from './schemas';

type JsonSchema = {
  properties?: Record<string, unknown>;
  $defs?: Record<string, { properties?: Record<string, unknown>; enum?: string[] }>;
};

const objectPairs: [string, z.ZodObject, JsonSchema][] = [
  ['EvaluationArtifact', S.Artifact, artifactSchema as JsonSchema],
  ['VariantSet.Variant', S.Variant, (variantSetSchema as JsonSchema).$defs!.Variant!],
];
const artDefs = (artifactSchema as JsonSchema).$defs!;
const vsDefs = (variantSetSchema as JsonSchema).$defs!;
const defPairs: [string, z.ZodObject, JsonSchema][] = [
  ['Construct', S.Construct, artDefs.Construct!],
  ['DataSource', S.DataSource, artDefs.DataSource!],
  ['EvalTask', S.EvalTask, artDefs.EvalTask!],
  ['GenerationRecord', S.GenerationRecord, artDefs.GenerationRecord!],
  ['GeneratorInfo', S.GeneratorInfo, artDefs.GeneratorInfo!],
  ['GraderSpec', S.GraderSpec, artDefs.GraderSpec!],
  ['ManualIntervention', S.ManualIntervention, artDefs.ManualIntervention!],
  ['RecipeRef', S.RecipeRef, artDefs.RecipeRef!],
  ['ReviewRecord', S.ReviewRecord, artDefs.ReviewRecord!],
  ['SelectionProcedure', S.SelectionProcedure, artDefs.SelectionProcedure!],
  ['SourceRef', S.SourceRef, artDefs.SourceRef!],
  ['Transformation', S.Transformation, artDefs.Transformation!],
  ['VariantOperation', S.VariantOperation, vsDefs.VariantOperation!],
  ['ExpectedEffect', S.ExpectedEffect, vsDefs.ExpectedEffect!],
];
const enumPairs: [string, z.ZodEnum, string[]][] = [
  ['GraderKind', S.GraderKind, artDefs.GraderKind!.enum!],
  ['ConstructKind', S.ConstructKind, artDefs.ConstructKind!.enum!],
  ['DataProvenance', S.Provenance, artDefs.DataProvenance!.enum!],
  ['ReviewStatus', S.ReviewStatus, artDefs.ReviewStatus!.enum!],
  ['Split', S.Split, artDefs.Split!.enum!],
  ['Direction', S.Direction, vsDefs.Direction!.enum!],
  ['VariantKind', S.VariantKind, vsDefs.VariantKind!.enum!],
  ['VariantStatus', S.VariantStatus, vsDefs.VariantStatus!.enum!],
  ['OperationAction', S.OperationAction, vsDefs.OperationAction!.enum!],
];

describe('zod schemas match backend JSON Schema snapshots', () => {
  it.each([...objectPairs, ...defPairs])('%s fields', (_name, zod, json) => {
    expect(Object.keys(zod.shape).sort()).toEqual(Object.keys(json.properties ?? {}).sort());
  });
  it.each(enumPairs)('%s values', (_name, zod, values) => {
    expect([...zod.options].sort()).toEqual([...values].sort());
  });
});
