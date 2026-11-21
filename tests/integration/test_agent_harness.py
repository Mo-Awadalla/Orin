import json
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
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
def provider(monkeypatch):
    requests = []
    in_flight = threading.Event()
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            messages = body["messages"]
            requests.append(messages)
            goal = next(message["content"] for message in messages if message["role"] == "user")
            results = [json.loads(message["content"]) for message in messages if message["role"] == "tool"]
            if goal == "Try a forged reference":
                tool, args = "read_passage", {"ref": "a" * 64}
            elif not results:
                tool, args = "search_documents", {"query": "deadline"}
            elif "results" in results[-1]:
                tool, args = "read_passage", {"ref": results[-1]["results"][0]["ref"]}
            elif goal.startswith("Ask ") and results[-1].get("answer") != ANSWER:
                tool, args = "ask_user", {"question": QUESTION}
            else:
                passage = next(row for row in results if row.get("text") == PASSAGE)
                if goal == "Hold delivery for revocation":
                    in_flight.set()
                    if not release.wait(15):
                        self.send_error(504)
                        return
                tool, args = "finish", {"text": PASSAGE, "citations": [{"ref": passage["ref"], "quote": PASSAGE}]}
            result = {"choices": [{"finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": None, "tool_calls": [{
                    "id": "fixture_call", "type": "function",
                    "function": {"name": tool, "arguments": json.dumps(args)},
                }],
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
def worker():
    with subprocess.Popen([sys.executable, "-m", "flask", "--app", "run.py", "agent", "work",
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
