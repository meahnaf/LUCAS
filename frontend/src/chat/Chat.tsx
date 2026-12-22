import { useEffect, useRef, useState } from "react";
import { Button, Input } from "antd";
import { ArrowUpOutlined } from "@ant-design/icons";

import ChatMessage, { type Message } from "./ChatMessage";
import streamChat from "./streamChat";

export default function Chat({ site }: { site: string }) {
  const [messages, setMessages] = useState<Message[]>([
    { role: "assistant", content: "What would you like to know about this site's documents?" },
  ]);
  const [loading, setLoading] = useState(false);
  const [prompt, setPrompt] = useState("");
  const active = useRef<AbortController | null>(null);

  useEffect(() => () => active.current?.abort(), []);

  async function submit() {
    const question = prompt.trim();
    if (!question || active.current) return;

    const controller = new AbortController();
    active.current = controller;
    setLoading(true);
    setPrompt("");
    setMessages((messages) => [
      ...messages,
      { role: "user", content: question },
      { role: "assistant", content: "", loading: true },
    ]);

    const append = (content: string) => {
      if (controller.signal.aborted) return;
      setMessages((messages) => {
        const last = messages[messages.length - 1];
        return [...messages.slice(0, -1), { ...last, content: last.content + content, loading: false }];
      });
    };

    try {
      await streamChat(site, question, append, controller.signal);
      append("");
    } catch (error) {
      append("\n\n" + (error instanceof Error ? error.message : "Chat request failed."));
    } finally {
      active.current = null;
      if (!controller.signal.aborted) setLoading(false);
    }
  }

  return (
    <div className="flex flex-col h-full w-full max-w-3xl mx-auto">
      <div className="flex-1 overflow-y-auto p-5">
        <div className="flex flex-col gap-8">
          {messages.map((entry, index) => <ChatMessage key={index} {...entry} />)}
        </div>
      </div>
      <form className="p-4" onSubmit={(event) => { event.preventDefault(); submit(); }}>
        <div className="flex gap-3">
          <Input
            aria-label="Question"
            placeholder="Ask a question"
            size="large"
            value={prompt}
            maxLength={2000}
            onChange={(event) => setPrompt(event.target.value)}
          />
          <Button
            aria-label="Send question"
            loading={loading}
            size="large"
            type="primary"
            htmlType="submit"
            icon={<ArrowUpOutlined />}
          />
        </div>
        <p className="text-center text-gray-500 mt-1 text-sm">AI can make mistakes. Verify important information.</p>
      </form>
    </div>
  );
}
