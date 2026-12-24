/** M34 multi-agent assistant: English/Tamil questions, verified answers with citations. */
import { useState } from "react";
import { post, useApi } from "../api/useApi";
import { Async, Btn, Empty, ErrorBox, Notice, PageHeader, Panel, Pill, Status } from "../components/kit";
import { useBase } from "../project/ProjectContext";

/* eslint-disable @typescript-eslint/no-explicit-any */
interface Msg { id: string; seq: number; role: string; language: string; content: string; output: any; trace: any[]; created_at: string }
interface Conv { id: string; title: string; updated_at: string }

const EXAMPLES = ["Find suitable check dam locations in this village.", "Suggest a conservation plan within Rs. 50 lakhs.",
  "Which sites involve private land?", "Compare these three sites.", "Show the proposed 3D model.",
  "ரூ. 50 லட்சத்திற்குள் ஒரு நீர் சேமிப்பு திட்டத்தை பரிந்துரை செய்"];

export function AssistantPage() {
  const base = useBase();
  const agents = useApi<any>("/assistant/agents");
  const convs = useApi<Conv[]>(base && `${base}/assistant/conversations`);
  const [cid, setCid] = useState<string | null>(null);
  const conv = useApi<{ messages: Msg[] }>(base && cid ? `${base}/assistant/conversations/${cid}` : null);
  const [q, setQ] = useState("");
  const [allow, setAllow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);

  const send = async (text: string) => {
    if (!base || !text.trim()) return;
    setBusy(true); setErr(null);
    try {
      const r = await post<{ conversation_id: string }>(`${base}/assistant/ask`, { query: text, conversation_id: cid ?? undefined, allow_actions: allow });
      setQ(""); setCid(r.conversation_id); conv.reload(); convs.reload();
    } catch (e) { setErr(e); } finally { setBusy(false); }
  };

  return (
    <>
      <PageHeader title="Assistant" subtitle="Ask in English or Tamil. Answers come from the project's agents and stored records, and are checked before they are shown." />
      <div className="grid gap-4 xl:grid-cols-[16rem_1fr_18rem]">
        <Panel title="Conversations" actions={<Btn variant="ghost" onClick={() => setCid(null)}>New</Btn>}>
          <Async state={convs} empty={(c) => (c.length ? null : "No conversations yet.")}>
            {(c) => (
              <ul className="space-y-1 text-sm">
                {c.map((x) => <li key={x.id}><button onClick={() => setCid(x.id)} className={`w-full truncate rounded px-2 py-1 text-left ${cid === x.id ? "bg-teal-700 text-white" : "hover:bg-teal-100"}`}>{x.title}</button></li>)}
              </ul>
            )}
          </Async>
        </Panel>
        <div className="space-y-3">
          <Panel>
            {!cid ? (
              <div className="space-y-2">
                <Empty>Start a conversation. Examples:</Empty>
                <div className="flex flex-wrap gap-2">{EXAMPLES.map((e) => <Btn key={e} variant="secondary" onClick={() => send(e)} disabled={busy}>{e}</Btn>)}</div>
              </div>
            ) : (
              <Async state={conv}>
                {(c) => (
                  <ol className="space-y-3" aria-live="polite">
                    {c.messages.map((m) => m.role === "user" ? (
                      <li key={m.id} className="ml-auto max-w-[80%] rounded-lg bg-navy-800 px-3 py-2 text-sm text-white" lang={m.language}>{m.content}</li>
                    ) : (
                      <li key={m.id} className="max-w-[95%] space-y-2 rounded-lg border border-navy-100 bg-white p-3 text-sm" lang={m.language}>
                        <div className="flex flex-wrap items-center gap-2">
                          <Pill value={m.output.intent} />
                          {m.output.verification?.passed ? <Status tone="good">verified against tool output</Status> : <Status tone="critical">verification failed</Status>}
                          {m.output.llm?.used && <Status tone={m.output.llm.accepted ? "info" : "warn"}>{m.output.llm.accepted ? "rephrased by language model" : "model answer discarded"}</Status>}
                          {m.output.actions_taken?.length > 0 && <Status tone="warn">action: {m.output.actions_taken.join(", ")}</Status>}
                        </div>
                        <p className="whitespace-pre-line text-navy-900">{m.content}</p>
                        {m.output.warnings?.length > 0 && <Notice tone="warn"><ul className="list-disc pl-4">{m.output.warnings.map((w: string) => <li key={w}>{w}</li>)}</ul></Notice>}
                        <details><summary className="cursor-pointer text-xs text-teal-800">Sources ({m.output.citations?.length ?? 0})</summary>
                          <ul className="mt-1 space-y-0.5 text-xs text-slate-600">{(m.output.citations ?? []).map((c: any, i: number) => (
                            <li key={i}>{c.via}: {Object.entries(c).filter(([k]) => k !== "via").map(([k, v]) => `${k}=${String(v).slice(0, 36)}`).join(", ")}</li>))}</ul>
                        </details>
                        <details><summary className="cursor-pointer text-xs text-teal-800">Execution trace ({m.trace.length} steps)</summary>
                          <ol className="mt-1 space-y-0.5 text-xs text-slate-600">{m.trace.map((t: any, i: number) => (
                            <li key={i}>{t.node}{t.agent ? ` · ${t.agent}.${t.tool}` : ""}{t.ok === false ? ` · ${t.error}` : ""} · {t.ms} ms</li>))}</ol>
                        </details>
                      </li>
                    ))}
                  </ol>
                )}
              </Async>
            )}
          </Panel>
          <ErrorBox error={err} />
          <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); send(q); }}>
            <label className="min-w-[16rem] flex-1 text-sm"><span className="sr-only">Question</span>
              <textarea value={q} onChange={(e) => setQ(e.target.value)} rows={2} placeholder="Ask about sites, water, costs, permissions… (English or தமிழ்)"
                className="w-full rounded-md border border-slate-300 px-2 py-1.5" /></label>
            <label className="flex items-center gap-1 text-xs text-slate-700"><input type="checkbox" checked={allow} onChange={(e) => setAllow(e.target.checked)} /> Allow actions (drafts only)</label>
            <Btn type="submit" disabled={busy || !q.trim()}>{busy ? "Working…" : "Ask"}</Btn>
          </form>
        </div>
        <Panel title="Agents">
          <Async state={agents}>
            {(a) => (
              <div className="space-y-2 text-xs">
                <p>{a.count} agents · language model: <strong>{a.llm.provider}</strong>{a.llm.available ? "" : " (deterministic answers)"}</p>
                <ul className="space-y-1">
                  <li><strong>orchestrator</strong> — {a.orchestrator.kind}</li>
                  {a.agents.map((x: any) => <li key={x.agent}><strong>{x.agent.replaceAll("_", " ")}</strong> — {x.tools.length} tools</li>)}
                </ul>
                <p className="text-slate-500">{a.retrieval.note}</p>
              </div>
            )}
          </Async>
        </Panel>
      </div>
    </>
  );
}
