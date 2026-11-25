import { useState, type ReactNode } from 'react';
import { Button } from '@feathers/components/button';
import type { NativePreviewData, Preview } from '@/data/expertReview';

const pageSize = 20;

export function ReviewPreview({ title, preview, children, showEvidenceIds = false, commentOnly = false }: {
  title: string;
  preview: Preview | NativePreviewData;
  children?: ReactNode;
  showEvidenceIds?: boolean;
  commentOnly?: boolean;
}) {
  const [page, setPage] = useState(0);
  return (
    <section aria-label={title} className="max-h-80 shrink-0 space-y-2 overflow-auto rounded border p-2 text-sm">
      <h2 className="font-semibold">{title}</h2>
      {!commentOnly && <>
        <p>{'reviewer' in preview && `${preview.reviewer} · ${preview.review_date} · `}
          {preview.rubric_status === 'draft' ? 'Draft rubric' : 'Approved rubric'}</p>
        <p>{Object.entries(preview.counts).map(([status, count]) => `${status}: ${count}`).join(', ')}</p>
      </>}
      {preview.errors.length > 0 && <p role="alert">{preview.errors.join(' ')}</p>}
      {!!(preview.changed_items.length || preview.added_items) && (
        <p>Changed or removed: {preview.changed_items.join(', ') || 'none'}. Added: {preview.added_items}.</p>
      )}
      {!commentOnly && <table className="w-full table-fixed text-left">
        <thead><tr><th>Item</th><th>Criterion</th><th>Response</th><th>Comment and errors</th></tr></thead>
        <tbody className="break-words">
          {preview.rows.slice(page * pageSize, (page + 1) * pageSize).map(row => (
            <tr key={`${row.item}:${row.criterion}`}>
              <td>{row.item}{showEvidenceIds && <details>
                <summary>Evidence revision</summary>
                <div>Item ID: {row.item_id}</div>
                <div>Evidence SHA-256: {row.evidence_sha256}</div>
              </details>}</td><td>{row.criterion}</td>
              <td>{row.status}{row.raw_score != null && `: ${row.raw_score}`}</td>
              <td>{[row.comment, ...row.errors].filter(Boolean).join(' · ')}</td>
            </tr>
          ))}
        </tbody>
      </table>}
      {!commentOnly && preview.rows.length > pageSize && <div className="flex items-center gap-2">
        <Button size="sm" variant="outline" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</Button>
        <span>Page {page + 1} of {Math.ceil(preview.rows.length / pageSize)}</span>
        <Button size="sm" variant="outline" disabled={(page + 1) * pageSize >= preview.rows.length}
          onClick={() => setPage(page + 1)}>Next</Button>
      </div>}
      {preview.item_comments && <div>
        <h3 className="font-semibold">Evidence comments</h3>
        <dl className="space-y-1">
          {Object.entries(preview.item_comments).map(([item, comment]) => (
            <div key={item} className="whitespace-pre-wrap break-words">
              <dt className="font-medium">{item}</dt><dd>{comment}</dd>
            </div>
          ))}
        </dl>
      </div>}
      {children}
    </section>
  );
}
