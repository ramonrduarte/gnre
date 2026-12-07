"""
Leitura do banco do Bimer (SQL Server), SOMENTE LEITURA.

Use um login de banco com permissão apenas de SELECT nas tabelas abaixo (script em
docs/bimer-login-leitura.sql). Variáveis: BIMER_SQL_SERVIDOR, BIMER_SQL_PORTA, BIMER_SQL_BANCO,
BIMER_SQL_USUARIO, BIMER_SQL_SENHA.

Onde estão os dados (conferido na base CASADASFECHADURAS_nova, Bimer 11.02):
  - Documento: a nota (StNFEletronica I/U = autorizada; StDocumentoCancelado 'S' = cancelada)
  - DocumentoNFEletronica.DsXMLSEFAZImpresso: o XML autorizado completo (nfeProc)
  - DocumentoItemValores: DIFAL (VlICMSUFDestino) e FCP (VlFCPUFDestino) por item
  - Devolução: a NF de devolução não traz a chave da venda. O vínculo é
      NF devolução.IdEntidadeOrigem → LoteDocDevolucao → IdEntidadeOrigem = PedidoDeVenda
      (PedidoDeVendaItem_DocumentoItem → DocumentoItem → nota de venda) ou o próprio Documento.
  - APagar: títulos a pagar (NrTitulo, baixa) — usado para não lançar duas vezes e saber se a guia foi paga.
Datas no SQL sempre em 'yyyymmdd' (nessa base 'yyyy-mm-dd' é lido como ano-dia-mês).
"""
import os
from contextlib import contextmanager
from datetime import date

_TABELAS = ("Documento", "DocumentoNFEletronica", "DocumentoItemValores", "DocumentoItem",
            "LoteDocDevolucao", "PedidoDeVendaItem_DocumentoItem", "APagar")


def configurado() -> bool:
    return bool(os.getenv("BIMER_SQL_SERVIDOR") and os.getenv("BIMER_SQL_USUARIO"))


@contextmanager
def _conexao():
    import pymssql

    if not configurado():
        raise RuntimeError("Acesso ao SQL do Bimer não configurado (BIMER_SQL_*).")
    con = pymssql.connect(
        server=os.getenv("BIMER_SQL_SERVIDOR"),
        port=int(os.getenv("BIMER_SQL_PORTA", "1433") or 1433),
        user=os.getenv("BIMER_SQL_USUARIO"),
        password=os.getenv("BIMER_SQL_SENHA", ""),
        database=os.getenv("BIMER_SQL_BANCO", "CASADASFECHADURAS_nova"),
        login_timeout=15, timeout=120, charset="UTF-8", as_dict=True,
    )
    try:
        yield con
    finally:
        con.close()


def _consultar(sql: str, params: tuple | dict = ()) -> list[dict]:
    with _conexao() as con:
        cur = con.cursor()
        cur.execute(sql, params)
        return [{k: (v.strip() if isinstance(v, str) else v) for k, v in r.items()} for r in cur.fetchall()]


def _ymd(d: date) -> str:
    return d.strftime("%Y%m%d")


def _lista(valores: list[str]) -> str:
    """Lista de literais para IN (...). Só identificadores/chaves do próprio Bimer, conferidos aqui."""
    limpos = [v for v in valores if v and all(c.isalnum() for c in v)]
    return ",".join(f"'{v}'" for v in limpos) or "''"


def notas_com_difal(desde: date, cnpjs: list[str]) -> list[dict]:
    """
    NF-e autorizadas emitidas pelas empresas (CNPJ na chave) desde a data, não canceladas e com
    DIFAL/FCP calculado (sem o XML: ver xml_da_nota). A decisão final (consumidor final, interestadual,
    não contribuinte) é feita no XML — ver bimer_integracao.avaliar_xml.
    """
    cnpjs = [c for c in cnpjs if c.isdigit() and len(c) == 14]
    if not cnpjs:
        return []
    filtro_cnpj = " OR ".join(f"d.CdChaveAcessoNFEletronica LIKE '______{c}55%'" for c in cnpjs)
    sql = f"""
        SELECT d.IdDocumento id_documento, d.NrDocumento n_nf, d.CdSerieSubSerie serie,
               d.CdChaveAcessoNFEletronica chave, d.DtEmissao dt_emissao
        FROM Documento d
        WHERE d.DtEmissao >= '{_ymd(desde)}'
          AND d.CdEspecie = 'NF-e' AND d.StNFEletronica IN ('I', 'U')
          AND ISNULL(d.StDocumentoCancelado, 'N') <> 'S'
          AND ({filtro_cnpj})
          AND EXISTS (SELECT 1 FROM DocumentoItemValores v WHERE v.IdDocumento = d.IdDocumento
                      AND (ISNULL(v.VlICMSUFDestino, 0) > 0 OR ISNULL(v.VlFCPUFDestino, 0) > 0))
          -- entrada (devolução de venda etc.) não gera guia: o DIFAL dela aparece na venda de origem
          AND NOT EXISTS (SELECT 1 FROM DocumentoNFEletronica x WHERE x.IdDocumento = d.IdDocumento
                          AND (x.DsXMLSEFAZImpresso LIKE '%<tpNF>0</tpNF>%'
                               OR x.DsXMLSEFAZImpresso LIKE '%<finNFe>4</finNFe>%'))
        ORDER BY d.DtEmissao, d.NrDocumento
    """
    return _consultar(sql)


def documentos_por_chave(chaves: list[str]) -> dict[str, dict]:
    """{chave: {id_documento, n_nf, serie, dt_emissao}} das NF-e do Bimer com essas chaves (canceladas inclusive)."""
    chaves = [c for c in chaves if c and c.isdigit() and len(c) == 44]
    if not chaves:
        return {}
    linhas = _consultar(f"""
        SELECT d.CdChaveAcessoNFEletronica chave, d.IdDocumento id_documento, d.NrDocumento n_nf,
               d.CdSerieSubSerie serie, d.DtEmissao dt_emissao
        FROM Documento d WHERE d.CdEspecie = 'NF-e' AND d.CdChaveAcessoNFEletronica IN ({_lista(chaves)})
    """)
    return {l["chave"]: l for l in linhas}


def xml_da_nota(id_documento: str) -> str | None:
    """XML autorizado (nfeProc) de uma nota, lido na hora da emissão (o sistema não guarda o XML)."""
    linhas = _consultar(f"""
        SELECT CAST(x.DsXMLSEFAZImpresso AS nvarchar(max)) xml
        FROM DocumentoNFEletronica x WHERE x.IdDocumento IN ({_lista([id_documento])})
    """)
    return linhas[0]["xml"] if linhas else None


def situacao_notas(ids_documento: list[str]) -> dict[str, dict]:
    """
    Situação atual das notas no Bimer: cancelada e devolução.
    Retorna {id_documento: {cancelada, cancelada_em, devolvida, devolucao_em, valor_devolvido, lotes}}.
    valor_devolvido = DIFAL + FCP das NF-e de devolução autorizadas ligadas à venda.
    """
    if not ids_documento:
        return {}
    ids = _lista(ids_documento)
    base = _consultar(f"""
        SELECT d.IdDocumento id_documento, d.StDocumentoCancelado canc, d.DtCancelamento dt_canc
        FROM Documento d WHERE d.IdDocumento IN ({ids})
    """)
    devol = _consultar(f"""
        WITH lote_venda AS (
            SELECT l.IdLoteDocDevolucao id_lote, l.CdChamada lote, l.DtEmissao dt_lote, l.IdEntidadeOrigem venda
            FROM LoteDocDevolucao l
            WHERE l.TpLoteDocDevolucao = 'D' AND l.NmEntidadeOrigem = 'Documento' AND l.IdEntidadeOrigem IN ({ids})
            UNION
            SELECT l.IdLoteDocDevolucao, l.CdChamada, l.DtEmissao, di.IdDocumento
            FROM LoteDocDevolucao l
            JOIN PedidoDeVendaItem_DocumentoItem pd ON pd.IdPedidoDeVenda = l.IdEntidadeOrigem
            JOIN DocumentoItem di ON di.IdDocumentoItem = pd.IdDocumentoItem
            WHERE l.TpLoteDocDevolucao = 'D' AND l.NmEntidadeOrigem = 'PedidoDeVenda' AND di.IdDocumento IN ({ids})
        )
        SELECT lv.venda, lv.lote, lv.dt_lote,
               (SELECT SUM(ISNULL(v.VlICMSUFDestino, 0) + ISNULL(v.VlFCPUFDestino, 0))
                  FROM Documento dd JOIN DocumentoItemValores v ON v.IdDocumento = dd.IdDocumento
                 WHERE dd.IdEntidadeOrigem = lv.id_lote AND dd.CdEspecie = 'NF-e'
                   AND dd.StNFEletronica IN ('I', 'U') AND ISNULL(dd.StDocumentoCancelado, 'N') <> 'S') valor
        FROM lote_venda lv
    """)
    out: dict[str, dict] = {}
    for r in base:
        out[r["id_documento"]] = {
            "cancelada": r["canc"] == "S", "cancelada_em": r["dt_canc"],
            "devolvida": False, "devolucao_em": None, "valor_devolvido": 0.0, "lotes": [],
        }
    for r in devol:
        s = out.get(r["venda"])
        if s is None:
            continue
        s["devolvida"] = True
        s["lotes"].append(r["lote"])
        s["valor_devolvido"] += float(r["valor"] or 0)
        if r["dt_lote"] and (s["devolucao_em"] is None or r["dt_lote"] < s["devolucao_em"]):
            s["devolucao_em"] = r["dt_lote"]
    return out


def titulos_por_numero(numeros: list[str], codigo_empresa: int = 1) -> dict[str, dict]:
    """Títulos a pagar (não excluídos) pelo número, com a situação da baixa."""
    nums = [n for n in numeros if n and all(c.isalnum() or c in "-/" for c in n)]
    if not nums:
        return {}
    lista = ",".join(f"'{n}'" for n in nums)
    linhas = _consultar(f"""
        SELECT a.IdAPagar id, a.NrTitulo numero, a.IdPessoa pessoa, a.VlTitulo valor, a.VlBaixado baixado,
               a.DtBaixa dt_baixa, a.DtVencimento vencimento
        FROM APagar a
        WHERE a.NrTitulo IN ({lista}) AND a.DtExclusao IS NULL AND a.CdEmpresa = %d
    """ % int(codigo_empresa))
    return {r["numero"]: r for r in linhas}


def titulo_por_id(ids: list[str]) -> dict[str, dict]:
    """Títulos pelo identificador (para acompanhar baixa e exclusão)."""
    if not ids:
        return {}
    linhas = _consultar(f"""
        SELECT a.IdAPagar id, a.NrTitulo numero, a.VlTitulo valor, a.VlBaixado baixado, a.DtBaixa dt_baixa,
               a.DtExclusao dt_exclusao
        FROM APagar a WHERE a.IdAPagar IN ({_lista(ids)})
    """)
    return {r["id"]: r for r in linhas}


def buscar_pessoas(termo: str) -> list[dict]:
    """Pessoas pelo nome ou código (mínimo 3 letras — nunca busca em branco)."""
    termo = (termo or "").strip()
    if len(termo) < 3:
        return []
    return _consultar("""
        SELECT TOP 20 p.IdPessoa id, p.CdChamada codigo, p.NmPessoa nome,
               STUFF((SELECT ', ' + c.NmCategoria FROM PessoaCategoria pc JOIN Categoria c ON c.IdCategoria = pc.IdCategoria
                      WHERE pc.IdPessoa = p.IdPessoa FOR XML PATH('')), 1, 2, '') categorias
        FROM Pessoa p WHERE p.NmPessoa LIKE %s OR p.CdChamada = %s ORDER BY p.NmPessoa
    """, (f"%{termo}%", termo))


def naturezas() -> list[dict]:
    """Naturezas de lançamento analíticas (as que aceitam título)."""
    return _consultar("""
        SELECT n.IdNaturezaLancamento id, RTRIM(n.CdClassificacao) classificacao, n.NmNaturezaLancamento nome
        FROM NaturezaLancamento n WHERE n.TpNaturezaLancamento = 'A' ORDER BY n.CdClassificacao
    """)


def formas_pagamento() -> list[dict]:
    return _consultar("SELECT f.IdFormaPagamento id, f.DsFormaPagamento nome FROM FormaPagamento f ORDER BY f.DsFormaPagamento")
