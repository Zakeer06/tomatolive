"""Authentication and role-based authorization tests."""

from datetime import timedelta

from app.core.security import create_access_token


def test_register_all_roles_and_me(client):
    roles = ["CUSTOMER", "RESTAURANT", "RIDER", "ADMIN"]
    for idx, role in enumerate(roles):
        reg = client.post(
            "/api/auth/register",
            json={
                "email": f"user_{idx}@tomato.live",
                "password": "StrongPassword123!",
                "full_name": f"Test {role}",
                "role": role,
            },
        )
        assert reg.status_code == 201, reg.text
        data = reg.json()
        assert data["role"] == role
        assert data["access_token"]

        me = client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {data['access_token']}"},
        )
        assert me.status_code == 200
        assert me.json()["role"] == role
        assert me.json()["email"] == f"user_{idx}@tomato.live"


def test_duplicate_email_rejected(client):
    payload = {
        "email": "dup@tomato.live",
        "password": "StrongPassword123!",
        "full_name": "Dup User",
        "role": "CUSTOMER",
    }
    assert client.post("/api/auth/register", json=payload).status_code == 201
    dup = client.post("/api/auth/register", json=payload)
    assert dup.status_code == 409
    assert dup.json()["success"] is False
    assert dup.json()["error"]["code"] == "EMAIL_EXISTS"


def test_invalid_login_returns_401(client):
    client.post(
        "/api/auth/register",
        json={
            "email": "valid@tomato.live",
            "password": "CorrectPassword1!",
            "full_name": "Valid User",
            "role": "CUSTOMER",
        },
    )
    bad = client.post(
        "/api/auth/login",
        json={"email": "valid@tomato.live", "password": "WrongPassword!"},
    )
    assert bad.status_code == 401
    assert bad.json()["success"] is False
    assert bad.json()["error"]["code"] == "INVALID_CREDENTIALS"


def test_expired_jwt_rejected(client):
    reg = client.post(
        "/api/auth/register",
        json={
            "email": "exp@tomato.live",
            "password": "Password123!",
            "full_name": "Exp User",
            "role": "CUSTOMER",
        },
    ).json()
    expired_token = create_access_token(
        subject=reg["user_id"],
        role="CUSTOMER",
        actor_id=reg["actor_id"],
        expires_delta=timedelta(seconds=-10),
    )
    resp = client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert resp.status_code == 401
    assert resp.json()["success"] is False
    assert resp.json()["error"]["code"] == "TOKEN_EXPIRED"


def test_unauthorized_role_rejected(client):
    cust = client.post(
        "/api/auth/register",
        json={
            "email": "cust_role@tomato.live",
            "password": "Password123!",
            "full_name": "Cust",
            "role": "CUSTOMER",
        },
    ).json()
    metrics = client.get(
        "/api/admin/metrics",
        headers={"Authorization": f"Bearer {cust['access_token']}"},
    )
    assert metrics.status_code == 403
    assert metrics.json()["success"] is False
    assert metrics.json()["error"]["code"] == "FORBIDDEN"

    unauth = client.get("/api/auth/me")
    assert unauth.status_code == 401
    assert unauth.json()["error"]["code"] == "UNAUTHORIZED"
