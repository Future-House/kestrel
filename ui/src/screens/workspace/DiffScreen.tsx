import { href } from '@/app/routing';
import { Mono, Section } from '@/components/Layout';
import { ChangesSince } from './ChangesSince';

/** Target of "files touched" links: what changed in one file, against a baseline you choose. */
export function DiffScreen({ path }: { path: string }) {
  return (
    <div className="space-y-4">
      <header>
        <h1 className="text-xl font-bold">What changed</h1>
        <p className="text-sm text-muted-foreground">
          <Mono>{path}</Mono> ·{' '}
          <a className="underline" href={href({ name: 'ws_doc', path })}>
            open the file
          </a>
        </p>
      </header>
      <Section title="Diff" id="diff">
        <ChangesSince path={path} initial="approved" />
      </Section>
    </div>
  );
}
