import { Button } from '@feathers/components/button';
import { ErrorFilled, WarningAltFilled } from '@feathers/icons';
import { ApiUnavailableError, DriftError, NotFoundError, summarizeUnknownFields } from '@/data';

function Frame({
  title,
  children,
  onRetry,
}: {
  title: string;
  children: React.ReactNode;
  onRetry?: () => void;
}) {
  return (
    <section
      role="alert"
      aria-label={title}
      className="flex gap-3 rounded-md border border-l-8 border-k-bad bg-card p-4 text-foreground"
    >
      <ErrorFilled className="mt-0.5 size-6 shrink-0 text-k-bad" aria-hidden />
      <div className="min-w-0 flex-1 space-y-2">
        <h2>{title}</h2>
        {children}
        {onRetry ? (
          <Button size="sm" variant="outline" onClick={onRetry}>
            Retry
          </Button>
        ) : null}
      </div>
    </section>
  );
}

/** Every load failure is explained; schema drift lists the exact mismatches. */
export function LoadErrorPanel({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  if (error instanceof DriftError) {
    const { file, foundVersion, expectedVersions, detectedBy } = error.opts;
    return (
      <Frame title={`Schema mismatch in ${error.what}`}>
        <p className="text-sm">
          The file does not match what this {detectedBy === 'api' ? 'Kestrel backend' : 'UI'}{' '}
          understands, so it is not displayed (rather than displayed wrongly).
        </p>
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 text-sm">
          {file ? (
            <>
              <dt className="text-muted-foreground">file</dt>
              <dd>
                <code>{file}</code>
              </dd>
            </>
          ) : null}
          <dt className="text-muted-foreground">schema_version</dt>
          <dd>
            <code>{foundVersion ?? 'unknown'}</code>
            {expectedVersions ? (
              <span className="text-muted-foreground">
                {' '}
                (expected {expectedVersions.join(', ')})
              </span>
            ) : null}
          </dd>
          <dt className="text-muted-foreground">detected by</dt>
          <dd>{detectedBy === 'api' ? 'local API (backend models)' : 'UI data layer (zod)'}</dd>
        </dl>
        <ul
          className="max-h-64 overflow-auto rounded bg-muted p-2 font-mono text-xs"
          aria-label="Schema issues"
        >
          {error.issues.slice(0, 50).map((issue, i) => (
            <li key={i}>{issue}</li>
          ))}
          {error.issues.length > 50 ? <li>… {error.issues.length - 50} more</li> : null}
        </ul>
        <p className="text-xs text-muted-foreground">
          Fix: use a UI build that matches the backend (<code>npm run schema:sync</code> and update{' '}
          <code>ui/src/data/schemas.ts</code>), or re-create the run with the current Kestrel. Check
          with <code>kestrel inspect &lt;file&gt;</code>.
        </p>
      </Frame>
    );
  }
  if (error instanceof NotFoundError) {
    return (
      <Frame title="Not found">
        <p className="text-sm">{error.message}.</p>
      </Frame>
    );
  }
  if (error instanceof ApiUnavailableError) {
    return (
      <Frame title="Cannot reach the local Kestrel API" onRetry={onRetry}>
        <p className="text-sm">
          Start it with <code>python -m kestrel.api --runs-dir .kestrel/runs</code> (needs the{' '}
          <code>api</code> extra).
        </p>
        <p className="font-mono text-xs text-muted-foreground">{error.detail}</p>
      </Frame>
    );
  }
  return (
    <Frame title="Unexpected error" onRetry={onRetry}>
      <p className="font-mono text-xs">{error instanceof Error ? error.message : String(error)}</p>
    </Frame>
  );
}

/** Non-blocking notice: fields the backend wrote that this UI does not know yet. */
export function UnknownFieldsNotice({ fields, what }: { fields: string[]; what: string }) {
  if (fields.length === 0) return null;
  const shown = summarizeUnknownFields(fields);
  return (
    <details className="rounded-md border border-k-warn/60 bg-card px-3 py-2 text-sm">
      <summary className="flex cursor-pointer items-center gap-2">
        <WarningAltFilled className="size-4 text-k-warn" aria-hidden />
        {what} contains {fields.length} field(s) this UI does not know; they are not shown.
      </summary>
      <ul className="mt-2 font-mono text-xs">
        {shown.map(f => (
          <li key={f}>{f}</li>
        ))}
      </ul>
    </details>
  );
}
