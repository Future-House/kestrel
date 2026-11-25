/* eslint-disable react-refresh/only-export-components -- transfer hook is bound to these controls */
import { useRef, useState } from 'react';
import { Button } from '@feathers/components/button';
import { Download } from '@feathers/icons';
import {
  reviewPath,
  ReviewPreview as previewSchema,
  SavedReview,
  type Preview,
  type ReviewMode,
} from '@/data/expertReview';
import { post, postResponse } from '@/data/workspaceApi';
import { ReviewPreview } from './ReviewPreview';

function readWorkbook(file: File): Promise<string> {
  if (!file.size || file.size > 12 * 1024 * 1024) {
    throw new Error('Choose a nonempty XLSX of at most 12 MiB.');
  }
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(',', 2)[1]!);
    reader.onerror = () => reject(new Error('Could not read the workbook.'));
    reader.readAsDataURL(file);
  });
}

export function useReviewTransfer(runId: string, mode: ReviewMode) {
  const fileInput = useRef<HTMLInputElement>(null);
  const [pending, setPending] = useState<{ workbook: string; preview: Preview }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState('');
  const [importRevision, setImportRevision] = useState(0);
  const path = reviewPath(runId);

  async function action(fn: () => Promise<void>) {
    setBusy(true);
    setError(null);
    setNotice('');
    try {
      await fn();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return {
    fileInput,
    mode,
    pending,
    setPending,
    busy,
    error,
    clearError: () => setError(null),
    notice,
    importRevision,
    exportZip: () =>
      void action(async () => {
        const response = await postResponse(`${path}/export`, 'run export', {
          mode,
        });
        const url = URL.createObjectURL(await response.blob());
        const link = document.createElement('a');
        link.href = url;
        link.download =
          /filename="(review-[a-f0-9]+\.zip)"/.exec(
            response.headers.get('Content-Disposition') ?? ''
          )?.[1] ?? 'review.zip';
        link.click();
        URL.revokeObjectURL(url);
      }),
    importFile: (file: File) =>
      void action(async () => {
        setPending(undefined);
        const workbook = await readWorkbook(file);
        const preview = previewSchema.parse(
          await post(`${path}/preview`, 'import preview', { workbook })
        );
        setPending({ workbook, preview });
      }),
    confirmImport: () => {
      if (!pending?.preview.confirmation) return;
      const { workbook, preview } = pending;
      void action(async () => {
        const saved = SavedReview.parse(
          await post(`${path}/confirm`, 'import confirmation', {
            workbook,
            confirmation: preview.confirmation,
          })
        );
        setNotice(`Submission ${saved.submission_id} saved.`);
        setImportRevision(n => n + 1);
        setPending(undefined);
      });
    },
  };
}

export type ReviewTransferState = ReturnType<typeof useReviewTransfer>;

export function ReviewTransferControls({ transfer }: { transfer: ReviewTransferState }) {
  return (
    <div className="flex shrink-0 items-center gap-1.5">
      <Button
        type="button"
        size="icon"
        variant="ghost"
        aria-label="Export"
        title={`Export ${transfer.mode === 'lite' ? 'Lite' : 'Verbose'}`}
        disabled={transfer.busy}
        onClick={transfer.exportZip}
      >
        <Download aria-hidden />
      </Button>
      <Button
        type="button"
        size="icon"
        variant="ghost"
        aria-label="Import"
        title="Import"
        disabled={transfer.busy}
        onClick={() => transfer.fileInput.current?.click()}
      >
        <svg
          aria-hidden="true"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
        >
          <path d="M4 17v4h16v-4M12 17V3m-6 6 6-6 6 6" />
        </svg>
      </Button>
      <input
        ref={transfer.fileInput}
        type="file"
        accept=".xlsx"
        hidden
        aria-label="Import workbook"
        onChange={event => {
          const file = event.target.files?.[0];
          event.target.value = '';
          if (file) transfer.importFile(file);
        }}
      />
    </div>
  );
}

export function ReviewTransferStatus({
  transfer,
  showError = false,
}: {
  transfer: ReviewTransferState;
  showError?: boolean;
}) {
  const preview = transfer.pending?.preview;
  const errorText =
    transfer.error == null
      ? ''
      : transfer.error instanceof Error
        ? transfer.error.message
        : String(transfer.error);
  return (
    <>
      {showError && errorText && (
        <p role="alert" className="text-sm">
          {errorText}
        </p>
      )}
      {transfer.notice && (
        <p role="status" className="text-sm">
          {transfer.notice}
        </p>
      )}
      {transfer.pending && preview && (
        <ReviewPreview title="Import preview" preview={preview}>
          <div className="flex gap-2">
            <Button
              size="sm"
              disabled={transfer.busy || !preview.confirmation}
              onClick={transfer.confirmImport}
            >
              Confirm import
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={transfer.busy}
              onClick={() => transfer.setPending(undefined)}
            >
              Cancel
            </Button>
          </div>
        </ReviewPreview>
      )}
    </>
  );
}

export function ReviewTransfer({ runId, mode = 'lite' }: { runId: string; mode?: ReviewMode }) {
  const transfer = useReviewTransfer(runId, mode);
  return (
    <>
      <div className="flex shrink-0 flex-wrap items-center justify-end gap-2">
        <ReviewTransferControls transfer={transfer} />
      </div>
      <ReviewTransferStatus transfer={transfer} showError />
    </>
  );
}
