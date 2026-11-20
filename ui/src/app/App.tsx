import { useRef, useState } from 'react';
import type { ImperativePanelHandle } from 'react-resizable-panels';
import { Button } from '@feathers/components/button';
import {
  ResizableHandle,
  ResizablePanel,
  ResizablePanelGroup,
} from '@feathers/components/resizable';
import { Document as DocumentIcon, SidePanelClose, SidePanelOpen } from '@feathers/icons';
import { ErrorBoundary } from '@/components/ErrorBoundary';
import { EmptyState, LoadingBlock } from '@/components/Layout';
import { LoadErrorPanel } from '@/components/LoadErrorPanel';
import {
  ChatPanel,
  ChatSessionProvider,
  ChatToolbar,
  useChatSession,
} from '@/components/chat/ChatPanel';
import { ArtifactScreen } from '@/screens/artifact/ArtifactScreen';
import { DiffScreen } from '@/screens/workspace/DiffScreen';
import { DocScreen } from '@/screens/workspace/DocScreen';
import { JobScreen } from '@/screens/workspace/JobScreen';
import { LaunchScreen } from '@/screens/workspace/LaunchScreen';
import { VariantPanel } from '@/screens/workspace/VariantPanel';
import { WorkspaceHome } from '@/screens/workspace/WorkspaceHome';
import { RunScreen } from '@/screens/run/RunScreen';
import { UsageList, UsageRun } from '@/screens/UsageScreen';
import { RunCatalog, RunReviewScreen } from '@/screens/run/RunReviewScreen';
import { ThemeMenu } from './ThemeMenu';
import { useRunReview } from './useRunReview';
import { EventsProvider } from './events';
import { useSessionState } from './sessionContext';
import { href, useRoute, type Route } from './routing';

function Screen({ route }: { route: Route }) {
  switch (route.name) {
    case 'runs':
      return (
        <div className="flex flex-col items-center gap-3 text-center text-sm text-muted-foreground">
          <DocumentIcon className="size-9" aria-hidden />
          <p>Select a run from the Runs pane.</p>
        </div>
      );
    case 'usage':
      return <UsageList />;
    case 'usage_run':
      return <UsageRun kind={route.kind} runKey={route.key} />;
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

function AgentChatHeader({
  workspaceName,
  onCollapse,
}: {
  workspaceName?: string;
  onCollapse: () => void;
}) {
  const chat = useChatSession();
  return (
    <div className="flex items-center justify-between gap-2">
      <h2 className="min-w-0 text-sm font-semibold break-words">
        Chat{workspaceName ? ` / ${workspaceName}` : ''}
      </h2>
      <div className="flex shrink-0 items-center">
        <ChatToolbar chat={chat} workspace={!!workspaceName} />
        <PaneToggle name="agent chat" side="left" open={true} onClick={onCollapse} />
      </div>
    </div>
  );
}

function PaneToggle({
  name,
  open,
  side,
  onClick,
}: {
  name: string;
  open: boolean;
  side: 'left' | 'right';
  onClick: () => void;
}) {
  return (
    <Button
      variant="ghost"
      size="sm"
      onClick={onClick}
      aria-expanded={open}
      aria-label={`${open ? 'Hide' : 'Show'} ${name}`}
      title={`${open ? 'Hide' : 'Show'} ${name}`}
    >
      {open ? (
        <SidePanelClose className={side === 'right' ? '-scale-x-100' : undefined} aria-hidden />
      ) : (
        <SidePanelOpen className={side === 'right' ? '-scale-x-100' : undefined} aria-hidden />
      )}
    </Button>
  );
}

export function App() {
  const route = useRoute();
  const sessionState = useSessionState();
  const session = sessionState.status === 'ok' ? sessionState.session : null;
  const inspector = useRef<ImperativePanelHandle>(null);
  const chat = useRef<ImperativePanelHandle>(null);
  const [panelOpen, setPanelOpen] = useState(true);
  const [chatOpen, setChatOpen] = useState(true);
  const reviewId = route.name === 'run' && route.tab === 'overview' ? route.runId : null;
  const review = useRunReview(reviewId);
  const togglePanel = (p: ImperativePanelHandle | null) => {
    if (!p) return;
    if (p.isCollapsed()) p.expand();
    else p.collapse();
  };

  return (
    <EventsProvider enabled={!!session?.workspace}>
      <div className="flex h-full min-w-0 flex-col overflow-hidden bg-background text-foreground">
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
        <header className="flex h-11 shrink-0 items-center border-b bg-card px-4">
          <a href={href({ name: 'runs' })} className="inline-flex items-center gap-2 text-sm">
            <img src="/kestrel.svg" alt="" className="size-6 shrink-0 invert dark:invert-0" />
            <span>FutureHouse</span>
            <span className="text-muted-foreground">/</span>
            <span className="font-semibold">Kestrel</span>
          </a>
          <div className="ml-auto">
            <ThemeMenu />
          </div>
        </header>
        <div className="flex min-h-0 min-w-0 flex-1 overflow-hidden">
          {!chatOpen && (
            <div className="shrink-0 border-r bg-card">
              <PaneToggle
                name="agent chat"
                side="left"
                open={false}
                onClick={() => togglePanel(chat.current)}
              />
            </div>
          )}
          <ResizablePanelGroup
            direction="horizontal"
            autoSaveId="kestrel-runs-layout"
            className="relative z-10 min-h-0 min-w-0 flex-1 overflow-hidden"
          >
            <ResizablePanel
              id="agent-chat"
              ref={chat}
              order={1}
              defaultSize={23}
              minSize={14}
              maxSize={32}
              collapsible
              collapsedSize={0}
              onCollapse={() => setChatOpen(false)}
              onExpand={() => setChatOpen(true)}
              className="bg-card"
            >
              <aside
                aria-label="Agent chat"
                className="flex h-full min-h-0 min-w-0 flex-col gap-2 overflow-auto p-3"
                inert={!chatOpen}
              >
                <ChatSessionProvider>
                  <AgentChatHeader
                    workspaceName={session?.workspace ?? undefined}
                    onCollapse={() => togglePanel(chat.current)}
                  />
                  <div className="min-h-0 flex-1">
                    <ErrorBoundary key={`chat-${session?.workspace ?? ''}`}>
                      {sessionState.status === 'loading' ? (
                        <LoadingBlock label="session" />
                      ) : sessionState.status === 'unavailable' ? (
                        <LoadErrorPanel error={sessionState.error} />
                      ) : (
                        <ChatPanel workspace={!!session?.workspace} />
                      )}
                    </ErrorBoundary>
                  </div>
                </ChatSessionProvider>
              </aside>
            </ResizablePanel>
            <ResizableHandle withHandle className="z-10" aria-label="Resize agent chat" />
            <ResizablePanel
              id="run-center"
              defaultSize={53}
              minSize={35}
              order={2}
              className="min-w-0 overflow-hidden"
            >
              {/* Plain overflow container: Radix ScrollArea's table-display viewport would let wide
              tables grow under the side panel instead of scrolling. The trace table owns scroll. */}
              <div
                className={
                  reviewId
                    ? 'h-full min-h-0 min-w-0 overflow-hidden'
                    : 'h-full min-w-0 overflow-auto'
                }
              >
                <main
                  id="main"
                  tabIndex={-1}
                  className={
                    reviewId
                      ? 'flex h-full min-h-0 min-w-0 flex-col p-4 outline-none'
                      : `mx-auto max-w-[1400px] min-w-0 p-4 outline-none ${route.name === 'runs' ? 'grid min-h-full place-items-center' : 'space-y-4'}`
                  }
                >
                  <ErrorBoundary key={href(route)}>
                    {reviewId ? (
                      <RunReviewScreen runId={reviewId} review={review} />
                    ) : (
                      <Screen route={route} />
                    )}
                  </ErrorBoundary>
                </main>
              </div>
            </ResizablePanel>
            <ResizableHandle withHandle className="z-10" aria-label="Resize runs pane" />
            <ResizablePanel
              id="run-inspector"
              ref={inspector}
              order={3}
              defaultSize={24}
              minSize={16}
              maxSize={33}
              collapsible
              collapsedSize={0}
              onCollapse={() => setPanelOpen(false)}
              onExpand={() => setPanelOpen(true)}
              className="bg-card"
            >
              <aside
                aria-label="Runs"
                className="h-full space-y-2 overflow-auto p-3 text-sm"
                inert={!panelOpen}
              >
                <div className="flex items-center justify-between gap-2">
                  <h2 className="font-semibold">Runs</h2>
                  <PaneToggle
                    name="runs pane"
                    side="right"
                    open={true}
                    onClick={() => togglePanel(inspector.current)}
                  />
                </div>
                <ErrorBoundary>
                  <RunCatalog
                    activeId={
                      route.name === 'run' || route.name === 'artifact' ? route.runId : null
                    }
                  />
                </ErrorBoundary>
              </aside>
            </ResizablePanel>
          </ResizablePanelGroup>
          {!panelOpen && (
            <div className="shrink-0 border-l bg-card">
              <PaneToggle
                name="runs pane"
                side="right"
                open={false}
                onClick={() => togglePanel(inspector.current)}
              />
            </div>
          )}
        </div>
      </div>
    </EventsProvider>
  );
}
