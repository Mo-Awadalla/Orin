import { useEffect, useId, useState } from "react";
import { Link } from "react-router";
import Button from "../components/ui/button/Button";
import { createHandoff, handoffError, listHandoffOptions, type CitedResult, type HandoffMatter } from "../services/api";

const muted = "text-sm text-gray-600 dark:text-gray-400";
const selectClass = "w-full rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm text-gray-900 focus-visible:outline-2 focus-visible:outline-brand-500 dark:border-gray-700 dark:bg-gray-900 dark:text-white [color-scheme:light] dark:[color-scheme:dark]";
const linkClass = "text-sm font-medium text-brand-600 underline underline-offset-2 dark:text-brand-400";

type ShareTarget = { matter: HandoffMatter; recipient: HandoffMatter["recipients"][number] };
type ShareState =
  | { status: "closed" | "loading" | "optionsError" | "unavailable" | "sign-in" }
  | { status: "choose"; matters: HandoffMatter[]; matterId: number; recipientId: number }
  | { status: "sending" | "retry"; target: ShareTarget }
  | { status: "recorded"; id: number; existed: boolean };

export function HandoffResultContent({ result }: { result: CitedResult }) {
  return <>
    <p className="whitespace-pre-wrap text-sm [overflow-wrap:anywhere]">{result.text}</p>
    <ul className="space-y-2" aria-label="Source citations">
      {result.citations.map((citation, index) => <li key={`${citation.document_id}:${index}`} className="border-l border-gray-300 pl-3 dark:border-gray-700">
        <p className="text-sm font-medium [overflow-wrap:anywhere]">
          {citation.name ?? `Document #${citation.document_id}`}
          {citation.version && <span className={`font-normal ${muted}`}> · {citation.version === "before" ? "Before the change" : "At this check"}</span>}
        </p>
        <blockquote className="mt-1 whitespace-pre-wrap text-sm [overflow-wrap:anywhere]">{citation.quote}</blockquote>
      </li>)}
    </ul>
  </>;
}

export default function ShareResult({ token, runId, result }: { token: string; runId: number; result: CitedResult }) {
  const [state, setState] = useState<ShareState>({ status: "closed" });
  const panelId = useId();
  const loading = state.status === "loading";

  useEffect(() => {
    if (!loading) return;
    const controller = new AbortController();
    listHandoffOptions(token, runId, controller.signal).then(({ matters }) => {
      if (!controller.signal.aborted) setState({ status: "choose", matters, matterId: 0, recipientId: 0 });
    }).catch((error: unknown) => {
      const status = handoffError(error);
      if (!controller.signal.aborted) setState({ status: status === "error" ? "optionsError" : status });
    });
    return () => controller.abort();
  }, [loading, runId, token]);

  async function confirm(target: ShareTarget) {
    setState({ status: "sending", target });
    try {
      const receipt = await createHandoff(token, runId, target.matter.id, target.recipient.id);
      setState({ status: "recorded", ...receipt });
    } catch (error: unknown) {
      const status = handoffError(error);
      setState(status === "error" ? { status: "retry", target } : { status });
    }
  }

  const choosing = state.status === "choose" ? state : null;
  const matter = choosing && choosing.matters.find(({ id }) => id === choosing.matterId);
  const recipient = matter?.recipients.find(({ id }) => id === choosing?.recipientId);
  const submitted = "target" in state ? state.target : null;
  const expanded = state.status !== "closed";
  return <>
    <button type="button" className={`${linkClass} disabled:opacity-50`} aria-expanded={expanded} aria-controls={expanded ? panelId : undefined}
      disabled={state.status === "sending"}
      onClick={() => setState({ status: expanded ? "closed" : "loading" })}>
      {expanded ? "Close private share" : "Share privately"}
    </button>
    {expanded && <section id={panelId} className="space-y-3 border-t border-gray-200 pt-3 dark:border-gray-800" aria-label="Private share">
      {loading && <p role="status" className={muted}>Loading eligible matters and recipients…</p>}
      {state.status === "optionsError" && <>
        <p role="alert" className={muted}>Unable to load eligible matters and recipients.</p>
        <Button size="sm" variant="outline" onClick={() => setState({ status: "loading" })}>Retry loading options</Button>
      </>}
      {state.status === "unavailable" && <p role="alert" className={muted}>This result or sharing access is no longer available. Refresh the run history before sharing again.</p>}
      {state.status === "sign-in" && <Link to="/login" className={linkClass}>Sign in again to share this result</Link>}
      {choosing && (choosing.matters.length === 0 ? <p role="status" className={muted}>
        No recipients are available for a new handoff. Check Handoffs for previous shares. A tenant admin can grant access to a matter covering every source in this watch.
      </p> : <div className="grid gap-3 sm:grid-cols-2">
        <label className="block min-w-0 space-y-1 text-sm font-medium">
          <span>Matter</span>
          <select className={selectClass} value={choosing.matterId || ""}
            onChange={(event) => setState({ ...choosing, matterId: Number(event.target.value), recipientId: 0 })}>
            <option value="">Choose a matter</option>
            {choosing.matters.map((option) => <option key={option.id} value={option.id}>{option.name}</option>)}
          </select>
        </label>
        <label className="block min-w-0 space-y-1 text-sm font-medium">
          <span>Recipient</span>
          <select className={selectClass} value={choosing.recipientId || ""} disabled={!matter}
            onChange={(event) => setState({ ...choosing, recipientId: Number(event.target.value) })}>
            <option value="">{matter ? "Choose a colleague" : "Choose a matter first"}</option>
            {matter?.recipients.map((person) => <option key={person.id} value={person.id}>{person.name} ({person.email})</option>)}
          </select>
        </label>
      </div>)}
      {submitted && <p className={`${muted} [overflow-wrap:anywhere]`}>
        {submitted.recipient.name} ({submitted.recipient.email}) · {submitted.matter.name}
      </p>}
      {((choosing && choosing.matters.length > 0) || submitted) && <div className="space-y-2">
        <p className="text-sm font-semibold">Result to share</p>
        <HandoffResultContent result={result} />
      </div>}
      {choosing && choosing.matters.length > 0 && <>
        <p className={muted}>Share this result and its citations with one colleague in Orin. This does not share future results or change document access.</p>
        <Button size="sm" disabled={!matter || !recipient}
          onClick={() => { if (matter && recipient) void confirm({ matter, recipient }); }}>
          Confirm private share
        </Button>
      </>}
      {state.status === "sending" && <p role="status" className={muted}>Recording handoff…</p>}
      {state.status === "retry" && <>
        <p role="alert" className={muted}>Orin could not confirm the handoff. Retry with the same recipient or check Handoffs. A retry cannot create a second receipt.</p>
        <div className="flex flex-wrap items-center gap-3">
          <Button size="sm" variant="outline" onClick={() => void confirm(state.target)}>Retry private share</Button>
          <Link to="/handoffs" className={linkClass}>Check Handoffs</Link>
        </div>
      </>}
      {state.status === "recorded" && <p role="status" className={muted}>
        {state.existed ? "This handoff already has a receipt. Retrying does not restore access." : "Handoff recorded."}{" "}
        <Link to={`/handoffs?receipt=${state.id}`} className={linkClass}>View handoff</Link>
      </p>}
    </section>}
  </>;
}
