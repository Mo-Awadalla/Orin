import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router";
import { useAuth } from "../auth/AuthContext";
import PageMeta from "../components/common/PageMeta";
import Button from "../components/ui/button/Button";
import WatchHistory, { type BriefApproval, type WatchChangeAttempt, type WatchChangeTarget } from "./WatchHistory";
import {
  ApiError, answerWatchQuestion, approvePrivateBrief, createWatch, draftWatchMeeting, draftWatchTiming, forgetWatchResolution, listDocuments, listWatches, revokeWatch,
  type BriefMode, type Document, type Watch, type WatchMeetingDraft, type WatchQuestion, type WatchReportMode, type WatchScheduleTrigger, type WatchTimingDraft, type WatchTrigger,
} from "../services/api";

const weekdays = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const sourceLimit = 16;
const maxMeetingLead = 10_080;
const meetingDateFormat = new Intl.DateTimeFormat(undefined, {
  year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit",
  hourCycle: "h23", timeZone: "UTC",
});
const fieldClass = "w-full rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm text-gray-900 focus-visible:outline-2 focus-visible:outline-brand-500 dark:border-gray-700 dark:bg-gray-900 dark:text-white";
const selectClass = `${fieldClass} [color-scheme:light] dark:[color-scheme:dark]`;
const panelClass = "min-w-0 rounded-xl border border-gray-200 bg-white p-5 dark:border-gray-800 dark:bg-white/[0.03]";
const muted = "text-sm text-gray-600 dark:text-gray-400";
const secondary = "rounded-lg border border-gray-300 px-3 py-2 text-sm font-medium hover:bg-gray-50 focus-visible:outline-2 focus-visible:outline-brand-500 disabled:opacity-50 dark:border-gray-700 dark:hover:bg-white/5";
const outcomes: Record<string, string> = {
  baseline: "Starting point recorded", unchanged: "No change detected", observed: "Change or scheduled check queued",
  quiet: "Nothing to report", report: "Report available", question: "Question for you",
  incomplete: "Incomplete coverage", failed: "Check failed",
};
const briefPermissions: Record<BriefMode, { label: string; description: string }> = {
  none: {
    label: "Report only",
    description: "Orin cannot replace your private working brief for this watch.",
  },
  propose: {
    label: "Propose for one-time approval",
    description: "Orin may rebuild the private working brief for this watch from the selected sources. Each replacement needs your approval.",
  },
  standing: {
    label: "Replace automatically on source changes",
    description: "After a source change, Orin may rebuild this watch’s private working brief from the selected sources without asking. It does not preserve the previous text.",
  },
};
const reportModes: Record<WatchReportMode, string> = { summary: "Summary", open_items: "Open items only" };
const meetingBriefPermission = "Create and update automatically";

type WatchOutput =
  | { reportMode: "summary"; briefMode: BriefMode }
  | { reportMode: "open_items"; briefMode: "none" };

const defaultOutput: WatchOutput = { reportMode: "summary", briefMode: "none" };

type ReviewedTiming =
  | { kind: "regular"; trigger: WatchScheduleTrigger; output: WatchOutput }
  | { kind: "meeting"; draft: WatchMeetingDraft; leadMinutes: number };

type Review = {
  key: string;
  instruction: string;
  sources: readonly Document[];
  timing: ReviewedTiming;
};

type Setup =
  | { state: "edit" }
  | { state: "review" | "saving" | "uncertain"; review: Review };

type TimingFields = { kind: WatchTrigger["kind"]; weekday: number; time: string; timezone: string };

type TimingDraft =
  | WatchTimingDraft
  | { state: "manual" | "loading" | "instruction_changed" }
  | { state: "error"; message: string };

type MeetingImport =
  | { state: "empty" | "loading" }
  | { state: "error"; message: string }
  | { state: "ready"; draft: WatchMeetingDraft };

function timing(trigger: WatchScheduleTrigger) {
  return trigger.kind === "on_change" ? "When a selected source changes"
    : `Every ${weekdays[trigger.weekday]} at ${trigger.time} (${trigger.timezone})`;
}

function MeetingTime({ instant }: { instant: string }) {
  return <time dateTime={instant}>{meetingDateFormat.format(new Date(instant))} UTC</time>;
}

function message(error: unknown, fallback: string) {
  return error instanceof Error ? error.message : fallback;
}

function WatchSetup({ token, onChange }: { token: string; onChange: () => Promise<void> }) {
  const [instruction, setInstruction] = useState("");
  const [selected, setSelected] = useState<Document[]>([]);
  const [manualTiming, setManualTiming] = useState<TimingFields>(() => ({
    kind: "on_change", weekday: 0, time: "",
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
  }));
  const [timingDraft, setTimingDraft] = useState<TimingDraft>({ state: "manual" });
  const { kind, weekday, time, timezone } = manualTiming;
  const timingReady = timingDraft.state === "manual";
  const [meetingImport, setMeetingImport] = useState<MeetingImport>({ state: "empty" });
  const [meetingLead, setMeetingLead] = useState("");
  const [output, setOutput] = useState<WatchOutput>(defaultOutput);
  const { reportMode, briefMode } = output;
  const [setup, setSetup] = useState<Setup>({ state: "edit" });
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [documents, setDocuments] = useState<Document[]>([]);
  const [pages, setPages] = useState(0);
  const [sourceError, setSourceError] = useState("");
  const [loadingSources, setLoadingSources] = useState(true);
  const instructionInput = useRef<HTMLTextAreaElement>(null);
  const timingRequest = useRef<AbortController | null>(null);
  const meetingRequest = useRef<AbortController | null>(null);
  const meetingFileInput = useRef<HTMLInputElement>(null);
  const timingInput = useRef<HTMLSelectElement>(null);
  const focusTiming = useRef(false);
  const reviewHeading = useRef<HTMLHeadingElement>(null);
  const previousStage = useRef(setup.state);

  useEffect(() => {
    const previous = previousStage.current;
    previousStage.current = setup.state;
    if (setup.state === "edit" && previous !== "edit") {
      if (meetingImport.state === "error") meetingFileInput.current?.focus();
      else instructionInput.current?.focus();
    }
    if (setup.state === "review" && previous === "edit") reviewHeading.current?.focus();
  }, [meetingImport.state, setup.state]);

  useEffect(() => () => {
    timingRequest.current?.abort();
    meetingRequest.current?.abort();
  }, []);

  useEffect(() => {
    if (timingReady && focusTiming.current) {
      focusTiming.current = false;
      timingInput.current?.focus();
    }
  }, [timingReady]);

  useEffect(() => {
    let active = true;
    setLoadingSources(true);
    setSourceError("");
    listDocuments({ page, per_page: 10, status: "completed", search: search.trim() || undefined }, token)
      .then((response) => {
        if (!active) return;
        if (page > Math.max(1, response.pages)) {
          setPage(Math.max(1, response.pages));
          return;
        }
        setDocuments(response.documents.filter((doc) => doc.scan_status === "clean"));
        setPages(response.pages);
      })
      .catch((error: unknown) => { if (active) setSourceError(message(error, "Unable to load documents.")); })
      .finally(() => { if (active) setLoadingSources(false); });
    return () => { active = false; };
  }, [page, search, token]);

  function changeInstruction(value: string) {
    timingRequest.current?.abort();
    setInstruction(value);
    setTimingDraft((draft) => draft.state === "manual" ? draft : { state: "instruction_changed" });
  }

  async function suggestTiming() {
    if (!instruction.trim() || timingRequest.current?.signal.aborted === false) return;
    const request = new AbortController();
    timingRequest.current = request;
    setTimingDraft({ state: "loading" });
    setError("");
    setNotice("");
    try {
      const draft = await draftWatchTiming(token, instruction, request.signal);
      if (!request.signal.aborted) setTimingDraft(draft);
    } catch (error) {
      if (!request.signal.aborted) setTimingDraft({ state: "error", message: message(error, "Unable to suggest timing.") });
    } finally {
      if (timingRequest.current === request) timingRequest.current = null;
    }
  }

  function clearMeeting() {
    meetingRequest.current?.abort();
    meetingRequest.current = null;
    setMeetingImport({ state: "empty" });
    setMeetingLead("");
  }

  async function importMeeting(file: File) {
    meetingRequest.current?.abort();
    const request = new AbortController();
    meetingRequest.current = request;
    setMeetingImport({ state: "loading" });
    setError("");
    setNotice("");
    try {
      const draft = await draftWatchMeeting(token, file, request.signal);
      if (!request.signal.aborted) setMeetingImport({ state: "ready", draft });
    } catch (error) {
      if (!request.signal.aborted) setMeetingImport({
        state: "error",
        message: error instanceof ApiError ? error.message : "Unable to import the calendar file. Choose a file to try again.",
      });
    } finally {
      if (meetingRequest.current === request) meetingRequest.current = null;
    }
  }

  function keepCompatibleOutput(next: WatchTrigger["kind"]) {
    setOutput((current) => (next === "on_change" && current.reportMode === "open_items")
      || (next === "weekly" && current.briefMode === "standing") ? defaultOutput : current);
  }

  function changeTiming(fields: Partial<TimingFields>) {
    setManualTiming((current) => ({ ...current, ...fields }));
    if (fields.kind) {
      if (kind === "meeting" && fields.kind !== "meeting") clearMeeting();
      keepCompatibleOutput(fields.kind);
    }
  }

  function applySuggestedTiming(trigger: WatchScheduleTrigger) {
    changeTiming(trigger);
    focusTiming.current = true;
    setTimingDraft({ state: "manual" });
  }

  function keepManualTiming() {
    timingRequest.current?.abort();
    keepCompatibleOutput(manualTiming.kind);
    focusTiming.current = true;
    setTimingDraft({ state: "manual" });
  }

  function review(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!timingReady) return;
    setNotice("");
    setError("");
    if (!instruction.trim() || !selected.length) {
      setError("Enter an instruction and select at least one source.");
      return;
    }
    if (kind === "weekly") {
      try {
        new Intl.DateTimeFormat(undefined, { timeZone: timezone.trim() });
      } catch {
        setError("Enter a valid time zone, such as America/New_York or UTC.");
        return;
      }
    }
    let timing: ReviewedTiming;
    if (kind === "meeting") {
      if (meetingImport.state !== "ready" || meetingRequest.current) return;
      const leadMinutes = Number(meetingLead);
      if (!Number.isInteger(leadMinutes) || leadMinutes < 1 || leadMinutes > maxMeetingLead) {
        setError("Enter a whole number from 1 to 10,080 for the meeting lead time.");
        return;
      }
      timing = { kind, draft: meetingImport.draft, leadMinutes };
    } else {
      timing = {
        kind: "regular",
        trigger: kind === "on_change" ? { kind } : { kind, weekday, time, timezone: timezone.trim() },
        output,
      };
    }
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
    const key = `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
    setSetup({ state: "review", review: {
      key,
      instruction: instruction.trim(), sources: selected,
      timing,
    } });
  }

  async function confirm() {
    if (setup.state !== "review" && setup.state !== "uncertain") return;
    const { review } = setup;
    setError("");
    setSetup({ state: "saving", review });
    let existed: boolean;
    try {
      const details = { instruction: review.instruction, source_document_ids: review.sources.map(({ id }) => id) };
      const { timing } = review;
      ({ existed } = await createWatch(token, review.key, timing.kind === "meeting" ? {
        ...details,
        trigger: { kind: "meeting", event_token: timing.draft.event_token, lead_minutes: timing.leadMinutes },
        brief_mode: "standing",
        report_mode: "summary",
      } : {
        ...details,
        trigger: timing.trigger,
        brief_mode: timing.output.briefMode,
        report_mode: timing.output.reportMode,
      }));
    } catch (error) {
      if (error instanceof ApiError && error.code === "meeting_draft_invalid" && review.timing.kind === "meeting") {
        setMeetingImport({ state: "error", message: error.message });
        setSetup({ state: "edit" });
        if (setup.state === "uncertain") {
          setError("Orin could not confirm whether this watch started. Check Your watches before trying again.");
          await onChange();
        }
      } else if (error instanceof ApiError && error.status < 500) {
        setSetup({ state: "review", review });
        setError(error.message);
      } else {
        setSetup({ state: "uncertain", review });
        setError("Orin could not confirm whether this watch started. Retry here without creating another watch. If you leave, check Your watches before starting again.");
        await onChange();
      }
      return;
    }
    setInstruction("");
    setTimingDraft({ state: "manual" });
    setSelected([]);
    setOutput(defaultOutput);
    if (review.timing.kind === "meeting") clearMeeting();
    setSetup({ state: "edit" });
    setNotice(existed ? "This watch was already confirmed. Check its current status." : "Watch started.");
    await onChange();
  }

  const reviewedTiming = setup.state === "edit" ? undefined : setup.review.timing;

  return (
    <section className={panelClass} aria-labelledby="watch-setup-title">
      <h2 id="watch-setup-title" className="text-lg font-semibold">New watch</h2>
      {error && <p role="alert" className="mt-3 text-sm text-error-700 dark:text-error-300">{error}</p>}
      {notice && <p role="status" className={`mt-3 ${muted}`}>{notice}</p>}
      {setup.state === "edit" ? (
        <form onSubmit={review} className="mt-4 flex flex-col gap-5">
          <label className="grid gap-1.5 text-sm font-medium">
            What should Orin watch for?
            <textarea ref={instructionInput} className={fieldClass} rows={3} required maxLength={2000} value={instruction}
              onChange={(e) => changeInstruction(e.target.value)} placeholder="Tell me when a decision changes." />
          </label>
          <fieldset className="min-w-0 space-y-2">
            <legend className="text-sm font-medium">Source documents</legend>
            <p className={muted}>Choose up to {sourceLimit} documents. Orin checks only the sources you select.</p>
            <label className="sr-only" htmlFor="watch-source-search">Search source documents</label>
            <input id="watch-source-search" className={fieldClass} type="search" placeholder="Search documents"
              value={search} onChange={(e) => { setSearch(e.target.value); setPage(1); }} />
            {loadingSources ? <p role="status" className={muted}>Loading documents…</p>
              : sourceError ? <p role="alert" className={muted}>{sourceError}</p>
              : documents.length === 0 ? <p className={muted}>No processed, scan-clean documents on this page.</p>
              : <ul className="divide-y divide-gray-200 dark:divide-gray-800">
                {documents.map((doc) => {
                  const checked = selected.some(({ id }) => id === doc.id);
                  return <li key={doc.id}>
                    <label className="flex cursor-pointer items-start gap-2 py-2 text-sm">
                      <input type="checkbox" className="mt-0.5 size-4 shrink-0 accent-brand-600" checked={checked}
                        disabled={!checked && selected.length >= sourceLimit}
                        onChange={() => setSelected((previous) => checked
                          ? previous.filter(({ id }) => id !== doc.id) : [...previous, doc])} />
                      <span className="min-w-0 wrap-anywhere">{doc.original_name} <span className={muted}>#{doc.id}</span></span>
                    </label>
                  </li>;
                })}
              </ul>}
            {!loadingSources && !sourceError && pages > 1 && <div className="flex flex-wrap items-center gap-2">
              <button type="button" className={secondary} disabled={page === 1} onClick={() => setPage(page - 1)}>Previous page</button>
              <span className={muted}>Page {page} of {pages}</span>
              <button type="button" className={secondary} disabled={page >= pages} onClick={() => setPage(page + 1)}>Next page</button>
            </div>}
            <div className="border-t border-gray-200 pt-2 dark:border-gray-800">
              <p className={muted}>{selected.length} of {sourceLimit} selected</p>
              <ul className="mt-1 space-y-1">
                {selected.map((doc) => <li key={doc.id} className="flex items-start justify-between gap-3 text-sm">
                  <span className="min-w-0 wrap-anywhere">{doc.original_name} #{doc.id}</span>
                  <button type="button" className={`${secondary} shrink-0`} aria-label={`Remove ${doc.original_name} #${doc.id}`}
                    onClick={() => setSelected((previous) => previous.filter(({ id }) => id !== doc.id))}>Remove</button>
                </li>)}
              </ul>
            </div>
          </fieldset>
          <div className="space-y-2">
            <div>
              <button type="button" className={`${secondary} aria-disabled:opacity-50`} disabled={!instruction.trim()}
                aria-disabled={timingDraft.state === "loading"} onClick={() => void suggestTiming()}>Suggest timing</button>
            </div>
            <p role="status" className={timingDraft.state === "manual" ? "sr-only" : muted}>
              {timingDraft.state === "loading" && "Suggesting timing…"}
              {timingDraft.state === "suggested" && <>Suggested timing: {timing(timingDraft.trigger)}.</>}
              {timingDraft.state === "instruction_changed" && "Instruction changed. Suggest timing again or use manual timing."}
              {(timingDraft.state === "needs_clarification" || timingDraft.state === "error") && timingDraft.message}
            </p>
            {!timingReady && <div className="flex flex-wrap gap-2">
              {timingDraft.state === "suggested" && <button type="button" className={secondary}
                onClick={() => applySuggestedTiming(timingDraft.trigger)}>Use suggested timing</button>}
              <button type="button" className={secondary} onClick={keepManualTiming}>Use manual timing</button>
            </div>}
          </div>
          {timingReady && <>
            <label className="grid gap-1.5 text-sm font-medium">
              When should Orin check?
              <select ref={timingInput} className={selectClass} value={kind}
                onChange={(e) => {
                  const value = e.target.value;
                  changeTiming({ kind: value === "weekly" || value === "meeting" ? value : "on_change" });
                }}>
                <option value="on_change">When a selected source changes</option>
                <option value="weekly">Every week</option>
                <option value="meeting">Prepare for a meeting</option>
              </select>
            </label>
            {kind === "weekly" && <div className="grid gap-3 sm:grid-cols-3">
              <label className="grid gap-1.5 text-sm font-medium">Weekday
                <select className={selectClass} value={weekday} onChange={(e) => changeTiming({ weekday: Number(e.target.value) })}>
                  {weekdays.map((day, index) => <option key={day} value={index}>{day}</option>)}
                </select>
              </label>
              <label className="grid gap-1.5 text-sm font-medium">Local time
                <input className={fieldClass} type="time" required value={time} onChange={(e) => changeTiming({ time: e.target.value })} />
              </label>
              <label className="grid gap-1.5 text-sm font-medium">Time zone
                <input className={fieldClass} required value={timezone} onChange={(e) => changeTiming({ timezone: e.target.value })} />
              </label>
            </div>}
            {kind === "meeting" && <fieldset className="min-w-0 space-y-3">
              <legend className="text-sm font-medium">Meeting details</legend>
              <p id="meeting-calendar-help" className={muted}>Import an .ics file for one meeting. Orin does not sync calendar changes.</p>
              <label className={`${secondary} inline-flex cursor-pointer focus-within:outline-2 focus-within:outline-brand-500`}>
                <input ref={meetingFileInput} className="sr-only" type="file" accept=".ics,text/calendar" aria-describedby="meeting-calendar-help"
                  onChange={(e) => {
                    const file = e.currentTarget.files?.[0];
                    e.currentTarget.value = "";
                    if (file) void importMeeting(file);
                  }} />
                {meetingImport.state === "ready" ? "Replace .ics file" : "Choose .ics file"}
              </label>
              <div role="status" className={muted}>
                {meetingImport.state === "loading" && "Importing calendar file…"}
                {meetingImport.state === "ready" && <>
                  <p className="font-medium text-gray-900 wrap-anywhere dark:text-white">{meetingImport.draft.event.title}</p>
                  <p>Meeting start <MeetingTime instant={meetingImport.draft.event.starts_at} /></p>
                </>}
              </div>
              {meetingImport.state === "error" && <p role="alert" className="text-sm text-error-700 wrap-anywhere dark:text-error-300">
                {meetingImport.message}
              </p>}
              <label className="grid gap-1.5 text-sm font-medium">
                Minutes before the meeting
                <input className={fieldClass} type="number" min={1} max={maxMeetingLead} step={1} required
                  value={meetingLead} onChange={(e) => setMeetingLead(e.target.value)} aria-describedby="meeting-lead-help" />
              </label>
              <p id="meeting-lead-help" className={muted}>Enter 1 to 10,080 minutes. If that time has passed, the watch is due when you confirm.</p>
            </fieldset>}
            {kind === "weekly" && <label className="grid gap-1.5 text-sm font-medium">
              Report mode
              <select className={selectClass} value={reportMode} onChange={(e) => {
                setOutput(e.target.value === "open_items"
                  ? { reportMode: "open_items", briefMode: "none" }
                  : { reportMode: "summary", briefMode });
              }}>
                <option value="summary">{reportModes.summary}</option>
                <option value="open_items">{reportModes.open_items}</option>
              </select>
            </label>}
            {kind !== "meeting" && <div className="grid gap-1.5">
              <label htmlFor="watch-brief-mode" className="text-sm font-medium">Private brief permission</label>
              <select id="watch-brief-mode" className={`${selectClass} disabled:opacity-50`} value={briefMode}
                disabled={reportMode === "open_items"}
                aria-describedby={kind === "weekly" ? "weekly-brief-permission" : undefined}
                onChange={(e) => {
                  const value = e.target.value;
                  setOutput({
                    reportMode: "summary",
                    briefMode: value === "propose" || (kind === "on_change" && value === "standing") ? value : "none",
                  });
                }}>
                <option value="none">{briefPermissions.none.label}</option>
                <option value="propose">{briefPermissions.propose.label}</option>
                {kind === "on_change" && <option value="standing">{briefPermissions.standing.label}</option>}
              </select>
              {kind === "weekly" && <p id="weekly-brief-permission" className={muted}>
                {reportMode === "open_items"
                  ? "An open-items digest cannot replace or propose changes to your private brief."
                  : "Weekly watches need your approval before replacing a private brief."}
              </p>}
            </div>}
          </>}
          <div><Button size="sm" disabled={!timingReady || (kind === "meeting" && meetingImport.state !== "ready")}>Review watch</Button></div>
        </form>
      ) : (
        <div className="mt-4 space-y-4">
          <h3 ref={reviewHeading} tabIndex={-1} className="text-base font-semibold">Review watch authority</h3>
          <dl className="space-y-3 text-sm">
            <div><dt className="font-medium">Instruction</dt><dd className="mt-1 whitespace-pre-wrap wrap-anywhere">{setup.review.instruction}</dd></div>
            <div><dt className="font-medium">Sources</dt><dd className="mt-1"><ul className="list-disc space-y-1 pl-5">
              {setup.review.sources.map((doc) => <li key={doc.id} className="wrap-anywhere">{doc.original_name} #{doc.id}</li>)}
            </ul></dd></div>
            {reviewedTiming?.kind === "meeting" ? <>
              <div><dt className="font-medium">Meeting</dt><dd className="mt-1 wrap-anywhere">{reviewedTiming.draft.event.title}</dd></div>
              <div><dt className="font-medium">Meeting start</dt>
                <dd className="mt-1"><MeetingTime instant={reviewedTiming.draft.event.starts_at} /></dd>
              </div>
              <div><dt className="font-medium">Start preparing</dt>
                <dd className="mt-1">
                  <MeetingTime instant={new Date(Date.parse(reviewedTiming.draft.event.starts_at) - reviewedTiming.leadMinutes * 60_000).toISOString()} />
                  <p className={muted}>Lead time: {reviewedTiming.leadMinutes} {reviewedTiming.leadMinutes === 1 ? "minute" : "minutes"}</p>
                </dd>
              </div>
              <div><dt className="font-medium">Standing private brief authority</dt>
                <dd className="mt-1 space-y-1">
                  <p>Orin may create your private meeting brief from the selected sources and replace it without asking if those sources materially change before the meeting starts. Orin may ask you a question when it needs clarification.</p>
                  <p>Orin cannot edit source documents or another watch, or send external messages.</p>
                </dd>
              </div>
              <div><dt className="font-medium">Calendar scope</dt>
                <dd className="mt-1">Calendar changes do not sync. If the meeting is cancelled, revoke this watch. If it moves, revoke this watch, import the updated file and confirm again.</dd>
              </div>
            </> : reviewedTiming && <>
              <div><dt className="font-medium">Timing</dt><dd className="mt-1">{timing(reviewedTiming.trigger)}</dd></div>
              {reviewedTiming.output.reportMode === "open_items" ? <div>
                <dt className="font-medium">Report mode: {reportModes.open_items}</dt>
                <dd className="mt-1">The digest contains only cited quotes for open items. Orin asks for your decision when status is unclear and stays quiet when none are open.</dd>
              </div> : <div><dt className="font-medium">Allowed responses</dt><dd className="mt-1">Report a finding, ask you a question, or stay quiet.</dd></div>}
              <div>
                <dt className="font-medium">Private brief permission: {briefPermissions[reviewedTiming.output.briefMode].label}</dt>
                <dd className="mt-1 space-y-1">
                  <p>{briefPermissions[reviewedTiming.output.briefMode].description}</p>
                  <p>Orin cannot edit source documents or another watch, or send external messages.</p>
                </dd>
              </div>
            </>}
            <div><dt className="font-medium">Recipient</dt><dd className="mt-1">Only you, in Orin.</dd></div>
          </dl>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" size="sm" disabled={setup.state === "saving"} onClick={() => {
              if (setup.state === "uncertain") {
                setInstruction("");
                setTimingDraft({ state: "manual" });
                setSelected([]);
                setOutput(defaultOutput);
                if (setup.review.timing.kind === "meeting") clearMeeting();
              }
              setSetup({ state: "edit" });
              setError("");
            }}>{setup.state === "uncertain" ? "Close review" : "Edit watch"}</Button>
            <Button size="sm" disabled={setup.state === "saving"} onClick={confirm}>
              {setup.state === "saving" ? "Starting…" : setup.state === "uncertain" ? "Retry confirmation" : "Confirm and start watch"}
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}

type PendingWatchChange = Extract<WatchChangeAttempt, { state: "pending" }> & { result: Promise<string> };
type WatchChange = PendingWatchChange | Extract<WatchChangeAttempt, { state: "settled" }>;

const pendingWatchChanges = new Map<string, PendingWatchChange>();

function WatchList({ ownerKey, token }: { ownerKey: string; token: string }) {
  const [watches, setWatches] = useState<Watch[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const latestRequest = useRef(0);
  const [revoking, setRevoking] = useState<number | null>(null);
  const [confirmRevoke, setConfirmRevoke] = useState<number | null>(null);
  const [openHistory, setOpenHistory] = useState<number | null>(null);
  const [change, setChange] = useState<WatchChange | undefined>(() => pendingWatchChanges.get(ownerKey));
  const [briefApproval, setBriefApproval] = useState<BriefApproval | null>(null);
  const refresh = useCallback(async () => {
    const request = ++latestRequest.current;
    setError("");
    setLoading(true);
    try {
      const { watches } = await listWatches(token);
      if (request === latestRequest.current) setWatches(watches);
    } catch (error) {
      if (request !== latestRequest.current) return;
      setWatches([]);
      setError(message(error, "Unable to load watches."));
    } finally {
      if (request === latestRequest.current) setLoading(false);
    }
  }, [token]);
  useEffect(() => { void refresh(); }, [refresh]);

  useEffect(() => {
    if (change?.state !== "pending") return;
    const { result, ...target } = change;
    let active = true;
    void result.then((message) => {
      if (active) setChange({ ...target, state: "settled", message });
    });
    return () => { active = false; };
  }, [change]);

  async function revoke(id: number) {
    setNotice("");
    setRevoking(id);
    setOpenHistory((open) => open === id ? null : open);
    try {
      await revokeWatch(token, id);
    } catch {
      setNotice("Orin could not confirm revocation. Check the refreshed status before trying again.");
    } finally {
      setConfirmRevoke(null);
      await refresh();
      setRevoking(null);
    }
  }

  function submitChange(target: WatchChangeTarget, send: () => Promise<string>) {
    if (pendingWatchChanges.has(ownerKey) || change?.state === "pending") return;
    const result = send().finally(() => pendingWatchChanges.delete(ownerKey));
    const pending: PendingWatchChange = { ...target, state: "pending", result };
    pendingWatchChanges.set(ownerKey, pending);
    setChange(pending);
  }

  function answer(watchId: number, taskId: string, question: WatchQuestion, value: string) {
    submitChange({ watchId, kind: "answer", questionId: question.id }, async () => {
      try {
        await answerWatchQuestion(token, taskId, question.id, value);
        return question.kind === "item_status" ? "Item status saved." : "Answer accepted. Orin will resume the check.";
      } catch (error) {
        return error instanceof ApiError && error.status === 409
          ? "This question is no longer pending. Your answer was not used."
          : "Orin could not confirm the answer. Check the refreshed history before trying again.";
      }
    });
  }

  function forgetResolution(watchId: number, resolutionId: number) {
    submitChange({ watchId, kind: "forget", resolutionId }, async () => {
      try {
        await forgetWatchResolution(token, watchId, resolutionId);
        return "Resolution forgotten. Completed digests are unchanged.";
      } catch (error) {
        return error instanceof ApiError && error.status === 404
          ? "This resolution is no longer available."
          : "Orin could not confirm the change. Check the refreshed history before trying again.";
      }
    });
  }

  async function approveBrief(watchId: number, taskId: string) {
    if (briefApproval?.state === "applying") return;
    const scope = { watchId, taskId };
    setBriefApproval({ ...scope, state: "applying" });
    let text: string;
    try {
      await approvePrivateBrief(token, taskId);
      text = "Replacement applied to your private working brief.";
    } catch (error) {
      const status = error instanceof ApiError ? error.status : null;
      text = status === 409 ? "This proposal is stale. No new brief revision was applied."
        : status === 404 ? "This proposal is no longer available."
        : "Orin could not confirm the replacement. Check the refreshed history before trying again.";
    }
    setBriefApproval({ ...scope, state: "settled", message: text });
  }

  return (
    <div className="grid items-start gap-5 xl:grid-cols-2">
      <WatchSetup token={token} onChange={refresh} />
      <section className={panelClass} aria-labelledby="watch-list-title">
        <div className="flex items-center justify-between gap-3">
          <h2 id="watch-list-title" className="text-lg font-semibold">Your watches</h2>
          <button type="button" className={secondary} disabled={loading || revoking !== null} onClick={refresh}>Refresh</button>
        </div>
        {error && <p role="alert" className="mt-3 text-sm text-error-700 dark:text-error-300">{error}</p>}
        {notice && <p role="status" className={`mt-3 ${muted}`}>{notice}</p>}
        {loading ? <p role="status" className={`mt-4 ${muted}`}>Loading watches…</p>
          : !error && watches.length === 0 ? <p className={`mt-4 ${muted}`}>No watches yet. Review a new watch to get started.</p>
          : <ul className="mt-3 divide-y divide-gray-200 dark:divide-gray-800">
            {watches.map((watch) => <li key={watch.id} className="space-y-2 py-4">
              <p className="text-sm font-semibold whitespace-pre-wrap wrap-anywhere">{watch.instruction}</p>
              {watch.trigger.kind === "meeting" ? <>
                <p className={`${muted} wrap-anywhere`}>Meeting: {watch.trigger.title}</p>
                <p className={muted}>Meeting start <MeetingTime instant={watch.trigger.starts_at} /></p>
              </> : <p className={muted}>{timing(watch.trigger)}</p>}
              {watch.report_mode === "open_items" && <p className={muted}>Report mode: {reportModes.open_items}</p>}
              <p className={`${muted} wrap-anywhere`}>Source IDs {watch.source_document_ids.map((id) => `#${id}`).join(", ")}</p>
              <p className={muted}>Private brief permission: {watch.trigger.kind === "meeting" ? meetingBriefPermission : briefPermissions[watch.brief_mode].label}</p>
              {watch.revoked_at ? <p className={muted}>Revoked</p> : <>
                <p className={muted}>{watch.last_outcome ? outcomes[watch.last_outcome] ?? "Status unavailable" : "Not checked yet"}</p>
                {watch.last_checked_at && <p className={muted}>Last recorded check <time dateTime={watch.last_checked_at}>{new Date(watch.last_checked_at).toLocaleString()}</time></p>}
                {watch.coverage?.kind === "complete" && <p className={muted}>All selected sources were readable.</p>}
                {watch.coverage?.kind === "unreadable" && <p className={muted}>
                  Known unreadable sources: {watch.coverage.document_ids.map((id) => `#${id}`).join(", ")}. No finding was made.
                </p>}
                {watch.coverage?.kind === "size_limit" && <p className={muted}>Selected sources exceeded the size limit. No finding was made.</p>}
                {watch.coverage?.kind === "access_unavailable" && <p className={muted}>Source access is unavailable. No finding was made.</p>}
                {watch.last_full_coverage_at && watch.last_full_coverage_at !== watch.last_checked_at && <p className={muted}>
                  All selected sources were last readable at <time dateTime={watch.last_full_coverage_at}>{new Date(watch.last_full_coverage_at).toLocaleString()}</time>
                </p>}
                {watch.next_due_at === null ? <p className={muted}>Schedule complete. No more checks.</p>
                  : <p className={muted}>Next check {watch.trigger.kind === "meeting" ? <MeetingTime instant={watch.next_due_at} />
                    : <time dateTime={watch.next_due_at}>{new Date(watch.next_due_at).toLocaleString()}</time>}</p>}
                <button type="button" className={secondary} disabled={revoking === watch.id}
                  aria-expanded={openHistory === watch.id} aria-controls={openHistory === watch.id ? `watch-history-${watch.id}` : undefined}
                  onClick={() => setOpenHistory((open) => open === watch.id ? null : watch.id)}>
                  {openHistory === watch.id ? "Hide runs" : "View runs"}
                </button>
                {openHistory === watch.id && revoking !== watch.id && <WatchHistory token={token} watchId={watch.id} outcomes={outcomes}
                  change={change}
                  onAnswer={(taskId, question, value) => answer(watch.id, taskId, question, value)}
                  onForgetResolution={(resolutionId) => forgetResolution(watch.id, resolutionId)}
                  briefMode={watch.brief_mode} briefApproval={briefApproval} reportMode={watch.report_mode}
                  onApproveBrief={(taskId) => void approveBrief(watch.id, taskId)} />}
                {confirmRevoke === watch.id ? <div className="space-y-2">
                  <p className={muted}>{watch.brief_mode === "none"
                    ? "Revoking stops future checks and removes access to previous results."
                    : "Revoking stops future checks and removes access to previous results and this watch’s private working brief."}</p>
                  <div className="flex flex-wrap gap-2">
                    <button type="button" className={secondary} disabled={revoking !== null} onClick={() => setConfirmRevoke(null)}>Keep watch</button>
                    <button type="button" className={secondary} disabled={revoking !== null} onClick={() => revoke(watch.id)}>
                      {revoking === watch.id ? "Revoking…" : "Confirm revocation"}
                    </button>
                  </div>
                </div> : <button type="button" className={secondary} disabled={revoking !== null} onClick={() => setConfirmRevoke(watch.id)}>Revoke watch</button>}
              </>}
            </li>)}
          </ul>}
      </section>
    </div>
  );
}

export default function Watches() {
  const { user, token, loading } = useAuth();
  const ownerKey = user ? `${user.tenant_id}/${user.id}` : "";
  return (
    <div className="space-y-5 text-gray-900 dark:text-white/90">
      <PageMeta title="Watches | Orin" description="Set up and manage your private standing watches." />
      <header className="space-y-1">
        <h1 className="text-2xl font-semibold">Watches</h1>
        <p className={muted}>Give Orin a standing instruction to check selected documents after you leave.</p>
      </header>
      {loading ? <p role="status" className={muted}>Checking your account…</p>
        : user && token ? <WatchList key={ownerKey} ownerKey={ownerKey} token={token} />
        : <Link className="text-sm font-medium text-brand-600 underline underline-offset-2 dark:text-brand-400" to="/login">Sign in to manage watches</Link>}
    </div>
  );
}
