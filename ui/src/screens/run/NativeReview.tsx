import { useEffect, useState, type ReactNode } from 'react';
import { Button } from '@feathers/components/button';
import { ChevronRight } from '@feathers/icons';
import { useResource, type Resource } from '@/app/useResource';
import { getJson } from '@/data/api';
import {
  ApprovedRubrics, BrowserReview, ItemEntries, NativePreview, SavedReview,
  reviewPath, type BrowserEvidence, type NativePreviewData, type ReviewMode,
} from '@/data/expertReview';
import { post } from '@/data/workspaceApi';
import { ReviewPreview } from './ReviewPreview';

const inputStyle = 'w-full rounded border bg-background p-1.5';
const errorText = (error: unknown) => error instanceof Error ? error.message : String(error);

function localDate() {
  const today = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${today.getFullYear()}-${pad(today.getMonth() + 1)}-${pad(today.getDate())}`;
}

type Draft = { scores?: Record<string, string>; comment?: string };
type ReviewBody = {
  review_id: string;
  review_date: string;
  item_comments: Record<string, string>;
  rows: { item: string; criterion: string; score: string | null }[];
};
const preferredEvidence: Record<string, string> = {
  task: 'Task trace',
  message: 'Trace message',
  execution: 'Trajectory',
  session: 'Trajectory',
};

export function NativeReview({
  runId, mode, importRevision, traceSelection, frame, onError,
}: {
  runId: string;
  mode: ReviewMode;
  importRevision: number;
  traceSelection?: { kind: string; sources: ReadonlySet<string>; contextSources: ReadonlySet<string> };
  frame?: (content: ReactNode) => ReactNode;
  onError?: (error: unknown | null) => void;
}) {
  const lite = mode === 'lite';
  const path = `${reviewPath(runId)}/native`;
  const [options, setOptions] = useState({ rubric: '', selection: '', revision: 0 });
  const [selected, setSelected] = useState('');
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [pending, setPending] = useState<{ item: string; body: ReviewBody; preview: NativePreviewData }>();
  const [busy, setBusy] = useState(false);
  const [childError, setChildError] = useState<unknown>(null);
  const [notice, setNotice] = useState<{ item: string; text: string }>();
  const [revision, setRevision] = useState(0);
  const [rubrics] = useResource(`${path}:${mode}`, async signal => lite
    ? ApprovedRubrics.parse(await getJson(`${path}/rubrics`, 'approved rubrics', signal)) : []);
  const [review, retry] = useResource(`${path}:${mode}:${options.revision}`, async () => BrowserReview.parse(
    await post(`${path}/open`, 'open browser review', {
      mode,
      ...(options.rubric && { rubric: JSON.parse(options.rubric) }),
      ...(options.selection.trim() && { selection: JSON.parse(options.selection) }),
    }),
  ));
  const error = childError ?? (review.status === 'error' ? review.error : null);
  useEffect(() => { onError?.(error); }, [onError, error]);

  const data = review.status === 'ok' ? review.data : undefined;
  const items = data?.items ?? [];
  const matches = traceSelection ? items.filter(item => item.source && traceSelection.sources.has(item.source)) : [];
  const primary = matches.find(item => item.kind === preferredEvidence[traceSelection?.kind ?? '']);
  const item = lite ? items.find(item => item.id === selected) ?? items[0] : primary ?? matches[0];
  const position = item ? items.indexOf(item) : -1;
  const relatedEvidence = data && items.filter(related => related !== item && (
    (matches.includes(related) && related.kind !== 'Final output')
    || (related.source && traceSelection?.contextSources.has(related.source))
  )).map(related => <details key={related.id} className="rounded border p-2">
    <summary>{related.kind}{!item && ' (context)'}</summary>
    <Evidence item={related} url={`${path}/${data.review_id}/evidence/${related.id}`} onError={setChildError} />
  </details>);
  const draft = item ? drafts[item.id] : undefined;
  const preview = item && pending?.item === item.id ? pending.preview : undefined;

  function reopen(rubric = options.rubric, selection = options.selection) {
    setOptions(current => ({ rubric, selection, revision: current.revision + 1 }));
    setSelected('');
    setDrafts({});
    setPending(undefined);
    setChildError(null);
    setNotice(undefined);
  }

  function updateDraft(id: string, update: (draft: Draft) => Draft) {
    setDrafts(current => ({ ...current, [id]: update(current[id] ?? {}) }));
    setPending(undefined);
    setChildError(null);
    setNotice(undefined);
  }

  async function action(fn: () => Promise<void>) {
    setBusy(true);
    setChildError(null);
    try {
      await fn();
    } catch (err) {
      setChildError(err);
    } finally {
      setBusy(false);
    }
  }

  const rubricOptions = <RubricOptions key={options.revision} options={options} current={data?.rubric}
    rubrics={rubrics} onOpen={reopen} />;
  const content = (
    <section aria-label={`${lite ? 'Lite' : 'Verbose'} browser review`} className="min-w-0 space-y-3 text-sm">
      {review.status === 'loading' && <p role="status">Opening review evidence…</p>}
      {!onError && error != null && <p role="alert">{errorText(error)}</p>}
      {review.status === 'error' && <Button size="sm" variant="outline" onClick={retry}>Retry opening review</Button>}
      {data && !item && <>
        <p>{lite ? 'No reviewable evidence was recorded.' : 'No reviewable evidence matches this trace record.'}</p>
        {relatedEvidence}
      </>}
      {lite && !item && review.status !== 'loading' && rubricOptions}
      {data && item && <article aria-label={lite ? 'Evidence card' : undefined} className={lite ? 'space-y-3 rounded border p-3' : 'space-y-3'}>
        {lite && <header className="flex flex-wrap items-center justify-between gap-2">
          <div aria-live="polite">
            <h2 className="font-semibold">{item.kind}</h2>
            <p className="text-muted-foreground">{item.id} · Evidence {position + 1} of {items.length}</p>
          </div>
          <div role="group" aria-label="Evidence navigation" className="flex gap-1">
            <Button size="icon" variant="outline" aria-label="Previous evidence" title="Previous evidence"
              disabled={busy || position <= 0} onClick={() => setSelected(items[position - 1]!.id)}>
              <ChevronRight className="rotate-180" aria-hidden />
            </Button>
            <Button size="icon" variant="outline" aria-label="Next evidence" title="Next evidence"
              disabled={busy || position + 1 >= items.length} onClick={() => setSelected(items[position + 1]!.id)}>
              <ChevronRight aria-hidden />
            </Button>
          </div>
        </header>}
        <Evidence key={item.id} item={item} url={`${path}/${data.review_id}/evidence/${item.id}`} onError={setChildError} />
        {relatedEvidence}
        <SavedEntries key={`${data.review_id}/${item.id}`} lite={lite}
          url={`${path}/${data.review_id}/entries/${item.id}`} revision={`${revision}:${importRevision}`} />
        <fieldset disabled={busy} className="space-y-3">
          {lite && <div aria-label="Scoring" role="group" className="space-y-2">
            {rubricOptions}
            {data.rubric.criteria.map(c => {
              const score = draft?.scores?.[c.id] ?? '';
              const setScore = (value: string) =>
                updateDraft(item.id, d => ({ ...d, scores: { ...d.scores, [c.id]: value } }));
              const scoreId = `${data.review_id}-${item.id}-${c.id}-score`;
              return <fieldset key={c.id} className="space-y-1 rounded border p-2">
                <legend className="font-semibold">{c.id} ({c.scale_type})</legend>
                <p className="whitespace-pre-wrap">{c.instructions}</p>
                <div className="flex flex-wrap items-end gap-2">
                  <label className="min-w-0 flex-1 basis-56">Score
                    <select id={scoreId} className={inputStyle} value={score} onChange={e => setScore(e.target.value)}>
                      <option value="" disabled hidden>Select a score</option>
                      {Object.entries(c.scale).map(([code, meaning]) => (
                        <option key={code} value={code}>{code} — {meaning}</option>
                      ))}
                      {(c.allow_missing || c.allow_not_applicable) && <optgroup label="Exceptions">
                        {c.allow_missing && <option value="missing">Evidence missing or insufficient</option>}
                        {c.allow_not_applicable && <option value="not_applicable">Criterion does not apply</option>}
                      </optgroup>}
                    </select>
                  </label>
                  {score && <Button size="sm" variant="ghost" onClick={() => {
                    setScore('');
                    document.getElementById(scoreId)?.focus();
                  }}>Clear score</Button>}
                </div>
              </fieldset>;
            })}
          </div>}
          <label className="block">{lite ? 'Evidence comment' : 'New comment'}
            <textarea className={inputStyle} maxLength={16000} value={draft?.comment ?? ''}
              onChange={e => { const comment = e.target.value; updateDraft(item.id, d => ({ ...d, comment })); }} />
          </label>
          <Button size="sm" disabled={!draft?.comment?.trim() && !Object.values(draft?.scores ?? {}).some(Boolean)}
            onClick={() => action(async () => {
              setPending(undefined);
              const body: ReviewBody = {
                review_id: data.review_id,
                review_date: localDate(),
                item_comments: draft?.comment?.trim() ? { [item.id]: draft.comment } : {},
                rows: lite ? data.rubric.criteria.map(c => ({
                  item: item.id, criterion: c.id, score: draft?.scores?.[c.id] || null,
                })) : [],
              };
              const validated = NativePreview.parse(await post(`${path}/preview`, 'review validation', body));
              setPending({ item: item.id, body, preview: validated });
            })}>{lite ? 'Preview review' : 'Preview comment'}</Button>
        </fieldset>
        {notice?.item === item.id && <p role="status">{notice.text}</p>}
        {preview && <ReviewPreview key={`preview:${item.id}`} title={lite ? 'Review validation preview' : 'Comment preview'}
          preview={preview} showEvidenceIds={lite} commentOnly={!lite}>
          {lite && <p>Blank, omitted, and invalid responses are saved as shown and do not count as valid scores.</p>}
          <Button size="sm" disabled={busy || !preview.confirmation} onClick={() => action(async () => {
            const saved = SavedReview.parse(await post(`${path}/confirm`, 'save review', {
              ...pending!.body, confirmation: preview.confirmation,
            }));
            updateDraft(item.id, () => ({}));
            setNotice({ item: item.id, text: `Submission ${saved.submission_id} saved.` });
            setRevision(n => n + 1);
          })}>{lite ? 'Save review' : 'Save comment'}</Button>
        </ReviewPreview>}
      </article>}
      {(preview?.changed_items.length || preview?.added_items || (error && /Source evidence changed/.test(errorText(error))))
        ? <Button size="sm" variant="outline" disabled={busy} onClick={() => reopen()}>Open new review</Button> : null}
    </section>
  );
  return frame ? frame(content) : content;
}

function RubricOptions({ options, current, rubrics, onOpen }: {
  options: { rubric: string; selection: string };
  current?: BrowserEvidence['rubric'];
  rubrics: Resource<ReturnType<typeof ApprovedRubrics.parse>>;
  onOpen: (rubric: string, selection: string) => void;
}) {
  const [rubric, setRubric] = useState(options.rubric);
  const [selection, setSelection] = useState(options.selection);
  return <details className="rounded border p-2">
    <summary>{!current ? 'Rubric and evidence selection' : current.status === 'draft'
      ? 'Built-in draft rubric' : `Approved rubric · ${current.study_id} / ${current.version}`}</summary>
    <div className="mt-2 space-y-2">
      <label className="block">Study rubric
        <select className={inputStyle} value={rubric} onChange={e => setRubric(e.target.value)}>
          <option value="">Built-in draft</option>
          {rubrics.status === 'ok' && rubrics.data.map(({ study_id, version }) => {
            const key = JSON.stringify([study_id, version]);
            return <option key={key} value={key}>{study_id} / {version} (approved)</option>;
          })}
        </select>
      </label>
      {rubrics.status === 'error' && <p role="alert">{errorText(rubrics.error)}</p>}
      <label className="block">Evidence selection JSON (optional)
        <textarea className={inputStyle} rows={3} value={selection} onChange={e => setSelection(e.target.value)} />
      </label>
      <p>Opening a new review clears unsaved responses in this view.</p>
      <Button size="sm" variant="outline" onClick={() => onOpen(rubric, selection)}>Open new review</Button>
    </div>
  </details>;
}

function SavedEntries({ url, lite, revision }: { url: string; lite: boolean; revision: string }) {
  const [entries] = useResource(`${url}:${revision}`, async signal =>
    ItemEntries.parse(await getJson(url, 'saved human entries', signal)));
  if (entries.status === 'error') return <p role="alert">{errorText(entries.error)}</p>;
  if (entries.status === 'loading') return <p role="status">Loading saved {lite ? 'reviews' : 'comments'}…</p>;
  return <details className="rounded border p-2">
    <summary>{lite ? 'Reviews' : 'Comments'} ({entries.data.length})</summary>
    {entries.data.length > 0 && <ol className="mt-2 space-y-2">
      {entries.data.map(entry => <li key={entry.submission_id} className="space-y-1 rounded border p-2">
        {lite && entry.rubric && <p className="text-muted-foreground">{entry.rubric.study_id} / {entry.rubric.rubric_version}</p>}
        {entry.rows.length > 0 && <ul>
          {entry.rows.map(row => <li key={row.criterion}>
            <strong>{row.criterion}:</strong> {row.raw_score == null ? row.status : `${row.raw_score} (${row.status})`}
            {row.comment && <p className="whitespace-pre-wrap break-words">{row.comment}</p>}
          </li>)}
        </ul>}
        {entry.comment && <p className="whitespace-pre-wrap break-words">{entry.comment}</p>}
      </li>)}
    </ol>}
  </details>;
}

function Evidence({ item, url, onError }: {
  item: BrowserEvidence['items'][number];
  url: string;
  onError: (error: unknown | null) => void;
}) {
  const [full, setFull] = useState<string>();
  const [busy, setBusy] = useState(false);
  return (
    <div className="space-y-2 rounded border p-2">
      {item.notes.map(note => <p key={note}>{note}</p>)}
      <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words">{full ?? item.preview}</pre>
      {item.truncated && <Button size="sm" variant="outline" disabled={busy} onClick={async () => {
        if (full) { setFull(undefined); return; }
        setBusy(true);
        onError(null);
        try {
          setFull(JSON.stringify(await getJson(url, 'complete recorded evidence'), null, 2));
        } catch (err) {
          onError(err);
        } finally {
          setBusy(false);
        }
      }}>{full ? 'Show evidence preview' : 'Show complete recorded evidence'}</Button>}
      {item.artifacts.length > 0 && <ul aria-label="Artifacts">
        {item.artifacts.map(artifact => <li key={artifact.id}>{artifact.available
          ? <a className="underline" href={`${url}?artifact=${artifact.id}`} download>Download {artifact.label}</a>
          : `${artifact.label}: unavailable`}</li>)}
      </ul>}
    </div>
  );
}
