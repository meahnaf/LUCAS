import { lazy, Suspense, useEffect, useState } from "react";
import { Alert, Button, ConfigProvider, Segmented, Select, Spin, theme } from "antd";
import { FolderOutlined, RobotOutlined } from "@ant-design/icons";
import { Navigate, Route, Routes, useMatch, useNavigate } from "react-router-dom";

const Chat = lazy(() => import("./chat/Chat"));
const Directory = lazy(() => import("./documents/Directory"));
const colorScheme = window.matchMedia("(prefers-color-scheme: dark)");

interface Site {
  id: string;
  name: string;
}

export default function App() {
  const navigate = useNavigate();
  const documents = useMatch("/documents");
  const [dark, setDark] = useState(colorScheme.matches);
  const [sites, setSites] = useState<Site[]>([]);
  const [site, setSite] = useState("");
  const [error, setError] = useState(false);

  useEffect(() => {
    const update = () => setDark(colorScheme.matches);
    colorScheme.addEventListener("change", update);
    return () => colorScheme.removeEventListener("change", update);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    async function loadSites() {
      try {
        const response = await fetch("/api/sites", { signal: controller.signal });
        if (!response.ok) throw new Error();
        const sites: Site[] = await response.json();
        if (!sites.length) throw new Error();
        setSites(sites);
        setSite(sites[0].id);
      } catch {
        if (!controller.signal.aborted) setError(true);
      }
    }
    loadSites();
    return () => controller.abort();
  }, []);

  return (
    <ConfigProvider theme={{ algorithm: dark ? theme.darkAlgorithm : theme.defaultAlgorithm }}>
      <main className="flex flex-col h-dvh bg-white dark:bg-black dark:text-white">
        <header className="w-full max-w-5xl mx-auto px-4 py-5 flex flex-wrap items-center gap-3">
          <h1 className="text-xl font-semibold tracking-wide mr-auto">LUCAS</h1>
          <Segmented
            size="large"
            value={documents ? "documents" : "chat"}
            options={[
              { label: "Chat", value: "chat", icon: <RobotOutlined /> },
              { label: "Documents", value: "documents", icon: <FolderOutlined /> },
            ]}
            onChange={(tab) => navigate(`/${tab}`)}
          />
          {site && (
            <div className="flex items-center gap-2 w-full md:w-80">
              <img
                key={site}
                src={`/sites/${encodeURIComponent(site)}.png`}
                className="h-10 w-14 rounded bg-white object-contain p-1"
                alt=""
                onError={(event) => (event.currentTarget.hidden = true)}
              />
              <Select
                aria-label="Site"
                className="flex-1 min-w-0"
                size="large"
                showSearch
                optionFilterProp="label"
                value={site}
                options={sites.map(({ id, name }) => ({ value: id, label: name }))}
                onChange={setSite}
              />
            </div>
          )}
        </header>
        {/* Changing site unmounts the active view and cancels its requests. */}
        <div key={site} className="flex-1 overflow-hidden">
          {error ? (
            <Alert
              type="error"
              message="Unable to load sites."
              action={<Button onClick={() => window.location.reload()}>Retry</Button>}
            />
          ) : site ? (
            <Suspense fallback={<Spin fullscreen />}>
              <Routes>
                <Route path="/chat" element={<Chat site={site} />} />
                <Route path="/documents" element={<Directory site={site} />} />
                <Route path="*" element={<Navigate to="/chat" replace />} />
              </Routes>
            </Suspense>
          ) : <Spin fullscreen />}
        </div>
      </main>
    </ConfigProvider>
  );
}
