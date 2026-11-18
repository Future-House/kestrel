/** Explains a failed write: every guard has its own message (never a generic "error"). */
import { ErrorFilled } from '@feathers/icons';
import {
  ApiUnavailableError,
  ConflictError,
  DriftError,
  InvalidError,
  NotFoundError,
  RefusedError,
  WritesDisabledError,
} from '@/data';

function Frame({ title, children }: { title: string; children?: React.ReactNode }) {
  return (
    <div
      role="alert"
      className="flex gap-2 rounded-md border border-l-8 border-k-bad bg-card p-3 text-sm"
    >
      <ErrorFilled className="mt-0.5 size-5 shrink-0 text-k-bad" aria-hidden />
      <div className="min-w-0 space-y-1">
        <p className="font-bold">{title}</p>
        {children}
      </div>
    </div>
  );
}

export function ActionError({ error }: { error: unknown }) {
  if (error instanceof InvalidError) {
    return (
      <Frame title="The backend rejected this change (nothing was written)">
        <ul className="list-disc pl-5 font-mono text-xs">
          {error.errors.map((e, i) => (
            <li key={i}>{e}</li>
          ))}
        </ul>
      </Frame>
    );
  }
  if (error instanceof RefusedError) {
    const titles = {
      actor_not_configured: 'No actor configured: scientific approvals are refused',
      agent_session_refused: 'Refused: this is an agent session',
      bad_token: 'Refused: missing or wrong session token (reload the page)',
      bad_origin: 'Refused: this page is not an allowed origin',
    } as const;
    return (
      <Frame title={titles[error.code]}>
        <p>{error.detail}</p>
      </Frame>
    );
  }
  if (error instanceof WritesDisabledError) {
    return (
      <Frame title="This server is read-only">
        <p>
          Restart it with <code>kestrel serve --workspace &lt;dir&gt; --allow-writes</code>.
        </p>
      </Frame>
    );
  }
  if (error instanceof ConflictError) {
    return (
      <Frame
        title={error.code === 'unreviewed_changes' ? 'Unreviewed changes' : 'The file changed'}
      >
        <p>{error.detail}</p>
        {error.ids.length ? <p className="font-mono text-xs">{error.ids.join(', ')}</p> : null}
      </Frame>
    );
  }
  if (error instanceof DriftError) {
    return (
      <Frame title={`Unexpected response from the server (${error.what})`}>
        <ul className="list-disc pl-5 font-mono text-xs">
          {error.issues.slice(0, 10).map((e, i) => (
            <li key={i}>{e}</li>
          ))}
        </ul>
      </Frame>
    );
  }
  if (error instanceof NotFoundError || error instanceof ApiUnavailableError) {
    return <Frame title={error.message} />;
  }
  return <Frame title={error instanceof Error ? error.message : 'Unexpected error'} />;
}
