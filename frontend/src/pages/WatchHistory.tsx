import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router";
import Button from "../components/ui/button/Button";
import { ApiError, listWatchRuns, type WatchRun } from "../services/api";

const metadata = "text-sm text-gray-600 dark:text-gray-400";

type History =
  | { status: "loading" }
  | { status: "loaded"; runs: WatchRun[] }
  | { status: "error"; text: string };

export type AnswerAttempt = { watchId: number; questionId: string } & (
  | { state: "sending" }
  | { state: "settled"; message: string }
);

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

export default function WatchHistory({ token, watchId, outcomes, attempt, sending, onAnswer }: {
  token: string;
  watchId: number;
  outcomes: Record<string, string>;
  attempt: AnswerAttempt | null;
  sending: boolean;
  onAnswer: (taskId: string, questionId: string, answer: string) => void;
}) {
  const [history, setHistory] = useState<History>({ status: "loading" });
  const [revision, setRevision] = useState(0);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const settled = attempt?.state === "settled" ? attempt : null;

  function reload() {
    setHistory({ status: "loading" });
    setRevision((value) => value + 1);
  }

  useEffect(() => {
    setHistory({ status: "loading" });
    const controller = new AbortController();
    listWatchRuns(token, watchId, controller.signal)
      .then(({ runs }) => { if (!controller.signal.aborted) setHistory({ status: "loaded", runs }); })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        const unavailable = error instanceof ApiError && (error.status === 404 || error.status === 401 || error.status === 403);
        setHistory({ status: "error", text: unavailable ? "This run history is no longer available." : "Unable to load run history. Refresh to try again." });
      });
    return () => controller.abort();
  }, [revision, settled, token, watchId]);

  return (
    <section id={`watch-history-${watchId}`} className="space-y-3 border-t border-gray-200 pt-3 dark:border-gray-800" aria-label="Run history">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">Run history</h3>
        <Button variant="outline" size="sm" disabled={history.status === "loading" || sending} onClick={reload}>Refresh history</Button>
      </div>
      {settled && history.status !== "error" && <p role="status" className={metadata}>{settled.message}</p>}
      {history.status === "loading" ? <p role="status" className={metadata}>Loading history…</p>
        : history.status === "error" ? <p role="alert" className={metadata}>{history.text}</p>
        : history.runs.length === 0 ? <p className={metadata}>No checks have run yet.</p>
        : <ol className="divide-y divide-gray-200 dark:divide-gray-800">
          {history.runs.map((run) => {
            const task = run.task_id;
            const question = run.question;
            return <li key={run.id} className="space-y-2 py-3">
              <p className="text-sm font-semibold">
                {run.state === "running" ? "Checking sources" : outcomes[run.outcome] ?? "Status unavailable"}
              </p>
              <p className={metadata}>Scheduled <time dateTime={run.scheduled_for}>{new Date(run.scheduled_for).toLocaleString()}</time></p>
              {run.superseded && <p className={metadata}>Superseded by newer evidence. Do not rely on this as current.</p>}
              {(question?.text ?? run.report) && <p className="whitespace-pre-wrap text-sm wrap-anywhere">{question?.text ?? run.report}</p>}
              {run.citations.length > 0 && <ul className="space-y-2" aria-label="Source citations">
                {run.citations.map((citation, index) => <li key={`${citation.ref}:${index}`} className="border-l border-gray-300 pl-3 dark:border-gray-700">
                  <p className="text-sm font-medium wrap-anywhere">{citation.name ?? `Document #${citation.document_id}`}</p>
                  <Link to={`/documents/${citation.document_id}`} className="text-sm font-medium text-brand-600 underline underline-offset-2 dark:text-brand-400">
                    Open current document
                  </Link>
                  {citation.version && <span className={metadata}> · {citation.version === "before" ? "Before the change" : "At this check"}</span>}
                  <blockquote className="mt-1 whitespace-pre-wrap text-sm wrap-anywhere">{citation.quote}</blockquote>
                </li>)}
              </ul>}
              {question && task && !run.superseded && <Clarification key={question.id}
                answer={drafts[question.id] ?? ""} disabled={sending}
                sending={attempt?.state === "sending" && attempt.questionId === question.id}
                change={(value) => setDrafts((previous) => ({ ...previous, [question.id]: value }))}
                send={(value) => onAnswer(task, question.id, value)} />}
            </li>;
          })}
        </ol>}
    </section>
  );
}
