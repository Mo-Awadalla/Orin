import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from io import BytesIO
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import pytest
from flask_migrate import upgrade
from sqlalchemy import create_engine, update
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from orin.app import create_app
from orin.app.auth import issue_token
from orin.app.extensions import db
from orin.app.models import Document, DocumentStatus, ScanStatus, Tenant, User, UserRole

ROOT = Path(__file__).resolve().parents[2]
TASKS = "/api/v1/agent/tasks"
PASSAGE = "The revised deadline is 10 business days. Reference ALOC-2941."
QUESTION = "Which deadline applies here? Reference ALOC-2941."
ANSWER = "Use the revised deadline."
WATCH_CHANGE = "Tell me when the filing decision changes."
WATCH_MATERIAL_ONLY = "Notify me only when the filing decision changes, not for unrelated edits."
WATCH_RENEWAL = "Notify me when the renewal date changes."
WATCH_BRIEF = "Prepare the filing decision brief."
MEETING_BRIEF = "Prepare the private meeting brief."
HELD_MEETING_BRIEF = "Prepare the private meeting brief after a delayed provider response."
WATCH_DIGEST = "Give me a Friday digest of unresolved items."
REVIEWED_DIGEST = "Prepare a reviewed list of unresolved filing items."
OPEN_ITEM = "The filing cover sheet still needs a signature."
RESOLVED_ITEM = "The room booking was confirmed and is resolved."
UNCERTAIN_ITEM = "The hearing index may already have been filed."
OTHER_UNCERTAIN_ITEM = "The delivery notice might have been sent."
MIXED_DIGEST = "Prepare an open-items report without quoting resolved items."
TWO_SOURCE_DIGEST = "Report the open signature item from each filing source."
PREVIOUS_DECISION = "The filing decision is to wait for review."
CURRENT_DECISION = "The filing decision is to proceed on Friday."
NEXT_DECISION = "The filing decision is to wait for Monday."


@pytest.fixture
def agent_app(monkeypatch):
    base_url = os.environ.get("ORIN_AGENT_TEST_DATABASE_URL")
    if not base_url:
        pytest.skip("Set ORIN_AGENT_TEST_DATABASE_URL to a PostgreSQL test database")
    base = make_url(base_url)
    if base.drivername == "postgresql":
        base = base.set(drivername="postgresql+psycopg2")
    engine = create_engine(base)
    schema = "agent_test_" + uuid4().hex
    isolated = base.update_query_dict({"options": f"-csearch_path={schema}"})
    with engine.begin() as connection:
        connection.execute(CreateSchema(schema))
    for name, value in {
        "DATABASE_URL": isolated.render_as_string(hide_password=False),
        "AUTO_CREATE_DB": "0",
        "SECRET_KEY": "synthetic-agent-test-signing-key",
        "API_KEY": "synthetic-agent-test-shared-key",
        "RATE_LIMIT_ENABLED": "0",
    }.items():
        monkeypatch.setenv(name, value)
    app = create_app()
    try:
        with app.app_context():
            upgrade(directory=str(ROOT / "migrations"))
            tenant = Tenant(name="Synthetic legal team", slug="synthetic-legal-team")
            db.session.add(tenant)
            db.session.flush()
            owner = User(tenant_id=tenant.id, name="Owner", email="owner@example.test", role=UserRole.ADMIN)
            peer = User(tenant_id=tenant.id, name="Peer", email="peer@example.test")
            for user in (owner, peer):
                user.set_password("synthetic-password")
            doc = Document(tenant_id=tenant.id, original_name="Addendum.txt", stored_path="unused.txt",
                           status=DocumentStatus.COMPLETED, scan_status=ScanStatus.CLEAN, extracted_text=PASSAGE)
            unreadable = Document(tenant_id=tenant.id, original_name="Unreadable.txt", stored_path="unused.txt")
            db.session.add_all((owner, peer, doc, unreadable))
            db.session.flush()
            tokens = [{"Authorization": "Bearer " + issue_token(user)} for user in (owner, peer)]
            doc_id = doc.id
            unreadable_id = unreadable.id
            db.session.commit()
        yield app.test_client(), *tokens, doc_id, unreadable_id
    finally:
        with app.app_context():
            db.session.remove()
            db.engine.dispose()
        with engine.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        engine.dispose()


@pytest.fixture
def provider(monkeypatch, request):
    batch_mode = getattr(request, "param", None)
    requests = []
    proposed_pairs = set()
    in_flight = threading.Event()
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            messages = body["messages"]
            requests.append(messages)
            goal = next(message["content"] for message in messages if message["role"] == "user")
            results = [json.loads(message["content"]) for message in messages if message["role"] == "tool"]
            if goal == "Retry the weekly filing report." and len(requests) == 1:
                self.send_error(503)
                return
            if goal == "Try a forged reference":
                tool, args = "read_passage", {"ref": "a" * 64}
            elif goal == "Try quiet without evidence":
                tool, args = "quiet", {}
            elif goal in (MEETING_BRIEF, HELD_MEETING_BRIEF):
                passages = {row["ref"]: row for row in results if "sections" in row}
                if not results:
                    tool, args = "search_documents", {"query": "filing decision"}
                elif unread := next((row for row in results[0]["results"] if row["ref"] not in passages), None):
                    tool, args = "read_passage", {"ref": unread["ref"]}
                else:
                    citations = [{
                        "ref": ref, "quote": next(note for note in (PREVIOUS_DECISION, CURRENT_DECISION)
                                                 if note in row["sections"]["Review notes"]),
                    } for ref, row in passages.items()]
                    if goal == HELD_MEETING_BRIEF:
                        in_flight.set()
                        if not release.wait(15):
                            self.send_error(504)
                            return
                    tool, args = "propose_private_brief", {
                        "text": " ".join(item["quote"] for item in citations), "citations": citations,
                    }
            elif goal in (WATCH_CHANGE, WATCH_BRIEF, WATCH_MATERIAL_ONLY, WATCH_RENEWAL):
                passages = {row["ref"]: row for row in results if "text" in row}
                cited = {}
                for ref, row in passages.items():
                    if goal == WATCH_RENEWAL:
                        quote = next((line.removeprefix("renewal date: ") for line in row["text"].splitlines()
                                      if line.startswith("renewal date: ")), None)
                    else:
                        quote = next((note for note in (PREVIOUS_DECISION, CURRENT_DECISION, NEXT_DECISION)
                                      if note in row["text"]), None)
                    if quote:
                        cited[row["version"]] = {"ref": ref, "quote": quote}
                if "before" in cited and "after" in cited:
                    citations = [cited["before"], cited["after"]]
                    pair = (citations[0]["ref"], citations[1]["ref"])
                    if goal == WATCH_MATERIAL_ONLY and pair in proposed_pairs:
                        tool, args = "quiet", {}
                    else:
                        if goal == WATCH_MATERIAL_ONLY:
                            proposed_pairs.add(pair)
                        tool = "propose_private_brief" if goal == WATCH_BRIEF else "finish"
                        args = {"text": " ".join(item["quote"] for item in citations), "citations": citations}
                elif not results:
                    query = "renewal date" if goal == WATCH_RENEWAL else "filing decision"
                    tool, args = "search_documents", {"query": query}
                else:
                    ref = next(row["ref"] for result in results if "results" in result
                               for row in result["results"] if row["ref"] not in passages)
                    tool, args = "read_passage", {"ref": ref}
            elif goal == MIXED_DIGEST and any("text" in row for row in results):
                passage = next(row for row in results if "text" in row)
                tool, args = "report_open_items", {"items": [
                    {"ref": passage["ref"], "quote": f"{OPEN_ITEM}\n{RESOLVED_ITEM}", "status": "open"},
                    {"ref": passage["ref"], "quote": RESOLVED_ITEM, "status": "resolved"},
                ]}
            elif goal == TWO_SOURCE_DIGEST:
                passages = {row["ref"]: row for row in results if "text" in row}
                if not results:
                    tool, args = "search_documents", {"query": "after:"}
                elif unread := next((row for row in results[0]["results"] if row["ref"] not in passages), None):
                    tool, args = "read_passage", {"ref": unread["ref"]}
                else:
                    tool, args = "report_open_items", {"items": [
                        {"ref": ref, "quote": OPEN_ITEM, "status": "open"}
                        for ref, row in passages.items() if OPEN_ITEM in row["text"]
                    ]}
            elif goal == REVIEWED_DIGEST and any("text" in row for row in results):
                passage = next(row for row in results if "text" in row)
                tool = "report_open_items"
                args = {"items": [
                    {"ref": passage["ref"], "quote": quote, "status": status} for quote, status in (
                        (OPEN_ITEM, "open"), (RESOLVED_ITEM, "resolved"), (UNCERTAIN_ITEM, "uncertain"),
                        (OTHER_UNCERTAIN_ITEM, "uncertain"),
                    )
                ]}
            elif not results:
                tool, args = "search_documents", {"query": "deadline"}
            elif "results" in results[-1]:
                tool, args = "read_passage", {"ref": results[-1]["results"][0]["ref"]}
            elif goal.startswith("Ask ") and results[-1].get("answer") != ANSWER:
                tool, args = "ask_user", {"question": QUESTION}
            elif goal == "Tell me if anything needs attention.":
                tool, args = "quiet", {}
            elif goal == "Cite a generated display label":
                passage = results[-1]
                tool, args = "finish", {
                    "text": "This cites a generated label, not document evidence.",
                    "citations": [{"ref": passage["ref"], "quote": "Extracted text:"}],
                }
            else:
                passage = next(row for row in results if PASSAGE in row.get("text", ""))
                if goal.startswith("Hold delivery"):
                    in_flight.set()
                    if not release.wait(15):
                        self.send_error(504)
                        return
                tool, args = "finish", {"text": PASSAGE, "citations": [{"ref": passage["ref"], "quote": PASSAGE}]}
            batch = []
            if batch_mode and goal == WATCH_CHANGE:
                if not results:
                    args = {"query": "before: filing decision"}
                    if batch_mode == "mixed":
                        batch = [("quiet", {})]
                    elif batch_mode == "malformed":
                        batch = [("search_documents", {})]
                    elif batch_mode == "oversized":
                        batch = [("search_documents", {"query": str(index)}) for index in range(4)]
                    else:
                        batch = [("search_documents", {"query": "after: filing decision"})]
                elif tool == "read_passage" and not passages:
                    if batch_mode == "interleaved":
                        batch = [("search_documents", {"query": "after: filing decision"})]
                    else:
                        other_ref = "a" * 64 if batch_mode == "forged" else next(
                            row["ref"] for row in results[1]["results"] if row["ref"] != args["ref"]
                        )
                        batch = [("read_passage", {"ref": other_ref})]
            calls = [{
                "id": f"fixture_call_{index}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            } for index, (name, arguments) in enumerate([(tool, args), *batch])]
            result = {"choices": [{"finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": None, "tool_calls": calls,
            }}]}
            payload = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        monkeypatch.setenv("ORIN_AGENT_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
        monkeypatch.setenv("ORIN_AGENT_API_KEY", "synthetic-local-test-only")
        monkeypatch.setenv("ORIN_AGENT_MODEL", "synthetic-model")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield requests, in_flight, release
        finally:
            release.set()
            server.shutdown()
            thread.join()


@contextmanager
def worker(group="agent"):
    with subprocess.Popen([sys.executable, "-m", "flask", "--app", "run.py", group, "work",
                           "--poll-seconds", "0.1"], cwd=ROOT) as process:
        try:
            yield
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def wait_for(client, headers, task_id, state):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        result = client.get(f"{TASKS}/{task_id}", headers=headers).get_json()
        if result["state"] == state:
            return result
        assert result["state"] not in {"failed", "blocked", "completed"}, result
        time.sleep(0.07)
    pytest.fail(f"Expected {state!r}, last task was {result!r}")


def test_agent_resumes_and_revokes_private_document_evidence(agent_app, provider):
    client, owner, peer, doc, unreadable = agent_app
    requests, in_flight, release = provider

    def create(goal):
        response = client.post(TASKS, headers=owner, json={"goal": goal, "source_document_ids": [doc]})
        assert response.status_code == 201
        return response.json["id"]

    def answer(task, question):
        return client.post(f"{TASKS}/{task}/answer", headers=owner, json={"question_id": question["id"], "answer": ANSWER})

    def revoke(task):
        return client.post(f"{TASKS}/{task}/sources/{doc}/revoke", headers=owner)

    def blocked(task):
        view = wait_for(client, owner, task, "blocked")
        assert view["outcome"] == "source_access_changed" and view["question"] is None
        assert view["result"]["citations"] == []
        assert "ALOC-2941" not in json.dumps(view)

    unauthorized = client.post(TASKS, headers={"X-API-Key": "synthetic-agent-test-shared-key"},
                               json={"goal": "Read the addendum", "source_document_ids": [doc]})
    assert unauthorized.status_code == 401
    invalid = client.post(TASKS, headers=owner, json={"goal": "Read it", "source_document_ids": [unreadable]})
    assert invalid.status_code == 409
    normal = create("Ask which deadline applies")
    revoked = create("Ask before revocation")
    with worker():
        normal_question = wait_for(client, owner, normal, "waiting")["question"]
        revoked_question = wait_for(client, owner, revoked, "waiting")["question"]
        assert normal_question["text"] == QUESTION
        assert client.get(f"{TASKS}/{normal}", headers=peer).status_code == 404
    assert revoke(revoked).status_code == 204
    assert answer(revoked, revoked_question).status_code == 409
    blocked(revoked)
    initial_requests = len(requests)
    assert answer(normal, normal_question).status_code == 202
    with worker():
        output = wait_for(client, owner, normal, "completed")["result"]
        assert output["text"] == PASSAGE and output["citations"][0]["document_id"] == doc
        assert ANSWER in json.dumps(requests[initial_requests:])
        assert not any("Ask before revocation" in json.dumps(packet) for packet in requests[initial_requests:])
        assert client.patch(f"/api/v1/documents/{doc}", headers=owner, json={"vendor": "Juniper"}).status_code == 200
        assert wait_for(client, owner, normal, "completed")["result"] == output
        assert revoke(normal).status_code == 204
        blocked(normal)
        held = create("Hold delivery for revocation")
        assert in_flight.wait(15), "worker did not reach the provider with authorized evidence"
        try:
            assert revoke(held).status_code == 204
        finally:
            release.set()
        forged = create("Try a forged reference")
        denied = wait_for(client, owner, forged, "failed")
        assert denied["outcome"] == "invalid_tool_action" and denied["result"] is None
        forged_packets = [messages for messages in requests if any(message.get("content") == "Try a forged reference" for message in messages)]
        assert forged_packets and all(PASSAGE not in json.dumps(messages) for messages in forged_packets)
        blocked(held)
        changed = create("Ask before a source revision")
        question = wait_for(client, owner, changed, "waiting")["question"]
        with client.application.app_context(), db.session.begin():
            db.session.execute(
                update(Document).where(Document.id == doc).values(extracted_text="The signed revision cancels the deadline.")
            )
        blocked(changed)
        assert answer(changed, question).status_code == 409


def test_standing_watches_use_the_same_agent_after_restart(agent_app, provider):
    from orin.app.watches.models import Watch

    client, owner, peer, doc, unreadable = agent_app
    requests, in_flight, release = provider
    watches = "/api/v1/watches"
    document = f"/api/v1/documents/{doc}"
    assert client.patch(document, headers=owner, json={"review_notes": PREVIOUS_DECISION}).status_code == 200

    def create(goal, trigger, source=doc):
        response = client.post(watches, headers=owner, json={
            "instruction": goal, "source_document_ids": [source], "trigger": trigger, "confirmed": True,
        })
        assert response.status_code == 201, response.json
        return response.json["id"]

    def runs(watch_id):
        response = client.get(f"{watches}/{watch_id}/runs", headers=owner)
        assert response.status_code == 200
        return response.json["runs"]

    def wait_for_run(watch_id, predicate):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if row := next((row for row in runs(watch_id) if predicate(row)), None):
                return row
            time.sleep(0.07)
        pytest.fail(f"Expected run did not appear: {runs(watch_id)}")

    def set_due(watch_id, due_at):
        with client.application.app_context(), db.session.begin():
            db.session.execute(update(Watch).where(Watch.id == watch_id).values(next_due_at=due_at))

    change = create(WATCH_CHANGE, {"kind": "on_change"})
    incomplete = create(WATCH_CHANGE, {"kind": "on_change"}, unreadable)
    weekly_trigger = {"kind": "weekly", "weekday": 4, "time": "17:00", "timezone": "UTC"}
    weekly = create(WATCH_DIGEST, weekly_trigger)
    set_due(weekly, datetime.now(timezone.utc) + timedelta(days=1))
    with worker("watches"):
        wait_for_run(change, lambda row: row["outcome"] == "baseline")
        wait_for_run(incomplete, lambda row: row["outcome"] == "incomplete")
        assert not runs(weekly)
        assert not requests

    assert client.patch(document, headers=owner, json={"review_notes": CURRENT_DECISION}).status_code == 200
    with worker("watches"), worker("watches"):
        task_id = wait_for_run(change, lambda row: row.get("task_id"))["task_id"]
        assert not requests
    assert client.get(f"{TASKS}/{task_id}", headers=peer).status_code == 404

    due = datetime.now(timezone.utc) - timedelta(seconds=1)
    set_due(weekly, due)
    with worker("watches"), worker():
        comparison = wait_for(client, owner, task_id, "completed")["result"]
        assert {item["quote"] for item in comparison["citations"]} == {PREVIOUS_DECISION, CURRENT_DECISION}
        weekly_task = wait_for_run(weekly, lambda row: row.get("task_id"))["task_id"]
        digest = wait_for(client, owner, weekly_task, "completed")["result"]
        assert digest["citations"][0]["quote"] == PASSAGE
        assert wait_for_run(change, lambda row: row.get("outcome") == "report")["report"] == comparison["text"]
        assert client.patch(document, headers=owner, json={"review_notes": CURRENT_DECISION}).status_code == 200
        set_due(change, due)
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            record = next(watch for watch in client.get(watches, headers=owner).json["watches"] if watch["id"] == change)
            if datetime.fromisoformat(record["next_due_at"]) > due:
                break
            time.sleep(0.07)
        else:
            pytest.fail("The watch did not recheck the duplicate")
        assert [row["task_id"] for row in runs(change) if row.get("task_id")] == [task_id]
        unchanged_report = next(row for row in runs(change) if row["task_id"] == task_id)
        assert unchanged_report["superseded"] is False

        waiting = create("Ask which deadline applies to the weekly filing.", weekly_trigger)
        set_due(waiting, due)
        waiting_run = wait_for_run(waiting, lambda row: row["outcome"] == "question")
        assert client.patch(document, headers=owner, json={"review_notes": NEXT_DECISION}).status_code == 200
        earlier = next(row for row in runs(change) if row["task_id"] == task_id)
        assert earlier["result"] == comparison
        assert earlier["superseded"] is True
        set_due(change, datetime.now(timezone.utc))
        latest = wait_for_run(change, lambda row: row["task_id"] not in (None, task_id) and row["outcome"] == "report")
        assert {item["quote"] for item in latest["citations"]} == {CURRENT_DECISION, NEXT_DECISION}
        assert latest["superseded"] is False
        assert wait_for(client, owner, task_id, "completed")["result"] == comparison

        question = waiting_run["question"]
        superseded = wait_for_run(waiting, lambda row: row.get("superseded") is True)
        assert superseded["question"] == question
        assert client.post(f"{TASKS}/{waiting_run['task_id']}/answer", headers=owner, json={
            "question_id": question["id"], "answer": ANSWER,
        }).status_code == 409
        assert wait_for(client, owner, waiting_run["task_id"], "waiting")["question"] == question
        assert client.post(f"{watches}/{change}/revoke", headers=owner).status_code == 204
        assert client.get(f"{watches}/{change}/runs", headers=owner).status_code == 404
        blocked = wait_for(client, owner, task_id, "blocked")
        assert not blocked["result"]["citations"] and CURRENT_DECISION not in json.dumps(blocked)

        held = create("Hold delivery for revocation", weekly_trigger)
        set_due(held, due)
        held_task = wait_for_run(held, lambda row: row.get("task_id"))["task_id"]
        assert in_flight.wait(15), "The watch task did not reach inference"
        try:
            assert client.post(f"{watches}/{held}/revoke", headers=owner).status_code == 204
        finally:
            release.set()

        quiet = create("Tell me if anything needs attention.", weekly_trigger)
        set_due(quiet, due)
        quiet_task = wait_for_run(quiet, lambda row: row.get("task_id"))["task_id"]
        assert wait_for(client, owner, quiet_task, "completed")["outcome"] == "quiet"
        assert wait_for_run(quiet, lambda row: row["outcome"] == "quiet")["report"] is None
        blocked = wait_for(client, owner, held_task, "blocked")
        assert not blocked["result"]["citations"] and PASSAGE not in json.dumps(blocked)

        in_flight.clear()
        release.clear()
        stale = create("Hold delivery for an ordinary edit", weekly_trigger)
        set_due(stale, due)
        stale_task = wait_for_run(stale, lambda row: row.get("task_id"))["task_id"]
        assert in_flight.wait(15), "The watch task did not reach inference"
        try:
            assert client.patch(document, headers=owner, json={"review_notes": PREVIOUS_DECISION}).status_code == 200
        finally:
            release.set()
        set_due(quiet, datetime.now(timezone.utc))
        wait_for_run(quiet, lambda row: row["task_id"] not in (None, quiet_task) and row["outcome"] == "quiet")
        blocked = wait_for(client, owner, stale_task, "blocked")
        assert blocked["outcome"] == "source_superseded"
        assert blocked["superseded"] is True
        assert not blocked["result"]["citations"]

        question_id = question["id"]
        assert client.post(f"{watches}/{waiting}/revoke", headers=owner).status_code == 204
        response = client.post(f"{TASKS}/{waiting_run['task_id']}/answer", headers=owner, json={
            "question_id": question_id, "answer": ANSWER,
        })
        assert response.status_code == 409
        assert wait_for(client, owner, waiting_run["task_id"], "blocked")["question"] is None


@pytest.fixture
def standing_watch(agent_app):
    from orin.app.watches.models import Watch

    client, owner, _, doc, _ = agent_app
    document = f"/api/v1/documents/{doc}"
    watches = "/api/v1/watches"

    def edit_document(**fields):
        response = client.patch(document, headers=owner, json=fields)
        assert response.status_code == 200, response.json

    def create(goal=WATCH_CHANGE, trigger=None, *, brief_mode=None, report_mode=None, source_document_ids=None):
        definition = {
            "instruction": goal, "source_document_ids": source_document_ids or [doc], "confirmed": True,
            "trigger": trigger or {"kind": "on_change"},
        }
        if brief_mode is not None:
            definition["brief_mode"] = brief_mode
        if report_mode is not None:
            definition["report_mode"] = report_mode
        response = client.post(watches, headers=owner, json=definition)
        assert response.status_code == 201, response.json
        watch_id = response.json["id"]

        def observe():
            due_at = datetime.now(timezone.utc) - timedelta(milliseconds=10)
            with client.application.app_context(), db.session.begin():
                db.session.execute(update(Watch).where(Watch.id == watch_id).values(next_due_at=due_at))
            until = time.monotonic() + 8
            while time.monotonic() < until:
                response = client.get(watches, headers=owner)
                record = next(row for row in response.json["watches"] if row["id"] == watch_id)
                if datetime.fromisoformat(record["next_due_at"]) > due_at:
                    history = client.get(f"{watches}/{watch_id}/runs", headers=owner).json["runs"]
                    return record, history
                time.sleep(0.07)
            pytest.fail(f"Watch {watch_id} did not observe the due slot")

        return observe

    return client, owner, doc, edit_document, create


@pytest.mark.parametrize("decision", ["open", "resolved", "stale"])
def test_open_item_digest_waits_for_exact_owner_decision(agent_app, standing_watch, provider, decision):
    client, owner, peer, doc, _ = agent_app
    _, _, _, edit, create = standing_watch
    requests, _, _ = provider
    edit(review_notes="\n".join((OPEN_ITEM, RESOLVED_ITEM, UNCERTAIN_ITEM, OTHER_UNCERTAIN_ITEM)))
    observe = create(REVIEWED_DIGEST, {
        "kind": "weekly", "weekday": 4, "time": "17:00", "timezone": "UTC",
    }, report_mode="open_items")
    with worker("watches"), worker():
        record, history = observe()
        task = wait_for(client, owner, history[0]["task_id"], "waiting")
        question = task["question"]
        assert question["kind"] == "item_status" and UNCERTAIN_ITEM in question["text"]
        assert question["citation"]["document_id"] == doc and question["citation"]["quote"] == UNCERTAIN_ITEM
        assert task["result"] is None
        url = f"{TASKS}/{task['id']}/answer"
        payload = {"question_id": question["id"], "answer": "resolved" if decision == "stale" else decision}
        assert client.post(url, headers=peer, json=payload).status_code == 404
        assert client.post(url, headers=owner, json={**payload, "answer": "perhaps"}).status_code == 400
        if decision == "stale":
            edit(review_notes="\n".join((OPEN_ITEM, RESOLVED_ITEM, "The index was never filed.")))
            assert client.post(url, headers=owner, json=payload).status_code == 409
            stale = client.get(f"{TASKS}/{task['id']}", headers=owner).json
            assert stale["superseded"] and stale["result"] is None
            return
        calls = len(requests)
        assert client.post(url, headers=owner, json=payload).status_code == 202
        assert client.post(url, headers=owner, json=payload).status_code == 409
        next_review = wait_for(client, owner, task["id"], "waiting")
        assert next_review["result"] is None
        next_question = next_review["question"]
        assert next_question["id"] != question["id"]
        assert next_question["kind"] == "item_status" and OTHER_UNCERTAIN_ITEM in next_question["text"]
        assert client.post(url, headers=owner, json={
            "question_id": next_question["id"], "answer": "resolved",
        }).status_code == 202
        result = wait_for(client, owner, task["id"], "completed")["result"]
        assert len(requests) == calls
    expected = {OPEN_ITEM, UNCERTAIN_ITEM} if decision == "open" else {OPEN_ITEM}
    assert {citation["quote"] for citation in result["citations"]} == expected
    assert OPEN_ITEM in result["text"] and RESOLVED_ITEM not in result["text"]
    assert OTHER_UNCERTAIN_ITEM not in result["text"]
    assert (UNCERTAIN_ITEM in result["text"]) == (decision == "open")
    runs = client.get(f"/api/v1/watches/{record['id']}/runs", headers=owner).json["runs"]
    assert runs[0]["outcome"] == "report" and runs[0]["report"] == result["text"]


def test_remembered_resolution_only_applies_to_unchanged_evidence(agent_app, standing_watch, provider):
    client, owner, peer, doc, companion = agent_app
    _, _, _, edit, create = standing_watch
    edit(review_notes="\n".join((OPEN_ITEM, RESOLVED_ITEM, UNCERTAIN_ITEM, OTHER_UNCERTAIN_ITEM)))
    with client.application.app_context(), db.session.begin():
        db.session.execute(update(Document).where(Document.id == companion).values(
            status=DocumentStatus.COMPLETED, scan_status=ScanStatus.CLEAN, extracted_text="Filing workspace.",
        ))
    observe = create(REVIEWED_DIGEST, {
        "kind": "weekly", "weekday": 4, "time": "17:00", "timezone": "UTC",
    }, report_mode="open_items", source_document_ids=[doc, companion])

    def mark(task, answer):
        return client.post(f"{TASKS}/{task['id']}/answer", headers=owner, json={
            "question_id": task["question"]["id"], "answer": answer,
        })

    with worker("watches"), worker():
        record, runs = observe()
        watch = f"/api/v1/watches/{record['id']}"
        history = f"{watch}/runs"
        first = runs[0]["task_id"]
        _, runs = observe()
        other_draft = runs[0]["task_id"]
        proposed = wait_for(client, owner, other_draft, "waiting")
        assert proposed["question"]["text"] == UNCERTAIN_ITEM
        for quote in (UNCERTAIN_ITEM, OTHER_UNCERTAIN_ITEM):
            question = wait_for(client, owner, first, "waiting")
            assert question["question"]["text"] == quote
            assert mark(question, "resolved").status_code == 202
        original = wait_for(client, owner, first, "completed")["result"]
        assert mark(proposed, "open").status_code == 202
        other_result = wait_for(client, owner, other_draft, "completed")["result"]
        assert {citation["quote"] for citation in other_result["citations"]} == {OPEN_ITEM, UNCERTAIN_ITEM}

        saved = client.get(history, headers=owner).json["remembered_resolutions"]
        assert {item["quote"] for item in saved} == {UNCERTAIN_ITEM, OTHER_UNCERTAIN_ITEM}
        assert all(item["document_id"] == doc for item in saved)
        forget_id = next(item["id"] for item in saved if item["quote"] == UNCERTAIN_ITEM)
        forget = f"{watch}/resolutions/{forget_id}/forget"
        assert client.get(history, headers=peer).status_code == 404
        assert client.post(forget, headers=peer).status_code == 404

        _, runs = observe()
        again = wait_for(client, owner, runs[0]["task_id"], "completed")
        assert again["result"]["text"] == OPEN_ITEM and again["question"] is None
        assert client.post(forget, headers=owner).status_code == 204
        assert client.get(f"{TASKS}/{first}", headers=owner).json["result"] == original

        _, runs = observe()
        again = wait_for(client, owner, runs[0]["task_id"], "waiting")
        assert again["question"]["text"] == UNCERTAIN_ITEM
        other_id = next(item["id"] for item in saved if item["quote"] == OTHER_UNCERTAIN_ITEM)
        assert client.post(f"{watch}/resolutions/{other_id}/forget", headers=owner).status_code == 204
        assert mark(again, "open").status_code == 202
        next_review = wait_for(client, owner, runs[0]["task_id"], "waiting")
        assert next_review["question"]["text"] == OTHER_UNCERTAIN_ITEM
        assert mark(next_review, "resolved").status_code == 202
        assert wait_for(client, owner, runs[0]["task_id"], "completed")["result"]["text"].endswith(UNCERTAIN_ITEM)

        for notes in ("Changed the companion evidence.", None):
            with client.application.app_context(), db.session.begin():
                db.session.execute(update(Document).where(Document.id == companion).values(review_notes=notes))
        assert client.get(history, headers=owner).json["remembered_resolutions"] == []
        _, runs = observe()
        new_id = runs[0]["task_id"]
        again = wait_for(client, owner, new_id, "waiting")
        assert again["question"]["text"] == UNCERTAIN_ITEM
        assert mark(again, "open").status_code == 202
        other = wait_for(client, owner, new_id, "waiting")
        assert other["question"]["text"] == OTHER_UNCERTAIN_ITEM
        assert mark(other, "resolved").status_code == 202
        assert client.get(history, headers=owner).json["remembered_resolutions"][0]["quote"] == OTHER_UNCERTAIN_ITEM
        with client.application.app_context():
            original_tenant = db.session.get(Document, companion).tenant_id
            restricted = Tenant(name="Fictional restricted workspace", slug="fictional-resolution-scope")
            db.session.add(restricted)
            db.session.flush()
            db.session.execute(update(Document).where(Document.id == companion).values(tenant_id=restricted.id))
            db.session.commit()
        assert client.get(history, headers=owner).status_code == 404
        with client.application.app_context(), db.session.begin():
            db.session.execute(update(Document).where(Document.id == companion).values(tenant_id=original_tenant))
        assert client.get(history, headers=owner).json["remembered_resolutions"] == []
        assert client.post(f"{watch}/revoke", headers=owner).status_code == 204
        assert client.get(history, headers=owner).status_code == 404


@pytest.mark.parametrize("interruption", ["later_metadata_edit", "temporary_unreadability"])
def test_watch_keeps_last_unreported_decision(standing_watch, provider, interruption):
    client, owner, doc, edit_document, create = standing_watch
    edit_document(review_notes=PREVIOUS_DECISION)
    observe = create()
    with worker("watches"):
        assert observe()[0]["last_outcome"] in {"baseline", "unchanged"}
        if interruption == "later_metadata_edit":
            edit_document(review_notes=CURRENT_DECISION)
            assert any(row["task_id"] for row in observe()[1])
            edit_document(vendor="Synthetic metadata update")
        else:
            with client.application.app_context(), db.session.begin():
                db.session.execute(update(Document).where(Document.id == doc).values(extracted_text="x" * 32_769))
            assert observe()[0]["last_outcome"] == "incomplete"
            edit_document(review_notes=CURRENT_DECISION)
            with client.application.app_context(), db.session.begin():
                db.session.execute(update(Document).where(Document.id == doc).values(extracted_text=PASSAGE))
        _, history = observe()
    task_id = next((row["task_id"] for row in history if row["task_id"]), None)
    assert task_id is not None, "The watch lost an observed decision during incomplete coverage"

    with worker():
        result = wait_for(client, owner, task_id, "completed")["result"]
    assert {item["version"]: item["quote"] for item in result["citations"]} == {
        "before": PREVIOUS_DECISION, "after": CURRENT_DECISION,
    }


def test_watch_does_not_publish_unchanged_citations_for_an_unrelated_edit(standing_watch, provider):
    client, owner, _, edit_document, create = standing_watch
    edit_document(review_notes=PREVIOUS_DECISION)
    observe = create(WATCH_MATERIAL_ONLY)
    with worker("watches"), worker():
        watch, _ = observe()
        edit_document(review_notes=f"{PREVIOUS_DECISION}\nThe archive box has a new label.")
        _, history = observe()
        task_id = next(row["task_id"] for row in history if row["task_id"])
        result = wait_for(client, owner, task_id, "completed")
        assert result["outcome"] == "quiet" and result["result"] is None
        runs = client.get(f"/api/v1/watches/{watch['id']}/runs", headers=owner).json["runs"]
        run = next(row for row in runs if row["task_id"] == task_id)
        assert run["report"] is None and run["question"] is None


def test_watch_reports_a_changed_field_even_when_its_old_value_moves_to_another_field(standing_watch, provider):
    client, owner, _, edit_document, create = standing_watch
    before, after = "2030-06-01", "2030-02-01"
    edit_document(renewal_date=before, review_date=after)
    observe = create(WATCH_RENEWAL)
    with worker("watches"), worker():
        observe()
        edit_document(renewal_date=after, review_date=before)
        _, history = observe()
        task_id = next(row["task_id"] for row in history if row["task_id"])
        report = wait_for(client, owner, task_id, "completed")["result"]
    assert {citation["version"]: citation["quote"] for citation in report["citations"]} == {
        "before": before, "after": after,
    }


@pytest.mark.parametrize(("provider", "expected", "attempts"), [
    ("research", "finished", 3),
    ("interleaved", "finished", 4),
    ("mixed", "invalid_model_response", 1),
    ("forged", "invalid_tool_action", 2),
    ("malformed", "invalid_model_response", 1),
    ("oversized", "invalid_model_response", 1),
], indirect=["provider"])
def test_change_watch_accepts_only_bounded_scoped_research_batches(standing_watch, provider, expected, attempts):
    client, owner, _, edit_document, create = standing_watch
    requests, _, _ = provider
    edit_document(review_notes=PREVIOUS_DECISION)
    observe = create(WATCH_CHANGE)
    with worker("watches"), worker():
        watch, _ = observe()
        edit_document(review_notes=CURRENT_DECISION)
        _, history = observe()
        task_id = next(row["task_id"] for row in history if row["task_id"])
        task = wait_for(client, owner, task_id, "completed" if expected == "finished" else "failed")
        runs = client.get(f"/api/v1/watches/{watch['id']}/runs", headers=owner).json["runs"]
        run = next(row for row in runs if row["task_id"] == task_id)

    assert len(requests) == attempts
    assert run["question"] is None
    assert task["outcome"] == expected
    if expected == "finished":
        messages = iter(requests[-1][2:])
        for width in (2, 2, 1) if attempts == 4 else (2, 2):
            assistant = next(messages)
            assert assistant["role"] == "assistant"
            call_ids = [call["id"] for call in assistant["tool_calls"]]
            assert len(set(call_ids)) == width
            assert call_ids == [next(messages)["tool_call_id"] for _ in range(width)]
        assert next(messages, None) is None
        assert run["report"] == f"{PREVIOUS_DECISION} {CURRENT_DECISION}"
        assert {item["version"]: item["quote"] for item in task["result"]["citations"]} == {
            "before": PREVIOUS_DECISION, "after": CURRENT_DECISION,
        }
    else:
        assert run["report"] is None


def test_watch_reports_unreadable_source_and_last_full_coverage(agent_app, standing_watch, provider):
    client, _, _, doc, other = agent_app
    _, _, _, _, create = standing_watch
    requests, _, _ = provider
    original = "Second fictional source is readable."
    with client.application.app_context(), db.session.begin():
        db.session.execute(update(Document).where(Document.id == other).values(
            status=DocumentStatus.COMPLETED, scan_status=ScanStatus.CLEAN, extracted_text=original,
        ))
    observe = create(source_document_ids=[doc, other])
    with worker("watches"):
        current, _ = observe()
        assert current["coverage"] == {"kind": "complete"}
        full = current["last_full_coverage_at"]
        assert full == current["last_checked_at"]

        with client.application.app_context(), db.session.begin():
            db.session.execute(update(Document).where(Document.id == other).values(extracted_text=" \n\t"))
        incomplete, history = observe()
        assert incomplete["last_outcome"] == "incomplete"
        assert incomplete["coverage"] == {"kind": "unreadable", "document_ids": [other]}
        assert incomplete["last_full_coverage_at"] == full
        assert all(row["task_id"] is None for row in history)

        with client.application.app_context(), db.session.begin():
            db.session.execute(update(Document).where(Document.id == other).values(extracted_text=original))
        recovered, _ = observe()
        assert recovered["coverage"] == {"kind": "complete"}
        assert datetime.fromisoformat(recovered["last_full_coverage_at"]) > datetime.fromisoformat(full)
        assert not requests


def test_restored_baseline_keeps_an_observation_without_publishing_stale_content(standing_watch, provider):
    client, owner, _, edit, create = standing_watch
    requests, _, _ = provider
    edit(review_notes=PREVIOUS_DECISION)
    observe = create()
    with worker("watches"):
        observe()
        edit(review_notes=CURRENT_DECISION)
        _, runs = observe()
        queued = next(run for run in runs if run["task_id"])
        assert queued["state"] == "queued"
        edit(review_notes=PREVIOUS_DECISION)
        _, runs = observe()
    observed = next(run for run in runs if run["id"] == queued["id"])
    assert observed["state"] == "blocked" and observed["superseded"]
    assert observed["report"] is None and observed["citations"] == []
    task = client.get(f"{TASKS}/{queued['task_id']}", headers=owner).json
    assert task["outcome"] == "source_superseded" and not requests


def test_observed_superseded_question_never_resumes_after_content_is_restored(standing_watch, provider):
    client, owner, _, edit_document, create = standing_watch
    edit_document(review_notes=PREVIOUS_DECISION)
    observe = create("Ask which deadline applies to the weekly filing.",
                     {"kind": "weekly", "weekday": 4, "time": "17:00", "timezone": "UTC"})
    with worker("watches"), worker():
        first_id = observe()[1][0]["task_id"]
        first_question = wait_for(client, owner, first_id, "waiting")["question"]
        task_id = observe()[1][0]["task_id"]
        question = wait_for(client, owner, task_id, "waiting")["question"]
        assert first_id != task_id
    path = f"{TASKS}/{task_id}"
    answer = {"question_id": question["id"], "answer": ANSWER}
    edit_document(review_notes=CURRENT_DECISION)
    assert client.get(path, headers=owner).json["superseded"] is True
    assert client.post(path + "/answer", headers=owner, json=answer).status_code == 409

    edit_document(review_notes=PREVIOUS_DECISION)
    restored = client.get(path, headers=owner).json
    assert restored["superseded"] is True and restored["question"] == question
    assert client.post(path + "/answer", headers=owner, json=answer).status_code == 409
    first_path = f"{TASKS}/{first_id}"
    sibling = client.get(first_path, headers=owner).json
    assert sibling["superseded"] is True and sibling["question"] == first_question
    first_answer = {"question_id": first_question["id"], "answer": ANSWER}
    assert client.post(first_path + "/answer", headers=owner, json=first_answer).status_code == 409


def test_watch_rejects_citation_to_generated_passage_label(standing_watch, provider):
    client, owner, _, _, create = standing_watch
    requests, _, _ = provider
    observe = create("Cite a generated display label",
                     {"kind": "weekly", "weekday": 4, "time": "17:00", "timezone": "UTC"})
    with worker("watches"):
        task_id = observe()[1][0]["task_id"]
    started = datetime.now(timezone.utc)
    with worker():
        wait_for_weekly_retry(client, owner, task_id, requests, after_requests=2)
        make_weekly_retry_due(client, task_id, started)
        result = wait_for(client, owner, task_id, "failed")
        time.sleep(0.25)
    assert len(requests) == 4
    assert result["outcome"] == "invalid_tool_action" and result["result"] is None


def test_weekly_watch_does_not_retry_model_after_source_retry(standing_watch, provider):
    client, owner, doc, _, create = standing_watch
    requests, _, _ = provider
    observe = create("Retry the weekly filing report.", {"kind": "weekly", "weekday": 4, "time": "17:00", "timezone": "UTC"})
    with client.application.app_context(), db.session.begin():
        db.session.execute(update(Document).where(Document.id == doc).values(extracted_text=None))
    with worker("watches"):
        record, _ = observe()
        assert record["last_outcome"] == "incomplete"
        with client.application.app_context(), db.session.begin():
            db.session.execute(update(Document).where(Document.id == doc).values(extracted_text=PASSAGE))
        _, (run,) = observe()
    with worker():
        task = wait_for(client, owner, run["task_id"], "failed")
    assert task["outcome"] == "provider_error"
    assert len(requests) == 1


def test_unchanged_watch_check_does_not_add_history(standing_watch):
    _, _, _, _, create = standing_watch
    observe = create()
    with worker("watches"):
        observe()
        record, history = observe()
    assert record["last_outcome"] == "unchanged"
    assert [item["outcome"] for item in history] == ["baseline"]


def test_failed_watch_is_not_reported_as_unchanged(standing_watch, provider):
    client, owner, _, edit_document, create = standing_watch
    edit_document(review_notes=PREVIOUS_DECISION)
    observe = create("Try quiet without evidence")
    with worker("watches"), worker():
        observe()
        edit_document(review_notes=CURRENT_DECISION)
        task_id = observe()[1][0]["task_id"]
        result = wait_for(client, owner, task_id, "failed")
        assert result["outcome"] == "invalid_tool_action"
        record, history = observe()
        assert record["last_outcome"] == "failed"
        assert [row["task_id"] for row in history if row["task_id"]] == [task_id]


def test_task_source_revocation_does_not_requeue_an_unchanged_watch(standing_watch):
    client, owner, doc, edit_document, create = standing_watch
    edit_document(review_notes=PREVIOUS_DECISION)
    observe = create()
    with worker("watches"):
        observe()
        edit_document(review_notes=CURRENT_DECISION)
        task_id = observe()[1][0]["task_id"]
        response = client.post(f"{TASKS}/{task_id}/sources/{doc}/revoke", headers=owner)
        assert response.status_code == 204
        record, history = observe()
        assert record["last_outcome"] == "unchanged"
        assert [row["task_id"] for row in history if row["task_id"]] == [task_id]
        assert client.get(f"{TASKS}/{task_id}", headers=owner).json["state"] == "blocked"
        edit_document(review_notes=NEXT_DECISION)
        replacement = observe()[1][0]["task_id"]
        assert replacement is not None and replacement != task_id


def test_weekly_watch_recovers_the_same_slot_after_blank_ocr(standing_watch, provider):
    client, owner, doc, _, create = standing_watch
    observe = create("Report the filing deadline.", {"kind": "weekly", "weekday": 4, "time": "17:00", "timezone": "UTC"})
    with client.application.app_context(), db.session.begin():
        db.session.execute(update(Document).where(Document.id == doc).values(extracted_text="\n\t\r"))
    with worker("watches"):
        record, history = observe()
    checked = datetime.fromisoformat(record["last_checked_at"])
    retry_at = datetime.fromisoformat(record["next_due_at"])
    assert record["last_outcome"] == "incomplete"
    assert retry_at == checked + timedelta(minutes=1)
    assert not any(run["task_id"] for run in history)
    with client.application.app_context(), db.session.begin():
        db.session.execute(update(Document).where(Document.id == doc).values(extracted_text=PASSAGE))

    with worker("watches"), worker():
        _, history = observe()
        run, = history
        report = wait_for(client, owner, run["task_id"], "completed")
    assert datetime.fromisoformat(run["scheduled_for"]) < checked
    assert report["result"]["citations"][0]["quote"] == PASSAGE


def wait_for_weekly_retry(client, owner, task_id, requests, *, after_requests=0):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        result = client.get(f"{TASKS}/{task_id}", headers=owner).json
        if len(requests) > after_requests and result["state"] != "running":
            assert result["state"] == "queued", result
            return
        time.sleep(0.07)
    pytest.fail("The failed weekly request did not return to the queue")


def test_open_item_digest_withholds_a_resolved_excerpt_nested_in_an_open_excerpt(standing_watch, provider):
    client, owner, _, edit, create = standing_watch
    requests, _, _ = provider
    edit(review_notes=f"{OPEN_ITEM}\n{RESOLVED_ITEM}")
    observe = create(MIXED_DIGEST, {
        "kind": "weekly", "weekday": 4, "time": "17:00", "timezone": "UTC",
    }, report_mode="open_items")
    with worker("watches"), worker():
        _, (run,) = observe()
        task_id = run["task_id"]
        wait_for_weekly_retry(client, owner, task_id, requests, after_requests=2)
        assert client.get(f"{TASKS}/{task_id}", headers=owner).json["result"] is None


def test_open_item_digest_keeps_identical_excerpts_from_different_sources(agent_app, standing_watch, provider):
    client, owner, _, doc, companion = agent_app
    _, _, _, edit, create = standing_watch
    edit(review_notes=OPEN_ITEM)
    with client.application.app_context(), db.session.begin():
        db.session.execute(update(Document).where(Document.id == companion).values(
            status=DocumentStatus.COMPLETED, scan_status=ScanStatus.CLEAN, extracted_text=OPEN_ITEM,
        ))
    observe = create(TWO_SOURCE_DIGEST, {
        "kind": "weekly", "weekday": 4, "time": "17:00", "timezone": "UTC",
    }, report_mode="open_items", source_document_ids=[doc, companion])
    with worker("watches"), worker():
        record, (run,) = observe()
        result = wait_for(client, owner, run["task_id"], "completed")["result"]
    citations = result["citations"]
    assert sorted(citation["document_id"] for citation in citations) == sorted((doc, companion))
    assert all(citation["quote"] == OPEN_ITEM for citation in citations)
    runs = client.get(f"/api/v1/watches/{record['id']}/runs", headers=owner).json["runs"]
    assert runs[0]["outcome"] == "report" and runs[0]["report"] == result["text"]


def make_weekly_retry_due(client, task_id, started):
    from orin.app.agent.models import AgentTask

    minute = timedelta(minutes=1)
    with client.application.app_context(), db.session.begin():
        task = db.session.get(AgentTask, task_id)
        assert started + minute <= task.weekly_retry_at <= datetime.now(timezone.utc) + minute
        task.weekly_retry_at = datetime.now(timezone.utc) - timedelta(seconds=1)


def test_weekly_watch_retries_provider_failure_in_the_same_slot(standing_watch, provider):
    client, owner, _, _, create = standing_watch
    requests, _, _ = provider
    observe = create("Retry the weekly filing report.", {"kind": "weekly", "weekday": 4, "time": "17:00", "timezone": "UTC"})
    with worker("watches"):
        record, (first_run,) = observe()
    task_id = first_run["task_id"]
    started = datetime.now(timezone.utc)
    with worker():
        wait_for_weekly_retry(client, owner, task_id, requests)
        time.sleep(0.25)
        assert len(requests) == 1
    make_weekly_retry_due(client, task_id, started)
    with worker():
        result = wait_for(client, owner, task_id, "completed")["result"]
    assert result["citations"][0]["quote"] == PASSAGE
    response = client.get(f"/api/v1/watches/{record['id']}/runs", headers=owner)
    run, = response.json["runs"]
    assert run["scheduled_for"] == first_run["scheduled_for"]
    assert run["task_id"] == task_id and run["outcome"] == "report"


def test_question_stays_stale_when_another_watch_observes_an_edit(standing_watch, provider):
    client, owner, _, edit_document, create = standing_watch
    edit_document(review_notes=PREVIOUS_DECISION)
    question_watch = create("Ask which deadline applies to the weekly filing.",
                            {"kind": "weekly", "weekday": 4, "time": "17:00", "timezone": "UTC"})
    change_watch = create()
    with worker("watches"), worker():
        task = question_watch()[1][0]["task_id"]
        question = wait_for(client, owner, task, "waiting")["question"]
        assert change_watch()[0]["last_outcome"] in {"baseline", "unchanged"}
        edit_document(review_notes=CURRENT_DECISION)
        change = change_watch()[1][0]["task_id"]
        wait_for(client, owner, change, "completed")
    edit_document(review_notes=PREVIOUS_DECISION)
    path = f"{TASKS}/{task}"
    old = client.get(path, headers=owner).json
    assert old["superseded"] is True and old["question"] == question
    response = client.post(path + "/answer", headers=owner, json={"question_id": question["id"], "answer": ANSWER})
    assert response.status_code == 409


@pytest.mark.parametrize("result_kind", ["report", "question"])
def test_owner_deactivation_scrubs_watches_before_access_restores(standing_watch, provider, result_kind):
    client, owner, doc, _, create = standing_watch
    created = client.post("/api/v1/users", headers=owner, json={
        "email": "other-admin@example.test", "password": "fictional-admin-password", "role": "admin",
    })
    assert created.status_code == 201
    login = client.post("/api/v1/auth/login", json={
        "email": "other-admin@example.test", "password": "fictional-admin-password",
    })
    assert login.status_code == 200
    admin = {"Authorization": "Bearer " + login.json["token"]}
    users = client.get("/api/v1/users", headers=admin).json["users"]
    owner_id = next(row["id"] for row in users if row["email"] == "owner@example.test")
    account = f"/api/v1/users/{owner_id}"
    goal = "Ask which deadline applies to the weekly filing." if result_kind == "question" else "Report the deadline."
    other_goal = "Report the deadline." if result_kind == "question" else "Ask which deadline applies to the weekly filing."
    observe = create(goal, {"kind": "weekly", "weekday": 4, "time": "17:00", "timezone": "UTC"})
    observe_other = create(other_goal, {"kind": "weekly", "weekday": 4, "time": "17:00", "timezone": "UTC"})
    observe_change = create()
    with worker("watches"), worker():
        record, history = observe()
        task = history[0]["task_id"]
        previous = wait_for(client, owner, task, "waiting" if result_kind == "question" else "completed")
        other_record, other_history = observe_other()
        other_task = other_history[0]["task_id"]
        other_previous = wait_for(
            client, owner, other_task, "waiting" if result_kind != "question" else "completed",
        )
        assert observe_change()[0]["coverage"] == {"kind": "complete"}
    path = f"{TASKS}/{task}"
    other_path = f"{TASKS}/{other_task}"
    history_path = f"/api/v1/watches/{record['id']}/runs"
    other_history_path = f"/api/v1/watches/{other_record['id']}/runs"
    assert client.post(account + "/deactivate", headers=admin).status_code == 200
    assert client.get(path, headers=owner).status_code == 401

    assert client.patch(account, headers=admin, json={"is_active": True}).status_code == 200
    task_checks = [(task, path, previous, result_kind == "question"),
                   (other_task, other_path, other_previous, result_kind != "question")]
    for task_id, task_path, result, has_question in task_checks:
        if has_question:
            answer = client.post(task_path + "/answer", headers=owner, json={
                "question_id": result["question"]["id"], "answer": ANSWER,
            })
            assert answer.status_code == 409
        blocked = client.get(task_path, headers=owner).json
        assert blocked["outcome"] == "source_access_changed" and blocked["question"] is None
        assert blocked["result"]["citations"] == []
        history_path = f"/api/v1/watches/{record['id']}/runs" if task_id == task else other_history_path
        run = next(
            row for row in client.get(history_path, headers=owner).json["runs"] if row["task_id"] == task_id
        )
        assert run["report"] is None and run["question"] is None and run["citations"] == []

    with client.application.app_context(), db.session.begin():
        db.session.execute(update(Document).where(Document.id == doc).values(extracted_text=" "))
    with worker("watches"):
        _, checks = observe_change()
    assert [check["outcome"] for check in checks] == ["incomplete", "baseline"]

@pytest.mark.parametrize("result_kind", ["report", "question"])
def test_scheduler_scrubs_all_tasks_after_source_access_is_lost_and_restored(
    standing_watch, provider, result_kind,
):
    from sqlalchemy import select

    from orin.app.models import Tenant, User
    from orin.app.watches.models import Watch

    client, owner, doc, _, create = standing_watch
    goal = "Ask which deadline applies to the weekly filing." if result_kind == "question" else "Report changes."
    observe = create(goal, {"kind": "weekly", "weekday": 4, "time": "17:00", "timezone": "UTC"})
    observe_sibling = create(goal, {"kind": "weekly", "weekday": 4, "time": "17:00", "timezone": "UTC"})
    with worker("watches"), worker():
        record, history = observe()
        task_ids = [history[0]["task_id"]]
        state = "waiting" if result_kind == "question" else "completed"
        wait_for(client, owner, task_ids[0], state)
        _, history = observe()
        task_ids.append(history[0]["task_id"])
        wait_for(client, owner, task_ids[1], state)
        sibling, sibling_history = observe_sibling()
        sibling_task = sibling_history[0]["task_id"]
        wait_for(client, owner, sibling_task, state)

    with client.application.app_context():
        owner_row = db.session.scalar(select(User).where(User.email == "owner@example.test"))
        original_tenant_id = owner_row.tenant_id
        other_tenant = Tenant(name="Fictional restricted team", slug="fictional-restricted")
        db.session.add(other_tenant)
        db.session.flush()
        db.session.execute(update(Document).where(Document.id == doc).values(tenant_id=other_tenant.id))
        db.session.commit()

    due_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    with client.application.app_context(), db.session.begin():
        db.session.execute(update(Watch).where(Watch.id == record["id"]).values(next_due_at=due_at))
    with worker("watches"):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            watches = client.get("/api/v1/watches", headers=owner).json["watches"]
            current = next(row for row in watches if row["id"] == record["id"])
            if current["last_outcome"] == "incomplete":
                break
            time.sleep(0.05)
        else:
            pytest.fail("The scheduler did not record the lost source access")

    with client.application.app_context(), db.session.begin():
        db.session.execute(update(Document).where(Document.id == doc).values(tenant_id=original_tenant_id))

    history = client.get(f"/api/v1/watches/{record['id']}/runs", headers=owner).json["runs"]
    for task in task_ids:
        blocked = client.get(f"{TASKS}/{task}", headers=owner).json
        assert blocked["outcome"] == "source_access_changed" and blocked["question"] is None
        assert blocked["result"]["citations"] == []
        run = next(row for row in history if row["task_id"] == task)
        assert run["report"] is None and run["question"] is None and run["citations"] == []
    blocked = client.get(f"{TASKS}/{sibling_task}", headers=owner).json
    assert blocked["outcome"] == "source_access_changed" and blocked["question"] is None
    assert blocked["result"]["citations"] == []
    response = client.get(f"/api/v1/watches/{sibling['id']}/runs", headers=owner)
    assert response.status_code == 200
    run = next(row for row in response.json["runs"] if row["task_id"] == sibling_task)
    assert run["report"] is None and run["question"] is None and run["citations"] == []


def test_timing_draft_suggests_exact_schedule_without_starting_watch(agent_app):
    client, owner, _, doc, _ = agent_app
    watches = "/api/v1/watches"
    url = f"{watches}/timing-draft"
    change = "Tell me immediately when a decision changes."
    weekly = "Give me a digest of unresolved items every Friday at 9 am in America/New_York."
    assert client.post(url, json={"instruction": change}).status_code == 401
    assert client.post(url, headers=owner, json={"instruction": "  "}).status_code == 400
    assert client.post(url, headers=owner, json={"instruction": "x" * 2001}).status_code == 400
    assert client.post(url, headers=owner, json={"instruction": "\ud800"}).status_code == 400
    assert client.post(url, headers=owner, json={"instruction": change, "confirmed": True}).status_code == 400

    def draft(instruction):
        response = client.post(url, headers=owner, json={"instruction": instruction})
        assert response.status_code == 200, (instruction, response.json)
        return response.json

    assert draft(change) == {"state": "suggested", "trigger": {"kind": "on_change"}}
    assert draft("Tell me when the filing deadline changes.") == draft(change)
    suggested = draft(weekly)
    assert suggested == {"state": "suggested", "trigger": {
        "kind": "weekly", "weekday": 4, "time": "09:00", "timezone": "America/New_York",
    }}
    assert draft("Give me a digest of changes every Friday at 9 am in America/New_York.") == suggested
    for instruction in (
        "Give me a Friday digest of unresolved items.",
        "Check every Friday at 9 am.",
        "Check every Friday at 9 America/New_York.",
        "Check every Friday at 09:00 Mars/Unknown.",
        "Don't check every Friday at 09:00 UTC.",
        "Check every Friday at 09:00 UTC except holidays.",
        "Tell me when a decision changes or every Friday at 09:00 UTC.",
        "Give me a digest only every Friday at 09:00 UTC.",
        "Tell me when a decision before Friday changes.",
        "Give me no digest every Friday at 09:00 UTC.",
        "Give me a digest excluding holidays every Friday at 09:00 UTC.",
        "Give me a biweekly digest every Friday at 09:00 UTC.",
        "Give me a digest starting next month every Friday at 09:00 UTC.",
        "Tell me when the decision no longer changes.",
        'The example is "Check every Friday at 09:00 UTC".',
        "Prepare a brief two hours before my next meeting.",
    ):
        result = draft(instruction)
        assert result["state"] == "needs_clarification" and "trigger" not in result
    assert client.get(watches, headers=owner).json == {"watches": []}

    definition = {"instruction": weekly, "source_document_ids": [doc], "trigger": suggested["trigger"]}
    assert client.post(watches, headers=owner, json={**definition, "confirmed": False}).status_code == 400
    assert client.post(watches, headers=owner, json={
        **definition, "confirmed": True, "brief_mode": "standing",
    }).status_code == 400
    assert client.post(watches, headers=owner, json={
        **definition, "confirmed": True, "source_document_ids": [2_147_483_647],
    }).status_code == 404
    assert client.post(watches, headers=owner, json={**definition, "confirmed": True}).status_code == 201
    assert client.get(watches, headers=owner).json["watches"][0]["trigger"] == suggested["trigger"]


def test_watch_creation_waits_for_owner_deactivation_gate(agent_app):
    from sqlalchemy import select, text

    from orin.app.agent.evidence import lock_owner_state

    client, owner, _, doc, _ = agent_app
    started, finished = threading.Event(), threading.Event()
    responses = []

    with client.application.app_context(), db.session.begin():
        owner_row = db.session.scalar(select(User).where(User.email == "owner@example.test"))
        assert lock_owner_state(owner_row.id, owner_row.tenant_id, exclusive=True) is True
        owner_row.is_active = False

        def create_watch():
            started.set()
            response = client.application.test_client().post("/api/v1/watches", headers=owner, json={
                "instruction": "Report decision changes.",
                "source_document_ids": [doc],
                "trigger": {"kind": "on_change"},
                "confirmed": True,
            })
            responses.append(response.status_code)
            finished.set()

        request = threading.Thread(target=create_watch)
        request.start()
        assert started.wait(2)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            with db.engine.connect() as connection:
                waiting = connection.scalar(text("""
                    SELECT EXISTS (
                        SELECT 1 FROM pg_stat_activity
                        WHERE pid <> pg_backend_pid() AND wait_event_type = 'Lock'
                          AND query ILIKE '%SELECT users.is_active%'
                    )
                """))
            if waiting:
                break
            time.sleep(0.05)
        else:
            pytest.fail("Watch creation did not wait for the owner lock")
        assert not finished.is_set()

    request.join(timeout=5)
    assert not request.is_alive() and responses == [401]


def test_watch_confirmation_reuses_only_the_reviewed_definition(agent_app):
    client, owner, peer, doc, _ = agent_app
    url = "/api/v1/watches"
    headers = {**owner, "Idempotency-Key": str(uuid4())}
    definition = {
        "instruction": "Report decision changes.",
        "source_document_ids": [doc],
        "trigger": {"kind": "on_change"},
        "confirmed": True,
    }
    ready = threading.Barrier(2)

    def confirm():
        ready.wait(timeout=5)
        return client.application.test_client().post(url, headers=headers, json=definition)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = [future.result(timeout=5) for future in (pool.submit(confirm), pool.submit(confirm))]
    assert sorted((first.status_code, second.status_code)) == [200, 201]
    assert first.json["id"] == second.json["id"]
    changed = client.post(url, headers=headers, json={**definition, "instruction": "Report all changes."})
    assert changed.status_code == 409
    assert [watch["id"] for watch in client.get(url, headers=owner).json["watches"]] == [first.json["id"]]

    independent = client.post(url, headers={**headers, **peer}, json=definition)
    assert independent.status_code == 201 and independent.json["id"] != first.json["id"]
    assert client.post(url, headers={**owner, "Idempotency-Key": "invalid"}, json=definition).status_code == 400

    watch_id = first.json["id"]
    assert client.post(f"{url}/{watch_id}/revoke", headers=owner).status_code == 204
    replay = client.post(url, headers=headers, json=definition)
    assert replay.status_code == 200 and replay.json["id"] == watch_id
    assert client.get(f"{url}/{watch_id}/runs", headers=owner).status_code == 404


def _meeting_file(start, *, uid="brief-1@example.test", extra="", start_params=""):
    return ("\r\n".join((
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Orin//Fictional test//EN", "BEGIN:VEVENT",
        f"UID:{uid}", "DTSTAMP:20261201T120000Z", f"DTSTART{start_params}:{start}", "SUMMARY:Orin meeting",
        extra, "END:VEVENT", "END:VCALENDAR", "",
    )).replace("\r\n\r\n", "\r\n")).encode()


def _meeting_preview(client, headers, content):
    return client.post("/api/v1/watches/meeting-draft", headers=headers, data={"file": (BytesIO(content), "demo.ics")})


def _meeting_definition(preview, document_id, **overrides):
    return {
        "instruction": MEETING_BRIEF, "source_document_ids": [document_id], "confirmed": True,
        "trigger": {"kind": "meeting", "event_token": preview["event_token"], "lead_minutes": 2},
        "brief_mode": "standing", **overrides,
    }


def test_recurring_meeting_preview_lists_exact_future_starts_without_activating(agent_app):
    client, owner, _, _, _ = agent_app
    first = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(microsecond=0)
    calendar = _meeting_file(first.strftime("%Y%m%dT%H%M%SZ"), extra="RRULE:FREQ=WEEKLY;COUNT=3")
    preview = _meeting_preview(client, owner, calendar)
    assert preview.status_code == 200, preview.json
    assert [datetime.fromisoformat(value) for value in preview.json["event"]["occurrence_starts_at"]] == [
        first, first + timedelta(days=7), first + timedelta(days=14),
    ]
    assert client.get("/api/v1/watches", headers=owner).json == {"watches": []}


def test_recurring_meeting_preserves_local_time_across_dst_or_refuses_a_gap(agent_app):
    client, owner, _, _, _ = agent_app
    march = datetime(datetime.now(timezone.utc).year + 1, 3, 1, 9)
    first_sunday = march + timedelta(days=(6 - march.weekday()) % 7)
    rule = "RRULE:COUNT=2;FREQ=WEEKLY"

    def preview(start, recurrence):
        return _meeting_preview(client, owner, _meeting_file(
            start.strftime("%Y%m%dT%H%M%S"), extra=recurrence, start_params=";TZID=America/New_York",
        ))

    valid = preview(first_sunday, rule)
    assert valid.status_code == 200, valid.json
    assert [datetime.fromisoformat(date).hour for date in valid.json["event"]["occurrence_starts_at"]] == [14, 13]
    assert preview(first_sunday.replace(hour=2, minute=30), rule).status_code == 400
    assert preview(first_sunday, rule + ";BYDAY=SU").status_code == 400
    assert preview(first_sunday, "RRULE:FREQ=WEEKLY;COUNT=53").status_code == 400


def _recurring_body(preview, matter_id, grant_id, selection="series", instruction=MEETING_BRIEF):
    return {
        "event_token": preview["event_token"], "selection": selection,
        "matter_id": matter_id, "grant_id": grant_id, "instruction": instruction,
        "lead_minutes": 2, "confirmed": True,
    }


def _owner_matter(agent_app):
    from sqlalchemy import select

    client, owner, _, doc, _ = agent_app
    with client.application.app_context():
        owner_id = db.session.scalar(select(User.id).where(User.email == "owner@example.test"))
    matter_id = _create_matter(client, owner, "Fictional recurring filing", [doc])
    return matter_id, _grant_matter(client, owner, matter_id, owner_id), owner_id


def test_recurring_meeting_confirmation_remembers_only_the_series_choice(agent_app):
    client, owner, peer, doc, _ = agent_app
    matter_id, grant_id, _ = _owner_matter(agent_app)
    watches = "/api/v1/watches"
    enrollment = f"{watches}/meeting-enrollments"
    start = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(microsecond=0)
    raw = _meeting_file(start.strftime("%Y%m%dT%H%M%SZ"), extra="RRULE:FREQ=WEEKLY;COUNT=3")
    preview = _meeting_preview(client, owner, raw).json
    dates = preview["event"]["occurrence_starts_at"]
    assert preview.get("remembered_matter_id") is None
    solo = _recurring_body(preview, matter_id, grant_id, {"starts_at": dates[1]})
    key = str(uuid4())
    one_headers = {**owner, "Idempotency-Key": key}
    assert client.post(enrollment, headers=one_headers, json={**solo, "confirmed": False}).status_code == 400
    assert client.post(enrollment, headers=one_headers, json={
        **solo, "selection": {"starts_at": start.isoformat().replace("+00:00", "Z")},
    }).status_code == 400
    assert client.post(enrollment, headers={**peer, "Idempotency-Key": key}, json=solo).status_code == 400
    assert client.post(watches, headers=owner, json=_meeting_definition(preview, doc)).status_code == 400
    single = client.post(enrollment, headers=one_headers, json=solo)
    assert single.status_code == 201, single.json
    assert len(single.json["watch_ids"]) == 1
    assert client.get(f"{enrollment}/{key}", headers=owner).json == single.json
    assert client.get(f"{enrollment}/{key}", headers=peer).status_code == 404
    assert _meeting_preview(client, owner, raw).json.get("remembered_matter_id") is None
    one, = client.get(watches, headers=owner).json["watches"]
    assert one["source_document_ids"] == [doc] and one["trigger"]["starts_at"] == dates[1]

    body = _recurring_body(preview, matter_id, grant_id)
    series_headers = {**owner, "Idempotency-Key": str(uuid4())}
    assert client.post(enrollment, headers=series_headers, json=body).status_code == 409
    assert client.post(f"{enrollment}/{single.json['id']}/revoke", headers=owner).status_code == 204

    barrier = threading.Barrier(2)

    def confirm(_):
        barrier.wait(timeout=3)
        return client.application.test_client().post(enrollment, headers=series_headers, json=body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(confirm, range(2))
    assert sorted((first.status_code, second.status_code)) == [200, 201]
    assert first.json == second.json and len(first.json["watch_ids"]) == 3
    assert _meeting_preview(client, owner, raw).json.get("remembered_matter_id") == matter_id
    assert _meeting_preview(client, peer, raw).json.get("remembered_matter_id") is None
    active = [row for row in client.get(watches, headers=owner).json["watches"] if not row["revoked_at"]]
    assert {row["trigger"]["starts_at"] for row in active} == set(dates)
    assert all(row["source_document_ids"] == [doc] for row in active)
    assert client.post(enrollment, headers=series_headers, json={**body, "lead_minutes": 3}).status_code == 409
    assert client.post(f"{enrollment}/{first.json['id']}/revoke", headers=peer).status_code == 404
    assert client.post(f"{enrollment}/{first.json['id']}/revoke", headers=owner).status_code == 204
    assert all(row["revoked_at"] for row in client.get(watches, headers=owner).json["watches"])
    replay = client.post(enrollment, headers=series_headers, json=body)
    assert replay.status_code == 200 and replay.json == first.json


def test_recurring_meeting_renewal_remembers_matter_without_revoking_finished_briefs(agent_app, provider):
    from orin.app.agent.provider import Provider
    from orin.app.agent.worker import work_one
    from orin.app.watches.models import Watch
    from orin.app.watches.worker import _work_once

    client, owner, _, doc, _ = agent_app
    matter_id, grant_id, _ = _owner_matter(agent_app)
    watches = "/api/v1/watches"
    enrollments = f"{watches}/meeting-enrollments"
    first = (datetime.now(timezone.utc) + timedelta(seconds=95)).replace(microsecond=0)

    def preview(start):
        raw = _meeting_file(start.strftime("%Y%m%dT%H%M%SZ"), extra="RRULE:FREQ=WEEKLY;COUNT=2")
        result = _meeting_preview(client, owner, raw)
        assert result.status_code == 200, result.json
        return result.json

    def confirm(draft):
        return client.post(enrollments, headers={**owner, "Idempotency-Key": str(uuid4())},
                           json=_recurring_body(draft, matter_id, grant_id))

    original = confirm(preview(first))
    assert original.status_code == 201, original.json
    earlier, later = original.json["watch_ids"]
    renewed = preview(first + timedelta(weeks=2))
    assert renewed["remembered_matter_id"] == matter_id
    assert confirm(renewed).status_code == 409
    assert client.patch(f"/api/v1/documents/{doc}", headers=owner, json={
        "review_notes": PREVIOUS_DECISION,
    }).status_code == 200
    with client.application.app_context():
        assert _work_once()
        assert work_one(Provider.from_environment())
    history = f"{watches}/{earlier}/runs"
    finished, = client.get(history, headers=owner).json["runs"]
    assert finished["report"] == PREVIOUS_DECISION and finished["brief_action"]["current"]
    with client.application.app_context(), db.session.begin():
        for watch_id in (earlier, later):
            watch = db.session.get(Watch, watch_id)
            ended = datetime.now(timezone.utc) - timedelta(days=1)
            watch.trigger = {**watch.trigger, "starts_at": ended.isoformat()}
            watch.next_due_at = None

    replacement = confirm(renewed)
    assert replacement.status_code == 201, replacement.json
    assert set(replacement.json["watch_ids"]).isdisjoint((earlier, later))
    assert client.get(history, headers=owner).json["runs"] == [finished]
    assert all(row["revoked_at"] is None for row in client.get(watches, headers=owner).json["watches"])


def test_recurring_meeting_grant_revocation_fences_an_inflight_brief_and_later_occurrences(agent_app, provider):
    from orin.app.agent.provider import Provider
    from orin.app.agent.worker import work_one
    from orin.app.watches.worker import _work_once

    client, owner, _, doc, _ = agent_app
    matter_id, grant_id, owner_id = _owner_matter(agent_app)
    requests, in_flight, release = provider
    watches = "/api/v1/watches"
    start = (datetime.now(timezone.utc) + timedelta(seconds=95)).replace(microsecond=0)
    raw = _meeting_file(start.strftime("%Y%m%dT%H%M%SZ"), extra="RRULE:FREQ=WEEKLY;COUNT=2")
    preview = _meeting_preview(client, owner, raw).json
    body = _recurring_body(preview, matter_id, grant_id, instruction=HELD_MEETING_BRIEF)
    created = client.post(f"{watches}/meeting-enrollments", headers={
        **owner, "Idempotency-Key": str(uuid4()),
    }, json=body)
    assert created.status_code == 201, created.json
    today, later = created.json["watch_ids"]
    assert client.patch(f"/api/v1/documents/{doc}", headers=owner, json={
        "review_notes": PREVIOUS_DECISION,
    }).status_code == 200
    with client.application.app_context():
        assert _work_once()
    assert client.get(f"{watches}/{later}/runs", headers=owner).json["runs"] == []
    run, = client.get(f"{watches}/{today}/runs", headers=owner).json["runs"]
    assert datetime.fromisoformat(run["scheduled_for"]) == start - timedelta(minutes=2)

    def complete_pending():
        with client.application.app_context():
            return work_one(Provider.from_environment())

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(complete_pending)
        try:
            assert in_flight.wait(5)
            url = f"/api/v1/matters/{matter_id}/grants/{grant_id}/revoke"
            assert client.post(url, headers=owner).status_code == 204
            rows = client.get(watches, headers=owner).json["watches"]
            assert all(row["next_due_at"] is None and row["coverage"] == {"kind": "access_unavailable"} for row in rows)
            admitted_calls = len(requests)
        finally:
            release.set()
        assert future.result(timeout=5)
    task_url = f"{TASKS}/{run['task_id']}"
    invalid = client.get(task_url, headers=owner).json
    assert invalid["state"] == "blocked" and invalid["outcome"] == "source_access_changed"
    assert invalid["result"]["citations"] == [] and PREVIOUS_DECISION not in invalid["result"]["text"]
    assert _grant_matter(client, owner, matter_id, owner_id) != grant_id
    invalid = client.get(task_url, headers=owner).json
    assert invalid["state"] == "blocked" and invalid["result"]["citations"] == []
    assert _meeting_preview(client, owner, raw).json.get("remembered_matter_id") is None
    assert not complete_pending()
    assert len(requests) == admitted_calls


def test_meeting_import_does_not_start_watch_and_confirmation_dedupes_uid(agent_app):
    client, owner, peer, doc, _ = agent_app
    url = "/api/v1/watches"
    starts = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(microsecond=0)
    value = starts.strftime("%Y%m%dT%H%M%SZ")
    content = _meeting_file(value, extra="ATTENDEE:mailto:other@example.test\r\nDESCRIPTION:Private notes")
    assert _meeting_preview(client, {}, content).status_code == 401
    preview = _meeting_preview(client, owner, content)
    assert preview.status_code == 200, preview.json
    assert set(preview.json) == {"event", "event_token"}
    assert preview.json["event"]["title"] == "Orin meeting"
    assert datetime.fromisoformat(preview.json["event"]["starts_at"]) == starts
    assert "Private notes" not in preview.get_data(as_text=True)
    for invalid in (
        _meeting_file(value, extra="STATUS:CANCELLED"),
        _meeting_file(value, extra="STATUS:TENTATIVE"),
        _meeting_file(value, extra="RRULE:FREQ=WEEKLY"),
        _meeting_file(value, extra="DTSTART:20271201T120000Z"),
        _meeting_file("20271201", start_params=";VALUE=DATE"),
        _meeting_file("20271201T120000"),
        _meeting_file("20301103T013000", start_params=";TZID=America/New_York"),
        _meeting_file("20301103T120000", start_params=";TZID=America"),
        _meeting_file("20301103T120000", start_params=";TZID=Factory"),
        _meeting_file("20261201T120000Z", uid="x" * (64 * 1024)),
    ):
        assert _meeting_preview(client, owner, invalid).status_code in (400, 413)
    assert client.get(url, headers=owner).json == {"watches": []}

    definition = _meeting_definition(preview.json, doc)
    assert client.post(url, headers=peer, json=definition).status_code == 400
    assert client.post(url, headers=owner, json={**definition, "confirmed": False}).status_code == 400
    assert client.post(url, headers=owner, json={**definition, "brief_mode": "none"}).status_code == 400
    assert client.post(url, headers=owner, json={
        **definition, "brief_mode": "none",
        "trigger": {"kind": "weekly", "weekday": 4, "time": "09:00", "timezone": "America"},
    }).status_code == 400
    assert client.post(url, headers=owner, json={
        **definition, "source_document_ids": [2_147_483_647],
    }).status_code == 404

    barrier = threading.Barrier(2)

    def confirm():
        barrier.wait(timeout=3)
        return client.application.test_client().post(
            url, headers={**owner, "Idempotency-Key": str(uuid4())}, json=definition,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(confirm), pool.submit(confirm)
        first, second = a.result(timeout=5), b.result(timeout=5)
    assert sorted((first.status_code, second.status_code)) == [200, 201]
    watch_id = first.json["id"]
    assert second.json["id"] == watch_id
    watch, = client.get(url, headers=owner).json["watches"]
    assert datetime.fromisoformat(watch["next_due_at"]) == starts - timedelta(minutes=2)
    assert watch["trigger"]["title"] == "Orin meeting" and "event_token" not in watch["trigger"]
    assert client.get(f"{url}/{watch_id}/runs", headers=peer).status_code == 404
    later = _meeting_preview(client, owner, _meeting_file((starts + timedelta(hours=1)).strftime("%Y%m%dT%H%M%SZ")))
    assert later.status_code == 200, later.json
    assert client.post(url, headers=owner, json=_meeting_definition(later.json, doc)).status_code == 409
    assert client.post(f"{url}/{watch_id}/revoke", headers=owner).status_code == 204
    replay = client.post(url, headers=owner, json=definition)
    assert replay.status_code == 200 and replay.json["id"] == watch_id
    assert client.get(url, headers=owner).json["watches"][0]["revoked_at"] is not None
    moved = client.post(url, headers=owner, json=_meeting_definition(later.json, doc))
    assert moved.status_code == 201 and moved.json["id"] != watch_id
    assert client.post(url, headers=owner, json=definition).json["id"] == watch_id
    active, = [watch for watch in client.get(url, headers=owner).json["watches"] if not watch["revoked_at"]]
    assert active["id"] == moved.json["id"]


def test_meeting_prepares_one_private_brief_and_replaces_it_for_material_changes(agent_app, provider):
    from orin.app.watches.models import Watch
    from orin.app.watches.worker import _work_once

    client, owner, peer, doc, _ = agent_app
    document_url = f"/api/v1/documents/{doc}"
    url = "/api/v1/watches"
    starts = (datetime.now(timezone.utc) + timedelta(seconds=95)).replace(microsecond=0)
    assert client.patch(document_url, headers=owner, json={"review_notes": PREVIOUS_DECISION}).status_code == 200
    preview = _meeting_preview(client, owner, _meeting_file(starts.strftime("%Y%m%dT%H%M%SZ")))
    created = client.post(url, headers=owner, json=_meeting_definition(preview.json, doc))
    assert created.status_code == 201, created.json
    watch_id = created.json["id"]
    history = f"{url}/{watch_id}/runs"

    def poll():
        with client.application.app_context():
            assert _work_once()
        return client.get(history, headers=owner).json["runs"]

    def make_due():
        with client.application.app_context(), db.session.begin():
            db.session.get(Watch, watch_id).next_due_at = datetime.now(timezone.utc) - timedelta(milliseconds=1)

    ready = threading.Barrier(2)

    def observe_due_slot(_):
        with client.application.app_context():
            ready.wait(timeout=3)
            return _work_once()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(observe_due_slot, range(2))) == [False, True]
    initial, = client.get(history, headers=owner).json["runs"]
    assert datetime.fromisoformat(initial["scheduled_for"]) == starts - timedelta(minutes=2)
    initial_id = initial["task_id"]
    assert initial_id
    make_due()
    assert [row["task_id"] for row in poll()] == [initial_id]
    with worker():
        finished = wait_for(client, owner, initial_id, "completed")
        assert finished["result"]["text"] == PREVIOUS_DECISION
        initial, = client.get(history, headers=owner).json["runs"]
        assert initial["brief_action"]["revision"] == 1 and initial["brief_action"]["current"]
        assert client.get(f"{TASKS}/{initial_id}", headers=peer).status_code == 404
        assert client.patch(document_url, headers=owner, json={"review_notes": CURRENT_DECISION}).status_code == 200
        make_due()
        latest, old = poll()
        assert old["task_id"] == initial_id and latest["task_id"] != initial_id
        new_id = latest["task_id"]
        update_result = wait_for(client, owner, new_id, "completed")["result"]
        assert {c["quote"] for c in update_result["citations"]} == {PREVIOUS_DECISION, CURRENT_DECISION}
        history_before_update = client.get(history, headers=owner).json["runs"]
        latest, old = history_before_update
        assert latest["brief_action"]["revision"] == 2 and latest["brief_action"]["current"]
        assert old["brief_action"]["revision"] == 1 and not old["brief_action"]["current"]
        make_due()
        assert [row["task_id"] for row in poll()] == [new_id, initial_id]
        assert client.get(document_url, headers=owner).json["extracted_text"] == PASSAGE
    with client.application.app_context(), db.session.begin():
        watch = db.session.get(Watch, watch_id)
        past = datetime.now(timezone.utc) - timedelta(seconds=1)
        watch.trigger = {**watch.trigger, "starts_at": past.isoformat()}
        watch.next_due_at = past
    expired, prior = poll()
    assert [expired["task_id"], prior["task_id"]] == [new_id, initial_id]
    assert expired["brief_action"]["current"] and expired["report"] == history_before_update[0]["report"]
    assert client.get(url, headers=owner).json["watches"][0]["next_due_at"] is None


def test_meeting_recovers_unreadable_sources_inside_preparation_window(agent_app, provider):
    from orin.app.watches.models import Watch
    from orin.app.watches.worker import _work_once

    client, owner, _, doc, _ = agent_app
    url = "/api/v1/watches"
    starts = (datetime.now(timezone.utc) + timedelta(seconds=95)).replace(microsecond=0)
    with client.application.app_context(), db.session.begin():
        source = db.session.get(Document, doc)
        source.extracted_text, source.review_notes = "", PREVIOUS_DECISION
    preview = _meeting_preview(client, owner, _meeting_file(starts.strftime("%Y%m%dT%H%M%SZ")))
    created = client.post(url, headers=owner, json=_meeting_definition(preview.json, doc))
    assert created.status_code == 201, created.json
    watch_id = created.json["id"]
    history = f"{url}/{watch_id}/runs"
    with client.application.app_context():
        assert _work_once()
    first, = client.get(history, headers=owner).json["runs"]
    assert first["outcome"] == "incomplete" and first["task_id"] is None
    assert datetime.fromisoformat(first["scheduled_for"]) == starts - timedelta(minutes=2)
    with client.application.app_context(), db.session.begin():
        db.session.get(Document, doc).extracted_text = PASSAGE
        db.session.get(Watch, watch_id).next_due_at = datetime.now(timezone.utc) - timedelta(milliseconds=1)
    with client.application.app_context():
        assert _work_once()
    recovered, initial = client.get(history, headers=owner).json["runs"]
    assert initial["id"] == first["id"] and recovered["task_id"]
    with worker():
        wait_for(client, owner, recovered["task_id"], "completed")
    latest, timed = client.get(history, headers=owner).json["runs"]
    assert latest["brief_action"]["revision"] == 1 and timed["outcome"] == "incomplete"


@pytest.mark.parametrize("change", ["meeting_started", "source_superseded"])
def test_meeting_blocks_in_flight_brief_when_authorized_evidence_changes(agent_app, provider, change):
    from orin.app.agent.provider import Provider
    from orin.app.agent.worker import work_one
    from orin.app.watches.models import Watch
    from orin.app.watches.worker import _work_once

    client, owner, _, doc, _ = agent_app
    _, in_flight, release = provider
    url = "/api/v1/watches"
    assert client.patch(f"/api/v1/documents/{doc}", headers=owner, json={
        "review_notes": PREVIOUS_DECISION,
    }).status_code == 200
    starts = (datetime.now(timezone.utc) + timedelta(seconds=100)).strftime("%Y%m%dT%H%M%SZ")
    preview = _meeting_preview(client, owner, _meeting_file(starts))
    created = client.post(url, headers=owner, json=_meeting_definition(preview.json, doc, instruction=HELD_MEETING_BRIEF))
    assert created.status_code == 201, created.json
    watch_id = created.json["id"]
    history = f"{url}/{watch_id}/runs"
    with client.application.app_context():
        assert _work_once()
    task_id = client.get(history, headers=owner).json["runs"][0]["task_id"]

    def complete_pending():
        with client.application.app_context():
            return work_one(Provider.from_environment())

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(complete_pending)
        try:
            assert in_flight.wait(5), "Provider never got the pending brief action"
            if change == "meeting_started":
                with client.application.app_context(), db.session.begin():
                    watch = db.session.get(Watch, watch_id)
                    started_at = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
                    watch.trigger = {**watch.trigger, "starts_at": started_at}
            else:
                assert client.patch(f"/api/v1/documents/{doc}", headers=owner, json={
                    "review_notes": CURRENT_DECISION,
                }).status_code == 200
        finally:
            release.set()
        assert future.result(timeout=5)
    blocked = client.get(f"{TASKS}/{task_id}", headers=owner).json
    assert blocked["state"] == "blocked" and blocked["outcome"] == change
    assert blocked["question"] is None and blocked["result"]["citations"] == []
    run, = client.get(history, headers=owner).json["runs"]
    assert run["report"] is None and run["citations"] == [] and "brief_action" not in run
    if change == "source_superseded":
        with client.application.app_context(), db.session.begin():
            db.session.get(Watch, watch_id).next_due_at = datetime.now(timezone.utc) - timedelta(milliseconds=1)
        with client.application.app_context():
            assert _work_once()
        assert complete_pending()
        recovered, stale = client.get(history, headers=owner).json["runs"]
        assert recovered["report"] == CURRENT_DECISION and recovered["brief_action"]["revision"] == 1
        assert stale["task_id"] == task_id and stale["report"] is None


@pytest.mark.parametrize("mode", ["propose", "standing", "none"])
def test_private_brief_respects_exact_watch_authority(agent_app, standing_watch, provider, mode):
    client, owner, peer, doc, _ = agent_app
    _, _, _, edit, create = standing_watch
    edit(review_notes=PREVIOUS_DECISION)
    observe = create(WATCH_BRIEF, brief_mode=mode)

    with worker("watches"), worker():
        record, _ = observe()
        history = f"/api/v1/watches/{record['id']}/runs"
        edit(review_notes=CURRENT_DECISION)
        _, runs = observe()
        task_id = next(run["task_id"] for run in runs if run["task_id"])
        approve = f"{TASKS}/{task_id}/approve-brief"
        state = "failed" if mode == "none" else "completed"
        wait_for(client, owner, task_id, state)
        result = next(run for run in client.get(history, headers=owner).json["runs"] if run["task_id"] == task_id)
        if mode == "none":
            assert result.get("brief_action") is None
            assert client.post(approve, headers=owner).status_code == 404
            return

        assert result["report"] == f"{PREVIOUS_DECISION} {CURRENT_DECISION}"
        assert {citation["version"] for citation in result["citations"]} == {"before", "after"}
        assert client.post(approve, headers=peer).status_code == 404
        if mode == "propose":
            assert result["brief_action"]["state"] == "pending"
            assert not result["brief_action"]["current"]
            assert client.post(approve, headers=owner).status_code == 204
            assert client.post(approve, headers=owner).status_code == 204
        result = next(run for run in client.get(history, headers=owner).json["runs"] if run["task_id"] == task_id)
        assert result["brief_action"] == {
            "state": "applied", "revision": 1, "current": True,
            "authority": "one_time" if mode == "propose" else "standing",
        }
        assert client.get(f"/api/v1/documents/{doc}", headers=owner).json["extracted_text"] == PASSAGE

        edit(review_notes=NEXT_DECISION)
        _, runs = observe()
        later = next(run["task_id"] for run in runs if run["task_id"] and run["task_id"] != task_id)
        wait_for(client, owner, later, "completed")
        result = next(run for run in client.get(history, headers=owner).json["runs"] if run["task_id"] == later)
        if mode == "standing":
            assert result["brief_action"]["revision"] == 2 and result["brief_action"]["current"]
        else:
            assert result["brief_action"]["state"] == "pending"
            assert client.post(approve, headers=owner).status_code == 409
            edit(review_notes="This later review withdrew the listed filing decision.")
            edit(review_notes=NEXT_DECISION)
            assert client.post(f"{TASKS}/{later}/approve-brief", headers=owner).status_code == 409
            stale = next(run for run in client.get(history, headers=owner).json["runs"] if run["task_id"] == later)
            assert stale["brief_action"]["state"] == "stale"

        with client.application.app_context():
            original_tenant = db.session.get(Document, doc).tenant_id
            other = Tenant(name="Fictional other office", slug="fictional-other-office")
            db.session.add(other)
            db.session.flush()
            db.session.execute(update(Document).where(Document.id == doc).values(tenant_id=other.id))
            db.session.commit()
            db.session.execute(update(Document).where(Document.id == doc).values(tenant_id=original_tenant))
            db.session.commit()
        for row in client.get(history, headers=owner).json["runs"]:
            assert row["report"] is None and row["citations"] == []
            assert not row.get("brief_action", {}).get("current")
        blocked = client.get(f"{TASKS}/{task_id}", headers=owner).json
        assert blocked["outcome"] == "source_access_changed"
        assert PREVIOUS_DECISION not in blocked["result"]["text"]

        assert client.post(f"/api/v1/watches/{record['id']}/revoke", headers=owner).status_code == 204
        assert client.get(history, headers=owner).status_code == 404
        assert client.post(f"{TASKS}/{later}/approve-brief", headers=owner).status_code == 404


@pytest.mark.parametrize("legacy_state", ["first_claim", "backoff", "retry_claim"])
def test_released_watch_schema_recovers_inflight_weekly_slot(agent_app, provider, legacy_state):
    from flask_migrate import downgrade
    from sqlalchemy import text

    from orin.app.watches.models import Watch

    client, owner, _, doc, _ = agent_app
    requests, _, _ = provider
    retry_pending = legacy_state == "backoff"
    retry_spent = legacy_state != "first_claim"
    now = datetime.now(timezone.utc)
    slot = now - timedelta(minutes=1)
    retry_at = now + timedelta(minutes=1)
    lease_expires_at = retry_at if retry_pending else now + timedelta(seconds=90)
    trigger = {"kind": "weekly", "weekday": 4, "time": "17:00", "timezone": "UTC"}
    with client.application.app_context():
        downgrade(revision="0010_agent_tasks")
        watch_id = db.session.execute(text("""
            INSERT INTO watches (
                owner_id, tenant_id, instruction, source_document_ids, trigger, created_at, next_due_at,
                last_checked_at, last_outcome
            )
            SELECT id, tenant_id, 'Retry the weekly filing report.', json_build_array(:doc), CAST(:trigger AS json),
                   now() - interval '7 days', :slot, :checked, :outcome
            FROM users WHERE email = 'owner@example.test' RETURNING id
        """), {
            "doc": doc, "trigger": json.dumps(trigger), "slot": slot,
            "checked": now if retry_spent else None, "outcome": "failed" if retry_spent else None,
        }).scalar_one()
        db.session.execute(text("""
            INSERT INTO watch_runs (watch_id, scheduled_for, attempts, lease_token, lease_expires_at)
            VALUES (:watch, :slot, :attempts, 'old-worker-lease', :lease_expires_at)
        """), {
            "watch": watch_id, "slot": slot, "attempts": 2 if legacy_state == "retry_claim" else 1,
            "lease_expires_at": lease_expires_at,
        })
        db.session.commit()
        upgrade()
        if retry_spent:
            downgrade(revision="0010_agent_tasks")
            restored = db.session.execute(text("""
                SELECT w.next_due_at, r.scheduled_for, r.lease_expires_at, r.attempts
                FROM watches w JOIN watch_runs r ON r.watch_id = w.id
                WHERE w.id = :watch AND r.outcome IS NULL
            """), {"watch": watch_id}).one()
            expected_deadline = retry_at if retry_pending else slot
            assert tuple(restored) == (slot, slot, expected_deadline, 1 if retry_pending else 2)
            db.session.rollback()
            upgrade()

    watches = client.get("/api/v1/watches", headers=owner).json["watches"]
    watch, = watches
    assert datetime.fromisoformat(watch["next_due_at"]) == (retry_at if retry_pending else slot)
    if retry_pending:
        with client.application.app_context(), db.session.begin():
            db.session.execute(update(Watch).where(Watch.id == watch_id).values(next_due_at=slot))

    with worker("watches"):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            response = client.get(f"/api/v1/watches/{watch_id}/runs", headers=owner)
            assert response.status_code == 200
            if history := response.json["runs"]:
                break
            time.sleep(0.07)
        else:
            pytest.fail("The scheduler did not recover the legacy slot")

    run, = history
    assert datetime.fromisoformat(run["scheduled_for"]) == slot
    assert run["outcome"] == "observed" and run["task_id"]
    task_id = run["task_id"]
    started = datetime.now(timezone.utc)
    with worker():
        if retry_spent:
            result = wait_for(client, owner, task_id, "failed")
            assert result["outcome"] == "provider_error"
            assert len(requests) == 1
        else:
            wait_for_weekly_retry(client, owner, task_id, requests)
            make_weekly_retry_due(client, task_id, started)
            result = wait_for(client, owner, task_id, "completed")
            assert result["result"]["citations"][0]["quote"] == PASSAGE


@pytest.mark.parametrize("early_schema", [False, True])
def test_revision_migration_invalidates_old_freshness_and_preserves_terminal_dedup(agent_app, early_schema):
    from flask_migrate import downgrade, upgrade
    from sqlalchemy import select, text

    from orin.app.watches.models import Watch, WatchRun
    from orin.app.watches.sources import lock_authorized_sources, snapshot_versions

    client, owner, _, doc, _ = agent_app
    with client.application.app_context():
        owner_row = db.session.scalar(select(User).where(User.email == "owner@example.test"))
        tenant_id = owner_row.tenant_id
        db.session.execute(update(Document).where(Document.id == doc).values(
            tenant_id=tenant_id, review_notes="Decision D",
        ))
        db.session.commit()
        current_sources = lock_authorized_sources(tenant_id, [doc])
        current = current_sources.snapshot
        current_versions = snapshot_versions(current)
        before_a = [dict(current[0], review_notes="Decision A")]
        after_b = [dict(current[0], review_notes="Decision B")]
        after_c = [dict(current[0], review_notes="Decision C")]
        owner_id = owner_row.id
        db.session.rollback()

        downgrade(revision="0011_watch_agent_tasks")
        if early_schema:
            db.session.execute(text("ALTER TABLE watches DROP COLUMN IF EXISTS weekly_retry_slot"))
            db.session.execute(text("ALTER TABLE watches DROP CONSTRAINT IF EXISTS fk_watches_pending_run"))
            db.session.execute(text("ALTER TABLE watches DROP COLUMN IF EXISTS pending_run_id"))
            db.session.execute(text("ALTER TABLE watch_runs DROP COLUMN IF EXISTS superseded"))

        def insert_watch(goal, prior):
            return db.session.execute(text("""
                INSERT INTO watches (
                    owner_id, tenant_id, instruction, source_document_ids, trigger, created_at,
                    next_due_at, prior_snapshot
                ) VALUES (
                    :owner, :tenant, :goal, CAST(:docs AS json), '{"kind":"on_change"}'::json,
                    now(), now() + interval '10 days', CAST(:prior AS json)
                ) RETURNING id
            """), {
                "owner": owner_id, "tenant": tenant_id, "goal": goal,
                "docs": f"[{doc}]", "prior": json.dumps(prior),
            }).scalar_one()

        def insert_task(task_id, state, goal, versions, *, turns=None, outcome=None, result=None):
            db.session.execute(text("""
                INSERT INTO agent_tasks (
                    id, owner_id, tenant_id, goal, source_versions, state, model_calls, turns, steps, outcome, result
                ) VALUES (
                    :id, :owner, :tenant, :goal, CAST(:versions AS json), :state, 1,
                    CAST(:turns AS json), '[]'::json, :outcome, CAST(:result AS json)
                )
            """), {
                "id": task_id, "owner": owner_id, "tenant": tenant_id, "goal": goal,
                "versions": json.dumps(versions), "state": state, "turns": json.dumps(turns or []),
                "outcome": outcome, "result": json.dumps(result) if result is not None else None,
            })

        def insert_run(watch_id, task_id, before, after, days):
            return db.session.execute(text("""
                INSERT INTO watch_runs (watch_id, scheduled_for, task_id, comparison, finished_at, outcome)
                VALUES (:watch, now() - (:days * interval '1 day'), :task, CAST(:comparison AS json), now(), 'observed')
                RETURNING id
            """), {
                "watch": watch_id, "task": task_id, "days": days,
                "comparison": json.dumps({"before": before, "after": after}),
            }).scalar_one()

        legacy_watch = insert_watch("Legacy report", None)
        legacy_run_id = db.session.execute(text("""
            INSERT INTO watch_runs (watch_id, scheduled_for, finished_at, outcome, report, citations)
            VALUES (:watch, now(), now(), 'report', 'Legacy fictional report', '[]'::json)
            RETURNING id
        """), {"watch": legacy_watch}).scalar_one()

        waiting_watch = insert_watch("Old waiting report", after_b)
        waiting_id = "a" * 32
        insert_task(
            waiting_id, "waiting", "Ask which deadline applies", snapshot_versions(after_b),
            turns=[{"step": 1, "tool": "ask_user", "id": "d" * 32, "text": "Which applies?", "answer": None}],
        )
        waiting_run_id = insert_run(waiting_watch, waiting_id, before_a, after_b, 4)

        sequence_watch = insert_watch("Completed after an older waiting task", after_c)
        earlier_id, later_id = "b" * 32, "e" * 32
        insert_task(
            earlier_id, "waiting", "Ask about the first amendment", snapshot_versions(after_b),
            turns=[{"step": 1, "tool": "ask_user", "id": "f" * 32, "text": "Which applies?", "answer": None}],
        )
        insert_run(sequence_watch, earlier_id, before_a, after_b, 4)
        insert_task(
            later_id, "completed", "Report the later amendment", snapshot_versions(after_c),
            outcome="finished", result={"text": "Completed fictional report.", "citations": []},
        )
        insert_run(sequence_watch, later_id, after_b, after_c, 3)

        failed_watch = insert_watch("Do not retry a failed occurrence after upgrade", current)
        failed_id = "c" * 32
        insert_task(
            failed_id, "failed", "Report the failed fictional change", current_versions,
            outcome="provider_error",
        )
        failed_run_id = insert_run(failed_watch, failed_id, after_c, current, 2)
        revoked_watch = insert_watch("Do not replay revoked evidence after upgrade", current if early_schema else after_c)
        revoked_id = "4" * 32
        if early_schema:
            older_id = "5" * 32
            insert_task(older_id, "waiting", "Ask about an earlier observation", current_versions,
                        turns=[{"step": 1, "tool": "ask_user", "id": "6" * 32, "text": "Which applies?", "answer": None}])
            insert_run(revoked_watch, older_id, before_a, current, 4)
        revoked_versions = {str(doc): None} if early_schema else current_versions
        insert_task(revoked_id, "blocked", "Revoked fictional change", revoked_versions,
                    outcome="source_access_changed")
        revoked_run_id = insert_run(revoked_watch, revoked_id, after_c, current, 2)
        db.session.execute(text("UPDATE watch_runs SET comparison = NULL WHERE id = :id"),
                           {"id": revoked_run_id})
        if not early_schema:
            db.session.execute(text("UPDATE watches SET pending_run_id = :run WHERE id = :watch"),
                               {"run": revoked_run_id, "watch": revoked_watch})
        db.session.commit()

        upgrade()
        legacy = db.session.get(WatchRun, legacy_run_id)
        waiting_run = db.session.get(WatchRun, waiting_run_id)
        failed_run = db.session.get(WatchRun, failed_run_id)
        waiting_cursor = db.session.get(Watch, waiting_watch)
        sequence_cursor = db.session.get(Watch, sequence_watch)
        failed_cursor = db.session.get(Watch, failed_watch)
        assert legacy.superseded and waiting_run.superseded and failed_run.superseded
        assert waiting_cursor.prior_snapshot == before_a
        assert sequence_cursor.prior_snapshot == after_c
        assert failed_cursor.prior_snapshot == after_c and failed_cursor.pending_run_id == failed_run_id

        waiting_view = client.get(f"{TASKS}/{waiting_id}", headers=owner).json
        assert waiting_view["superseded"] and waiting_view["question"]["text"] == "Which applies?"
        answer = client.post(f"{TASKS}/{waiting_id}/answer", headers=owner, json={
            "question_id": "d" * 32, "answer": ANSWER,
        })
        assert answer.status_code == 409

        before_tasks = db.session.scalar(text("SELECT count(*) FROM agent_tasks"))
        db.session.execute(update(Watch).where(Watch.id == failed_watch).values(
            next_due_at=db.session.scalar(text("select now() - interval '1 second'")),
        ))
        db.session.commit()
        db.session.expire_all()
        from orin.app.watches.worker import _work_once

        assert _work_once()
        db.session.expire_all()
        assert db.session.scalar(text("SELECT count(*) FROM agent_tasks")) == before_tasks
        assert db.session.get(Watch, failed_watch).last_outcome == "failed"
        db.session.execute(update(Watch).where(Watch.id == revoked_watch).values(
            next_due_at=db.session.scalar(text("select now() - interval '1 second'")),
        ))
        db.session.commit()
        assert _work_once()
        assert db.session.scalar(text("SELECT count(*) FROM agent_tasks")) == before_tasks
        assert db.session.get(Watch, revoked_watch).last_outcome == ("baseline" if early_schema else "unchanged")

        db.session.rollback()
        downgrade(revision="0011_watch_agent_tasks")
        db.session.execute(text("ALTER TABLE watches DROP COLUMN weekly_retry_slot"))
        if early_schema:
            db.session.execute(text("ALTER TABLE watches DROP CONSTRAINT fk_watches_pending_run"))
            db.session.execute(text("ALTER TABLE watches DROP COLUMN pending_run_id"))
            db.session.execute(text("ALTER TABLE watch_runs DROP COLUMN superseded"))
        db.session.commit()
        downgrade(revision="0010_agent_tasks")
        for task_id in (waiting_id, later_id):
            state, turns, result = db.session.execute(text(
                "SELECT state, turns, result FROM agent_tasks WHERE id = :task",
            ), {"task": task_id}).one()
            assert (state, turns, result) == ("blocked", [], None)
        assert db.session.scalar(text(
            "SELECT count(*) FROM watch_runs WHERE watch_id IN (:waiting, :completed)",
        ), {"waiting": waiting_watch, "completed": sequence_watch}) == 0
        assert db.session.scalar(text(
            "SELECT prior_snapshot FROM watches WHERE id = :watch",
        ), {"watch": sequence_watch}) is None


def test_auto_created_postgres_installs_watch_revision_trigger(monkeypatch):
    from flask_migrate import upgrade
    from sqlalchemy import text

    base_url = os.environ.get("ORIN_AGENT_TEST_DATABASE_URL")
    if not base_url:
        pytest.skip("Set ORIN_AGENT_TEST_DATABASE_URL to a PostgreSQL database")
    base = make_url(base_url)
    if base.drivername == "postgresql":
        base = base.set(drivername="postgresql+psycopg2")
    engine = create_engine(base)
    schema = "watch_create_" + uuid4().hex
    with engine.begin() as connection:
        connection.execute(CreateSchema(schema))
    isolated = base.update_query_dict({"options": f"-csearch_path={schema}"})
    schema_engine = create_engine(isolated)
    for name, value in {
        "DATABASE_URL": isolated.render_as_string(hide_password=False),
        "AUTO_CREATE_DB": "0",
        "FLASK_SKIP_DOTENV": "1",
        "SECRET_KEY": "fictional-watch-revision-test",
        "API_KEY": "fictional-watch-revision-api-key",
        "RATE_LIMIT_ENABLED": "0",
        "BOOTSTRAP_ADMIN_EMAIL": "",
        "BOOTSTRAP_ADMIN_PASSWORD": "",
    }.items():
        monkeypatch.setenv(name, value)

    migration_app = create_app()
    try:
        with migration_app.app_context():
            upgrade(directory=str(ROOT / "migrations"))
    finally:
        with migration_app.app_context():
            db.engine.dispose()

    with schema_engine.begin() as connection:
        connection.execute(text("DROP TRIGGER documents_watch_revision ON documents"))
    monkeypatch.setenv("AUTO_CREATE_DB", "1")
    app = create_app()
    try:
        with app.app_context():
            tenant = Tenant(name="Fictional revision team", slug="fictional-revision-team")
            db.session.add(tenant)
            db.session.flush()
            document = Document(
                tenant_id=tenant.id, original_name="Fictional revision.txt", stored_path="unused",
                status=DocumentStatus.COMPLETED, scan_status=ScanStatus.CLEAN, extracted_text="A",
            )
            db.session.add(document)
            db.session.flush()
            document_id = document.id
            db.session.commit()
            db.session.execute(update(Document).where(Document.id == document_id).values(review_notes="B"))
            db.session.expire_all()
            assert db.session.get(Document, document_id).watch_revision == 1
            db.session.execute(update(Document).where(Document.id == document_id).values(review_notes="A"))
            db.session.expire_all()
            assert db.session.get(Document, document_id).watch_revision == 2
    finally:
        with app.app_context():
            db.session.remove()
            db.engine.dispose()
        schema_engine.dispose()
        with engine.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        engine.dispose()


@pytest.fixture
def completed_handoff_report(agent_app, provider):
    from sqlalchemy import select

    from orin.app.agent.provider import Provider
    from orin.app.agent.worker import work_one
    from orin.app.watches.models import Watch
    from orin.app.watches.worker import _work_once

    client, owner, peer, document_id, other_document_id = agent_app
    watches = "/api/v1/watches"
    with client.application.app_context(), db.session.begin():
        peer_id = db.session.scalar(select(User.id).where(User.email == "peer@example.test"))
        owner_id = db.session.scalar(select(User.id).where(User.email == "owner@example.test"))
        db.session.get(Document, document_id).review_notes = ""
        other = db.session.get(Document, other_document_id)
        other.status, other.scan_status = DocumentStatus.COMPLETED, ScanStatus.CLEAN
        other.extracted_text = "This other authorized source contributes context without adding factual conclusions."
    definition = {
        "instruction": "Prepare a private report from these files.", "confirmed": True,
        "source_document_ids": [document_id, other_document_id],
        "trigger": {"kind": "weekly", "weekday": 0, "time": "09:00", "timezone": "UTC"},
    }
    created = client.post(watches, headers=owner, json=definition)
    assert created.status_code == 201, created.json
    watch_id = created.json["id"]
    with client.application.app_context(), db.session.begin():
        db.session.get(Watch, watch_id).next_due_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    with client.application.app_context():
        assert _work_once()
        assert work_one(Provider.from_environment())
    run, = client.get(f"{watches}/{watch_id}/runs", headers=owner).json["runs"]
    assert run["outcome"] == "report" and run["report"] == PASSAGE
    assert [citation["document_id"] for citation in run["citations"]] == [document_id]
    return client, owner, peer, owner_id, peer_id, definition["source_document_ids"], watch_id, run


def _create_matter(client, admin, name, document_ids):
    response = client.post("/api/v1/matters", headers=admin, json={"name": name, "source_document_ids": document_ids})
    assert response.status_code == 201, response.json
    return response.json["id"]


def _grant_matter(client, admin, matter_id, user_id, *, key=None, expected=201):
    headers = {**admin, "Idempotency-Key": key or str(uuid4())}
    response = client.post(f"/api/v1/matters/{matter_id}/grants", headers=headers, json={"user_id": user_id})
    assert response.status_code == expected, response.json
    return response.json["id"]


def test_matter_scope_and_admin_visibility_do_not_grant_access(agent_app):
    client, owner, peer, doc, other = agent_app
    url = "/api/v1/matters"
    scope = {"name": "Matière fictive", "source_document_ids": [doc, other]}
    first = client.post(url, headers=owner, json=scope)
    assert first.status_code == 201
    assert client.post(url, headers=peer, json=scope).status_code == 403
    duplicate = client.post(url, headers=owner, json={
        "name": "Matie\u0300re fictive", "source_document_ids": [other, doc],
    })
    assert duplicate.status_code == 200 and duplicate.json["id"] == first.json["id"]
    assert client.post(url, headers=owner, json={**scope, "source_document_ids": [doc]}).status_code == 409
    assert client.post(url, headers=owner, json={**scope, "name": "Filing \u202EREV"}).status_code == 400
    assert client.get(url, headers=peer).json == {"matters": []}
    matter, = client.get(url, headers=owner).json["matters"]
    assert matter["id"] == first.json["id"] and matter["granted"] is False


def test_handoff_requires_independent_matter_access_and_delivers_exact_report_once(completed_handoff_report):
    client, owner, peer, owner_id, peer_id, documents, watch_id, run = completed_handoff_report
    handoffs = "/api/v1/handoffs"
    assert client.get(handoffs, headers={"X-API-Key": "synthetic-agent-test-shared-key"}).status_code == 401
    assert client.get(handoffs, query_string={"api_key": owner["Authorization"].split()[1]}).status_code == 401
    options = f"{handoffs}/options?run_id={run['id']}"
    assert client.get(f"/api/v1/documents/{documents[0]}", headers=peer).status_code == 200
    assert client.get(f"/api/v1/watches/{watch_id}/runs", headers=peer).status_code == 404
    assert client.get(options, headers=peer).status_code == 404
    assert client.get(handoffs, headers=peer).json["received"] == []

    subset = _create_matter(client, owner, "Only the first document", documents[:1])
    for user_id in (owner_id, peer_id):
        _grant_matter(client, owner, subset, user_id)
    request = {"run_id": run["id"], "recipient_id": peer_id, "matter_id": subset, "confirmed": True}
    assert client.get(options, headers=owner).json == {"matters": []}
    assert client.post(handoffs, headers=owner, json=request).status_code == 404

    scope = _create_matter(client, owner, "Entire filing matter", documents)
    assert client.post(f"/api/v1/matters/{scope}/grants", headers={
        **peer, "Idempotency-Key": str(uuid4()),
    }, json={"user_id": peer_id}).status_code == 403
    _grant_matter(client, owner, scope, owner_id)
    assert client.get(options, headers=owner).json == {"matters": []}
    assert client.post(handoffs, headers=owner, json={**request, "matter_id": scope}).status_code == 404
    _grant_matter(client, owner, scope, peer_id)
    eligible, = client.get(options, headers=owner).json["matters"]
    assert eligible["id"] == scope and [item["id"] for item in eligible["recipients"]] == [peer_id]

    request["matter_id"] = scope
    assert client.post(handoffs, headers=owner, json={**request, "confirmed": False}).status_code == 400
    assert client.post(handoffs, headers=peer, json=request).status_code == 404
    barrier = threading.Barrier(2)

    def send(_):
        barrier.wait(timeout=3)
        return client.application.test_client().post(handoffs, headers=owner, json=request)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(send, range(2))
    assert sorted((first.status_code, second.status_code)) == [200, 201]
    receipt_id = first.json["id"]
    assert second.json["id"] == receipt_id
    assert client.get(options, headers=owner).json == {"matters": []}
    assert [item["id"] for item in client.get(handoffs, headers=peer).json["received"]] == [receipt_id]
    receipt_url = f"{handoffs}/{receipt_id}"
    opened = client.get(receipt_url, headers=peer)
    assert opened.status_code == 200, opened.json
    assert opened.json["result"]["text"] == run["report"]
    assert [citation["quote"] for citation in opened.json["result"]["citations"]] == [PASSAGE]
    assert run["task_id"] not in opened.get_data(as_text=True)
    assert client.get(f"{TASKS}/{run['task_id']}", headers=peer).status_code == 404
    assert client.post(receipt_url + "/revoke", headers=peer).status_code == 404
    assert client.post(receipt_url + "/revoke", headers=owner).status_code == 204
    assert client.get(receipt_url, headers=peer).status_code == 404
    replay = client.post(handoffs, headers=owner, json=request)
    assert replay.status_code == 200 and replay.json["id"] == receipt_id
    assert client.get(options, headers=owner).json == {"matters": []}
    sent, = client.get(handoffs, headers=owner).json["sent"]
    assert sent["id"] == receipt_id and sent["revoked_at"] is not None


@pytest.mark.parametrize("loss", [
    "grant_revoked", "recipient_deactivated", "recipient_transferred",
    "source_edited", "source_transferred", "watch_revoked",
])
def test_handoff_stays_unavailable_when_access_or_evidence_is_restored(completed_handoff_report, loss):
    client, owner, peer, owner_id, peer_id, documents, watch_id, run = completed_handoff_report
    scope = _create_matter(client, owner, "Quarterly filing", documents)
    _grant_matter(client, owner, scope, owner_id)
    grant_key = str(uuid4())
    initial = _grant_matter(client, owner, scope, peer_id, key=grant_key)
    handoffs = "/api/v1/handoffs"
    definition = {"run_id": run["id"], "recipient_id": peer_id, "matter_id": scope, "confirmed": True}
    sent = client.post(handoffs, headers=owner, json=definition)
    assert sent.status_code == 201, sent.json
    receipt_id = sent.json["id"]
    receipt_url = f"{handoffs}/{receipt_id}"

    if loss == "grant_revoked":
        duplicate_key = str(uuid4())
        assert _grant_matter(client, owner, scope, peer_id, key=duplicate_key, expected=200) == initial
        revoke = f"/api/v1/matters/{scope}/grants/{initial}/revoke"
        assert client.post(revoke, headers=owner).status_code == 204
        assert _grant_matter(client, owner, scope, peer_id, key=grant_key, expected=200) == initial
        assert _grant_matter(client, owner, scope, peer_id, key=duplicate_key, expected=200) == initial
        assert _grant_matter(client, owner, scope, peer_id) != initial
        assert client.post(revoke, headers=owner).status_code == 204
    elif loss == "recipient_deactivated":
        for active in (False, True):
            with client.application.app_context(), db.session.begin():
                db.session.get(User, peer_id).is_active = active
        assert _grant_matter(client, owner, scope, peer_id) != initial
    elif loss == "recipient_transferred":
        with client.application.app_context(), db.session.begin():
            recipient = db.session.get(User, peer_id)
            original_tenant = recipient.tenant_id
            other = Tenant(name="Fictional other tenant", slug="fictional-other-tenant")
            db.session.add(other)
            db.session.flush()
            recipient.tenant_id = other.id
        assert client.get(receipt_url, headers=peer).status_code == 404
        with client.application.app_context(), db.session.begin():
            db.session.get(User, peer_id).tenant_id = original_tenant
        assert _grant_matter(client, owner, scope, peer_id) != initial
    elif loss == "source_edited":
        for notes in ("A revised fictional status.", None):
            assert client.patch(f"/api/v1/documents/{documents[0]}", headers=owner, json={
                "review_notes": notes,
            }).status_code == 200
    elif loss == "watch_revoked":
        assert client.post(f"/api/v1/watches/{watch_id}/revoke", headers=owner).status_code == 204
    else:
        with client.application.app_context(), db.session.begin():
            document = db.session.get(Document, documents[-1])
            original_tenant = document.tenant_id
            other = Tenant(name="Fictional other tenant", slug="fictional-other-tenant")
            db.session.add(other)
            db.session.flush()
            document.tenant_id = other.id
        with client.application.app_context(), db.session.begin():
            db.session.get(Document, documents[-1]).tenant_id = original_tenant

    assert client.get(receipt_url, headers=peer).status_code == 404
    replay = client.post(handoffs, headers=owner, json=definition)
    assert replay.status_code == 200 and replay.json["id"] == receipt_id
    assert client.get(receipt_url, headers=peer).status_code == 404


def test_handoff_open_loses_to_a_committed_matter_revocation(completed_handoff_report):
    from sqlalchemy import func, select, text

    from orin.app.matters.models import Matter, MatterGrant

    client, owner, peer, owner_id, peer_id, documents, _, run = completed_handoff_report
    scope = _create_matter(client, owner, "Contested review", documents)
    _grant_matter(client, owner, scope, owner_id)
    grant_id = _grant_matter(client, owner, scope, peer_id)
    shared = client.post("/api/v1/handoffs", headers=owner, json={
        "run_id": run["id"], "matter_id": scope, "recipient_id": peer_id, "confirmed": True,
    })
    assert shared.status_code == 201, shared.json
    receipt_url = f"/api/v1/handoffs/{shared.json['id']}"

    def open_receipt():
        return client.application.test_client().get(receipt_url, headers=peer)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with client.application.app_context(), db.session.begin():
            db.session.scalar(select(Matter.id).where(Matter.id == scope).with_for_update())
            blocker_pid = db.session.scalar(select(func.pg_backend_pid()))
            future = pool.submit(open_receipt)
            deadline = time.monotonic() + 3
            with db.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                while time.monotonic() < deadline and not future.done():
                    if connection.scalar(text("""
                        SELECT EXISTS (SELECT 1 FROM pg_stat_activity
                            WHERE :blocker = ANY(pg_blocking_pids(pid)))
                    """), {"blocker": blocker_pid}):
                        break
                    time.sleep(0.01)
                else:
                    pytest.fail("Recipient read did not wait for the matter authorization change")
            db.session.execute(update(MatterGrant).where(MatterGrant.id == grant_id).values(
                revoked_at=func.clock_timestamp(),
            ))
        response = future.result(timeout=3)
    assert response.status_code == 404 and PASSAGE not in response.get_data(as_text=True)
