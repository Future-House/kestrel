import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { ChatPanelView, ChatToolbar } from '@/components/chat/ChatPanel';
import type { UseChat } from '@/components/chat/useChat';
import { chatReducer, initialChatState, type ChatCapabilities, type ChatSessionInfo } from '@/data';
import { replayEvents, SCENARIOS } from '@/test/workspaceFixtures';

const caps: ChatCapabilities = {
  engine: 'replay',
  live_allowed: false,
  scenarios: [...SCENARIOS],
  limits: { max_turns: 20, max_session_minutes: 30, max_cost_usd: 2 },
  budget_notice: null,
};
const info: ChatSessionInfo = {
  session_id: 's-test',
  engine: 'replay',
  mode: 'workspace',
  live: false,
  mode_label: 'Can read recorded runs, traces, grades, and resource use',
  scenarios: [...SCENARIOS],
  limits: caps.limits,
};

function chatWith(events: ReturnType<typeof replayEvents>, over: Partial<UseChat> = {}): UseChat {
  const state = events.reduce(
    (s, event) => chatReducer(s, { type: 'event', event }),
    initialChatState
  );
  return {
    caps,
    capsError: null,
    session: info,
    state,
    starting: false,
    error: null,
    streamProblem: null,
    start: vi.fn(async () => {}),
    send: vi.fn(async () => {}),
    respond: vi.fn(async () => {}),
    cancel: vi.fn(async () => {}),
    reset: vi.fn(),
    ...over,
  };
}

describe('chat transcript from recorded fixtures', () => {
  it('shows a borderless loader before the first tool call and removes it when the call arrives', () => {
    const events = replayEvents('normal_turn');
    const { rerender } = render(<ChatPanelView chat={chatWith(events.slice(0, 1))} />);
    const loader = screen.getByRole('status', { name: 'Assistant is working' });
    expect(loader).toBeInTheDocument();
    expect(loader.closest('li')).not.toHaveClass('border');
    rerender(<ChatPanelView chat={chatWith(events.slice(0, 2))} />);
    expect(screen.queryByRole('status', { name: 'Assistant is working' })).not.toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Tool call read' })).toBeInTheDocument();
    expect(screen.queryByText('You')).not.toBeInTheDocument();
  });

  it('normal turn: tool calls and the final answer appear without a turn-finished row', async () => {
    render(
      <ChatPanelView
        chat={chatWith(replayEvents('normal_turn', { text: 'what is in the spec?' }))}
      />
    );
    const log = screen.getByRole('log', { name: 'Chat transcript' });
    expect(within(log).getByText('what is in the spec?')).toBeInTheDocument();
    const tool = within(log).getByRole('region', { name: 'Tool call read' });
    expect(tool).toHaveAttribute('data-state', 'done');
    const toggle = within(tool).getByRole('button');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(within(tool).queryByText(/82 lines/)).not.toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(
      within(tool).getByText('suites/bench/agents/toy-science-agent.yaml')
    ).toBeInTheDocument();
    expect(within(tool).queryByText(/82 lines/)).not.toBeInTheDocument();
    expect(within(log).getByText(/lists nine components/)).toBeInTheDocument();
    expect(within(log).queryByText('Turn finished')).not.toBeInTheDocument();
    expect(within(log).queryByLabelText('Turn finished')).not.toBeInTheDocument();
    expect(screen.queryByText('Design mode')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Message to the assistant').getAttribute('placeholder')).toMatch(
      /Ask about a run or its results/
    );
    expect(
      screen.getByLabelText('Message to the assistant').getAttribute('placeholder')
    ).not.toMatch(/design/i);
  });

  it('strips trailing line counts from expanded tool results while keeping useful content', async () => {
    const events = replayEvents('normal_turn').map(e =>
      e.type === 'tool_call' && e.state === 'done'
        ? { ...e, result_summary: 'suite_id: bench (14 lines)' }
        : e
    );
    render(<ChatPanelView chat={chatWith(events)} />);
    const tool = screen.getByRole('region', { name: 'Tool call read' });
    expect(within(tool).queryByText(/suite_id: bench/)).not.toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(within(tool).getByRole('button'));
    expect(within(tool).getByText('suite_id: bench')).toBeInTheDocument();
    expect(within(tool).queryByText(/14 lines/)).not.toBeInTheDocument();
  });

  it('permission request: allow/deny are keyboard-operable buttons that call respond()', async () => {
    const chat = chatWith(replayEvents('permission_request').slice(0, 3));
    render(<ChatPanelView chat={chat} />);
    const card = screen.getByRole('region', { name: /Permission request: Write a file/ });
    expect(within(card).getByText(/status: proposed/)).toBeInTheDocument();
    expect(within(card).getByText(/never approves variants/)).toBeInTheDocument();
    const user = userEvent.setup();
    await user.tab(); // reach the first control by keyboard
    const allow = within(card).getByRole('button', { name: /Allow/ });
    allow.focus();
    await user.keyboard('{Enter}');
    expect(chat.respond).toHaveBeenCalledWith('t1-p1', 'allow');
    await user.click(within(card).getByRole('button', { name: /Deny/ }));
    expect(chat.respond).toHaveBeenLastCalledWith('t1-p1', 'deny');
    // while a turn is open the composer is read-only and cancel is offered
    expect(screen.getByLabelText('Message to the assistant')).toHaveAttribute('readonly');
    expect(screen.getByRole('button', { name: 'Cancel turn' })).toBeEnabled();
  });

  it('allowed branch: files touched link into the diff view', () => {
    render(
      <ChatPanelView chat={chatWith(replayEvents('permission_request', { branch: 'allow' }))} />
    );
    const files = screen.getByRole('region', { name: 'Files touched' });
    const link = within(files).getByRole('link');
    expect(link).toHaveAttribute(
      'href',
      expect.stringMatching(/^#\/ws\/diff\/suites%2Fbench%2Fvariants/)
    );
  });

  it('a card answered before turn_end stays answered', () => {
    const events = replayEvents('permission_request', { branch: 'allow' });
    let s = events
      .slice(0, 3)
      .reduce((st, event) => chatReducer(st, { type: 'event', event }), initialChatState);
    s = chatReducer(s, { type: 'permission_sent', id: 't1-p1', decision: 'allow' });
    s = events.slice(3).reduce((st, event) => chatReducer(st, { type: 'event', event }), s);
    render(<ChatPanelView chat={{ ...chatWith([]), state: s }} />);
    expect(screen.getByText('You allowed this.')).toBeInTheDocument();
    expect(screen.queryByText(/No answer was given/)).not.toBeInTheDocument();
  });

  it('denied permission: policy denial and user denial are shown as collapsed denied tool calls', async () => {
    render(
      <ChatPanelView chat={chatWith(replayEvents('denied_permission', { branch: 'deny' }))} />
    );
    const denied = screen
      .getAllByRole('region', { name: /Tool call/ })
      .filter(el => el.getAttribute('data-state') === 'denied');
    expect(denied).toHaveLength(2);
    expect(screen.queryByText(/denied by design-mode policy/)).not.toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(within(denied[0]!).getByRole('button'));
    expect(screen.getByText(/denied by design-mode policy/)).toBeInTheDocument();
    expect(screen.getByText(/Without network access/)).toBeInTheDocument();
    expect(screen.getByRole('region', { name: /Use the network/ })).toHaveTextContent(
      'price unknown'
    );
  });

  it('error: shown as an alert with recovery hint, turn ends with error', () => {
    render(<ChatPanelView chat={chatWith(replayEvents('error'))} />);
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('engine_error');
    expect(alert).toHaveTextContent('You can send another message');
    expect(screen.getByLabelText('Turn ended with an error')).toBeInTheDocument();
    expect(screen.getByLabelText('Message to the assistant')).not.toHaveAttribute('readonly');
  });

  it('cancel: busy turn offers Cancel; cancelled turn_end re-enables the composer', async () => {
    const running = replayEvents('cancel').slice(0, 3);
    const chat = chatWith(running);
    const { rerender } = render(<ChatPanelView chat={chat} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Cancel turn' }));
    expect(chat.cancel).toHaveBeenCalled();
    rerender(<ChatPanelView chat={chatWith(replayEvents('cancel', { branch: 'cancelled' }))} />);
    expect(screen.getByLabelText('Turn cancelled')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
    expect(screen.getByLabelText('Message to the assistant')).not.toHaveAttribute('readonly');
  });

  it('Enter sends, Shift+Enter does not, Escape cancels a running turn', async () => {
    const idle = chatWith(replayEvents('normal_turn'));
    render(<ChatPanelView chat={idle} />);
    const box = screen.getByLabelText('Message to the assistant');
    const user = userEvent.setup();
    await user.type(box, 'hello{Shift>}{Enter}{/Shift}more');
    expect(idle.send).not.toHaveBeenCalled();
    await user.keyboard('{Enter}');
    expect(idle.send).toHaveBeenCalledWith('hello\nmore');
  });

  it('Escape cancels while busy', async () => {
    const busy = chatWith(replayEvents('cancel').slice(0, 2));
    render(<ChatPanelView chat={busy} />);
    const user = userEvent.setup();
    screen.getByLabelText('Message to the assistant').focus();
    await user.keyboard('{Escape}');
    expect(busy.cancel).toHaveBeenCalled();
  });

  it('renders model markdown safely without interpreting raw HTML or unsafe links', () => {
    const md = [
      '## Summary',
      '',
      'Run `demo_run` scored **0.92** (*high*) with ~~old~~ metric_id.',
      '',
      '- First item',
      '  - Nested item',
      '- [Safe link](https://example.org/docs) and [Bad](javascript:alert(1))',
      '',
      '| Metric | Value |',
      '| --- | ---: |',
      '| accuracy | **0.92** |',
      '',
      '```python',
      'x = 1',
      '```',
      '',
      '> Quoted note',
      '',
      '<img src=x onerror=alert(1)> ![pic](https://evil.test/a.png)',
    ].join('\n');
    const events = replayEvents('normal_turn', { text: '<img src=x onerror=alert(1)>' }).map(e =>
      e.type === 'assistant_message' ? { ...e, text: md } : e
    );
    const { container } = render(<ChatPanelView chat={chatWith(events)} />);
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('a[href^="javascript:"]')).toBeNull();
    expect(screen.getByRole('heading', { level: 2, name: 'Summary' })).toBeInTheDocument();
    expect(container.querySelector('strong')?.textContent).toBe('0.92');
    expect(container.querySelector('em')?.textContent).toBe('high');
    expect(container.querySelector('del')?.textContent).toBe('old');
    expect(screen.getByText('demo_run').tagName).toBe('CODE');
    expect(screen.getByText(/metric_id/)).toBeInTheDocument();
    expect(screen.getByText('Nested item')).toBeInTheDocument();
    const link = screen.getByRole('link', { name: 'Safe link' });
    expect(link).toHaveAttribute('href', 'https://example.org/docs');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(container.querySelector('pre code')?.textContent).toBe('x = 1');
    expect(container.querySelector('blockquote')?.textContent).toContain('Quoted note');
    expect(screen.getByText('<img src=x onerror=alert(1)>')).toBeInTheDocument();
    expect(screen.getByText(/<img src=x onerror=alert\(1\)> !\[pic\]/)).toBeInTheDocument();
  });

  it('does not link files outside the workspace', () => {
    const ev = replayEvents('permission_request', { branch: 'allow' }).map(e =>
      e.type === 'files_touched' ? { ...e, paths: ['/etc/passwd', '../x', 'suites/a/b.yaml'] } : e
    );
    render(<ChatPanelView chat={chatWith(ev)} />);
    const files = screen.getByRole('region', { name: 'Files touched' });
    expect(within(files).getAllByRole('link')).toHaveLength(1);
    expect(within(files).getByText('/etc/passwd').closest('a')).toBeNull();
  });
});

describe('chat start and availability', () => {
  it('shows how to enable chat when the server has no engine', () => {
    render(
      <ChatPanelView chat={chatWith([], { caps: { ...caps, engine: null }, session: null })} />
    );
    expect(screen.getByRole('status')).toHaveTextContent('--chat ldp --allow-chat');
    expect(screen.getByRole('log', { name: 'Chat transcript' })).toBeInTheDocument();
    expect(screen.getByLabelText('Message to the assistant')).toHaveAttribute('readonly');
  });

  it('does not offer recorded scenarios in the workspace UI', () => {
    render(<ChatPanelView chat={chatWith([], { session: null })} />);
    expect(screen.getByRole('status')).toHaveTextContent('Live chat is off.');
    expect(screen.queryByRole('button', { name: 'Start conversation' })).not.toBeInTheDocument();
    expect(screen.getByLabelText('Message to the assistant')).toHaveAttribute('readonly');
  });

  it('starts a live conversation by sending without a separate start button', async () => {
    const live: ChatCapabilities = {
      ...caps,
      engine: 'ldp',
      live_allowed: true,
      scenarios: [],
      budget_notice: 'LDP billed by your provider; nothing is spent until you confirm',
    };
    const chat = chatWith([], { caps: live, session: null });
    render(<ChatPanelView chat={chat} />);
    expect(screen.queryByText(/LDP billed by your provider/)).not.toBeInTheDocument();
    expect(screen.queryByRole('radio')).not.toBeInTheDocument();
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Start conversation' })).not.toBeInTheDocument();
    expect(screen.getByLabelText('Message to the assistant')).not.toHaveAttribute('readonly');
    const user = userEvent.setup();
    await user.type(screen.getByLabelText('Message to the assistant'), 'hello{Enter}');
    expect(chat.send).toHaveBeenCalledWith('hello');
  });

  it('starts a Pi conversation by sending', async () => {
    const live: ChatCapabilities = {
      ...caps,
      engine: 'pi',
      live_allowed: true,
      scenarios: [],
      budget_notice: 'billed by your provider; nothing is spent until you confirm',
    };
    const chat = chatWith([], { caps: live, session: null });
    render(<ChatPanelView chat={chat} />);
    expect(screen.queryByText(/billed by your provider/)).not.toBeInTheDocument();
    expect(screen.queryByText(/\$2 USD per session/)).not.toBeInTheDocument();
    expect(screen.getByLabelText('Message to the assistant')).not.toHaveAttribute('readonly');
    const user = userEvent.setup();
    await user.type(screen.getByLabelText('Message to the assistant'), 'hello{Enter}');
    expect(chat.send).toHaveBeenCalledWith('hello');
  });

  it('keeps the composer visible without a workspace or when capabilities fail', () => {
    const { rerender } = render(
      <ChatPanelView workspace={false} chat={chatWith([], { session: null })} />
    );
    expect(screen.getByRole('status')).toHaveTextContent('workspace');
    expect(screen.getByRole('log')).toBeInTheDocument();
    rerender(
      <ChatPanelView
        chat={chatWith([], { session: null, caps: null, capsError: new Error('offline') })}
      />
    );
    expect(screen.getByRole('log')).toBeInTheDocument();
    expect(screen.getByLabelText('Message to the assistant')).toHaveAttribute('readonly');
  });

  it('stream problems are announced, not silent', () => {
    render(
      <ChatPanelView chat={chatWith([], { streamProblem: 'dropped an off-protocol chat event' })} />
    );
    expect(screen.getByRole('status')).toHaveTextContent('off-protocol');
  });

  it('disables new conversation when the transcript is already empty', () => {
    render(<ChatToolbar chat={chatWith([], { session: null })} />);
    expect(screen.getByRole('button', { name: 'New conversation' })).toBeDisabled();
  });

  it('exports the transcript and starts a new conversation from the header icons', async () => {
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    const chat = chatWith(replayEvents('normal_turn', { text: 'what is in the spec?' }));
    render(<ChatToolbar chat={chat} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Export conversation' }));
    expect(click).toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'New conversation' }));
    expect(chat.reset).toHaveBeenCalled();
    click.mockRestore();
  });

  it('lists archived conversations from the workspace', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (String(url).endsWith('/api/chat/archives')) {
          return Response.json({
            archives: [
              {
                session_id: 's-old',
                path: '.kestrel/chat/s-old.txt',
                bytes: 12,
                modified: 1,
              },
            ],
          });
        }
        return Response.json({
          session_id: 's-old',
          path: '.kestrel/chat/s-old.txt',
          body: 'You: hi',
        });
      })
    );
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    render(<ChatToolbar chat={chatWith([])} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Conversation history' }));
    await user.click(await screen.findByRole('button', { name: 's-old' }));
    expect(click).toHaveBeenCalled();
    click.mockRestore();
    vi.unstubAllGlobals();
  });
});
