import { useRef, useState } from 'react';
import type { ImperativePanelHandle } from 'react-resizable-panels';
import { Badge } from '@feathers/components/badge';
import { Button } from '@feathers/components/button';
import {
  ResizableHandle,
  ResizablePanel,
  ResizablePanelGroup,
} from '@feathers/components/resizable';
import { SidePanelClose, SidePanelOpen } from '@feathers/icons';
import { ErrorBoundary } from '@/components/ErrorBoundary';
import { EmptyState } from '@/components/Layout';
import { ArtifactScreen } from '@/screens/artifact/ArtifactScreen';
import { DiffScreen } from '@/screens/workspace/DiffScreen';
import { DocScreen } from '@/screens/workspace/DocScreen';
import { JobScreen } from '@/screens/workspace/JobScreen';
import { LaunchScreen } from '@/screens/workspace/LaunchScreen';
import { VariantPanel } from '@/screens/workspace/VariantPanel';
import { WorkspaceHome } from '@/screens/workspace/WorkspaceHome';
import { RunScreen } from '@/screens/run/RunScreen';
import { RunsList } from '@/screens/RunsList';
import { ContextPanel } from './ContextPanel';
import { EventsProvider } from './events';
import { useSession, useSessionState } from './sessionContext';
import { href, useRoute, type Route } from './routing';
import { ThemeMenu } from './ThemeMenu';

function Screen({ route }: { route: Route }) {
  switch (route.name) {
    case 'runs':
      return <RunsList />;
    case 'run':
      return <RunScreen runId={route.runId} tab={route.tab} />;
    case 'artifact':
      return <ArtifactScreen runId={route.runId} caseId={route.caseId} designer={route.designer} />;
    case 'ws':
      return <WorkspaceHome />;
    case 'ws_variants':
      return <VariantPanel path={route.path} />;
    case 'ws_doc':
      return <DocScreen path={route.path} />;
    case 'ws_diff':
      return <DiffScreen path={route.path} />;
    case 'ws_launch':
      return <LaunchScreen suite={route.suite} />;
    case 'ws_job':
      return <JobScreen runId={route.runId} />;
    case 'not_found':
      return (
        <EmptyState>
          No view for <code>{route.hash}</code>. <a href={href({ name: 'runs' })}>Back to runs</a>.
        </EmptyState>
      );
  }
}

function ModeBadges() {
  const state = useSessionState();
  const session = useSession();
  if (state.status === 'loading') return null;
  if (!session) {
    return (
      <Badge variant="outline" title="Could not read /api/session">
        read-only (no session)
      </Badge>
    );
  }
  return (
    <>
      <Badge
        variant="outline"
        title={
          session.writes_allowed
            ? 'Panel actions are enabled (--allow-writes)'
            : 'This server never writes files. Start with --workspace --allow-writes to enable actions.'
        }
      >
        {session.writes_allowed ? 'writes enabled' : 'read-only'}
      </Badge>
      {session.workspace ? (
        <Badge
          variant="outline"
          title="Identity stamped on your approvals (from ~/.kestrel/config.yaml)"
        >
          {session.actor ? `acting as ${session.actor}` : 'no actor set'}
        </Badge>
      ) : null}
    </>
  );
}

function Nav() {
  const session = useSession();
  if (!session?.workspace) return null;
  return (
    <nav aria-label="Main" className="flex gap-3 text-sm">
      <a className="underline-offset-4 hover:underline" href={href({ name: 'ws' })}>
        Workspace
      </a>
      <a className="underline-offset-4 hover:underline" href={href({ name: 'runs' })}>
        Runs
      </a>
    </nav>
  );
}

export function App() {
  const route = useRoute();
  const session = useSession();
  const panel = useRef<ImperativePanelHandle>(null);
  const [panelOpen, setPanelOpen] = useState(true);
  const togglePanel = () => {
    const p = panel.current;
    if (!p) return;
    if (p.isCollapsed()) p.expand();
    else p.collapse();
  };

  return (
    <EventsProvider enabled={!!session?.workspace}>
      <div className="flex h-full flex-col bg-background text-foreground">
        <a
          href="#main"
          onClick={e => {
            e.preventDefault();
            document.getElementById('main')?.focus();
          }}
          className="sr-only z-50 rounded bg-card p-2 focus:not-sr-only focus:absolute focus:top-2 focus:left-2"
        >
          Skip to content
        </a>
        <header className="flex h-12 shrink-0 items-center gap-3 border-b bg-card px-4">
          <a href={href({ name: 'runs' })} className="font-bold tracking-tight">
            Kestrel
          </a>
          <span className="hidden text-sm text-muted-foreground sm:inline">evaluation review</span>
          <Nav />
          <ModeBadges />
          <Badge variant="outline">research prototype</Badge>
          <div className="ml-auto flex items-center gap-1">
            <ThemeMenu />
            <Button
              variant="ghost"
              size="sm"
              onClick={togglePanel}
              aria-pressed={panelOpen}
              aria-label={panelOpen ? 'Hide context panel' : 'Show context panel'}
            >
              {panelOpen ? <SidePanelClose aria-hidden /> : <SidePanelOpen aria-hidden />}
            </Button>
          </div>
        </header>
        <ResizablePanelGroup
          direction="horizontal"
          autoSaveId="kestrel-layout"
          className="min-h-0 flex-1"
        >
          <ResizablePanel defaultSize={76} minSize={45} order={1}>
            {/* Plain overflow container: Radix ScrollArea's table-display viewport would let wide
              tables grow under the side panel instead of scrolling. */}
            <div className="h-full overflow-auto">
              <main
                id="main"
                tabIndex={-1}
                className="mx-auto max-w-[1400px] min-w-0 space-y-4 p-4 outline-none"
              >
                <ErrorBoundary key={href(route)}>
                  <Screen route={route} />
                </ErrorBoundary>
              </main>
            </div>
          </ResizablePanel>
          <ResizableHandle withHandle aria-label="Resize context panel" />
          <ResizablePanel
            ref={panel}
            order={2}
            defaultSize={24}
            minSize={16}
            maxSize={45}
            collapsible
            collapsedSize={0}
            onCollapse={() => setPanelOpen(false)}
            onExpand={() => setPanelOpen(true)}
            className="bg-card"
          >
            <ErrorBoundary key={`ctx-${session?.workspace ?? ''}`}>
              <ContextPanel route={route} />
            </ErrorBoundary>
          </ResizablePanel>
        </ResizablePanelGroup>
      </div>
    </EventsProvider>
  );
}
