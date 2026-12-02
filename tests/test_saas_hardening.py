import io

import pytest

from orin.app import create_app
from orin.app.extensions import db
from orin.app.models import Document, DocumentJob, DocumentJobStatus, ReviewStatus, Tenant, User, UserRole
from orin.config import Config


def _app(tmp_path, monkeypatch, **env):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'saas.db'}")
    monkeypatch.setenv("UPLOAD_FOLDER", str(tmp_path / "uploads"))
    monkeypatch.setenv("PROCESSED_FOLDER", str(tmp_path / "processed"))
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("JOB_BACKEND", "sync")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", "password123")
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "0")
    for key, value in env.items():
        monkeypatch.setenv(key, str(value))
    Config._instance = None
    app = create_app()
    app.config.update(TESTING=True)
    return app


def _login(client, email="admin@example.com", password="password123"):
    response = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()["token"]


def _headers(token):
    return {"Authorization": f"Bearer {token}"}


def _upload(client, token, name="Acme_NDA.txt", body=b"Acme NDA digitally signed by Jane Doe"):
    response = client.post(
        "/api/v1/upload",
        headers=_headers(token),
        data={"file": (io.BytesIO(body), name)},
        content_type="multipart/form-data",
    )
    assert response.status_code == 201, response.get_data(as_text=True)
    return response.get_json()["id"]


def test_production_config_validation_rejects_unsafe_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'prod.db'}")
    monkeypatch.setenv("SECRET_KEY", "dev-key-change-in-production")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", "change-me-in-production")
    monkeypatch.setenv("AUTO_CREATE_DB", "1")
    monkeypatch.setenv("CORS_ORIGINS", "")
    Config._instance = None
    with pytest.raises(RuntimeError) as exc:
        create_app()
    assert "Invalid production configuration" in str(exc.value)
    assert "SQLite" in str(exc.value)
    assert "SECRET_KEY" in str(exc.value)


def test_health_ready_and_public_config(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch, MAX_UPLOAD_MB="7")
    client = app.test_client()
    assert client.get("/healthz").status_code == 200
    ready = client.get("/readyz")
    assert ready.status_code == 200
    public = client.get("/api/v1/config/public")
    assert public.status_code == 200
    assert public.get_json()["max_upload_mb"] == 7
    assert ".pdf" in public.get_json()["allowed_extensions"]


def test_tenant_and_user_admin_apis_are_tenant_scoped(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    client = app.test_client()
    token = _login(client)

    tenant = client.patch("/api/v1/tenant", headers=_headers(token), json={"name": "Acme Legal", "slug": "acme"})
    assert tenant.status_code == 200
    assert tenant.get_json()["name"] == "Acme Legal"

    short = client.post("/api/v1/users", headers=_headers(token), json={"email": "short@example.com", "password": "short"})
    assert short.status_code == 400

    created = client.post("/api/v1/users", headers=_headers(token), json={"email": "reviewer@example.com", "password": "password123", "role": "reviewer"})
    assert created.status_code == 201
    user_id = created.get_json()["id"]
    users = client.get("/api/v1/users", headers=_headers(token)).get_json()["users"]
    assert {u["email"] for u in users} == {"admin@example.com", "reviewer@example.com"}

    patched = client.patch(f"/api/v1/users/{user_id}", headers=_headers(token), json={"name": "Reviewer One", "role": "user"})
    assert patched.status_code == 200
    assert patched.get_json()["role"] == "user"
    deactivated = client.post(f"/api/v1/users/{user_id}/deactivate", headers=_headers(token))
    assert deactivated.status_code == 200
    assert deactivated.get_json()["is_active"] is False

    with app.app_context():
        other_tenant = Tenant(name="Other", slug="other")
        db.session.add(other_tenant)
        db.session.flush()
        other = User(tenant_id=other_tenant.id, email="other@example.com", name="Other", role=UserRole.USER)
        other.set_password("password123")
        db.session.add(other)
        db.session.commit()
        other_id = other.id
    assert client.patch(f"/api/v1/users/{other_id}", headers=_headers(token), json={"name": "Nope"}).status_code == 404
    duplicate_slug = client.patch("/api/v1/tenant", headers=_headers(token), json={"slug": "other"})
    assert duplicate_slug.status_code == 409


def test_document_validation_review_queue_and_export(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    client = app.test_client()
    token = _login(client)
    doc_id = _upload(client, token)

    invalid_date = client.patch(f"/api/v1/documents/{doc_id}", headers=_headers(token), json={"effective_date": "not-a-date"})
    assert invalid_date.status_code == 400
    invalid_order = client.patch(f"/api/v1/documents/{doc_id}", headers=_headers(token), json={"effective_date": "2025-01-01", "expiration_date": "2024-01-01"})
    assert invalid_order.status_code == 400
    invalid_type = client.patch(f"/api/v1/documents/{doc_id}", headers=_headers(token), json={"document_type": "BAD"})
    assert invalid_type.status_code == 400
    too_long = client.patch(f"/api/v1/documents/{doc_id}", headers=_headers(token), json={"review_notes": "x" * 4001})
    assert too_long.status_code == 400

    ok = client.patch(
        f"/api/v1/documents/{doc_id}",
        headers=_headers(token),
        json={"document_type": "NDA", "execution_status": "signed", "retention_category": "indefinite", "effective_date": "2024-01-01", "expiration_date": "2025-01-01"},
    )
    assert ok.status_code == 200
    with app.app_context():
        doc = db.session.get(Document, doc_id)
        doc.review_status = ReviewStatus.NEEDS_REVIEW
        db.session.commit()
    queue = client.get("/api/v1/documents/review-queue", headers=_headers(token))
    assert queue.status_code == 200
    queue_body = queue.get_json()
    assert queue_body["documents"][0]["id"] == doc_id
    assert queue_body["total"] == 1
    assert queue_body["page"] == 1
    export = client.get("/api/v1/documents/export.csv", headers=_headers(token))
    assert export.status_code == 200
    assert b"original_name" in export.data and b"Acme_NDA.txt" in export.data


def test_upload_content_validation_rejects_empty_and_mismatched_files(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    client = app.test_client()
    token = _login(client)
    empty = client.post("/api/v1/upload", headers=_headers(token), data={"file": (io.BytesIO(b""), "empty.txt")}, content_type="multipart/form-data")
    assert empty.status_code == 400
    mismatch = client.post("/api/v1/upload", headers=_headers(token), data={"file": (io.BytesIO(b"not a pdf"), "fake.pdf")}, content_type="multipart/form-data")
    assert mismatch.status_code == 400
    txt_binary = client.post("/api/v1/upload", headers=_headers(token), data={"file": (io.BytesIO(b"abc\x00def"), "bad.txt")}, content_type="multipart/form-data")
    assert txt_binary.status_code == 400


def test_api_key_cannot_cross_tenant_or_use_role_protected_document_mutation(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch, API_KEY="secret-token")
    client = app.test_client()
    admin_token = _login(client)
    tenant_doc_id = _upload(client, admin_token, name="Tenant_NDA.txt", body=b"Tenant confidential NDA")

    api_upload = client.post(
        "/api/v1/upload",
        headers={"X-API-Key": "secret-token"},
        data={"file": (io.BytesIO(b"API key document"), "Api_Doc.txt")},
        content_type="multipart/form-data",
    )
    assert api_upload.status_code == 201

    listed = client.get("/api/v1/documents", headers={"X-API-Key": "secret-token"})
    assert listed.status_code == 200
    names = {doc["original_name"] for doc in listed.get_json()["documents"]}
    assert "Api_Doc.txt" in names
    assert "Tenant_NDA.txt" not in names

    mutation = client.patch(
        f"/api/v1/documents/{tenant_doc_id}",
        headers={"X-API-Key": "secret-token"},
        json={"document_type": "NDA"},
    )
    assert mutation.status_code == 403


TENANT_DOC, OTHER_DOC, OPEN_DOC = 9101, 9102, 9103
OWN_JOB, OTHER_TENANT_JOB, JOB_CLAIMS_OWN_TENANT_ON_OTHER_DOC, NULL_JOB_ON_TENANT_DOC = 9201, 9202, 9203, 9204
OPEN_JOB, TENANT_JOB_ON_OPEN_DOC = 9205, 9206
PARENT_WITH_FOREIGN_CHILD, FOREIGN_CHILD, PARENT_WITH_OWN_CHILD, OWN_CHILD = 9207, 9208, 9209, 9210
FRESH_RETRY_DOC, FRESH_RETRY_JOB = 9104, 9211


def _seed_job_scope(app):
    with app.app_context():
        own_tenant = User.query.filter_by(email="admin@example.com").one().tenant_id
        other_tenant = Tenant(name="Other", slug="other")
        db.session.add(other_tenant)
        db.session.flush()
        for doc_id, tenant_id in (
            (TENANT_DOC, own_tenant), (OTHER_DOC, other_tenant.id), (OPEN_DOC, None), (FRESH_RETRY_DOC, own_tenant),
        ):
            db.session.add(Document(
                id=doc_id, tenant_id=tenant_id, original_name=f"{doc_id}.txt", stored_path=f"/fake/{doc_id}.txt",
            ))
        jobs = (
            (OWN_JOB, TENANT_DOC, own_tenant, DocumentJobStatus.FAILED, None),
            (OTHER_TENANT_JOB, OTHER_DOC, other_tenant.id, DocumentJobStatus.FAILED, None),
            (JOB_CLAIMS_OWN_TENANT_ON_OTHER_DOC, OTHER_DOC, own_tenant, DocumentJobStatus.FAILED, None),
            (NULL_JOB_ON_TENANT_DOC, TENANT_DOC, None, DocumentJobStatus.FAILED, None),
            (OPEN_JOB, OPEN_DOC, None, DocumentJobStatus.FAILED, None),
            (TENANT_JOB_ON_OPEN_DOC, OPEN_DOC, own_tenant, DocumentJobStatus.FAILED, None),
            (PARENT_WITH_FOREIGN_CHILD, TENANT_DOC, own_tenant, DocumentJobStatus.FAILED, None),
            (FOREIGN_CHILD, OTHER_DOC, other_tenant.id, DocumentJobStatus.PENDING, PARENT_WITH_FOREIGN_CHILD),
            (PARENT_WITH_OWN_CHILD, TENANT_DOC, own_tenant, DocumentJobStatus.FAILED, None),
            (OWN_CHILD, TENANT_DOC, own_tenant, DocumentJobStatus.QUEUED, PARENT_WITH_OWN_CHILD),
            (FRESH_RETRY_JOB, FRESH_RETRY_DOC, own_tenant, DocumentJobStatus.FAILED, None),
        )
        for job_id, doc_id, tenant_id, status, parent_id in jobs:
            db.session.add(DocumentJob(
                id=job_id, document_id=doc_id, tenant_id=tenant_id, status=status, backend="sync",
                correlation_id=f"fake-{job_id}", parent_job_id=parent_id,
            ))
        db.session.commit()


def _absent(response):
    return response.status_code == 404 and response.get_json() == {"error": "Job not found"}


def test_tenant_job_status_requires_job_and_document_in_actor_tenant(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    _seed_job_scope(app)
    client = app.test_client()
    headers = _headers(_login(client))

    own = client.get(f"/api/v1/jobs/{OWN_JOB}", headers=headers)
    assert own.status_code == 200
    assert (own.get_json()["id"], own.get_json()["document_id"]) == (OWN_JOB, TENANT_DOC)
    for job_id in (OTHER_TENANT_JOB, JOB_CLAIMS_OWN_TENANT_ON_OTHER_DOC, NULL_JOB_ON_TENANT_DOC,
                   OPEN_JOB, TENANT_JOB_ON_OPEN_DOC, 999999):
        assert _absent(client.get(f"/api/v1/jobs/{job_id}", headers=headers)), job_id


def test_api_key_job_status_sees_only_tenantless_jobs_on_tenantless_documents(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch, API_KEY="secret-token")
    _seed_job_scope(app)
    client = app.test_client()
    headers = {"X-API-Key": "secret-token"}

    open_job = client.get(f"/api/v1/jobs/{OPEN_JOB}", headers=headers)
    assert open_job.status_code == 200
    assert (open_job.get_json()["id"], open_job.get_json()["document_id"]) == (OPEN_JOB, OPEN_DOC)
    for job_id in (OWN_JOB, OTHER_TENANT_JOB, JOB_CLAIMS_OWN_TENANT_ON_OTHER_DOC, NULL_JOB_ON_TENANT_DOC,
                   TENANT_JOB_ON_OPEN_DOC, 999999):
        assert _absent(client.get(f"/api/v1/jobs/{job_id}", headers=headers)), job_id


def test_admin_retry_is_scoped_to_parent_and_redrive_child(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    _seed_job_scope(app)
    client = app.test_client()
    headers = _headers(_login(client))

    for job_id in (OTHER_TENANT_JOB, JOB_CLAIMS_OWN_TENANT_ON_OTHER_DOC, NULL_JOB_ON_TENANT_DOC,
                   TENANT_JOB_ON_OPEN_DOC, PARENT_WITH_FOREIGN_CHILD):
        assert _absent(client.post(f"/api/v1/jobs/{job_id}/retry", headers=headers)), job_id

    existing = client.post(f"/api/v1/jobs/{PARENT_WITH_OWN_CHILD}/retry", headers=headers)
    assert existing.status_code == 200
    assert existing.get_json()["id"] == OWN_CHILD

    reused = client.post(f"/api/v1/jobs/{OWN_JOB}/retry", headers=headers)
    assert reused.status_code == 200
    assert reused.get_json()["id"] == OWN_CHILD

    created = client.post(f"/api/v1/jobs/{FRESH_RETRY_JOB}/retry", headers=headers)
    assert created.status_code == 201
    body = created.get_json()
    assert (body["parent_job_id"], body["document_id"]) == (FRESH_RETRY_JOB, FRESH_RETRY_DOC)
    with app.app_context():
        own_tenant = User.query.filter_by(email="admin@example.com").one().tenant_id
        assert body["tenant_id"] == own_tenant
        redriven = {job.parent_job_id for job in DocumentJob.query.filter(DocumentJob.parent_job_id.isnot(None))}
        assert redriven == {PARENT_WITH_FOREIGN_CHILD, PARENT_WITH_OWN_CHILD, FRESH_RETRY_JOB}
