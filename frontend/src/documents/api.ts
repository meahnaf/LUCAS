export interface DocumentRow {
  size: number;
  name: string;
  last_modified: string;
  index_status: "pending" | "processing" | "indexed" | "failed";
}

export const PAGE_SIZE = 10;

async function directoryRequest(site: string, path: string, options: RequestInit) {
  const response = await fetch(`/api/sites/${encodeURIComponent(site)}/files${path}`, options);
  if (!response.ok) {
    // The API sends a detail string, but gateway errors may have an HTML body.
    const error = await response.json().catch(() => null);
    throw new Error(typeof error?.detail === "string" ? error.detail : `Request failed (${response.status}).`);
  }
  return response;
}

export async function fetchDocuments(
  site: string,
  after: string,
  signal: AbortSignal
): Promise<DocumentRow[]> {
  // One extra row tells us if another page exists without counting the entire site.
  const query = new URLSearchParams({ after, limit: String(PAGE_SIZE + 1) });
  const response = await directoryRequest(site, `?${query}`, { signal, cache: "no-store" });
  return response.json();
}

export async function uploadFile(file: File, site: string, signal: AbortSignal) {
  const body = new FormData();
  body.append("uploaded_files", file);
  const response = await directoryRequest(site, "/upload", { method: "POST", body, signal });
  return response.json();
}

export async function fileAction(site: string, names: string[], action: "download" | "delete") {
  const response = await directoryRequest(site, `/${action}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ selected_files: names }),
  });
  if (action === "download") {
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = names.length === 1 ? `${names[0]}.zip` : "documents.zip";
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}
