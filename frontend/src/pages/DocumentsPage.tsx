/** Document management (M29): folders, upload, search, checksum verification, packages. */
import { useState } from "react";
import { download, post, upload, useApi } from "../api/useApi";
import { Async, Btn, DataTable, Empty, ErrorBox, Input, Notice, PageHeader, Panel, Pill, Select, Tabs, date } from "../components/kit";
import { useBase, useProject } from "../project/ProjectContext";

/* eslint-disable @typescript-eslint/no-explicit-any */
interface Folder { code: string; name: string; path: string; documents: number }
interface Doc { id: string; title: string; folder_code: string | null; folder: string; doc_type: string | null; access_level: string;
  current_version: number; current: { file_name: string; sha256: string; size_bytes: number; verify_status: string; uploaded_at: string } | null }
interface Hit { id: string; title: string; folder: string; doc_type: string | null; version: number; snippet: string }

type Tab = "files" | "search" | "packages";

export function DocumentsPage() {
  const base = useBase();
  const { project } = useProject();
  const [tab, setTab] = useState<Tab>("files");
  const [folder, setFolder] = useState("all");
  const folders = useApi<{ folders: Folder[] }>(base && `${base}/documents/folders`);
  const docs = useApi<Doc[]>(base && `${base}/documents${folder === "all" ? "" : `?folder=${folder}`}`);
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const hits = useApi<Hit[]>(base && query ? `${base}/documents/search?q=${encodeURIComponent(query)}` : null);
  const pkgs = useApi<{ packages: { id: string; name: string; officer_designation: string; purpose: string }[] }>(base && `${base}/documents/packages`);
  const [pkg, setPkg] = useState<string | null>(null);
  const pack = useApi<any>(base && pkg ? `${base}/documents/packages/${pkg}` : null);
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [upFolder, setUpFolder] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const [verify, setVerify] = useState<Record<string, string>>({});

  const doUpload = async () => {
    if (!file || !base) return;
    setBusy(true); setErr(null);
    const f = new FormData();
    f.append("file", file);
    if (title) f.append("title", title);
    if (upFolder) f.append("folder_code", upFolder);
    try { await upload(`${base}/documents`, f); setFile(null); setTitle(""); docs.reload(); folders.reload(); }
    catch (e) { setErr(e); } finally { setBusy(false); }
  };
  const doVerify = async (d: Doc) => {
    try {
      const r = await post<{ versions?: { status: string }[]; results?: { status: string }[] }>(`${base}/documents/${d.id}/verify`);
      const st = (r.versions ?? r.results ?? []).map((v) => v.status);
      setVerify((v) => ({ ...v, [d.id]: st.every((s) => s === "ok") ? "ok" : st.find((s) => s !== "ok") ?? "unknown" }));
    } catch (e) { setErr(e); }
  };
  const folderOpts = [{ value: "all", label: "All folders" }, ...(folders.data?.folders ?? []).map((f) => ({ value: f.code, label: `${f.path} (${f.documents})` }))];

  return (
    <>
      <PageHeader title="Documents" subtitle="Project document organizer with versions, checksums and access levels."
        actions={<Btn variant="secondary" onClick={() => download(`${base}/documents/export.zip`, `${project?.code ?? "project"}_documents.zip`).catch(setErr)}>Export ZIP</Btn>} />
      <ErrorBox error={err} />
      <Tabs value={tab} onChange={setTab} tabs={[{ key: "files", label: "Files" }, { key: "search", label: "Search" }, { key: "packages", label: "Officer packages" }]} />
      {tab === "files" && (
        <div className="grid gap-4 lg:grid-cols-[1fr_20rem]">
          <Panel title="Files" actions={<Select label="Folder" value={folder} onChange={setFolder} options={folderOpts} />}>
            <Async state={docs} empty={(d) => (d.length ? null : "No documents in this folder.")}>
              {(d) => (
                <DataTable rows={d} rowKey={(x) => x.id} columns={[
                  { key: "title", label: "Title" },
                  { key: "folder", label: "Folder" },
                  { key: "doc_type", label: "Type", value: (x) => (x.doc_type ?? "unclassified").replaceAll("_", " ") },
                  { key: "access_level", label: "Access", render: (x) => <Pill value={x.access_level} /> },
                  { key: "v", label: "Ver.", align: "right", value: (x) => x.current_version },
                  { key: "uploaded", label: "Uploaded", value: (x) => date(x.current?.uploaded_at) },
                  { key: "check", label: "Checksum", render: (x) => (
                    <span className="flex items-center gap-2">
                      <Pill value={verify[x.id] ?? x.current?.verify_status ?? "—"} />
                      <Btn variant="ghost" onClick={(e) => { e.stopPropagation(); doVerify(x); }}>Re-check</Btn>
                    </span>) },
                  { key: "dl", label: "", render: (x) => x.current && (
                    <Btn variant="ghost" onClick={() => download(`${base}/documents/${x.id}/versions/${x.current_version}/download`, x.current!.file_name).catch(setErr)}>Download</Btn>) },
                ]} />
              )}
            </Async>
          </Panel>
          <Panel title="Upload">
            <div className="space-y-2">
              <input type="file" aria-label="File" onChange={(e) => setFile(e.target.files?.[0] ?? null)} className="text-sm" />
              <Input label="Title (optional)" value={title} onChange={(e) => setTitle(e.target.value)} />
              <Select label="Folder" value={upFolder} onChange={setUpFolder}
                options={[{ value: "", label: "Classify automatically" }, ...(folders.data?.folders ?? []).map((f) => ({ value: f.code, label: f.path }))]} />
              <Btn disabled={!file || busy} onClick={doUpload}>{busy ? "Uploading…" : "Upload"}</Btn>
              <p className="text-xs text-slate-500">Text is extracted (OCR where available) and a SHA-256 checksum is stored for every version.</p>
            </div>
          </Panel>
        </div>
      )}
      {tab === "search" && (
        <Panel title="Full-text search">
          <form className="mb-3 flex gap-2" onSubmit={(e) => { e.preventDefault(); setQuery(q.trim()); }}>
            <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Words in title or text (English or Tamil)"
              aria-label="Search documents" className="w-full max-w-md rounded-md border border-slate-300 px-2 py-1.5 text-sm" />
            <Btn type="submit">Search</Btn>
          </form>
          {!query ? <Empty>Enter search words.</Empty> : (
            <Async state={hits} empty={(h) => (h.length ? null : "No documents match.")}>
              {(h) => (
                <ul className="space-y-2 text-sm">
                  {h.map((x) => <li key={x.id} className="rounded border border-slate-200 p-2"><strong>{x.title}</strong> · {x.folder}<p className="text-slate-600">{x.snippet}</p></li>)}
                </ul>
              )}
            </Async>
          )}
        </Panel>
      )}
      {tab === "packages" && (
        <div className="grid gap-4 lg:grid-cols-[18rem_1fr]">
          <Panel title="Packages">
            <Async state={pkgs}>
              {(p) => (
                <ul className="space-y-1 text-sm">
                  {p.packages.map((x) => (
                    <li key={x.id}><button onClick={() => setPkg(x.id)} className={`w-full rounded px-2 py-1 text-left ${pkg === x.id ? "bg-teal-700 text-white" : "hover:bg-teal-100"}`}>{x.name}</button></li>
                  ))}
                </ul>
              )}
            </Async>
          </Panel>
          {!pkg ? <Empty>Select a package.</Empty> : (
            <Async state={pack}>
              {(p) => (
                <Panel title={p.package.name} actions={<Btn variant="secondary" onClick={() => download(`${base}/documents/packages/${pkg}/download.zip`, `${pkg}.zip`).catch(setErr)}>Download package</Btn>}>
                  <p className="mb-2 text-sm text-slate-600">For: {p.package.officer_designation} · {p.package.purpose}</p>
                  <div className="mb-3">{p.complete ? <Pill value="complete" /> : <Pill value="missing attachments" />}</div>
                  {p.missing_required.length > 0 && (
                    <Notice tone="serious">Missing required: {p.missing_required.map((m: any) => m.name).join("; ")}</Notice>
                  )}
                  {p.permission_records_without_file?.length > 0 && (
                    <Notice tone="warn">Permission records without a file: {p.permission_records_without_file.length}</Notice>
                  )}
                  <div className="mt-3">
                    <DataTable rows={p.items} rowKey={(i: any) => `${i.doc_type}-${i.id}`} columns={[
                      { key: "name", label: "Requirement" }, { key: "requirement", label: "Need" },
                      { key: "title", label: "Document" }, { key: "version", label: "Ver.", align: "right" },
                    ]} />
                  </div>
                  <p className="mt-2 text-xs text-slate-500">{p.notice}</p>
                </Panel>
              )}
            </Async>
          )}
        </div>
      )}
    </>
  );
}
