"""Tests for share links: creation, access, claim logic.

Core scenarios:
1. POST /api/share — creates link, validates ownership, dedupes existing
2. GET /api/short/{hash} — owner access, unclaimed → claim, claimed → reuse
3. GET /api/sessions/{sid}/resources/{rid}?hash= — validates hash access
4. Expiry enforcement
5. Cross-user rejection
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport

from src import main, sessions
from src import results as results_module
from tests.conftest import override_current_user as _override_as

_USER_A = 1
_USER_B = 2


async def _create_session_with_resource(user_id: int):
    """Create a done session with a captured resource for share tests."""
    s = await sessions.create_session(
        user_id=user_id,
        topic="test share",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(s.id, platform_session_id="platform-run-share")

    # Create resource metadata in DB (simulate capture)
    results_dir = results_module._results_root()
    from src.results import result_file_path

    session_dir = results_dir / s.id
    session_dir.mkdir(parents=True, exist_ok=True)
    # result_file_path returns: results/<session_id>/<resource_id>
    # We create a real file for the endpoint to serve
    resource_path = result_file_path(s.id, "resource123")
    resource_path.parent.mkdir(parents=True, exist_ok=True)
    resource_path.write_text("# Test Report\n\nContent here.")

    from src.sessions import _connect

    async with _connect() as db:
        await db.execute(
            """
            INSERT INTO session_resources
            (session_id, resource_id, role, original_name, media_type, byte_size, captured_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                s.id,
                "resource123",
                "",
                "final_report.md",
                "text/markdown",
                100,
                "2026-01-01T00:00:00",
            ),
        )
        await db.commit()

    uri = f"/api/sessions/{s.id}/resources/resource123"
    return s, uri


@pytest.fixture
def share_test_client():
    """HTTP test client pointing at the app."""
    transport = ASGITransport(app=main.app)
    return pytest.importorskip("httpx").AsyncClient(transport=transport, base_url="http://test")


class TestCreateShareLink:
    """POST /api/share"""

    async def test_creates_link_for_owned_resource(self, share_test_client):
        _override_as(_USER_A)
        _s, uri = await _create_session_with_resource(_USER_A)

        response = await share_test_client.post(
            "/api/share",
            json={"uri": uri},
        )
        assert response.status_code == 200
        data = response.json()
        assert "hash" in data
        assert "short_url" in data
        assert data["original_uri"] == uri

    async def test_returns_existing_unclaimed_link(self, share_test_client):
        _override_as(_USER_A)
        _s, uri = await _create_session_with_resource(_USER_A)

        r1 = await share_test_client.post("/api/share", json={"uri": uri})
        hash1 = r1.json()["hash"]

        r2 = await share_test_client.post("/api/share", json={"uri": uri})
        assert r2.json()["hash"] == hash1

    async def test_rejects_unowned_session(self, share_test_client):
        _override_as(_USER_A)
        _s, uri = await _create_session_with_resource(_USER_B)

        response = await share_test_client.post(
            "/api/share",
            json={"uri": uri},
        )
        assert response.status_code == 404

    async def test_rejects_invalid_uri(self, share_test_client):
        _override_as(_USER_A)

        response = await share_test_client.post(
            "/api/share",
            json={"uri": "/invalid/path"},
        )
        assert response.status_code == 400

    async def test_rejects_missing_resource(self, share_test_client):
        _override_as(_USER_A)
        s = await sessions.create_session(
            user_id=_USER_A,
            topic="no resource",
            project_name="datavibe",
            skill_name="datavibe",
        )
        uri = f"/api/sessions/{s.id}/resources/nonexistent"

        response = await share_test_client.post("/api/share", json={"uri": uri})
        assert response.status_code == 404


class TestAccessShortLink:
    """GET /api/short/{hash}"""

    async def test_owner_redirects_to_resource(self, share_test_client):
        _override_as(_USER_A)
        _s, uri = await _create_session_with_resource(_USER_A)

        create_resp = await share_test_client.post("/api/share", json={"uri": uri})
        hash_val = create_resp.json()["hash"]

        response = await share_test_client.get(f"/api/short/{hash_val}", follow_redirects=False)
        assert response.status_code in (302, 307)
        location = response.headers.get("location", "")
        # Location includes /be prefix in prod, or bare uri in test
        assert f"hash={hash_val}" in location

    async def test_unclaimed_sets_allowed_user(self, share_test_client):
        _override_as(_USER_A)
        _s, uri = await _create_session_with_resource(_USER_A)

        create_resp = await share_test_client.post("/api/share", json={"uri": uri})
        hash_val = create_resp.json()["hash"]

        _override_as(_USER_B)
        response = await share_test_client.get(f"/api/short/{hash_val}", follow_redirects=False)
        assert response.status_code in (302, 307)

        from src.sessions import _connect

        async with (
            _connect() as db,
            db.execute(
                "SELECT allowed_user_id FROM share_links WHERE hash = ?",
                (hash_val,),
            ) as cur,
        ):
            row = await cur.fetchone()
        assert row[0] == _USER_B

    async def test_already_claimed_rejected_for_different_user(self, share_test_client):
        _override_as(_USER_A)
        _s, uri = await _create_session_with_resource(_USER_A)

        create_resp = await share_test_client.post("/api/share", json={"uri": uri})
        hash_val = create_resp.json()["hash"]

        _override_as(_USER_B)
        await share_test_client.get(f"/api/short/{hash_val}", follow_redirects=False)

        _override_as(3)
        response = await share_test_client.get(f"/api/short/{hash_val}", follow_redirects=False)
        assert response.status_code == 403

    async def test_claimed_user_can_access(self, share_test_client):
        _override_as(_USER_A)
        _s, uri = await _create_session_with_resource(_USER_A)

        create_resp = await share_test_client.post("/api/share", json={"uri": uri})
        hash_val = create_resp.json()["hash"]

        _override_as(_USER_B)
        await share_test_client.get(f"/api/short/{hash_val}", follow_redirects=False)

        response = await share_test_client.get(f"/api/short/{hash_val}", follow_redirects=False)
        assert response.status_code in (302, 307)

    async def test_expired_link_returns_410(self, share_test_client):
        _override_as(_USER_A)
        _s, uri = await _create_session_with_resource(_USER_A)

        create_resp = await share_test_client.post("/api/share", json={"uri": uri})
        hash_val = create_resp.json()["hash"]

        from src.sessions import _connect

        async with _connect() as db:
            await db.execute(
                "UPDATE share_links SET expires_at = '2020-01-01T00:00:00' WHERE hash = ?",
                (hash_val,),
            )
            await db.commit()

        response = await share_test_client.get(f"/api/short/{hash_val}", follow_redirects=False)
        assert response.status_code == 410

    async def test_nonexistent_hash_returns_404(self, share_test_client):
        _override_as(_USER_A)
        response = await share_test_client.get("/api/short/nonexistenthash", follow_redirects=False)
        assert response.status_code == 404


class TestResourceAccessWithHash:
    """GET /api/sessions/{sid}/resources/{rid}?hash="""

    async def test_valid_hash_allows_access(self, share_test_client):
        _override_as(_USER_A)
        _s, uri = await _create_session_with_resource(_USER_A)

        create_resp = await share_test_client.post("/api/share", json={"uri": uri})
        hash_val = create_resp.json()["hash"]

        from src.sessions import _connect

        async with _connect() as db:
            await db.execute(
                "UPDATE share_links SET allowed_user_id = ? WHERE hash = ?",
                (_USER_B, hash_val),
            )
            await db.commit()

        _override_as(_USER_B)
        response = await share_test_client.get(f"{uri}?hash={hash_val}")
        assert response.status_code == 200

    async def test_invalid_hash_rejected(self, share_test_client):
        _override_as(_USER_A)
        _s, uri = await _create_session_with_resource(_USER_A)

        _override_as(_USER_B)
        response = await share_test_client.get(f"{uri}?hash=invalidhash")
        assert response.status_code == 404

    async def test_expired_hash_rejected(self, share_test_client):
        _override_as(_USER_A)
        _s, uri = await _create_session_with_resource(_USER_A)

        create_resp = await share_test_client.post("/api/share", json={"uri": uri})
        hash_val = create_resp.json()["hash"]

        from src.sessions import _connect

        async with _connect() as db:
            await db.execute(
                "UPDATE share_links SET expires_at = '2020-01-01T00:00:00' WHERE hash = ?",
                (hash_val,),
            )
            await db.execute(
                "UPDATE share_links SET allowed_user_id = ? WHERE hash = ?",
                (_USER_B, hash_val),
            )
            await db.commit()

        _override_as(_USER_B)
        response = await share_test_client.get(f"{uri}?hash={hash_val}")
        assert response.status_code == 410
