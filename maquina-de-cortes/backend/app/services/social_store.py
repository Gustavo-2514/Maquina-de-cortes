"""Credenciais e contas conectadas das redes sociais (publicação direta).

Ficam em `data/social.json`, separado do `settings.json`: o token de refresh dá acesso de envio ao canal e
nunca vai para o navegador. O arquivo é gravado com permissão 600. Formato:

    {"youtube": {"client_id": "...", "client_secret": "...",
                 "account": {"refresh_token", "access_token", "expires_at", "channel_id", "channel_title",
                             "thumbnail", "connected_at", "expired"}}}

API e worker são processos diferentes e os dois gravam (o worker renova o access token): a escrita é atômica
(arquivo temporário + rename) e cada alteração relê o arquivo antes de gravar.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable

from ..config import get_settings

_lock = threading.Lock()


def _path():
    return get_settings().data_dir / "social.json"


def load() -> dict:
    path = _path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _save(data: dict) -> None:
    path = _path()
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def platform(name: str) -> dict:
    p = load().get(name)
    return p if isinstance(p, dict) else {}


def modify(name: str, fn: Callable[[dict], None]) -> dict:
    """Relê, aplica `fn` na seção da plataforma e grava. Devolve a seção atualizada."""
    with _lock:
        data = load()
        sec = data.get(name) if isinstance(data.get(name), dict) else {}
        fn(sec)
        data[name] = sec
        _save(data)
        return sec
