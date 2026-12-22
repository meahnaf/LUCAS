import { useState, useEffect } from "react";
import { Alert, Button, Space } from "antd";
import { ReloadOutlined } from "@ant-design/icons";

import DocumentTable from "./DocumentTable";
import UploadArea from "./UploadArea";
import { PAGE_SIZE, fetchDocuments, type DocumentRow } from "./api";

export default function Directory({ site }: { site: string }) {
  const [files, setFiles] = useState<DocumentRow[]>([]);
  const [cursors, setCursors] = useState([""]);
  const [refresh, setRefresh] = useState(0);
  const [error, setError] = useState(false);
  const [loading, setLoading] = useState(true);
  const after = cursors[cursors.length - 1];
  const refreshDirectory = () => setRefresh((value) => value + 1);

  useEffect(() => {
    const controller = new AbortController();
    let timer: number | undefined;
    setLoading(true);

    const load = async () => {
      try {
        const rows = await fetchDocuments(site, after, controller.signal);
        if (controller.signal.aborted) return;
        if (!rows.length && after) {
          // The last document on this page was removed.
          setCursors((history) => history.slice(0, -1));
          return;
        }
        setError(false);
        setFiles(rows);
        if (rows.slice(0, PAGE_SIZE).some((row) => ["pending", "processing"].includes(row.index_status))) {
          timer = window.setTimeout(load, 4000);
        }
      } catch {
        if (controller.signal.aborted) return;
        setError(true);
        timer = window.setTimeout(load, 8000);
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    };

    load();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [site, after, refresh]);

  return (
    <div className="h-full overflow-y-auto">
      <div className="w-full max-w-5xl mx-auto p-4 space-y-5">
        <UploadArea site={site} onUploaded={refreshDirectory} />
        <div className="flex items-center justify-between gap-2">
          <h2 className="font-medium dark:text-white">Documents</h2>
          <Button icon={<ReloadOutlined />} onClick={refreshDirectory} loading={loading}>Refresh</Button>
        </div>
        {error && <Alert type="error" message="Files are temporarily unavailable. Retrying…" />}
        <DocumentTable
          key={after}
          rows={error ? [] : files.slice(0, PAGE_SIZE)}
          site={site}
          loading={loading}
          onDelete={refreshDirectory}
        />
        <Space className="float-right pb-4 dark:text-white">
          <Button
            disabled={!after || loading}
            onClick={() => setCursors(cursors.slice(0, -1))}
          >Previous</Button>
          Page {cursors.length}
          <Button
            disabled={files.length <= PAGE_SIZE || loading || error}
            onClick={() => setCursors([...cursors, files[PAGE_SIZE - 1].name])}
          >Next</Button>
        </Space>
      </div>
    </div>
  );
}
