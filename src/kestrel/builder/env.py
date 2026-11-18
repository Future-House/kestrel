"""``BuilderEnv``: the builder session as an Aviary ``Environment`` (needs the ``ldp``/``builder``
extra). Tool schemas come from ``aviary.core.Tool.from_function`` on the session's methods;
dispatch goes through ``BuilderSession.call`` so budget checks, the ``trust_remote_code``
refusal, and logging apply to every call."""

from __future__ import annotations

import json

from aviary.core import Environment, Message, Tool, ToolRequestMessage, ToolResponseMessage

from kestrel.builder.core import BuilderSession, initial_prompt


class BuilderEnv(Environment[BuilderSession]):
    def __init__(self, session: BuilderSession):
        self.state = session

    async def reset(self) -> tuple[list[Message], list[Tool]]:
        s = self.state
        self.tools = [Tool.from_function(getattr(s, n)) for n in s.TOOL_NAMES]
        return [Message(content=initial_prompt(s))], self.tools

    async def step(self, action: ToolRequestMessage) -> tuple[list[Message], float, bool, bool]:
        s = self.state
        if not isinstance(action, ToolRequestMessage) or not action.tool_calls:
            if s.done:
                return [], 0.0, True, False
            out = s.call("__no_tool__", {})
            msg = Message(content=out + " Call one of the tools.")
            return [msg], 0.0, s.done, s.log.stop_reason is not None
        msgs: list[Message] = []
        for tc in action.tool_calls:
            args = tc.function.arguments
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {"__unparsed__": args}
            out = s.call(tc.function.name, args)
            msgs.append(ToolResponseMessage.from_call(tc, content=out))
        reward = 1.0 if s.accepted is not None else 0.0
        truncated = s.log.stop_reason is not None
        return msgs, reward, s.done, truncated

    def export_frame(self):  # pragma: no cover - aviary rendering hook
        from aviary.core import Frame

        return Frame(state=self.state.summary())
