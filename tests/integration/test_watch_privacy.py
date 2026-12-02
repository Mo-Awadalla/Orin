from orin.app import create_app
from orin.app.extensions import db
from orin.app.models import Document, Tenant, User, UserRole


def test_watch_requires_user_and_does_not_share_history_with_same_tenant(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'watches.db'}")
    monkeypatch.setenv("SECRET_KEY", "test-watch-privacy")
    monkeypatch.setenv("API_KEY", "test-shared-key")
    monkeypatch.setenv("AUTO_CREATE_DB", "1")
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "0")
    monkeypatch.delenv("BOOTSTRAP_ADMIN_EMAIL", raising=False)
    app = create_app()
    with app.app_context():
        tenant = Tenant(name="Example legal team", slug="legal-team")
        db.session.add(tenant)
        db.session.flush()
        for email, role in (("owner@example.test", UserRole.ADMIN), ("peer@example.test", UserRole.USER)):
            user = User(tenant_id=tenant.id, name=email, email=email, role=role)
            user.set_password("test-password")
            db.session.add(user)
        doc = Document(tenant_id=tenant.id, original_name="notes.txt", stored_path="notes.txt")
        db.session.add(doc)
        db.session.flush()
        document_id = doc.id
        db.session.commit()

    client = app.test_client()

    def credentials(email):
        response = client.post("/api/v1/auth/login", json={"email": email, "password": "test-password"})
        assert response.status_code == 200
        return {"Authorization": f"Bearer {response.json['token']}"}

    owner = credentials("owner@example.test")
    peer = credentials("peer@example.test")
    watch = {
        "instruction": "Report changes in the team decision.",
        "source_document_ids": [document_id],
        "trigger": {"kind": "on_change"},
        "confirmed": True,
    }
    route = "/api/v1/watches"
    assert client.post(route, json=watch, headers={"X-API-Key": "test-shared-key"}).status_code == 401
    created = client.post(route, json=watch, headers=owner)
    assert created.status_code == 201
    watch_id = created.json["id"]
    history = f"{route}/{watch_id}/runs"
    assert client.get(history, headers=owner).json == {"runs": []}
    assert client.get(history, headers=peer).status_code == 404
    assert client.post(f"{route}/{watch_id}/revoke", headers=peer).status_code == 404
    assert client.post(f"{route}/{watch_id}/revoke", headers=owner).status_code == 204
    assert client.get(history, headers=owner).status_code == 404

    with app.app_context():
        owner_id = User.query.filter_by(email="owner@example.test").with_entities(User.id).scalar()
    assert client.post(f"/api/v1/users/{owner_id}/deactivate", headers=owner).status_code == 200
