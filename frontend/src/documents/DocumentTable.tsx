import { useState } from "react";
import { Space, Table, Button, Popconfirm, message } from "antd";
import { DownloadOutlined, DeleteOutlined } from "@ant-design/icons";

import { fileAction, type DocumentRow } from "./api";

interface Props {
  rows: DocumentRow[];
  loading: boolean;
  site: string;
  onDelete: () => void;
}

const statusLabels = {
  pending: "Queued",
  processing: "Indexing",
  indexed: "Ready",
  failed: "Failed",
};

export default function DocumentTable({ rows, site, onDelete, loading }: Props) {
  const [selected, setSelected] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  // Only offer actions for names still visible after a background refresh.
  const visible = selected.filter((name) => rows.some((row) => row.name === name));

  async function run(names: string[], action: "download" | "delete") {
    setBusy(true);
    try {
      await fileAction(site, names, action);
      if (action === "delete") {
        message.success("Deleted successfully.");
        setSelected([]);
        onDelete();
      }
    } catch (error) {
      message.error(error instanceof Error ? error.message : "File request failed.");
    } finally {
      setBusy(false);
    }
  }

  function actions(names: string[], bulk = false) {
    const label = bulk ? `${names.length} selected` : names[0];
    return (
      <Space>
        <Button
          icon={<DownloadOutlined />}
          aria-label={`Download ${label}`}
          disabled={busy}
          onClick={() => run(names, "download")}
        >
          {bulk && "Download ZIP"}
        </Button>
        <Popconfirm
          title={`Delete ${label}?`}
          description="This also removes the selected content from search."
          okText="Delete"
          okButtonProps={{ danger: true }}
          onConfirm={() => run(names, "delete")}
        >
          <Button aria-label={`Delete ${label}`} disabled={busy} icon={<DeleteOutlined />} danger>
            {bulk && "Delete selected"}
          </Button>
        </Popconfirm>
      </Space>
    );
  }

  return (
    <>
      {visible.length > 0 && actions(visible, true)}
      <Table<DocumentRow>
        dataSource={rows}
        rowKey="name"
        loading={loading || busy}
        pagination={false}
        scroll={{ x: 720 }}
        rowSelection={{ selectedRowKeys: visible, onChange: (keys) => setSelected(keys.map(String)) }}
      >
        <Table.Column title="Document name" dataIndex="name" className="break-all" />
        <Table.Column title="Bytes" dataIndex="size" render={(size: number) => size.toLocaleString()} />
        <Table.Column
          title="Search status"
          dataIndex="index_status"
          render={(status: DocumentRow["index_status"]) => statusLabels[status]}
        />
        <Table.Column title="Uploaded (UTC)" dataIndex="last_modified" />
        <Table.Column title="Actions" key="actions" render={(_, row: DocumentRow) => actions([row.name])} />
      </Table>
    </>
  );
}
