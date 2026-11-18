import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { ChatPanelView } from '@/components/chat/ChatPanel';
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
  mode: 'design',
  live: false,
  mode_label: 'Design mode: can read suites (dev variants only)',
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
  it('normal turn: user message, tool card, streamed answer, turn end', () => {
    render(
      <ChatPanelView
        chat={chatWith(replayEvents('normal_turn', { text: 'what is in the spec?' }))}
      />
    );
    const log = screen.getByRole('log', { name: 'Chat transcript' });
    expect(within(log).getByText('what is in the spec?')).toBeInTheDocument();
    const tool = within(log).getByRole('region', { name: 'Tool call read' });
    expect(tool).toHaveAttribute('data-state', 'done');
    expect(within(log).getByText(/lists nine components/)).toBeInTheDocument();
    expect(within(log).getByLabelText('Turn finished')).toBeInTheDocument();
    expect(screen.getByText('Replay (no model)')).toBeInTheDocument();
    expect(screen.getByText('Design mode')).toBeInTheDocument();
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

  it('denied permission: policy denial and user denial are shown as denied tool calls', () => {
    render(
      <ChatPanelView chat={chatWith(replayEvents('denied_permission', { branch: 'deny' }))} />
    );
    const denied = screen
      .getAllByRole('region', { name: /Tool call/ })
      .filter(el => el.getAttribute('data-state') === 'denied');
    expect(denied).toHaveLength(2);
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
    expect(screen.getByRole('button', { name: 'Cancel turn' })).toBeDisabled();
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

  it('renders model text as plain text, never as HTML', () => {
    const events = replayEvents('normal_turn', { text: '<img src=x onerror=alert(1)>' });
    const { container } = render(<ChatPanelView chat={chatWith(events)} />);
    expect(container.querySelector('img')).toBeNull();
    expect(screen.getByText('<img src=x onerror=alert(1)>')).toBeInTheDocument();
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
    expect(screen.getByTestId('chat-off')).toHaveTextContent('--chat replay');
  });

  it('design is the default mode; analysis is explicit and labelled', async () => {
    const chat = chatWith([], { session: null });
    render(<ChatPanelView chat={chat} />);
    expect(screen.getByRole('radio', { name: /Design/ })).toBeChecked();
    expect(screen.getByText(/do not use it to design evaluations/)).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole('radio', { name: /Analysis/ }));
    await user.click(screen.getByRole('button', { name: 'Start conversation' }));
    expect(chat.start).toHaveBeenCalledWith(expect.objectContaining({ mode: 'analysis' }));
  });

  it('ldp live chat cannot start without the budget confirmation', async () => {
    const live: ChatCapabilities = {
      ...caps,
      engine: 'ldp',
      live_allowed: true,
      scenarios: [],
      budget_notice: 'LDP billed by your provider; nothing is spent until you confirm',
    };
    const chat = chatWith([], { caps: live, session: null });
    render(<ChatPanelView chat={chat} />);
    expect(screen.getByText(/LDP billed by your provider/)).toBeInTheDocument();
    const start = screen.getByRole('button', { name: 'Start conversation' });
    expect(start).toBeDisabled();
    const user = userEvent.setup();
    await user.click(screen.getByRole('checkbox', { name: /spends model tokens/ }));
    expect(start).toBeEnabled();
    await user.click(start);
    expect(chat.start).toHaveBeenCalledWith(
      expect.objectContaining({ mode: 'design', budgetConfirmed: true })
    );
  });

  it('live chat cannot start without the budget confirmation, and shows the notice', async () => {
    const live: ChatCapabilities = {
      ...caps,
      engine: 'pi',
      live_allowed: true,
      scenarios: [],
      budget_notice: 'billed by your provider; nothing is spent until you confirm',
    };
    const chat = chatWith([], { caps: live, session: null });
    render(<ChatPanelView chat={chat} />);
    expect(screen.getByText(/billed by your provider/)).toBeInTheDocument();
    expect(screen.getByText(/\$2 USD per session/)).toBeInTheDocument();
    const start = screen.getByRole('button', { name: 'Start conversation' });
    expect(start).toBeDisabled();
    const user = userEvent.setup();
    await user.click(screen.getByRole('checkbox', { name: /spends model tokens/ }));
    expect(start).toBeEnabled();
    await user.click(start);
    expect(chat.start).toHaveBeenCalledWith(
      expect.objectContaining({ mode: 'design', budgetConfirmed: true })
    );
  });

  it('analysis sessions are labelled in the header', () => {
    render(<ChatPanelView chat={chatWith([], { session: { ...info, mode: 'analysis' } })} />);
    expect(screen.getByText(/Analysis mode: sees results, read-only/)).toBeInTheDocument();
  });

  it('stream problems are announced, not silent', () => {
    render(
      <ChatPanelView chat={chatWith([], { streamProblem: 'dropped an off-protocol chat event' })} />
    );
    expect(screen.getByRole('status')).toHaveTextContent('off-protocol');
  });
});
