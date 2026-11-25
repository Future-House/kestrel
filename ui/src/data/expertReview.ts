import { z } from 'zod';

export const reviewPath = (runId: string) => `/api/runs/${encodeURIComponent(runId)}/expert-review`;
export type ReviewMode = 'lite' | 'verbose';

const counts = z.record(z.string(), z.number());
export const ReviewPreview = z.object({
  reviewer: z.string(), review_date: z.string(), rubric_status: z.string(),
  counts, confirmation: z.string().optional(),
  item_comments: z.record(z.string(), z.string()).optional(),
  errors: z.array(z.string()), changed_items: z.array(z.string()), added_items: z.number(),
  rows: z.array(z.object({
    item: z.string(), criterion: z.string(), status: z.string(), raw_score: z.string().nullable(),
    comment: z.string().nullable(), errors: z.array(z.string()),
    item_id: z.string().optional(), evidence_sha256: z.string().optional(),
  })),
});
export const NativePreview = ReviewPreview.omit({ reviewer: true, review_date: true });
export const SavedReview = z.object({ submission_id: z.string() });
export const ItemEntries = z.array(SavedReview.extend({
  comment: z.string().nullable(),
  rubric: z.object({ study_id: z.string(), rubric_version: z.string() }).optional(),
  rows: z.array(z.object({
    criterion: z.string(), status: z.string(), raw_score: z.string().nullable(), comment: z.string().nullable(),
  })),
}));
export const ApprovedRubrics = z.array(z.object({ study_id: z.string(), version: z.string() }));
export const BrowserReview = z.object({
  review_id: z.string(),
  rubric: z.object({
    study_id: z.string(), version: z.string(), status: z.enum(['draft', 'approved']),
    approved_by: z.string().nullable(),
    criteria: z.array(z.object({
      id: z.string(), instructions: z.string(), scale: z.record(z.string(), z.string()),
      scale_type: z.string(), allow_missing: z.boolean(), allow_not_applicable: z.boolean(),
    })),
  }),
  items: z.array(z.object({
    id: z.string(), kind: z.string(), source: z.string().optional(),
    notes: z.array(z.string()), preview: z.string(), truncated: z.boolean(),
    artifacts: z.array(z.object({ id: z.number(), label: z.string(), available: z.boolean() })),
  })),
});

export type Preview = z.infer<typeof ReviewPreview>;
export type NativePreviewData = z.infer<typeof NativePreview>;
export type BrowserEvidence = z.infer<typeof BrowserReview>;
