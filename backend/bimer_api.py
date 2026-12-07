"""
Cliente da API do Bimer (Alterdata, versão 11.02.03.x) — usado SÓ para lançar o título a pagar da guia.

Comportamento confirmado da API:
  - /auth/token recebe multipart/form-data (username, password); o token dura ~2h (expiresIn é unix absoluto)
  - respostas em PascalCase (Erros, ListaObjetos)
  - POST /api/titulosAPagar cria o título; a API não tem exclusão (excluir é pela tela do Bimer)

Variáveis: BIMER_API_URL (padrão http://192.168.0.60:8084), BIMER_API_USUARIO, BIMER_API_SENHA.
Use um usuário do Bimer só para isso, com permissão de incluir títulos a pagar.

Usuário de aplicação (ex.: bimerapi): com BIMER_API_CLIENT_ID preenchido o login vai para /oauth/token
(form-urlencoded: client_id, client_secret, grant_type=password, username, password, nonce), com
BIMER_API_CLIENT_SECRET e BIMER_API_NONCE. Sem ele, usa /auth/token (usuário comum do Bimer).
"""
import os
import threading
import time

import requests

_lock = threading.Lock()
_token: dict = {"valor": None, "expira": 0.0}


class BimerApiErro(RuntimeError):
    pass


def configurada() -> bool:
    return bool(os.getenv("BIMER_API_USUARIO") and os.getenv("BIMER_API_SENHA"))


def _url() -> str:
    return (os.getenv("BIMER_API_URL") or "http://192.168.0.60:8084").rstrip("/")


def _erros(j) -> str:
    if not isinstance(j, dict):
        return ""
    erros = j.get("Erros") or j.get("erros") or []
    msgs = []
    for e in erros:
        if isinstance(e, dict):
            msgs.append(e.get("ErrorMessage") or e.get("errorMessage") or str(e))
            causa = e.get("PossibleCause") or e.get("possibleCause")
            if causa:
                msgs.append(f"({causa})")
        else:
            msgs.append(str(e))
    return " ".join(m for m in msgs if m)


def _obter_token() -> str:
    with _lock:
        if _token["valor"] and _token["expira"] - time.time() > 300:
            return _token["valor"]
        if not configurada():
            raise BimerApiErro("Usuário da API do Bimer não configurado (BIMER_API_USUARIO / BIMER_API_SENHA).")
        try:
            if os.getenv("BIMER_API_CLIENT_ID"):
                r = requests.post(f"{_url()}/oauth/token", data={
                    "client_id": os.getenv("BIMER_API_CLIENT_ID"),
                    "client_secret": os.getenv("BIMER_API_CLIENT_SECRET", ""),
                    "grant_type": "password",
                    "username": os.getenv("BIMER_API_USUARIO"),
                    "password": os.getenv("BIMER_API_SENHA"),
                    "nonce": os.getenv("BIMER_API_NONCE", ""),
                }, timeout=20)
            else:
                r = requests.post(
                    f"{_url()}/auth/token",
                    files={"username": (None, os.getenv("BIMER_API_USUARIO")), "password": (None, os.getenv("BIMER_API_SENHA"))},
                    timeout=20,
                )
        except requests.RequestException as exc:
            raise BimerApiErro(f"API do Bimer indisponível: {exc.__class__.__name__}") from exc
        try:
            j = r.json()
        except ValueError:
            j = {}
        token = (j.get("accessToken") or j.get("access_token")) if isinstance(j, dict) else None
        if not r.ok or not token:
            msg = (j.get("mensagem") or j.get("Mensagem") or _erros(j)) if isinstance(j, dict) else ""
            raise BimerApiErro(f"Login na API do Bimer recusado (HTTP {r.status_code}). {msg}".strip())
        exp = float(j.get("expiresIn") or j.get("expires_in") or 0)
        _token["valor"] = token
        _token["expira"] = exp if exp > 1e9 else time.time() + (exp or 3600)
        return token


def consultar(caminho: str, params: dict | None = None):
    """GET autenticado (só leitura), usado para conferir o acesso."""
    r = requests.get(f"{_url()}{caminho}", params=params, headers={"Authorization": f"Bearer {_obter_token()}"}, timeout=30)
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, r.text


def _identificador(j) -> str | None:
    """Procura o identificador do registro criado na resposta (formato varia entre versões)."""
    if isinstance(j, str) and j.strip():
        return j.strip().strip('"')
    if isinstance(j, dict):
        for k in ("Identificador", "identificador"):
            if isinstance(j.get(k), str) and j[k]:
                return j[k]
        for k in ("ListaObjetos", "listaObjetos", "Objeto", "objeto"):
            v = j.get(k)
            if isinstance(v, list) and v:
                return _identificador(v[0])
            if v:
                return _identificador(v)
    return None


def criar_titulo_a_pagar(titulo: dict) -> str:
    """POST /api/titulosAPagar. Devolve o identificador do título criado."""
    for tentativa in (1, 2):
        token = _obter_token()
        try:
            r = requests.post(
                f"{_url()}/api/titulosAPagar", json=titulo,
                headers={"Authorization": f"Bearer {token}"}, timeout=60,
            )
        except requests.RequestException as exc:
            raise BimerApiErro(f"API do Bimer indisponível: {exc.__class__.__name__}") from exc
        if r.status_code == 401 and tentativa == 1:
            with _lock:
                _token["valor"] = None  # token derrubado antes da hora: faz login de novo
            continue
        try:
            j = r.json()
        except ValueError:
            j = r.text
        erro = _erros(j)
        if not r.ok or erro:
            raise BimerApiErro(f"Bimer recusou o título (HTTP {r.status_code}): {erro or str(j)[:300]}")
        return _identificador(j) or ""
    raise BimerApiErro("Bimer recusou o token.")
