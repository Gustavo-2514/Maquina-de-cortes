"""Publicação direta no YouTube: OAuth, metadados, upload resumável (API do Google simulada) e o job `publish`."""

from __future__ import annotations

import base64
import hashlib
import json
import stat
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
from app.services import social_store, youtube
from app.worker import runner, tasks

init_db()

CID = "123-abc.apps.googleusercontent.com"


@pytest.fixture(autouse=True)
def _clean_store(monkeypatch):
    path = get_settings().data_dir / "social.json"
    path.unlink(missing_ok=True)
    monkeypatch.setattr(youtube, "_sleep", lambda s: None)
    yield
    path.unlink(missing_ok=True)


def _connect_account(**extra):
    social_store.modify("youtube", lambda s: s.update(client_id=CID, client_secret="segredo-1234", account={
        "refresh_token": "rt", "access_token": "at", "expires_at": time.time() + 3600,
        "channel_id": "UC1", "channel_title": "Meu Canal", "expired": False, **extra}))


# --- OAuth -------------------------------------------------------------------------
def test_pkce_and_auth_url():
    verifier, challenge = youtube.pkce_pair()
    assert 43 <= len(verifier) <= 128
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert challenge == expected
    q = parse_qs(urlparse(youtube.auth_url(CID, "http://127.0.0.1:8000/cb", "st", challenge)).query)
    assert q["access_type"] == ["offline"] and q["code_challenge_method"] == ["S256"] and q["state"] == ["st"]
    assert set(q["scope"][0].split()) == set(youtube.SCOPES)


def test_parse_client_json():
    raw = json.dumps({"installed": {"client_id": CID, "client_secret": "s3"}})
    assert youtube.parse_client_json(raw) == (CID, "s3")
    with pytest.raises(youtube.YouTubeError):
        youtube.parse_client_json("{}")
    with pytest.raises(youtube.YouTubeError):
        youtube.parse_client_json("não é json")


def test_store_is_private():
    _connect_account()
    path = get_settings().data_dir / "social.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_access_token_refresh_and_revoked(monkeypatch):
    _connect_account(access_token="", expires_at=0)
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(parse_qs(req.content.decode()))
        if len(calls) == 1:
            return httpx.Response(200, json={"access_token": "novo", "expires_in": 3599})
        return httpx.Response(400, json={"error": "invalid_grant"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        assert youtube.access_token(http) == "novo"
        assert calls[0]["grant_type"] == ["refresh_token"] and calls[0]["refresh_token"] == ["rt"]
        assert youtube.access_token(http) == "novo"  # em cache, não pede de novo
        assert len(calls) == 1
        social_store.modify("youtube", lambda s: s["account"].update(expires_at=0))
        with pytest.raises(youtube.YouTubeError, match="Reconecte"):
            youtube.access_token(http)
    assert social_store.platform("youtube")["account"]["expired"] is True


# --- metadados ---------------------------------------------------------------------
def test_video_metadata():
    post = {"shorts": {"title": "Ele <não> esperava", "description": "Um trecho.", "hashtags": ["podcast", "Brasil"]}}
    m = youtube.video_metadata(post, "Título interno", "unlisted", "pt-BR")
    assert m["snippet"]["title"] == "Ele não esperava"
    assert m["snippet"]["description"] == "Um trecho.\n\n#podcast #Brasil #Shorts"
    assert m["snippet"]["tags"] == ["podcast", "Brasil"] and m["snippet"]["defaultLanguage"] == "pt"
    assert m["status"] == {"privacyStatus": "unlisted", "selfDeclaredMadeForKids": False}
    # sem pacote: usa o título do corte
    m = youtube.video_metadata({}, "x" * 150, "private")
    assert m["snippet"]["title"] == "x" * 100 and m["snippet"]["description"] == "#Shorts" and "tags" not in m["snippet"]
    with pytest.raises(youtube.YouTubeError):
        youtube.video_metadata({}, "t", "secreto")
    assert youtube.video_url("abc", 59).endswith("/shorts/abc")
    assert youtube.video_url("abc", 600).endswith("watch?v=abc")


def test_api_error_reasons():
    r = httpx.Response(403, json={"error": {"code": 403, "errors": [{"reason": "quotaExceeded"}]}})
    assert "cota" in str(youtube.api_error(r)).lower()
    r = httpx.Response(401, json={"error": {"code": 401}})
    assert "Reconecte" in str(youtube.api_error(r))
    assert "HTTP 418" in str(youtube.api_error(httpx.Response(418, text="?")))


# --- upload resumável --------------------------------------------------------------
class FakeYouTube:
    """Servidor de upload resumável: guarda os bytes recebidos; `fail` = respostas forçadas por PUT."""

    def __init__(self, fail: list[int] | None = None) -> None:
        self.data = b""
        self.size = 0
        self.fail = list(fail or [])
        self.metadata: dict = {}
        self.ranges: list[str] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            self.metadata = json.loads(req.content)
            self.size = int(req.headers["X-Upload-Content-Length"])
            return httpx.Response(200, headers={"Location": "https://upload.example/sess1"})
        cr = req.headers["Content-Range"]
        self.ranges.append(cr)
        if cr.startswith("bytes */"):  # consulta de status
            if len(self.data) == self.size:
                return httpx.Response(200, json={"id": "VID", "status": {"privacyStatus": "private"}})
            return self._incomplete()
        if self.fail:
            return httpx.Response(self.fail.pop(0))
        start = int(cr.split()[1].split("-")[0])
        assert start == len(self.data)
        self.data += req.content
        if len(self.data) == self.size:
            return httpx.Response(200, json={"id": "VID", "status": {"privacyStatus": "private"}})
        return self._incomplete()

    def _incomplete(self) -> httpx.Response:
        headers = {"Range": f"bytes=0-{len(self.data) - 1}"} if self.data else {}
        return httpx.Response(308, headers=headers)


def test_upload_in_chunks_with_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(youtube, "CHUNK_SIZE", 256 * 1024)
    content = bytes(range(256)) * 4000  # ~1 MB → 4 blocos
    f = tmp_path / "corte.mp4"
    f.write_bytes(content)
    server = FakeYouTube()
    progress, sessions = [], []
    calls = {"n": 0}

    def handler(req):
        if req.method == "PUT" and not req.headers["Content-Range"].startswith("bytes */"):
            calls["n"] += 1
            if calls["n"] == 2:  # 2º bloco: 1 falha temporária
                return httpx.Response(503)
        return server(req)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        video = youtube.upload(http, lambda: "tok", f, {"snippet": {"title": "t"}},
                               on_progress=lambda d, t: progress.append(d), on_session=sessions.append)
    assert video["id"] == "VID" and server.data == content
    assert sessions == ["https://upload.example/sess1"] and server.metadata == {"snippet": {"title": "t"}}
    assert progress[-1] == len(content) and progress == sorted(progress)
    assert any(r.startswith("bytes */") for r in server.ranges)  # perguntou o status depois do 503


def test_upload_resume_and_cancel(tmp_path, monkeypatch):
    monkeypatch.setattr(youtube, "CHUNK_SIZE", 256 * 1024)
    content = b"x" * (600 * 1024)
    f = tmp_path / "corte.mp4"
    f.write_bytes(content)
    server = FakeYouTube()
    server.size = len(content)
    server.data = content[:256 * 1024]  # a sessão anterior já tinha mandado o 1º bloco
    with httpx.Client(transport=httpx.MockTransport(server)) as http:
        video = youtube.upload(http, lambda: "tok", f, {}, resume_url="https://upload.example/sess1")
    assert video["id"] == "VID" and server.data == content and server.metadata == {}  # não abriu sessão nova
    with httpx.Client(transport=httpx.MockTransport(FakeYouTube())) as http, pytest.raises(youtube.Canceled):
        youtube.upload(http, lambda: "tok", f, {}, is_canceled=lambda: True)


def test_upload_fatal_error(tmp_path):
    f = tmp_path / "corte.mp4"
    f.write_bytes(b"abc")

    def handler(req):
        return httpx.Response(403, json={"error": {"errors": [{"reason": "uploadLimitExceeded"}]}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http, pytest.raises(youtube.YouTubeError, match="limitou"):
        youtube.upload(http, lambda: "tok", f, {})


# --- API -----------------------------------------------------------------------------
def test_credentials_and_connect_flow(monkeypatch):
    with TestClient(app) as c:
        st = c.get("/api/social/accounts").json()["youtube"]
        assert st["configured"] is False and st["redirect_uri"].startswith("http://127.0.0.1:")
        assert c.post("/api/social/youtube/connect", json={}).status_code == 409
        assert c.put("/api/social/youtube/credentials", json={"client_id": "x", "client_secret": "y"}).status_code == 422
        st = c.put("/api/social/youtube/credentials",
                   json={"client_json": json.dumps({"installed": {"client_id": CID, "client_secret": "s3cr3t-9876"}})}).json()
        assert st["configured"] and st["client_secret"] == "••••9876"  # segredo nunca volta inteiro
        # salvar com o segredo mascarado mantém o salvo
        c.put("/api/social/youtube/credentials", json={"client_id": CID, "client_secret": st["client_secret"]})
        assert youtube.credentials() == (CID, "s3cr3t-9876")

        url = c.post("/api/social/youtube/connect", json={"return_to": "http://localhost:5173"}).json()["url"]
        q = parse_qs(urlparse(url).query)
        assert q["client_id"] == [CID] and q["redirect_uri"] == [social.redirect_uri()]
        state = q["state"][0]

        seen = {}

        def fake_exchange(http, cid, secret, code, verifier, redirect_uri):
            seen.update(code=code, verifier=verifier, redirect_uri=redirect_uri)
            return {"access_token": "at", "refresh_token": "rt", "expires_in": 3600, "scope": " ".join(youtube.SCOPES)}

        monkeypatch.setattr(youtube, "exchange_code", fake_exchange)
        monkeypatch.setattr(youtube, "channel_info", lambda http, tok: {"channel_id": "UC1", "channel_title": "Meu Canal",
                                                                         "thumbnail": ""})
        r = c.get("/api/social/youtube/callback", params={"state": state, "code": "abc"}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("http://localhost:5173/configuracoes?")
        assert "status=ok" in r.headers["location"] and seen["code"] == "abc"
        st = c.get("/api/social/accounts").json()["youtube"]
        assert st["connected"] and st["channel_title"] == "Meu Canal" and "refresh_token" not in st
        # state usado não vale de novo; return_to externo é ignorado
        r = c.get("/api/social/youtube/callback", params={"state": state, "code": "abc"}, follow_redirects=False)
        assert "status=error" in r.headers["location"]
        assert social._safe_return_to("http://evil.example").startswith("http://127.0.0.1:")

        monkeypatch.setattr(httpx.Client, "post", lambda self, *a, **k: httpx.Response(200))
        st = c.delete("/api/social/youtube").json()
        assert not st["connected"] and st["configured"]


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


def test_publish_job_end_to_end(tmp_path, monkeypatch):
    mp4 = tmp_path / "corte.mp4"
    mp4.write_bytes(b"\x00" * 1000)
    with Session(engine) as s:
        p = Project(name="Pub", source_path=str(mp4), duration_s=60, status="ready", stage="done",
                    detected_language="pt")
        s.add(p)
        s.commit()
        s.refresh(p)
        post = {"shorts": {"title": "Título bom", "description": "Desc.", "hashtags": ["podcast"]}}
        ready = Clip(project_id=p.id, title="A", start_s=0, end_s=30, status="rendered", output_path=str(mp4),
                     rendered_at=datetime.now(UTC), post_json=json.dumps(post))
        raw = Clip(project_id=p.id, title="B", start_s=0, end_s=30)
        s.add_all([ready, raw])
        s.commit()
        a, b = ready.id, raw.id

    with TestClient(app) as c:
        assert c.post(f"/api/clips/{a}/publish", json={}).status_code == 409  # sem canal conectado
        _connect_account()
        assert c.post(f"/api/clips/{b}/publish", json={}).status_code == 409  # não renderizado
        assert c.post(f"/api/clips/{a}/publish", json={"privacy": "secreto"}).status_code == 422
        job = c.post(f"/api/clips/{a}/publish", json={"privacy": "unlisted"}).json()
        assert job["type"] == "publish" and not job["uses_gpu"]
        assert c.post(f"/api/clips/{a}/publish", json={}).json()["id"] == job["id"]  # não duplica

    sent = {}

    def fake_upload(http, token, path, metadata, on_progress=None, is_canceled=lambda: False, resume_url=None,
                    on_session=None):
        sent.update(metadata=metadata, token=token(), resume=resume_url)
        on_session("https://upload.example/s")
        on_progress(500, 1000)
        return {"id": "VID9", "status": {"privacyStatus": "unlisted"}}

    monkeypatch.setattr(youtube, "upload", fake_upload)
    done = _run(job["id"])
    assert done.status == "done", done.error_detail
    assert sent["token"] == "at" and sent["resume"] is None
    assert sent["metadata"]["snippet"]["title"] == "Título bom" and sent["metadata"]["status"]["privacyStatus"] == "unlisted"
    assert "session" not in json.loads(done.params_json)
    with Session(engine) as s:
        info = json.loads(s.get(Clip, a).publish_json)["youtube"]  # type: ignore[union-attr]
    assert info["video_id"] == "VID9" and info["url"] == "https://youtube.com/shorts/VID9"
    assert info["channel_title"] == "Meu Canal" and info["rendered_at"]

    with TestClient(app) as c:
        assert c.post(f"/api/clips/{a}/publish", json={}).status_code == 409  # mesmo MP4 já publicado
        assert c.post(f"/api/clips/{a}/publish", json={"force": True}).status_code == 200


def test_publish_job_error_is_friendly(tmp_path, monkeypatch):
    mp4 = tmp_path / "corte.mp4"
    mp4.write_bytes(b"\x00" * 10)
    with Session(engine) as s:
        p = Project(name="Pub2", source_path=str(mp4), status="ready", stage="done")
        s.add(p)
        s.commit()
        s.refresh(p)
        clip = Clip(project_id=p.id, title="A", start_s=0, end_s=30, status="rendered", output_path=str(mp4),
                    rendered_at=datetime.now(UTC))
        s.add(clip)
        s.commit()
        cid = clip.id
    _connect_account()
    with TestClient(app) as c:
        job = c.post(f"/api/clips/{cid}/publish", json={}).json()

    def boom(*a, **k):
        raise youtube.YouTubeError("A cota diária da API do YouTube acabou.", "HTTP 403")

    monkeypatch.setattr(youtube, "upload", boom)
    done = _run(job["id"])
    assert done.status == "error" and done.error == "A cota diária da API do YouTube acabou."
