interface ChatEvent {
  status: number;
  message: string;
}

export default async function streamChat(
  siteId: string,
  prompt: string,
  onMessage: (message: string) => void,
  signal: AbortSignal
): Promise<void> {
  const response = await fetch(`/api/sites/${encodeURIComponent(siteId)}/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({ message: prompt }),
    signal,
  });
  if (response.status === 429) throw new Error("Chat is busy. Try again shortly.");
  if (!response.ok || !response.body) {
    throw new Error("Chat is temporarily unavailable. Try again.");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) {
        throw new Error("The response ended early. Try again.");
      }
      buffer += decoder.decode(value, { stream: true });
      let end = buffer.indexOf("\n\n");
      while (end !== -1) {
        const frame = buffer.slice(0, end);
        buffer = buffer.slice(end + 2);
        if (frame.startsWith("data: ")) {
          const data = frame.slice(6);
          if (data === "[DONE]") return;
          const event: ChatEvent = JSON.parse(data);
          if (event.status !== 200) throw new Error(event.message);
          onMessage(event.message);
        }
        end = buffer.indexOf("\n\n");
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
