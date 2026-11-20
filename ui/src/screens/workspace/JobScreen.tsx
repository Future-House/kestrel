/** One background run: status, pid, log tail (live while running), cancel, link to the run. */
import { useEffect } from 'react';
import { Button } from '@feathers/components/button';
import { useEventSnapshot } from '@/app/eventStore';
import { href } from '@/app/routing';
import { useSession } from '@/app/sessionContext';
import { useResource } from '@/app/useResource';
import { ActionError } from '@/components/ActionError';
import { KeyValues, LoadingBlock, Mono, Section } from '@/components/Layout';
import { LoadErrorPanel } from '@/components/LoadErrorPanel';
import { StatusChip, type ChipTone } from '@/components/StatusChip';
import { cancelJob, fetchJob, fetchJobLog, type Job, type JobLog } from '@/data';
import { useWrite } from './useWrite';

const TONE: Record<Job['state'], ChipTone> = {
  queued: 'info',
  running: 'info',
  done: 'good',
  failed: 'bad',
  cancelled: 'warn',
};

export function JobScreen({ runId }: { runId: string }) {
  const snap = useEventSnapshot();
  const sse = snap.jobs[runId] ?? '';
  const [job, reloadJob] = useResource(`job|${runId}|${sse}`, s => fetchJob(runId, s));
  const [log, reloadLog] = useResource(`joblog|${runId}|${sse}`, s => fetchJobLog(runId, s));
  const running =
    job.status === 'ok' && (job.data.state === 'running' || job.data.state === 'queued');
  // The event stream announces state changes; while running, also poll the log tail.
  useEffect(() => {
    if (!running) return;
    const t = setInterval(() => {
      reloadLog();
      reloadJob();
    }, 2000);
    return () => clearInterval(t);
  }, [running, reloadLog, reloadJob]);

  if (job.status === 'loading') return <LoadingBlock label="job" />;
  if (job.status === 'error') return <LoadErrorPanel error={job.error} onRetry={reloadJob} />;
  return (
    <JobView
      job={job.data}
      log={log.status === 'ok' ? log.data : null}
      onChanged={() => {
        reloadJob();
        reloadLog();
      }}
    />
  );
}

export function JobView({
  job,
  log,
  onChanged,
}: {
  job: Job;
  log: JobLog | null;
  onChanged: () => void;
}) {
  const session = useSession();
  const [write, run] = useWrite();
  const active = job.state === 'running' || job.state === 'queued';
  return (
    <div className="space-y-4">
      <header>
        <h1 className="text-xl font-bold">
          Job <Mono>{job.run_id}</Mono>
        </h1>
        <p className="text-sm">
          <StatusChip tone={TONE[job.state]} label={job.state} />
        </p>
      </header>
      <Section
        title="Status"
        id="status"
        actions={
          active ? (
            <Button
              size="sm"
              variant="outline"
              disabled={!session?.writes_allowed || write.pending}
              onClick={async () => {
                if (await run(() => cancelJob(job.run_id))) onChanged();
              }}
            >
              {write.pending ? 'Cancelling…' : 'Cancel job'}
            </Button>
          ) : null
        }
      >
        <KeyValues
          items={[
            ['suite', <Mono key="s">{job.suite}</Mono>],
            ['designers', job.designers.join(', ')],
            ['split', job.split],
            ['pre-registration', job.prereg ?? 'none (exploratory)'],
            ['pid', job.pid === null ? '—' : String(job.pid)],
            ['started', job.started ?? '—'],
            ['finished', job.finished ?? '—'],
            ['exit code', job.exit_code === null ? '—' : String(job.exit_code)],
            [
              'log file',
              <Mono key="l">
                runs/{job.run_id}/{job.log}
              </Mono>,
            ],
            ['error', job.error ?? '—'],
          ]}
        />
        {job.state === 'done' ? (
          <p className="mt-3 text-sm">
            <a
              className="underline"
              href={href({ name: 'run', runId: job.run_id, tab: 'overview' })}
            >
              Open the new run
            </a>
          </p>
        ) : null}
        {write.error ? (
          <div className="mt-3">
            <ActionError error={write.error} />
          </div>
        ) : null}
      </Section>
      <Section title="Command" description="Argument vector recorded by the job manager.">
        <code className="block overflow-auto rounded bg-muted p-2 text-xs break-all">
          {JSON.stringify(job.command)}
        </code>
      </Section>
      <Section
        title="Log (tail)"
        id="log"
        description={log?.truncated ? `Showing the last part of ${log.size} bytes.` : undefined}
      >
        <pre
          aria-label="Job log"
          // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- scrollable region must be keyboard-focusable
          tabIndex={0}
          className="max-h-96 overflow-auto rounded-md bg-muted p-2 font-mono text-xs whitespace-pre-wrap"
        >
          {log?.text || '(no output yet)'}
        </pre>
      </Section>
    </div>
  );
}
