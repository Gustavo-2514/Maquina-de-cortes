"""Publicação no TikTok: PKCE (hex), tokens com refresh girando, envio em blocos, status e o job `publish`."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.api import social
from app.config import get_settings
from app.db import engine, init_db
from app.main import app
from app.models import Clip, Job, Project
from app.services import social_store, tiktok
from app.worker import publish as publish_mod
from app.worker import runner, tasks

init_db()

KEY = "awtestclientkey123"
ALL_SCOPES = ["user.info.basic", "video.upload", "video.publish"]
CREATOR = {"creator_username": "eu.mesmo", "creator_nickname": "Eu Mesmo", "creator_avatar_url": "",
           "privacy_level_options": ["FOLLOWER_OF_CREATOR", "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY"],
           "comment_disabled": False, "duet_disabled": True, "stitch_disabled": True,
           "max_video_post_duration_sec": 600}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    path = get_settings().data_dir / "social.json"
    path.unlink(missing_ok=True)
    monkeypatch.setattr(tiktok, "_sleep", lambda s: None)
    yield
    path.unlink(missing_ok=True)


def _connect(scopes=ALL_SCOPES, **extra):
    social_store.modify("tiktok", lambda s: s.update(client_key=KEY, client_secret="segredo-tt-5678", account={
        "open_id": "o1", "refresh_token": "rt1", "access_token": "at1", "expires_at": time.time() + 3600,
        "refresh_expires_at": time.time() + 86400 * 100, "scopes": scopes, "display_name": "Eu Mesmo",
        "username": "eu.mesmo", "expired": False, **extra}))


def ok(data: dict) -> httpx.Response:
    return httpx.Response(200, json={"data": data, "error": {"code": "ok", "message": ""}})


# --- OAuth -------------------------------------------------------------------------
def test_pkce_is_hex_and_auth_url():
    verifier, challenge = tiktok.pkce_pair()
    assert 43 <= len(verifier) <= 128
    assert challenge == hashlib.sha256(verifier.encode()).hexdigest() and len(challenge) == 64
    q = parse_qs(urlparse(tiktok.auth_url(KEY, "http://127.0.0.1:8000/cb", "st", challenge)).query)
    assert q["client_key"] == [KEY] and q["scope"] == [",".join(tiktok.SCOPES)]
    assert q["code_challenge_method"] == ["S256"] and q["response_type"] == ["code"]


def test_refresh_rotates_token_and_marks_expired():
    _connect(access_token="", expires_at=0)
    calls = []

    def handler(req):
        calls.append(parse_qs(req.content.decode()))
        if len(calls) == 1:
            return httpx.Response(200, json={"access_token": "at2", "expires_in": 7200, "refresh_token": "rt2",
                                             "refresh_expires_in": 15552000, "scope": "video.upload,user.info.basic"})
        return httpx.Response(400, json={"error": "invalid_grant", "error_description": "x"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        assert tiktok.access_token(http) == "at2"
        acc = social_store.platform("tiktok")["account"]
        assert acc["refresh_token"] == "rt2" and acc["scopes"] == ["video.upload", "user.info.basic"]
        assert calls[0]["grant_type"] == ["refresh_token"] and calls[0]["client_key"] == [KEY]
        social_store.modify("tiktok", lambda s: s["account"].update(expires_at=0))
        with pytest.raises(tiktok.TikTokError, match="Reconecte"):
            tiktok.access_token(http)
    assert social_store.platform("tiktok")["account"]["expired"] is True


def test_api_error_codes():
    r = httpx.Response(403, json={"error": {"code": "unaudited_client_can_only_post_to_private_accounts"}})
    with pytest.raises(tiktok.TikTokError, match="Rascunho"):
        tiktok._api_data(r)
    with pytest.raises(tiktok.TikTokError, match="HTTP 418"):
        tiktok._api_data(httpx.Response(418, text="?"))
    assert tiktok._api_data(ok({"a": 1})) == {"a": 1}


# --- envio -------------------------------------------------------------------------
def test_chunk_plan():
    assert tiktok.chunk_plan(4_000_000) == (4_000_000, 1)
    assert tiktok.chunk_plan(64 * 1024 * 1024) == (64 * 1024 * 1024, 1)
    size = 100 * 1024 * 1024 + 123
    chunk, count = tiktok.chunk_plan(size)
    assert chunk == tiktok.CHUNK_SIZE and count == 10  # arredonda para baixo: o último leva o resto


class FakeUpload:
    def __init__(self, fail: dict[int, int] | None = None) -> None:
        self.data = b""
        self.ranges: list[str] = []
        self.fail = dict(fail or {})
        self.n = 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.n += 1
        assert "Authorization" not in req.headers and req.headers["Content-Type"] == "video/mp4"
        if self.n in self.fail:
            return httpx.Response(self.fail.pop(self.n))
        cr = req.headers["Content-Range"]
        self.ranges.append(cr)
        start, rest = cr.split()[1].split("-")
        end, total = rest.split("/")
        assert int(start) == len(self.data) and int(req.headers["Content-Length"]) == len(req.content)
        self.data += req.content
        return httpx.Response(201 if len(self.data) == int(total) else 206)


def test_send_file_chunks_and_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(tiktok, "SINGLE_MAX", 1000)
    monkeypatch.setattr(tiktok, "CHUNK_SIZE", 300)
    content = bytes(range(256)) * 5  # 1280 bytes → blocos de 300, 300, 300, 380
    f = tmp_path / "c.mp4"
    f.write_bytes(content)
    server = FakeUpload(fail={2: 503})
    progress = []
    with httpx.Client(transport=httpx.MockTransport(server)) as http:
        tiktok.send_file(http, "https://up.example/u", f, on_progress=lambda d, t: progress.append(d))
    assert server.data == content
    assert server.ranges == ["bytes 0-299/1280", "bytes 300-599/1280", "bytes 600-899/1280", "bytes 900-1279/1280"]
    assert progress[-1] == 1280
    with httpx.Client(transport=httpx.MockTransport(FakeUpload(fail={1: 403}))) as http, \
            pytest.raises(tiktok.TikTokError, match="expirou"):
        tiktok.send_file(http, "https://up.example/u", f)
    with httpx.Client(transport=httpx.MockTransport(FakeUpload())) as http, pytest.raises(tiktok.Canceled):
        tiktok.send_file(http, "https://up.example/u", f, is_canceled=lambda: True)


def test_wait_status():
    seq = iter([{"status": "PROCESSING_UPLOAD"}, {"status": "SEND_TO_USER_INBOX"}])
    with httpx.Client(transport=httpx.MockTransport(lambda r: ok(next(seq)))) as http:
        assert tiktok.wait_status(http, lambda: "t", "p1", "inbox")["status"] == "SEND_TO_USER_INBOX"
    fail = {"status": "FAILED", "fail_reason": "duration_check_failed"}
    with httpx.Client(transport=httpx.MockTransport(lambda r: ok(fail))) as http, \
            pytest.raises(tiktok.TikTokError, match="mais longo"):
        tiktok.wait_status(http, lambda: "t", "p1", "direct")
    with httpx.Client(transport=httpx.MockTransport(lambda r: ok({"status": "PROCESSING_UPLOAD"}))) as http:
        assert tiktok.wait_status(http, lambda: "t", "p1", "direct", timeout_s=0)["status"] == "PROCESSING_UPLOAD"


# --- API -----------------------------------------------------------------------------
def test_credentials_and_connect(monkeypatch):
    with TestClient(app) as c:
        st = c.get("/api/social/accounts").json()["tiktok"]
        assert not st["configured"] and st["redirect_uri"].endswith("/api/social/tiktok/callback")
        assert c.post("/api/social/tiktok/connect", json={}).status_code == 409
        st = c.put("/api/social/tiktok/credentials", json={"client_key": KEY, "client_secret": "abcdef-9999"}).json()
        assert st["configured"] and st["client_secret"] == "••••9999"
        url = c.post("/api/social/tiktok/connect", json={"return_to": "http://localhost:5173"}).json()["url"]
        q = parse_qs(urlparse(url).query)
        assert q["redirect_uri"] == [social.redirect_uri("tiktok")]
        state = q["state"][0]
        # state do TikTok não vale no callback do YouTube
        r = c.get("/api/social/youtube/callback", params={"state": state, "code": "x"}, follow_redirects=False)
        assert "status=error" in r.headers["location"]
        url = c.post("/api/social/tiktok/connect", json={"return_to": "http://localhost:5173"}).json()["url"]
        state = parse_qs(urlparse(url).query)["state"][0]

        seen = {}

        def fake_exchange(http, key, secret, code, verifier, redirect_uri):
            seen.update(code=code, verifier=verifier)
            return {"access_token": "at", "refresh_token": "rt", "expires_in": 7200, "refresh_expires_in": 15552000,
                    "open_id": "o1", "scope": "user.info.basic,video.upload,video.publish"}

        monkeypatch.setattr(tiktok, "exchange_code", fake_exchange)
        monkeypatch.setattr(tiktok, "user_info", lambda http, tok: {"display_name": "Eu Mesmo", "avatar_url": ""})
        monkeypatch.setattr(tiktok, "creator_info", lambda http, tok: CREATOR)
        r = c.get("/api/social/tiktok/callback", params={"state": state, "code": "abc", "scopes": "x"},
                  follow_redirects=False)
        assert r.status_code == 303 and "status=ok" in r.headers["location"]
        assert r.headers["location"].startswith("http://localhost:5173/configuracoes?") and seen["code"] == "abc"
        st = c.get("/api/social/accounts").json()["tiktok"]
        assert st["connected"] and st["username"] == "eu.mesmo" and set(st["scopes"]) == set(ALL_SCOPES)
        assert "refresh_token" not in json.dumps(st)

        info = c.get("/api/social/tiktok/creator-info").json()
        assert info["privacy_level_options"] == CREATOR["privacy_level_options"] and "privacy_labels" in info

        r = c.get("/api/social/tiktok/callback", params={"state": "nada", "error": "access_denied"},
                  follow_redirects=False)
        assert "status=error" in r.headers["location"]
        monkeypatch.setattr(httpx.Client, "post", lambda self, *a, **k: httpx.Response(200, json={}))
        assert not c.delete("/api/social/tiktok").json()["connected"]


def _run(job_id: int) -> Job:
    with Session(engine) as s:
        job = s.get(Job, job_id)
        job.status = "running"  # type: ignore[union-attr]
        s.add(job)
        s.commit()
        s.refresh(job)
        ctx = tasks.JobContext(job)  # type: ignore[arg-type]
    runner._execute(ctx)
    with Session(engine) as s:
        return s.get(Job, job_id)  # type: ignore[return-value]


def _clip(tmp_path, name="Pub TT") -> int:
    mp4 = tmp_path / "corte.mp4"
    mp4.write_bytes(b"\x00" * 2000)
    with Session(engine) as s:
        p = Project(name=name, source_path=str(mp4), status="ready", stage="done")
        s.add(p)
        s.commit()
        s.refresh(p)
        post = {"tiktok": {"caption": "Ele não esperava", "hashtags": ["podcast"]}, "cover_t": 1.5}
        c = Clip(project_id=p.id, title="A", start_s=0, end_s=30, status="rendered", output_path=str(mp4),
                 rendered_at=datetime.now(UTC), post_json=json.dumps(post))
        s.add(c)
        s.commit()
        return c.id  # type: ignore[return-value]


class FakeTikTok:
    """API de postagem simulada: init (inbox/direto) → upload → status."""

    def __init__(self, final="SEND_TO_USER_INBOX") -> None:
        self.final = final
        self.inits: list[tuple[str, dict]] = []
        self.uploaded = 0
        self.status_calls = 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path.endswith("/creator_info/query/"):
            return ok(CREATOR)
        if path.endswith("/video/init/"):
            self.inits.append((path, json.loads(req.content)))
            return ok({"publish_id": "v_pub_1", "upload_url": "https://open-upload.tiktokapis.com/up?x=1"})
        if req.url.host == "open-upload.tiktokapis.com":
            self.uploaded += len(req.content)
            return httpx.Response(201)
        if path.endswith("/status/fetch/"):
            self.status_calls += 1
            return ok({"status": self.final if self.status_calls > 1 else "PROCESSING_UPLOAD",
                       "publicaly_available_post_id": [7123] if self.final == "PUBLISH_COMPLETE" else []})
        return httpx.Response(404)


def _patch_http(monkeypatch, fake):
    real = httpx.Client.__init__

    def init(self, *a, **k):
        k["transport"] = httpx.MockTransport(fake)
        real(self, *a, **k)

    monkeypatch.setattr(httpx.Client, "__init__", init)


def test_publish_inbox(tmp_path, monkeypatch):
    cid = _clip(tmp_path)
    with TestClient(app) as c:
        assert c.post(f"/api/clips/{cid}/publish", json={"platform": "tiktok"}).status_code == 409  # sem conta
        _connect(scopes=["user.info.basic", "video.upload"])
        assert c.post(f"/api/clips/{cid}/publish", json={"platform": "tiktok", "mode": "direct",
                                                          "privacy_level": "SELF_ONLY"}).status_code == 409
        job = c.post(f"/api/clips/{cid}/publish", json={"platform": "tiktok"}).json()
        assert job["type"] == "publish" and json.loads(job["params_json"])["mode"] == "inbox"
    fake = FakeTikTok()
    _patch_http(monkeypatch, fake)
    done = _run(job["id"])
    assert done.status == "done", done.error_detail
    path, body = fake.inits[0]
    assert path.endswith("/inbox/video/init/") and "post_info" not in body
    assert body["source_info"] == {"source": "FILE_UPLOAD", "video_size": 2000, "chunk_size": 2000, "total_chunk_count": 1}
    assert fake.uploaded == 2000
    with Session(engine) as s:
        info = json.loads(s.get(Clip, cid).publish_json)["tiktok"]  # type: ignore[union-attr]
    assert info["status"] == "SEND_TO_USER_INBOX" and info["mode"] == "inbox" and info["publish_id"] == "v_pub_1"
    with TestClient(app) as c:
        assert c.post(f"/api/clips/{cid}/publish", json={"platform": "tiktok"}).status_code == 409  # já enviado


def test_publish_direct(tmp_path, monkeypatch):
    cid = _clip(tmp_path, "Pub TT 2")
    _connect()
    with TestClient(app) as c:
        base = {"platform": "tiktok", "mode": "direct"}
        assert c.post(f"/api/clips/{cid}/publish", json=base).status_code == 422  # sem visibilidade (sem padrão)
        assert c.post(f"/api/clips/{cid}/publish", json={**base, "privacy_level": "SELF_ONLY",
                                                          "brand_content": True}).status_code == 422
        job = c.post(f"/api/clips/{cid}/publish", json={**base, "privacy_level": "SELF_ONLY", "caption": "Legenda #x",
                                                         "allow_comment": True, "allow_duet": True}).json()
    fake = FakeTikTok(final="PUBLISH_COMPLETE")
    _patch_http(monkeypatch, fake)
    done = _run(job["id"])
    assert done.status == "done", done.error_detail
    path, body = fake.inits[0]
    assert path.endswith("/post/publish/video/init/")
    pi = body["post_info"]
    assert pi["title"] == "Legenda #x" and pi["privacy_level"] == "SELF_ONLY"
    assert pi["disable_comment"] is False and pi["disable_duet"] is True  # dueto desligado na conta
    assert pi["disable_stitch"] is True and pi["video_cover_timestamp_ms"] == 1500
    with Session(engine) as s:
        info = json.loads(s.get(Clip, cid).publish_json)["tiktok"]  # type: ignore[union-attr]
    assert info["url"] == "https://www.tiktok.com/@eu.mesmo/video/7123"

    # privacidade que a conta não oferece → erro amigável no job
    with TestClient(app) as c:
        job = c.post(f"/api/clips/{cid}/publish", json={**base, "privacy_level": "PUBLIC_TO_EVERYONE",
                                                         "force": True}).json()
    done = _run(job["id"])
    assert done.status == "error" and "visibilidade" in done.error


def test_publish_still_processing_and_refresh(tmp_path, monkeypatch):
    cid = _clip(tmp_path, "Pub TT 3")
    _connect()
    with TestClient(app) as c:
        job = c.post(f"/api/clips/{cid}/publish", json={"platform": "tiktok"}).json()
    fake = FakeTikTok(final="PROCESSING_UPLOAD")
    _patch_http(monkeypatch, fake)
    monkeypatch.setattr(publish_mod, "STATUS_WAIT_S", 0)
    done = _run(job["id"])
    assert done.status == "done"
    with Session(engine) as s:
        assert json.loads(s.get(Clip, cid).publish_json)["tiktok"]["status"] == "PROCESSING_UPLOAD"  # type: ignore[union-attr]
    fake.final = "SEND_TO_USER_INBOX"
    with TestClient(app) as c:
        clip = c.post(f"/api/clips/{cid}/publish/tiktok/refresh").json()
    assert json.loads(clip["publish_json"])["tiktok"]["status"] == "SEND_TO_USER_INBOX"
