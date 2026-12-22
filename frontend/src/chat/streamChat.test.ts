import { afterEach, expect, test, vi } from "vitest";
import streamChat from "./streamChat";

afterEach(() => vi.unstubAllGlobals());

function mockStream(content: string) {
  // A network chunk can split both an event boundary and a UTF-8 character.
  const bytes = new TextEncoder().encode(content);
  let position = 0;
  const reader = {
    read: async () => position === bytes.length
      ? { done: true }
      : { done: false, value: bytes.slice(position, ++position) },
    cancel: vi.fn().mockResolvedValue(undefined),
    releaseLock: vi.fn(),
  };
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, body: { getReader: () => reader } }));
  return reader;
}

test("streams Markdown and Unicode across fragmented responses", async () => {
  const event = JSON.stringify({ status: 200, message: "Café\n\n**yes**" });
  const reader = mockStream(`data: ${event}\n\ndata: [DONE]\n\n`);
  const append = vi.fn();
  await streamChat("site", "question", append, new AbortController().signal);
  expect(append).toHaveBeenCalledWith("Café\n\n**yes**");
  expect(reader.releaseLock).toHaveBeenCalled();
});

test("a truncated response is reported and releases the stream", async () => {
  const reader = mockStream('data: {"message": "part');
  await expect(streamChat("site", "question", vi.fn(), new AbortController().signal))
    .rejects.toThrow("ended early");
  expect(reader.cancel).toHaveBeenCalled();
});

test("a busy API is reported without opening a stream", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ status: 429, ok: false }));
  await expect(streamChat("site", "question", vi.fn(), new AbortController().signal))
    .rejects.toThrow("Chat is busy");
});
