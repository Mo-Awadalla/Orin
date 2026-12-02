import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router";
import Button from "../components/ui/button/Button";
import {
  ApiError, listWatchRuns, type BriefAction, type BriefMode, type RememberedResolution, type WatchQuestion, type WatchReportMode, type WatchRun,
} from "../services/api";
import ShareResult from "./ShareResult";

const metadata = "text-sm text-gray-600 dark:text-gray-400";
const supersededWarning = "Superseded by newer evidence. Do not rely on this as current.";
const briefStates: Record<BriefAction["state"], string> = {
  pending: "Proposed private brief replacement",
  applied: "Private brief replacement applied",
  stale: "Stale private brief proposal",
  unavailable: "Private brief unavailable",
};

type History =
  | { status: "loading" }
  | {
      status: "loaded";
      token: string;
      runs: WatchRun[];
      resolutions: RememberedResolution[] | undefined;
      change: WatchChangeAttempt | null;
      approval: BriefApproval | null;
    }
  | { status: "error"; text: string };

export type WatchChangeTarget = { watchId: number } & (
  | { kind: "answer"; questionId: string }
  | { kind: "forget"; resolutionId: number }
);

export type WatchChangeAttempt = WatchChangeTarget & (
  | { state: "pending" }
  | { state: "settled"; message: string }
);

export type BriefApproval = { watchId: number; taskId: string } & (
  | { state: "applying" }
  | { state: "settled"; message: string }
);

function RunEvidence({ run, citedOnly = false }: { run: WatchRun; citedOnly?: boolean }) {
  const item = run.question?.kind === "item_status" ? run.question.citation : null;
  const text = item ? null : run.question?.text ?? (citedOnly ? null : run.report);
  const citations = item ? [item] : run.citations;
  return <>
    {text && <p className="whitespace-pre-wrap text-sm [overflow-wrap:anywhere]">{text}</p>}
    {citations.length > 0 && <ul className="space-y-2" aria-label="Source citations">
      {citations.map((citation, index) => <li key={`${citation.ref}:${index}`} className="border-l border-gray-300 pl-3 dark:border-gray-700">
        <p className="text-sm font-medium [overflow-wrap:anywhere]">{citation.name ?? `Document #${citation.document_id}`}</p>
        <Link to={`/documents/${citation.document_id}`} className="text-sm font-medium text-brand-600 underline underline-offset-2 dark:text-brand-400">
          Open current document
        </Link>
        {citation.version && <span className={metadata}> · {citation.version === "before" ? "Before the change" : "At this check"}</span>}
        <blockquote className="mt-1 whitespace-pre-wrap text-sm [overflow-wrap:anywhere]">{citation.quote}</blockquote>
      </li>)}
    </ul>}
  </>;
}

function ShareRun({ token, run }: { token: string; run: WatchRun }) {
  const { brief_action: action, result } = run;
  if (run.state !== "completed" || run.outcome !== "report" || run.superseded
    || (action && (action.state !== "applied" || !action.current))
    || !result?.text || !result.citations.length) return null;
  return <ShareResult token={token} runId={run.id} result={result} />;
}

function BriefReceipt({ action }: { action: BriefAction }) {
  if (action.revision === null || action.authority === null) return null;
  return <p className={metadata}>
    Revision {action.revision}. Applied {action.authority === "standing" ? "under standing permission." : "with one-time approval."}
  </p>;
}

function Clarification({ answer, change, disabled, sending, send }: {
  answer: string;
  change: (value: string) => void;
  disabled: boolean;
  sending: boolean;
  send: (value: string) => void;
}) {
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!disabled && answer.trim()) send(answer.trim());
  }

  return (
    <form className="space-y-2" onSubmit={submit}>
      <label className="grid gap-1 text-sm font-medium">
        Your answer
        <textarea className="min-h-20 w-full rounded-lg border border-gray-300 bg-transparent px-3 py-2 text-sm focus-visible:outline-2 focus-visible:outline-brand-500 dark:border-gray-700"
          required maxLength={2000} value={answer} disabled={disabled} onChange={(event) => change(event.target.value)} />
      </label>
      <Button size="sm" disabled={disabled || !answer.trim()}>{sending ? "Sending…" : "Send answer"}</Button>
    </form>
  );
}

export default function WatchHistory({
  token, watchId, outcomes, change, onAnswer, onForgetResolution, briefMode, briefApproval, onApproveBrief, reportMode,
}: {
  token: string;
  watchId: number;
  outcomes: Record<string, string>;
  change: WatchChangeAttempt | undefined;
  onAnswer: (taskId: string, question: WatchQuestion, answer: string) => void;
  onForgetResolution: (resolutionId: number) => void;
  briefMode: BriefMode;
  briefApproval: BriefApproval | null;
  onApproveBrief: (taskId: string) => void;
  reportMode: WatchReportMode;
}) {
  const [history, setHistory] = useState<History>({ status: "loading" });
  const [revision, setRevision] = useState(0);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const historyHeading = useRef<HTMLHeadingElement>(null);
  const thisChange = change?.watchId === watchId ? change : null;
  const settled = thisChange?.state === "settled" ? thisChange : null;
  const changing = change?.state === "pending";
  const answering = changing && thisChange?.kind === "answer";
  const forgetting = changing && thisChange?.kind === "forget";
  const applying = briefApproval?.state === "applying";
  const approvalSettled = briefApproval?.state === "settled" && briefApproval.watchId === watchId ? briefApproval : null;
  const refreshing = history.status === "loaded"
    && (history.token !== token || history.change !== settled || history.approval !== approvalSettled);
  const latestBrief = history.status === "loaded" ? history.runs.reduce<WatchRun | undefined>((latest, run) => {
    const revision = run.brief_action?.revision ?? 0;
    return revision > (latest?.brief_action?.revision ?? 0) ? run : latest;
  }, undefined) : undefined;
  const latestAction = latestBrief?.brief_action;

  function reload() {
    setHistory({ status: "loading" });
    setRevision((value) => value + 1);
  }

  function answerStatus(taskId: string, question: WatchQuestion, value: "open" | "resolved") {
    historyHeading.current?.focus();
    onAnswer(taskId, question, value);
  }

  useEffect(() => {
    setHistory({ status: "loading" });
    const controller = new AbortController();
    listWatchRuns(token, watchId, controller.signal)
      .then(({ runs, remembered_resolutions }) => {
        if (!controller.signal.aborted) setHistory({
          status: "loaded", token, runs, resolutions: remembered_resolutions, change: settled, approval: approvalSettled,
        });
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        const unavailable = error instanceof ApiError && (error.status === 404 || error.status === 401 || error.status === 403);
        setHistory({ status: "error", text: unavailable ? "This run history is no longer available." : "Unable to load run history. Refresh to try again." });
      });
    return () => controller.abort();
  }, [revision, settled, approvalSettled, token, watchId]);

  return (
    <section id={`watch-history-${watchId}`} className="space-y-3 border-t border-gray-200 pt-3 dark:border-gray-800" aria-label="Run history">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 ref={historyHeading} tabIndex={-1} className="text-sm font-semibold">Run history</h3>
        <Button variant="outline" size="sm" disabled={history.status === "loading" || refreshing || changing || applying} onClick={reload}>Refresh history</Button>
      </div>
      {settled && history.status !== "error" && <p role="status" className={metadata}>{settled.message}</p>}
      {approvalSettled && history.status !== "error" && <p role="status" className={metadata}>{approvalSettled.message}</p>}
      {history.status === "loaded" && !refreshing && briefMode !== "none" && <div className="space-y-2 border-b border-gray-200 pb-3 dark:border-gray-800">
        <h4 className="text-sm font-semibold">Current private brief</h4>
        {latestBrief && latestAction ? <>
          <BriefReceipt action={latestAction} />
          {latestBrief.superseded && <p className={metadata}>{supersededWarning}</p>}
          {latestAction.current && latestAction.state === "applied" && latestBrief.report
            ? <>
              <RunEvidence run={latestBrief} />
              <ShareRun key={latestBrief.id} token={token} run={latestBrief} />
            </>
            : <p className={metadata}>The latest applied revision is unavailable. No older revision is shown as current.</p>}
        </> : <p className={metadata}>No replacement has been applied to this watch’s private working brief yet.</p>}
      </div>}
      {history.status === "loaded" && !refreshing && reportMode === "open_items" && history.resolutions && <section
        className="space-y-2 border-b border-gray-200 pb-3 dark:border-gray-800" aria-labelledby={`watch-resolutions-${watchId}`}>
        <h4 id={`watch-resolutions-${watchId}`} className="text-sm font-semibold">Remembered resolutions</h4>
        {history.resolutions.length === 0 ? <p className={metadata}>No saved resolutions match the currently readable sources.</p> : <>
          <p className={metadata}>After a source edit, Orin reassesses the evidence. Forgetting does not change completed digests.</p>
          <ul className="space-y-3">
            {history.resolutions.map((resolution) => <li key={resolution.id} className="space-y-2 border-l border-gray-300 pl-3 dark:border-gray-700">
              <blockquote className="whitespace-pre-wrap text-sm [overflow-wrap:anywhere]">{resolution.quote}</blockquote>
              <p className={metadata}>
                <Link to={`/documents/${resolution.document_id}`} className="font-medium text-brand-600 underline underline-offset-2 dark:text-brand-400">
                  Open current document #{resolution.document_id}
                </Link>
                {" · Resolved "}<time dateTime={resolution.resolved_at}>{new Date(resolution.resolved_at).toLocaleString()}</time>
              </p>
              <Button variant="outline" size="sm" disabled={changing} onClick={() => {
                historyHeading.current?.focus();
                onForgetResolution(resolution.id);
              }}>
                {forgetting && thisChange.resolutionId === resolution.id ? "Forgetting…" : "Forget resolution"}
                <span className="sr-only"> for {resolution.quote.slice(0, 80)}</span>
              </Button>
            </li>)}
          </ul>
        </>}
      </section>}
      {history.status === "loading" || refreshing ? <p role="status" className={metadata}>Loading history…</p>
        : history.status === "error" ? <p role="alert" className={metadata}>{history.text}</p>
        : history.runs.length === 0 ? <p className={metadata}>No checks have run yet.</p>
        : <ol className="divide-y divide-gray-200 dark:divide-gray-800">
          {history.runs.map((run) => {
            const task = run.task_id;
            const question = run.question;
            const action = run.brief_action;
            return <li key={run.id} className="space-y-2 py-3">
              <p className="text-sm font-semibold">
                {action ? briefStates[action.state]
                  : run.state === "running" ? "Checking sources"
                  : run.superseded && (run.state === "blocked" || question?.kind === "item_status") ? "Superseded before completion"
                  : question?.kind === "item_status" && !run.superseded ? "Review item status"
                  : outcomes[run.outcome] ?? "Status unavailable"}
              </p>
              <p className={metadata}>Scheduled <time dateTime={run.scheduled_for}>{new Date(run.scheduled_for).toLocaleString()}</time></p>
              {run.task_outcome === "resolved_excerpt_overlap" && <p className={metadata}>
                A candidate excerpt included a remembered resolution. Orin withheld the digest. Review the saved resolutions or update the source.
              </p>}
              {action && <BriefReceipt action={action} />}
              {action?.state === "applied" && !action.current && <p className={metadata}>Replaced by a later revision.</p>}
              {run.superseded && <p className={metadata}>{supersededWarning}</p>}
              {action?.state === "stale" && <p className={metadata}>This proposal can no longer be applied.</p>}
              {action?.state !== "unavailable" && !action?.current && <RunEvidence run={run} citedOnly={reportMode === "open_items"} />}
              {!action?.current && <ShareRun token={token} run={run} />}
              {action?.state === "pending" && briefMode === "propose" && !run.superseded && task && run.report && run.citations.length > 0 && <>
                <p className={metadata}>Apply this exact replacement to your private working brief for this watch only. Future proposals still need your approval.</p>
                <Button size="sm" disabled={applying} onClick={() => {
                  historyHeading.current?.focus();
                  onApproveBrief(task);
                }}>
                  {applying && briefApproval.taskId === task ? "Applying…" : "Apply once"}
                </Button>
              </>}
              {question && task && !run.superseded && (question.kind === "item_status" ? <fieldset className="space-y-2">
                <legend className="text-sm font-medium">Item status</legend>
                <p className={metadata}>Mark open applies to this draft only. Mark resolved saves this exact excerpt for this watch while all selected sources stay unchanged.</p>
                <div className="flex flex-wrap gap-2">
                  <Button variant="outline" size="sm" disabled={changing} onClick={() => answerStatus(task, question, "open")}>Mark open</Button>
                  <Button variant="outline" size="sm" disabled={changing} onClick={() => answerStatus(task, question, "resolved")}>Mark resolved</Button>
                </div>
                {answering && thisChange.questionId === question.id && <p role="status" className={metadata}>Saving item status…</p>}
              </fieldset> : <Clarification key={question.id}
                answer={drafts[question.id] ?? ""} disabled={changing}
                sending={answering && thisChange.questionId === question.id}
                change={(value) => setDrafts((previous) => ({ ...previous, [question.id]: value }))}
                send={(value) => onAnswer(task, question, value)} />)}
            </li>;
          })}
        </ol>}
    </section>
  );
}
