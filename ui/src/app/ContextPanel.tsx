/**
 * Right-hand panel: chat (when the server has an engine) and the CLI equivalent of the current
 * view (every UI view must have one).
 */
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@feathers/components/tabs';
import { Terminal } from '@feathers/icons';
import { ChatPanel } from '@/components/chat/ChatPanel';
import { chatCli } from '@/data';
import { cliForRoute } from './cliForRoute';
import type { Route } from './routing';
import { useSession } from './sessionContext';

export function CliHints({ route }: { route: Route }) {
  const hints = [...cliForRoute(route), ...(route.name === 'ws' ? chatCli() : [])];
  return (
    <section aria-labelledby="cli-title" className="space-y-2">
      <h2 id="cli-title" className="flex items-center gap-2">
        <Terminal aria-hidden /> Same view from the CLI
      </h2>
      <p className="text-xs text-muted-foreground">
        Everything this UI does has a CLI equivalent over the same files.
      </p>
      <ul className="space-y-2">
        {hints.map(h => (
          <li key={h.command}>
            <p className="text-xs text-muted-foreground">{h.label}</p>
            <code className="block rounded bg-muted px-2 py-1 font-mono text-xs break-all select-all">
              {h.command}
            </code>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function ContextPanel({ route }: { route: Route }) {
  const session = useSession();
  const hasWorkspace = !!session?.workspace;
  if (!hasWorkspace) {
    return (
      <aside aria-label="Context panel" className="h-full space-y-4 overflow-auto p-4">
        <CliHints route={route} />
      </aside>
    );
  }
  return (
    <aside aria-label="Context panel" className="flex h-full min-h-0 flex-col p-3">
      <Tabs defaultValue="chat" className="min-h-0 flex-1">
        <TabsList>
          <TabsTrigger value="chat">Chat</TabsTrigger>
          <TabsTrigger value="cli">CLI</TabsTrigger>
        </TabsList>
        {/* forceMount keeps the conversation alive while the CLI tab is shown */}
        <TabsContent
          value="chat"
          forceMount
          className="min-h-0 flex-1 overflow-auto data-[state=inactive]:hidden"
        >
          <ChatPanel />
        </TabsContent>
        <TabsContent value="cli" className="overflow-auto">
          <CliHints route={route} />
        </TabsContent>
      </Tabs>
    </aside>
  );
}
