import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { useAuth } from "../auth/AuthContext";
import PageMeta from "../components/common/PageMeta";
import Button from "../components/ui/button/Button";
import { getHandoff, handoffError, listHandoffs, revokeHandoff, type HandoffDetail, type HandoffInbox, type HandoffReceipt } from "../services/api";
import { HandoffResultContent } from "./ShareResult";

const muted = "text-sm text-gray-600 dark:text-gray-400";
const panelClass = "min-w-0 space-y-3 rounded-xl border border-gray-200 bg-white p-5 dark:border-gray-800 dark:bg-white/[0.03]";
const linkClass = "text-sm font-medium text-brand-600 underline underline-offset-2 dark:text-brand-400";

type Load<T> = { status: "loading" | "error" | "sign-in" } | { status: "ready"; data: T };
type Detail = Load<HandoffDetail> | { status: "unavailable" };
type Revocation = "idle" | "confirm" | "pending" | "retry" | "revoked" | "unavailable" | "sign-in";

function ReceiptTime({ instant }: { instant: string }) {
  return <time dateTime={instant}>{new Date(instant).toLocaleString()}</time>;
}

function ReceiptList({ title, receipts, activeId }: { title: string; receipts: HandoffReceipt[]; activeId: number | null }) {
  return <section className="space-y-2" aria-label={title}>
    <h3 className="text-sm font-semibold">{title}</h3>
    {receipts.length === 0 ? <p className={muted}>No {title.toLowerCase()} handoffs.</p>
      : <ul className="divide-y divide-gray-200 dark:divide-gray-800">
        {receipts.map((receipt) => <li key={receipt.id} className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 py-2">
          <Link className={linkClass} to={`/handoffs?receipt=${receipt.id}`} aria-current={activeId === receipt.id ? "true" : undefined}>
            Handoff #{receipt.id}
          </Link>
          <p className={muted}><ReceiptTime instant={receipt.created_at} />{receipt.revoked_at && " · Revoked"}</p>
        </li>)}
      </ul>}
  </section>;
}

function ReceiptDetail({ token, id, isSender, serverRevoked, refreshList, listRevision }: {
  token: string;
  id: number;
  isSender: boolean;
  serverRevoked: boolean;
  refreshList: () => void;
  listRevision: number;
}) {
  const [detail, setDetail] = useState<Detail>({ status: "loading" });
  const [revision, setRevision] = useState(0);
  const [revocation, setRevocation] = useState<Revocation>("idle");
  const heading = useRef<HTMLHeadingElement>(null);
  const revoked = revocation === "revoked" || serverRevoked;
  const canRevoke = isSender && !revoked;

  useEffect(() => { heading.current?.focus(); }, []);
  useEffect(() => {
    if (revoked) {
      setRevocation("revoked");
      setDetail({ status: "unavailable" });
      return;
    }
    setDetail({ status: "loading" });
    const controller = new AbortController();
    getHandoff(token, id, controller.signal).then((data) => {
      if (!controller.signal.aborted) setDetail({ status: "ready", data });
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setDetail({ status: handoffError(error) });
    });
    return () => controller.abort();
  }, [id, listRevision, revision, revoked, token]);

  async function revoke() {
    if (!canRevoke || (revocation !== "confirm" && revocation !== "retry")) return;
    setRevocation("pending");
    setDetail({ status: "unavailable" });
    try {
      await revokeHandoff(token, id);
      setRevocation("revoked");
      refreshList();
    } catch (error: unknown) {
      const status = handoffError(error);
      setRevocation(status === "error" ? "retry" : status);
      if (status === "unavailable") refreshList();
    }
  }

  const checkingRevocation = revocation === "pending" || revocation === "retry";
  return <section className={panelClass} aria-labelledby="handoff-detail-title">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h2 id="handoff-detail-title" ref={heading} tabIndex={-1} className="font-semibold">Handoff #{id}</h2>
      <Link to="/handoffs" className={linkClass}>Close handoff</Link>
    </div>
    {revoked ? <p role="status" className={muted}>Handoff revoked. Its result is no longer available here.</p>
      : revocation === "pending" ? <p role="status" className={muted}>Revoking handoff…</p>
      : revocation === "retry" ? <p role="alert" className={muted}>Orin could not confirm the revocation. Retry the same handoff.</p>
      : revocation === "sign-in" || detail.status === "sign-in" ? <Link to="/login" className={linkClass}>Sign in again to view this handoff</Link>
      : revocation === "unavailable" || detail.status === "unavailable" ? <p role="status" className={muted}>This handoff is no longer available.</p>
      : detail.status === "loading" ? <p role="status" className={muted}>Loading handoff…</p>
      : detail.status === "error" ? <p role="alert" className={muted}>Unable to load this handoff.</p>
      : detail.status === "ready" && <>
        <dl className="space-y-1 text-sm [overflow-wrap:anywhere]">
          <div><dt className="inline font-medium">Matter: </dt><dd className="inline">{detail.data.matter_name}</dd></div>
          <div><dt className="inline font-medium">From: </dt><dd className="inline">{detail.data.sender.name} ({detail.data.sender.email})</dd></div>
          <div><dt className="inline font-medium">To: </dt><dd className="inline">{detail.data.recipient.name} ({detail.data.recipient.email})</dd></div>
          <div><dt className="inline font-medium">Shared: </dt><dd className="inline"><ReceiptTime instant={detail.data.created_at} /></dd></div>
        </dl>
        <section aria-labelledby="handoff-result-title" className="space-y-2 border-t border-gray-200 pt-3 dark:border-gray-800">
          <h3 id="handoff-result-title" className="text-sm font-semibold">Shared result</h3>
          <HandoffResultContent result={detail.data.result} />
        </section>
      </>}
    {!revoked && !checkingRevocation && revocation !== "unavailable" && revocation !== "sign-in"
      && detail.status !== "loading" && detail.status !== "sign-in" && <div className="flex flex-wrap gap-2">
      <Button size="sm" variant="outline" onClick={() => {
        setRevision((value) => value + 1);
      }}>{detail.status === "error" ? "Retry loading handoff" : "Refresh handoff"}</Button>
      {canRevoke && revocation === "idle" && <Button size="sm" variant="outline" onClick={() => setRevocation("confirm")}>Revoke handoff</Button>}
    </div>}
    {canRevoke && revocation === "confirm" && <div className="space-y-2">
      <p className={muted}>Revocation removes access through this handoff. It cannot undo what the recipient has already seen.</p>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" onClick={() => setRevocation("idle")}>Keep handoff</Button>
        <Button size="sm" onClick={() => void revoke()}>Confirm revocation</Button>
      </div>
    </div>}
    {canRevoke && revocation === "retry" && <Button size="sm" variant="outline" onClick={() => void revoke()}>Retry revocation</Button>}
  </section>;
}

function HandoffDashboard({ token }: { token: string }) {
  const [params] = useSearchParams();
  const selected = params.get("receipt");
  const receiptId = Number(selected);
  const id = Number.isSafeInteger(receiptId) && receiptId > 0 ? receiptId : null;
  const [inbox, setInbox] = useState<Load<HandoffInbox>>({ status: "loading" });
  const [revision, setRevision] = useState(0);

  function refreshList() {
    setInbox({ status: "loading" });
    setRevision((value) => value + 1);
  }

  useEffect(() => {
    const controller = new AbortController();
    listHandoffs(token, controller.signal).then((data) => {
      if (!controller.signal.aborted) setInbox({ status: "ready", data });
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setInbox({ status: handoffError(error) === "sign-in" ? "sign-in" : "error" });
    });
    return () => controller.abort();
  }, [revision, token]);

  const sentReceipt = inbox.status === "ready" ? inbox.data.sent.find((receipt) => receipt.id === id) : undefined;
  const listedReceipt = sentReceipt ?? (inbox.status === "ready" ? inbox.data.received.find((receipt) => receipt.id === id) : undefined);
  return <div className="grid items-start gap-5 xl:grid-cols-2">
    <section className={panelClass} aria-labelledby="handoff-list-title">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="handoff-list-title" className="font-semibold">Your handoffs</h2>
        <Button size="sm" variant="outline" disabled={inbox.status === "loading"} onClick={refreshList}>
          {inbox.status === "error" ? "Retry loading handoffs" : "Refresh list"}
        </Button>
      </div>
      {inbox.status === "loading" ? <p role="status" className={muted}>Loading handoffs…</p>
        : inbox.status === "sign-in" ? <Link to="/login" className={linkClass}>Sign in again to view your handoffs</Link>
        : inbox.status === "error" ? <p role="alert" className={muted}>Unable to load your handoffs.</p>
        : inbox.status === "ready" && <div className="space-y-4 divide-y divide-gray-200 dark:divide-gray-800">
          <ReceiptList title="Received" receipts={inbox.data.received} activeId={id} />
          <div className="pt-4"><ReceiptList title="Sent" receipts={inbox.data.sent} activeId={id} /></div>
        </div>}
    </section>
    {id !== null ? <ReceiptDetail key={id} token={token} id={id} isSender={Boolean(sentReceipt)}
      serverRevoked={Boolean(listedReceipt?.revoked_at)} refreshList={refreshList} listRevision={revision} />
      : selected !== null && <p role="status" className={`${panelClass} ${muted}`}>This handoff is no longer available.</p>}
  </div>;
}

export default function Handoffs() {
  const { user, token, loading } = useAuth();
  return <div className="space-y-5 text-gray-900 dark:text-white/90">
    <PageMeta title="Handoffs | Orin" description="View private handoffs sent and received in Orin." />
    <header className="space-y-1">
      <h1 className="text-2xl font-semibold">Handoffs</h1>
      <p className={muted}>Open results shared privately in Orin. A tenant admin sets up matters and grants each participant access through the API.</p>
    </header>
    {loading ? <p role="status" className={muted}>Checking your account…</p>
      : user && token ? <HandoffDashboard key={`${user.tenant_id}/${user.id}/${token}`} token={token} />
      : <Link className={linkClass} to="/login">Sign in to view handoffs</Link>}
  </div>;
}
