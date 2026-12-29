// The messages between the canvas, the extension and the engine worker.
import type { Api } from "@volery/engine/graph";

export type Method = keyof Api;
export interface Ask { id: number; method: Method; args: string[] }
export type Answer = { id: number; result: unknown } | { id: number; error: string };
/** `chat` is a file for the agent chat. The extension answers it under the same id. */
export type ToExtension = Ask | { open: string; line: number } | { id: number; chat: { name: string; text: string } };
export type ToCanvas = Answer | { changed: true } | { show: string };
export type ToWorker = Ask | { changed: string[] } | { close: true };
