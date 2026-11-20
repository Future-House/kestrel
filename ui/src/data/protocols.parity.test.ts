/**
 * Parity between the UI's zod protocol/file schemas and the backend JSON Schema snapshots
 * (`npm run schema:sync` regenerates them from `kestrel schema <kind>`).
 */
import { describe, expect, it } from 'vitest';
import type { z } from 'zod';
import agentSpecSchema from './schemas/agent_spec.schema.json';
import apiSchema from './schemas/api_events.schema.json';
import chatSchema from './schemas/chat_events.schema.json';
import variantSetSchema from './schemas/variant_set.schema.json';
import * as P from './protocols';
import * as W from './workspaceSchemas';

type Def = {
  properties?: Record<string, { const?: string; enum?: string[]; items?: unknown }>;
  required?: string[];
  enum?: string[];
  $defs?: Record<string, Def>;
};
const chat = (chatSchema as Def).$defs!;
const api = (apiSchema as Def).$defs!;
const agent = agentSpecSchema as Def;
const vsets = variantSetSchema as Def;

const sortedKeys = (o: object) => Object.keys(o).sort();

const chatObjects: [string, z.ZodObject, string][] = [
  ['UserMessageEvent', P.UserMessageEvent, 'user_message'],
  ['AssistantDelta', P.AssistantDelta, 'assistant_delta'],
  ['AssistantMessage', P.AssistantMessage, 'assistant_message'],
  ['ToolCall', P.ToolCall, 'tool_call'],
  ['PermissionRequest', P.PermissionRequest, 'permission_request'],
  ['FilesTouched', P.FilesTouched, 'files_touched'],
  ['ChatError', P.ChatError, 'error'],
  ['TurnEnd', P.TurnEnd, 'turn_end'],
  ['UserMessage', P.UserMessage, 'user_message'],
  ['PermissionResponse', P.PermissionResponse, 'permission_response'],
  ['Cancel', P.Cancel, 'cancel'],
];
const apiObjects: [string, z.ZodObject, string][] = [
  ['FileChanged', P.FileChanged, 'file_changed'],
  ['JobStatus', P.JobStatus, 'job_status'],
  ['Heartbeat', P.Heartbeat, 'heartbeat'],
];

describe('kestrel.chat/v1 parity', () => {
  it.each(chatObjects)('%s fields and type tag', (name, zod, tag) => {
    const def = chat[name]!;
    expect(sortedKeys(zod.shape)).toEqual(sortedKeys(def.properties ?? {}));
    expect(def.properties!.type!.const).toBe(tag);
    // every field the backend requires is required here too (no silently optional fields)
    for (const req of def.required ?? []) {
      const field = zod.shape[req];
      expect(field, `${name}.${req}`).toBeDefined();
    }
  });
  it('PermissionCost fields', () => {
    expect(sortedKeys(P.PermissionCost.shape)).toEqual(
      sortedKeys(chat.PermissionCost!.properties ?? {})
    );
  });
  it('enums', () => {
    expect([...P.ToolState.options].sort()).toEqual(
      [...chat.ToolCall!.properties!.state!.enum!].sort()
    );
    expect([...P.TurnEndReason.options].sort()).toEqual(
      [...chat.TurnEnd!.properties!.reason!.enum!].sort()
    );
    expect([...P.PermissionKind.options].sort()).toEqual(
      [...chat.PermissionRequest!.properties!.kind!.enum!].sort()
    );
    expect([...P.PermissionResponse.shape.decision.options].sort()).toEqual(
      [...chat.PermissionResponse!.properties!.decision!.enum!].sort()
    );
  });
  it('protocol id and event/client type sets are exactly the backend', () => {
    expect(P.CHAT_PROTOCOL).toBe('kestrel.chat/v1');
    const root = chatSchema as unknown as { properties: Record<string, { const?: string }> };
    expect(root.properties.protocol!.const).toBe(P.CHAT_PROTOCOL);
    const serverTypes = P.ChatEvent.options.map(o => o.shape.type.value).sort();
    expect(serverTypes).toEqual(
      [
        'assistant_delta',
        'assistant_message',
        'error',
        'files_touched',
        'permission_request',
        'tool_call',
        'turn_end',
        'user_message',
      ].sort()
    );
    const clientTypes = P.ChatClientMessage.options.map(o => o.shape.type.value).sort();
    expect(clientTypes).toEqual(['cancel', 'permission_response', 'user_message']);
  });
  it('has no scientific-approval message anywhere in the protocol', () => {
    const all = JSON.stringify(chatSchema).toLowerCase();
    expect(all).not.toMatch(/approve_variant|prereg|lock_hash/);
    for (const o of [...P.ChatEvent.options, ...P.ChatClientMessage.options]) {
      expect(o.shape.type.value).not.toMatch(/approv|reject|lock|review/);
    }
  });
});

describe('kestrel.api_events/v1 parity', () => {
  it.each(apiObjects)('%s fields and type tag', (name, zod, tag) => {
    const def = api[name]!;
    expect(sortedKeys(zod.shape)).toEqual(sortedKeys(def.properties ?? {}));
    expect(def.properties!.type!.const).toBe(tag);
  });
  it('enums', () => {
    expect([...P.FileChanged.shape.by.options].sort()).toEqual(
      [...api.FileChanged!.properties!.by!.enum!].sort()
    );
    expect(P.JobState.options).toEqual(['queued', 'running', 'done', 'failed', 'cancelled']);
  });
});

describe('AgentSpec / VariantSet file parity', () => {
  it('AgentSpec fields', () => {
    expect(sortedKeys(W.AgentSpec.shape)).toEqual(sortedKeys(agent.properties ?? {}));
    expect(sortedKeys(W.AgentComponent.shape)).toEqual(
      sortedKeys(agent.$defs!.AgentComponent!.properties ?? {})
    );
    expect(sortedKeys(W.AdapterHandle.shape)).toEqual(
      sortedKeys(agent.$defs!.AdapterHandle!.properties ?? {})
    );
    expect([...W.ComponentKind.options].sort()).toEqual(
      [...agent.$defs!.ComponentKind!.enum!].sort()
    );
  });
  it('VariantSet file fields', () => {
    expect(sortedKeys(W.VariantSetFile.shape)).toEqual(sortedKeys(vsets.properties ?? {}));
  });
});
