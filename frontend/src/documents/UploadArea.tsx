import { useRef, useState } from "react";
import { Upload, message } from "antd";
import type { UploadFile, UploadProps } from "antd";
import { InboxOutlined } from "@ant-design/icons";

import { uploadFile } from "./api";

interface UploadAreaProps {
  site: string;
  onUploaded: () => void;
}

export default function UploadArea({ site, onUploaded }: UploadAreaProps) {
  const [fileList, setFileList] = useState<UploadFile[]>([]);
  const queue = useRef(Promise.resolve());
  const props: UploadProps = {
    name: "uploaded_files",
    multiple: true,
    fileList,
    beforeUpload(file) {
      if (!file.size || file.size > 32 * 1024 * 1024) {
        message.error(`${file.name} must have content and be at most 32 MiB.`);
        return Upload.LIST_IGNORE;
      }
    },
    customRequest: ({ file, onSuccess, onError }) => {
      if (!(file instanceof File)) return;
      const controller = new AbortController();
      // Ant invokes this for every selected file at once. Keep one transfer
      // active per browser, and allow removal to cancel queued files too.
      queue.current = queue.current.then(async () => {
        if (controller.signal.aborted) return;
        try {
          const result = await uploadFile(file, site, controller.signal);
          if (controller.signal.aborted) return;
          onSuccess?.(result);
          onUploaded();
        } catch (error) {
          if (controller.signal.aborted) return;
          const failure = error instanceof Error ? error : new Error("Upload failed.");
          onError?.(failure);
          message.error(`Could not upload ${file.name}. ${failure.message}`);
        }
      });
      return { abort: () => controller.abort() };
    },
    onChange({ file, fileList: next }) {
      if (file.status === "done") {
        message.success(`${file.name} uploaded. Check its search status below.`);
      }
      setFileList(next.every((item) => item.status === "done") ? [] : next);
    },
  };

  return (
    <Upload.Dragger {...props}>
      <p className="ant-upload-drag-icon">
        <InboxOutlined />
      </p>
      <p className="ant-upload-text">Click or drag files here to upload</p>
      <p className="ant-upload-hint">Up to 32 MiB per file. Stay on this page until uploads finish.</p>
    </Upload.Dragger>
  );
}
