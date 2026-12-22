import { memo, useState } from "react";
import { Button, Spin, message } from "antd";
import { CheckOutlined, CopyOutlined } from "@ant-design/icons";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";

export interface Message {
  role: "user" | "assistant";
  content: string;
  loading?: boolean;
}

// Streaming updates should only re-render the last answer.
export default memo(function ChatMessage({ role, content, loading }: Message) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(content);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      message.error("Unable to copy the answer.");
    }
  }

  if (role === "user") {
    return <div className="self-end max-w-[85%] break-words rounded-lg bg-gray-100 dark:bg-neutral-800 p-3">{content}</div>;
  }
  return (
    <div className="flex gap-3 items-start">
      <img src="/logo.png" alt="LUCAS" className="w-7 h-7 rounded-lg" />
      {loading ? <Spin size="small" /> : (
        <div className="min-w-0 break-words">
          <Markdown
            remarkPlugins={[remarkGfm]}
            skipHtml
            disallowedElements={["img"]}
            className="answer"
            components={{
              table: ({ children }) => <div className="overflow-x-auto"><table>{children}</table></div>,
            }}
          >
            {content}
          </Markdown>
          <Button
            type="text"
            size="small"
            className="mt-2"
            aria-label="Copy answer"
            icon={copied ? <CheckOutlined /> : <CopyOutlined />}
            onClick={copy}
          />
        </div>
      )}
    </div>
  );
});
