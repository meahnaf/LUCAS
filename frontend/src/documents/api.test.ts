import { afterEach, expect, test, vi } from "vitest";
import { fetchDocuments, fileAction, PAGE_SIZE } from "./api";

afterEach(() => vi.unstubAllGlobals());

test("directory pages preserve special characters and request one lookahead row", async () => {
  const name = "A&B #2 + café.pdf";
  const request = vi.fn().mockResolvedValue({ ok: true, json: async () => [] });
  vi.stubGlobal("fetch", request);
  const controller = new AbortController();
  await fetchDocuments("site", name, controller.signal);
  const [path, options] = request.mock.calls[0];
  const url = new URL(path, "https://example.com");
  expect(url.pathname).toEqual("/api/sites/site/files");
  expect(url.searchParams.get("after")).toEqual(name);
  expect(url.searchParams.get("limit")).toEqual(String(PAGE_SIZE + 1));
  expect(options.signal).toBe(controller.signal);
});

test("bulk deletion submits only the selected names to the selected site", async () => {
  const request = vi.fn().mockResolvedValue({ ok: true });
  vi.stubGlobal("fetch", request);
  const files = ["one.pdf", "two.txt"];
  await fileAction("site", files, "delete");
  const [path, options] = request.mock.calls[0];
  expect(path).toEqual("/api/sites/site/files/delete");
  expect(JSON.parse(options.body)).toEqual({ selected_files: files });
});

test("file actions show the API error without starting a download", async () => {
  const detail = "Selected files exceed the download limit";
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 413, json: async () => ({ detail }) }));
  await expect(fileAction("site", ["file.pdf"], "download")).rejects.toThrow(detail);
});
