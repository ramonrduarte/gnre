"""
DARE-SP (ICMS) pela Web API da SEFAZ-SP — substitui a automação do portal DareICMS (CAPTCHA).

Acesso liberado em 04/12/2026 por api_dare_icms@fazenda.sp.gov.br. A chave (api-key) vai no
cabeçalho `api-key` e é diferente em cada ambiente:
  Homologação: https://apigateway-hml.fazenda.sp.gov.br/dare-icms  (DARE sem validade)
  Produção:    https://apigateway.fazenda.sp.gov.br/dare-icms

Métodos: GET /receitas · POST /dare-unitario/emitir · POST /dare-lote/emitir.

Receitas usadas no DIFAL EC 87/2015 (contribuinte de outra UF, sem inscrição em SP):
  101-6 / serviço 10101  ICMS - DIFAL (outra UF) - RPA - Sem cadastro em SP
  103-0 / serviço 1030   FECOEP - DIFAL (outra UF) - RPA - Sem cadastro em SP

Variáveis:
  SP_DARE_AMBIENTE      1=produção, 2=homologação (padrão: o mesmo do GNRE_AMBIENTE)
  SP_DARE_API_KEY_PROD  chave de produção
  SP_DARE_API_KEY_HML   chave de homologação

O servidor de homologação não envia o certificado intermediário (Let's Encrypt YE1). Em vez
de desligar a verificação, a cadeia oficial publicada pelo Let's Encrypt (YE1 + Root YE
assinada pela ISRG Root X2) fica em certs/sp_hml_chain.pem e é somada ao certifi.
"""
import logging
import os
import tempfile
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import requests

from models import GuiaGerada, NFeDados

logger = logging.getLogger(__name__)

_URL_PROD = "https://apigateway.fazenda.sp.gov.br/dare-icms"
_URL_HML = "https://apigateway-hml.fazenda.sp.gov.br/dare-icms"

RECEITA_DIFAL = {"codigo": "101-6", "codigoServicoDARE": 10101,
                 "nome": "ICMS - DIFAL (outra UF) - RPA - Sem cadastro em SP (10101)"}
RECEITA_FECOEP = {"codigo": "103-0", "codigoServicoDARE": 1030,
                  "nome": "FECOEP - DIFAL (outra UF) - RPA - Sem cadastro em SP (1030)"}

_CADEIA_HML = Path(__file__).parent / "certs" / "sp_hml_chain.pem"
_bundle_hml: str | None = None


def ambiente() -> str:
    return os.getenv("SP_DARE_AMBIENTE") or os.getenv("GNRE_AMBIENTE", "2")


def _chave() -> str:
    return os.getenv("SP_DARE_API_KEY_PROD" if ambiente() == "1" else "SP_DARE_API_KEY_HML", "").strip()


def configurada() -> bool:
    return bool(_chave())


def _verify() -> str | bool:
    """Produção: certifi padrão. Homologação: certifi + cadeia Let's Encrypt que o servidor omite."""
    global _bundle_hml
    if ambiente() == "1":
        return True
    if _bundle_hml is None:
        import certifi
        dest = Path(tempfile.gettempdir()) / "sp_dare_hml_bundle.pem"
        dest.write_text(Path(certifi.where()).read_text() + "\n" + _CADEIA_HML.read_text())
        _bundle_hml = str(dest)
    return _bundle_hml


def _digits(s: str | None) -> str:
    return "".join(c for c in (s or "") if c.isdigit())


def _referencia(dados: NFeDados) -> str:
    try:
        return datetime.fromisoformat((dados.dh_emi or "")[:19]).strftime("%m/%Y")
    except ValueError:
        return date.today().strftime("%m/%Y")


def _linha_digitavel(cb48: str | None) -> str | None:
    if not cb48 or len(cb48) != 48:
        return None
    return " ".join(f"{cb48[i:i + 11]}-{cb48[i + 11]}" for i in range(0, 48, 12))


def _montar(dados: NFeDados, receita: dict, valor: Decimal, data_pag: date) -> dict:
    emit = dados.emitente
    end = emit.endereco
    logradouro = ", ".join(p for p in (end.logradouro, end.numero) if p)
    nf = f"NF-e {dados.n_nf}" + (f" s.{dados.serie}" if dados.serie else "") if dados.n_nf else "NF-e"
    chave = _digits(dados.chave_nfe)
    return {
        "receita": receita,
        "referencia": _referencia(dados),
        "dataVencimento": f"{data_pag.isoformat()}T00:00:00",
        "cnpj": _digits(emit.cnpj),
        "razaoSocial": emit.razao_social[:100],
        "endereco": (logradouro or "")[:100],
        "cidade": (end.municipio_nome or "")[:50],
        "uf": end.uf or dados.uf_emit,
        "telefone": "",
        "valor": float(valor),
        "gerarPDF": True,
        "observacao": (f"DIFAL EC 87/2015 - {nf}" + (f" - Chave {chave}" if chave else ""))[:200],
    }


def _emitir_um(dados: NFeDados, receita: dict, descricao: str, valor: Decimal, data_pag: date) -> GuiaGerada:
    base = _URL_PROD if ambiente() == "1" else _URL_HML
    corpo = _montar(dados, receita, valor, data_pag)
    guia = dict(tipo="DARE-SP", uf="SP", receita_codigo=receita["codigo"], receita_descricao=descricao,
                valor=valor, data_vencimento=data_pag.strftime("%d/%m/%Y"))
    import time
    for tentativa in range(3):
        try:
            r = requests.post(f"{base}/dare-unitario/emitir", json=corpo, timeout=60, verify=_verify(),
                              headers={"api-key": _chave(), "Accept": "application/json"})
            break
        except requests.ConnectionError as exc:
            # a API da SEFAZ-SP às vezes fecha a conexão sem responder: tenta de novo em instantes
            if tentativa == 2:
                return GuiaGerada(**guia, status="erro", mensagem=f"Sem conexão com a API DARE-SP: {exc}")
            time.sleep(5 * (tentativa + 1))
        except requests.RequestException as exc:
            return GuiaGerada(**guia, status="erro", mensagem=f"Sem conexão com a API DARE-SP: {exc}")
    if r.status_code != 200:
        return GuiaGerada(**guia, status="erro", mensagem=f"API DARE-SP HTTP {r.status_code}: {r.text[:300]}")
    try:
        j = r.json()
    except ValueError:
        return GuiaGerada(**guia, status="erro", mensagem=f"Resposta inválida da API DARE-SP: {r.text[:300]}")

    erro = j.get("erro") or {}
    if not erro.get("estaOk"):
        msgs = "; ".join(erro.get("mensagens") or []) or "sem detalhe"
        return GuiaGerada(**guia, status="erro", mensagem=f"DARE-SP rejeitado: {msgs}")

    venc = (j.get("dataVencimento") or "")[:10]
    if venc:  # a SEFAZ-SP adia o vencimento que cai em fim de semana/feriado
        guia["data_vencimento"] = datetime.strptime(venc, "%Y-%m-%d").strftime("%d/%m/%Y")
    numero = str(j.get("numeroControleDarePrincipal") or "") or None
    logger.info("DARE-SP emitido: receita=%s controle=%s valor=%s", receita["codigo"], numero, valor)
    return GuiaGerada(
        **guia,
        codigo_barras=j.get("codigoBarra44") or None,
        linha_digitavel=_linha_digitavel(j.get("codigoBarra48")),
        qrcode_pix=j.get("pixCopiaCola") or None,
        pdf_base64=j.get("documentoImpressao") or None,
        numero_guia=numero,
        status="gerada",
        mensagem=f"DARE-SP nº controle {numero} emitido. Valor: R$ {valor:.2f}"
                 + ("" if ambiente() == "1" else " (HOMOLOGAÇÃO — sem validade)"),
    )


def emitir(dados: NFeDados, valor_difal: Decimal, valor_fecp: Decimal, data_pag: date) -> list[GuiaGerada]:
    guias = []
    if valor_difal > 0:
        guias.append(_emitir_um(dados, RECEITA_DIFAL, "ICMS DIFAL EC 87/2015 – SP (DARE 101-6)", valor_difal, data_pag))
    if valor_fecp > 0:
        guias.append(_emitir_um(dados, RECEITA_FECOEP, "FECOEP DIFAL – SP (DARE 103-0)", valor_fecp, data_pag))
    return guias
