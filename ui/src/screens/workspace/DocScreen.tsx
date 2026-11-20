/**
 * Review of one workspace file: request, AgentSpec, suite, variant set, profile, prereg.
 * Rendered (not raw), validated by the backend's own models (every issue listed), with the diff
 * against the previous saved version. Read-only: editing is done in files, by people or agents.
 */
import { Badge } from '@feathers/components/badge';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@feathers/components/table';
import { useFileVersion } from '@/app/eventStore';
import { href } from '@/app/routing';
import { useResource } from '@/app/useResource';
import { SplitBadge } from '@/components/Badges';
import { EmptyState, KeyValues, LoadingBlock, Mono, Section } from '@/components/Layout';
import { LoadErrorPanel } from '@/components/LoadErrorPanel';
import { StatusChip } from '@/components/StatusChip';
import { AgentSpec, fetchDoc, parseWithDrift, RequestHeadline, type DocView } from '@/data';
import { ChangesSince } from './ChangesSince';

const KIND_LABEL: Record<DocView['kind'], string> = {
  suite: 'Suite manifest',
  request: 'Design request',
  agent_spec: 'AgentSpec',
  variant_set: 'Variant set',
  profile: 'Metric profile',
  prereg: 'Pre-registration',
  other: 'File',
};

export function DocScreen({ path }: { path: string }) {
  const version = useFileVersion(path);
  const [res, reload] = useResource(`doc|${path}|${version}`, s => fetchDoc(path, s));
  if (res.status === 'loading') return <LoadingBlock label="file" />;
  if (res.status === 'error') return <LoadErrorPanel error={res.error} onRetry={reload} />;
  return <DocView_ doc={res.data} />;
}

export function DocView_({ doc }: { doc: DocView }) {
  return (
    <div className="space-y-4">
      <header className="space-y-1">
        <h1 className="text-xl font-bold">{KIND_LABEL[doc.kind]}</h1>
        <p className="text-sm text-muted-foreground">
          <Mono>{doc.path}</Mono> / <Mono>{doc.sha256.slice(0, 19)}…</Mono>{' '}
          <StatusChip
            tone={doc.validation.ok ? 'good' : 'bad'}
            label={doc.validation.ok ? 'valid (backend models)' : 'does not validate'}
          />
        </p>
      </header>
      {!doc.validation.ok ? (
        <Section
          title={`Backend validation: ${doc.validation.errors.length} issue(s)`}
          id="validation"
          description="Reported by Kestrel's own models, the same ones the CLI uses. Nothing here is guessed by the UI."
        >
          <ul className="list-disc pl-5 font-mono text-xs">
            {doc.validation.errors.map((e, i) => (
              <li key={i}>{e}</li>
            ))}
          </ul>
        </Section>
      ) : null}
      {doc.validation.ok ? <Rendered doc={doc} /> : null}
      <Section
        title="Changes since the previous saved version"
        id="diff"
        description="Compared with the last different version Kestrel saw of this file."
      >
        <ChangesSince path={doc.path} initial="previous" />
      </Section>
      <Section title="Raw file" id="raw">
        <details>
          <summary className="cursor-pointer text-sm">Show the file as saved</summary>
          <pre className="mt-2 max-h-96 overflow-auto rounded-md bg-muted p-2 font-mono text-xs whitespace-pre-wrap">
            {doc.text}
          </pre>
        </details>
      </Section>
    </div>
  );
}

function Rendered({ doc }: { doc: DocView }) {
  try {
    switch (doc.kind) {
      case 'agent_spec':
        return (
          <AgentSpecView
            spec={
              parseWithDrift(AgentSpec, doc.parsed, { what: 'AgentSpec', file: doc.path }).value
            }
          />
        );
      case 'request':
        return (
          <RequestView
            r={
              parseWithDrift(RequestHeadline, doc.parsed, {
                what: 'design request',
                file: doc.path,
              }).value
            }
          />
        );
      case 'variant_set':
        return (
          <EmptyState>
            This is a variant set. Review and approve it in the{' '}
            <a className="underline" href={href({ name: 'ws_variants', path: doc.path })}>
              variant panel
            </a>
            .
          </EmptyState>
        );
      default:
        return null;
    }
  } catch (e) {
    return <LoadErrorPanel error={e} />;
  }
}

export function AgentSpecView({ spec }: { spec: AgentSpec }) {
  return (
    <Section
      title={`AgentSpec: ${spec.name} ${spec.version}`}
      id="agent-spec"
      description={spec.summary}
    >
      <div className="space-y-3">
        <KeyValues
          items={[
            ['framework', spec.framework],
            ['I/O contract', spec.io_contract || '—'],
            ['claimed capabilities', spec.claimed_capabilities.join(', ') || '—'],
            [
              'adapter',
              spec.adapter ? (
                <span>
                  <Mono>{spec.adapter.kind}</Mono> — how Kestrel runs the agent; hidden from
                  designers
                </span>
              ) : (
                'none'
              ),
            ],
          ]}
        />
        <Table aria-label="AgentSpec components">
          <TableHeader>
            <TableRow>
              <TableHead>Component</TableHead>
              <TableHead>Kind</TableHead>
              <TableHead>Claimed to support</TableHead>
              <TableHead>State</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {spec.components.map(c => (
              <TableRow key={c.id}>
                <TableCell className="whitespace-normal">
                  <Mono>{c.id}</Mono>
                  <p className="text-xs text-muted-foreground">{c.description}</p>
                </TableCell>
                <TableCell>{c.kind}</TableCell>
                <TableCell className="font-mono text-xs whitespace-normal">
                  {c.supports.join(', ') || '—'}
                </TableCell>
                <TableCell className="space-x-1">
                  <Badge variant="outline">{c.enabled ? 'enabled' : 'disabled'}</Badge>
                  <Badge variant="outline">{c.removable ? 'removable' : 'not removable'}</Badge>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
    </Section>
  );
}

export function RequestView({ r }: { r: RequestHeadline }) {
  return (
    <Section title={`Design request: ${r.case_id}`} id="request" description={r.intent}>
      <div className="space-y-3">
        <KeyValues
          items={[
            ['split', <SplitBadge key="s" split={r.split} what="case" />],
            ['area / domain', `${r.area} / ${r.domain}`],
            [
              'provenance',
              `${r.provenance.kind} (author ${r.provenance.author}, ${r.provenance.created})`,
            ],
            ['AgentSpec attached', r.agent_spec ? 'yes' : 'no (suite default applies)'],
          ]}
        />
        <div>
          <h3 className="mb-1 text-sm font-medium">Required capabilities</h3>
          <ul className="list-disc pl-5 text-sm">
            {r.required_capabilities.map(c => (
              <li key={c.id}>
                <Mono>{c.id}</Mono> ({c.construct_kind}): {c.description}
              </li>
            ))}
          </ul>
        </div>
        {r.constraints.length ? (
          <div>
            <h3 className="mb-1 text-sm font-medium">Constraints</h3>
            <ul className="list-disc pl-5 text-sm">
              {r.constraints.map((c, i) => (
                <li key={i}>{c}</li>
              ))}
            </ul>
          </div>
        ) : null}
        <div>
          <h3 className="mb-1 text-sm font-medium">Acceptance criteria</h3>
          {r.acceptance_criteria.length === 0 ? (
            <p className="text-sm text-muted-foreground">None declared.</p>
          ) : (
            <ul className="list-disc pl-5 text-sm">
              {r.acceptance_criteria.map(c => (
                <li key={c.id}>
                  <Mono>{c.id}</Mono>: {c.description}{' '}
                  <span className="text-xs text-muted-foreground">
                    ({c.check ? 'automatic check' : 'needs an expert'}; source {c.source})
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </Section>
  );
}
