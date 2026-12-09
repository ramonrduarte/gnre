"""
Integração com o Bimer: emissão das guias DIFAL a partir das NF-e e lançamento do título a pagar.

Ciclo (a cada BIMER_INTERVALO_MIN, padrão 10 min):
  1. importar   — lê no SQL do Bimer as NF-e autorizadas, não canceladas, com DIFAL/FCP, desde a data
                  de início. Cada nota nova é avaliada pelo XML da SEFAZ (avaliar_xml) e entra como
                  'aguardando' ou 'ignorada' (com o motivo).
  2. fila       — passada a carência (padrão 60 min após a autorização, pega a maioria dos
                  cancelamentos), confere de novo se foi cancelada e: modo automático → emite a guia;
                  modo assistido → fica 'pendente' até alguém clicar em emitir.
  3. situação   — acompanha no Bimer cancelamento e devolução das notas (até 120 dias).
  4. títulos    — para cada guia 'gerada' em produção, lança o título a pagar pela API do Bimer
                  (número NF{nº}-{UF}-D/F). Antes de lançar, procura o número no SQL: nunca lança duas vezes.
  5. baixas     — lê no SQL se o título foi baixado (pago) ou excluído no Bimer.

O Bimer só é LIDO pelo SQL; a única gravação é o título a pagar pela API (quando ligado).
"""
import asyncio
import json
import logging
from datetime import date, datetime, timedelta
from decimal import Decimal

from lxml import etree
from sqlalchemy.orm import Session

import bimer_api
import bimer_sql
from database import BimerNota, BimerTitulo, Configuracao, Empresa, Guia

logger = logging.getLogger(__name__)

_NS = {"n": "http://www.portalfiscal.inf.br/nfe"}

CONFIG_PADRAO = {
    "modo": "desligado",            # desligado | assistido | automatico
    "data_inicio": None,            # AAAA-MM-DD: notas emitidas a partir desta data
    "carencia_min": 60,             # espera após a autorização antes de emitir
    "titulos": "desligado",         # desligado | automatico
    "titulos_desde": None,          # AAAA-MM-DD: só guias criadas a partir desta data recebem título
    "codigo_empresa": 1,
    "pessoa_id": "",                # fornecedor padrão do título (ex.: SECRETARIA DA FAZENDA - OUTRAS UFS)
    "pessoa_nome": "",
    "pessoas_uf": {},               # {"SP": {"id": "...", "nome": "..."}} — opcional, por UF
    "natureza_difal": "",
    "natureza_fcp": "",
    "forma_pagamento": "00A0000003",  # BOLETO BANCÁRIO (a mesma do ICMS mensal)
}

_MAX_EMISSOES_POR_CICLO = 20
_MAX_TENTATIVAS = 3


# ── Configuração ───────────────────────────────────────────────────────────────

def _ler(db: Session, chave: str, padrao):
    c = db.get(Configuracao, chave)
    if not c:
        return padrao
    try:
        return json.loads(c.valor)
    except ValueError:
        return padrao


def _gravar(db: Session, chave: str, valor) -> None:
    texto = json.dumps(valor, ensure_ascii=False, default=str)
    c = db.get(Configuracao, chave)
    if c:
        c.valor = texto
    else:
        db.add(Configuracao(chave=chave, valor=texto))
    db.commit()


def obter_config(db: Session) -> dict:
    return {**CONFIG_PADRAO, **_ler(db, "bimer", {})}


def salvar_config(db: Session, novos: dict) -> dict:
    conf = obter_config(db)
    for k, v in novos.items():
        if k in CONFIG_PADRAO and v is not None:
            conf[k] = v
    if conf["modo"] not in ("desligado", "assistido", "automatico"):
        raise ValueError("Modo deve ser desligado, assistido ou automatico.")
    if conf["titulos"] not in ("desligado", "automatico"):
        raise ValueError("Títulos: desligado ou automatico.")
    if conf["modo"] != "desligado" and not conf["data_inicio"]:
        raise ValueError("Informe a data de início (notas emitidas a partir dela).")
    for campo in ("data_inicio", "titulos_desde"):
        if conf[campo]:
            datetime.strptime(conf[campo], "%Y-%m-%d")
    if conf["titulos"] == "automatico":
        if not conf["pessoa_id"]:
            raise ValueError("Escolha o fornecedor (pessoa) dos títulos.")
        if not conf["titulos_desde"]:
            conf["titulos_desde"] = date.today().isoformat()
    conf["carencia_min"] = max(0, int(conf["carencia_min"] or 0))
    _gravar(db, "bimer", conf)
    return conf


def ultimo_ciclo(db: Session) -> dict:
    return _ler(db, "bimer_ultimo", {})


# ── Avaliação da NF-e pelo XML ─────────────────────────────────────────────────

def _t(el, xpath: str) -> str:
    n = el.find(xpath, _NS) if el is not None else None
    return (n.text or "").strip() if n is not None and n.text else ""


def avaliar_xml(xml: str | bytes) -> dict:
    """
    Decide pelo XML autorizado se a NF-e precisa de guia DIFAL paga pelo emitente:
    autorizada (cStat 100/150), saída (tpNF 1), normal (finNFe 1), interestadual (idDest 2),
    consumidor final (indFinal 1), não contribuinte (indIEDest 9 ou 2 = isento), UF destino ≠ UF
    emitente e vICMSUFDest + vFCPUFDest > 0. Devolve {elegivel, motivo, ...dados para a tabela}.
    """
    if isinstance(xml, str):
        xml = xml.encode("utf-8")
    try:
        root = etree.fromstring(xml)
    except etree.XMLSyntaxError:
        return {"elegivel": False, "motivo": "XML da nota ilegível no Bimer"}
    inf = root.find(".//n:infNFe", _NS)
    if inf is None:
        return {"elegivel": False, "motivo": "XML sem infNFe"}
    ide, dest, tot = inf.find("n:ide", _NS), inf.find("n:dest", _NS), inf.find("n:total/n:ICMSTot", _NS)
    prot = root.find(".//n:protNFe/n:infProt", _NS)
    dados = {
        "n_nf": _t(ide, "n:nNF"), "serie": _t(ide, "n:serie"), "dh_emi": _t(ide, "n:dhEmi"),
        "uf_dest": _t(dest, "n:enderDest/n:UF"), "destinatario": _t(dest, "n:xNome"),
        "valor_difal": Decimal(_t(tot, "n:vICMSUFDest") or "0"),
        "valor_fcp": Decimal(_t(tot, "n:vFCPUFDest") or "0"),
        "autorizada_em": None,
    }
    dh_rec = _t(prot, "n:dhRecbto")
    if dh_rec:
        try:
            dados["autorizada_em"] = datetime.fromisoformat(dh_rec).replace(tzinfo=None)
        except ValueError:
            pass
    uf_emit = _t(inf, "n:emit/n:enderEmit/n:UF")
    c_stat = _t(prot, "n:cStat")
    regras = [
        (c_stat in ("100", "150"), f"NF-e não autorizada (cStat {c_stat or 'ausente'})"),
        (_t(ide, "n:tpNF") == "1", "nota de entrada"),
        (_t(ide, "n:finNFe") == "1", f"finalidade {_t(ide, 'n:finNFe')} (devolução, ajuste ou complementar)"),
        (_t(ide, "n:idDest") == "2", "operação não é interestadual"),
        (dados["uf_dest"] and dados["uf_dest"] != uf_emit, "destinatário no mesmo estado"),
        (_t(ide, "n:indFinal") == "1", "não é venda para consumidor final"),
        (_t(dest, "n:indIEDest") in ("9", "2"), "destinatário contribuinte do ICMS (o DIFAL é dele)"),
        (dados["valor_difal"] + dados["valor_fcp"] > 0, "sem DIFAL/FCP no XML"),
    ]
    # entrada / devolução: não entra na lista (o DIFAL dela aparece como devolução na venda de origem)
    dados["entrada"] = _t(ide, "n:tpNF") == "0" or _t(ide, "n:finNFe") == "4"
    for ok, motivo in regras:
        if not ok:
            return {**dados, "elegivel": False, "motivo": motivo}
    return {**dados, "elegivel": True, "motivo": None}


# ── Ciclo ──────────────────────────────────────────────────────────────────────

def _cnpjs_empresas(db: Session) -> list[str]:
    return [e.cnpj for e in db.query(Empresa).filter(Empresa.tem_certificado.is_(True)).all()]


def importar(db: Session, conf: dict) -> dict:
    # notas de entrada lidas antes do filtro: saem da lista (nunca têm guia)
    for velha in db.query(BimerNota).filter(BimerNota.situacao == "ignorada", (BimerNota.motivo == "nota de entrada") | BimerNota.motivo.like("finalidade 4 %")).all():
        if not db.query(Guia.id).filter(Guia.chave_nfe == velha.chave_nfe).first():
            db.delete(velha)
    inicio =datetime.strptime(conf["data_inicio"], "%Y-%m-%d").date()
    desde = max(inicio, date.today() - timedelta(days=15))
    notas = bimer_sql.notas_com_difal(desde, _cnpjs_empresas(db))
    chaves = [n["chave"] for n in notas if n.get("chave")]
    conhecidas = {c for (c,) in db.query(BimerNota.chave_nfe).filter(BimerNota.chave_nfe.in_(chaves)).all()} if chaves else set()
    novas = ignoradas = 0
    for n in notas:
        chave = n.get("chave")
        if not chave or chave in conhecidas:
            continue
        xml = bimer_sql.xml_da_nota(n["id_documento"])
        av = avaliar_xml(xml) if xml else {"elegivel": False, "motivo": "nota sem XML autorizado no Bimer"}
        if av.get("entrada"):
            continue
        situacao = "aguardando" if av["elegivel"] else "ignorada"
        motivo = av.get("motivo")
        if av["elegivel"] and db.query(Guia).filter(Guia.chave_nfe == chave, Guia.ambiente == "1",
                                                    Guia.status.in_(("gerada", "processando"))).first():
            situacao, motivo = "emitida", "guia já emitida no sistema antes da integração"
        db.add(BimerNota(
            chave_nfe=chave, id_documento=n["id_documento"], n_nf=av.get("n_nf") or n.get("n_nf"),
            serie=av.get("serie") or n.get("serie"), dh_emi=av.get("dh_emi"),
            autorizada_em=av.get("autorizada_em") or n.get("dt_emissao"),
            uf_dest=av.get("uf_dest"), destinatario=av.get("destinatario"),
            valor_difal=av.get("valor_difal"), valor_fcp=av.get("valor_fcp"),
            situacao=situacao, motivo=motivo,
        ))
        novas += 1
        ignoradas += situacao == "ignorada"
    db.commit()
    return {"lidas": len(notas), "novas": novas, "ignoradas": ignoradas}


async def emitir_nota(db: Session, nota: BimerNota) -> BimerNota:
    """Emite a(s) guia(s) da nota pelo mesmo caminho do upload de XML (com proteção contra duplicidade)."""
    from guide_router import gerar_guias_completo
    from nfe_parser import parse_nfe_xml

    nota.tentativas = (nota.tentativas or 0) + 1
    try:
        xml = await asyncio.to_thread(bimer_sql.xml_da_nota, nota.id_documento)
        if not xml:
            raise ValueError("XML autorizado não encontrado no Bimer")
        dados = parse_nfe_xml(xml.encode("utf-8"))
        resultado = await gerar_guias_completo(dados, db=db)
    except Exception as exc:  # noqa: BLE001 — a falha fica registrada na nota
        nota.situacao, nota.motivo = "erro", f"{exc}"[:1000]
        db.commit()
        return nota
    ok = [g for g in resultado.guias if g.status in ("gerada", "processando")]
    falhas = [g for g in resultado.guias if g.status not in ("gerada", "processando")]
    if ok and falhas:
        # parte saiu (ex.: DIFAL) e parte não (ex.: FCP recusado): emitir de novo gera só o que faltou
        nota.situacao = "erro"
        nota.motivo = ("Guia parcial — falta emitir: " + " | ".join(
            f"{g.receita_codigo or g.tipo}: {g.mensagem or g.status}" for g in falhas))[:1000]
    elif ok:
        nota.situacao = "emitida"
        nota.emitida_em = datetime.now()
        nota.motivo = "guia já existia" if resultado.ja_emitida else None
    else:
        nota.situacao = "erro"
        nota.motivo = " | ".join(f"{g.receita_codigo or g.tipo}: {g.mensagem or g.status}" for g in resultado.guias)[:1000] \
            or "nenhuma guia gerada"
    db.commit()
    return nota


async def processar_fila(db: Session, conf: dict) -> dict:
    agora = datetime.now()
    limite = agora - timedelta(minutes=int(conf["carencia_min"]))
    situacoes = ["aguardando"] + (["pendente"] if conf["modo"] == "automatico" else [])
    prontas = (db.query(BimerNota)
               .filter(BimerNota.situacao.in_(situacoes),
                       (BimerNota.autorizada_em.is_(None)) | (BimerNota.autorizada_em <= limite))
               .order_by(BimerNota.autorizada_em).all())
    # tentativas automáticas de novo para erro (ex.: portal da UF fora do ar), com limite
    if conf["modo"] == "automatico":
        prontas += (db.query(BimerNota)
                    .filter(BimerNota.situacao == "erro", BimerNota.tentativas < _MAX_TENTATIVAS,
                            BimerNota.atualizado_em <= agora - timedelta(minutes=30)).all())
    if not prontas:
        return {"emitidas": 0, "pendentes": 0, "canceladas": 0, "erros": 0}
    sit = await asyncio.to_thread(bimer_sql.situacao_notas, [n.id_documento for n in prontas])
    r = {"emitidas": 0, "pendentes": 0, "canceladas": 0, "erros": 0}
    for nota in prontas:
        s = sit.get(nota.id_documento) or {}
        if s.get("cancelada"):
            nota.situacao, nota.motivo, nota.cancelada = "ignorada", "NF-e cancelada antes da guia", True
            nota.cancelada_em = s.get("cancelada_em")
            r["canceladas"] += 1
            continue
        if conf["modo"] != "automatico":
            nota.situacao = "pendente"
            r["pendentes"] += 1
            continue
        if r["emitidas"] + r["erros"] >= _MAX_EMISSOES_POR_CICLO:
            continue
        await emitir_nota(db, nota)
        r["emitidas" if nota.situacao == "emitida" else "erros"] += 1
    db.commit()
    return r


def vincular_guias_avulsas(db: Session) -> dict:
    """
    Guias de produção geradas fora da leitura do Bimer (upload de XML, formulário, antes da integração)
    passam a ser acompanhadas: cria a BimerNota da chave (situação "emitida") para que o cancelamento e
    a devolução da NF-e apareçam na guia. Só as dos últimos 120 dias, como atualizar_situacao.
    """
    guias = (db.query(Guia.chave_nfe, Guia.n_nf, Guia.serie, Guia.dh_emi, Guia.uf_dest, Guia.destinatario)
             .filter(Guia.ambiente == "1", Guia.chave_nfe.isnot(None),
                     Guia.status.in_(("gerada", "processando", "pendente_webservice")),
                     Guia.criado_em >= datetime.now() - timedelta(days=120)).all())
    por_chave = {g.chave_nfe: g for g in guias if g.chave_nfe}
    if not por_chave:
        return {"vinculadas": 0}
    conhecidas = set()
    chaves = list(por_chave)
    for i in range(0, len(chaves), 500):
        conhecidas |= {c for (c,) in db.query(BimerNota.chave_nfe).filter(BimerNota.chave_nfe.in_(chaves[i:i + 500])).all()}
    faltam = [c for c in chaves if c not in conhecidas]
    novas = 0
    for i in range(0, len(faltam), 200):
        docs = bimer_sql.documentos_por_chave(faltam[i:i + 200])
        for chave, d in docs.items():
            g = por_chave[chave]
            db.add(BimerNota(
                chave_nfe=chave, id_documento=d["id_documento"], n_nf=g.n_nf or (d.get("n_nf") or "").strip(),
                serie=g.serie, dh_emi=g.dh_emi, autorizada_em=d.get("dt_emissao"), uf_dest=g.uf_dest,
                destinatario=g.destinatario, situacao="emitida", motivo="guia emitida fora da leitura do Bimer",
            ))
            novas += 1
    db.commit()
    return {"vinculadas": novas}


def reabrir_parciais(db: Session) -> dict:
    """
    Nota marcada como emitida em que uma guia GNRE não saiu (recusada no envio, ex.: HTTP 429, ou na
    consulta do lote, ex.: código 404) e não há outra guia ativa da mesma receita: volta para "erro",
    para o botão "Emitir de novo" emitir só o que faltou.
    """
    notas = (db.query(BimerNota).filter(BimerNota.situacao == "emitida", BimerNota.cancelada.is_(False),
                                        BimerNota.criado_em >= datetime.now() - timedelta(days=30)).all())
    from guia_store import limpar_substituidas
    limpar_substituidas(db)  # tentativas com erro já substituídas por uma guia emitida
    reabertas = 0
    for n in notas:
        guias = db.query(Guia).filter(Guia.chave_nfe == n.chave_nfe, Guia.ambiente == "1", Guia.tipo == "GNRE").all()
        ativas = {g.receita_codigo for g in guias if g.status in ("gerada", "processando")}
        # inclui a recusa que só chega na consulta do lote (ex.: "Código 404: Erro no processamento do lote")
        falhou = [g for g in guias if g.status in ("erro", "pendente_webservice") and g.receita_codigo not in ativas]
        if falhou:
            n.situacao = "erro"
            n.motivo = (("Guia parcial — falta emitir: " if ativas else "Guia não saiu: ") + " | ".join(
                f"{g.receita_codigo}: {(g.mensagem or g.status).splitlines()[0]}" for g in falhou))[:1000]
            reabertas += 1
    db.commit()
    return {"reabertas": reabertas}


def atualizar_situacao(db: Session) -> dict:
    """Cancelamento e devolução no Bimer das notas acompanhadas (até 120 dias)."""
    notas = (db.query(BimerNota)
             .filter(BimerNota.situacao.in_(("aguardando", "pendente", "emitida", "erro")),
                     BimerNota.criado_em >= datetime.now() - timedelta(days=120)).all())
    mudou = 0
    for i in range(0, len(notas), 200):
        bloco = notas[i:i + 200]
        sit = bimer_sql.situacao_notas([n.id_documento for n in bloco])
        for n in bloco:
            s = sit.get(n.id_documento)
            if not s:
                continue
            antes = (n.cancelada, n.devolvida, n.valor_devolvido)
            n.cancelada, n.cancelada_em = s["cancelada"], s["cancelada_em"]
            n.devolvida, n.devolucao_em = s["devolvida"], s["devolucao_em"]
            n.valor_devolvido = Decimal(str(round(s["valor_devolvido"], 2))) if s["devolvida"] else None
            n.lotes_devolucao = ", ".join(s["lotes"])[:255] or None
            if n.cancelada and n.situacao in ("aguardando", "pendente", "erro"):
                n.situacao, n.motivo = "ignorada", "NF-e cancelada antes da guia"
            if antes != (n.cancelada, n.devolvida, n.valor_devolvido):
                mudou += 1
    db.commit()
    return {"acompanhadas": len(notas), "mudaram": mudou}


# ── Títulos a pagar ────────────────────────────────────────────────────────────

def numero_titulo(g: Guia) -> str:
    """NF{nº}-{UF}-D (DIFAL) ou -F (FCP). Até 20 caracteres (NrTitulo do Bimer)."""
    eh_fcp = g.receita_codigo in ("100129", "103-0", "1030")
    n = "".join(c for c in (g.n_nf or "") if c.isdigit()).lstrip("0") or str(g.id)
    return f"NF{n}-{g.uf_dest}-{'F' if eh_fcp else 'D'}"[:20]


def montar_titulo(g: Guia, conf: dict) -> dict:
    eh_fcp = g.receita_codigo in ("100129", "103-0", "1030")
    pessoa = (conf.get("pessoas_uf") or {}).get(g.uf_dest) or {"id": conf["pessoa_id"], "nome": conf["pessoa_nome"]}
    natureza = conf["natureza_fcp"] if eh_fcp else conf["natureza_difal"]
    emissao = (g.criado_em or datetime.now()).date()
    venc = g.vencimento or emissao
    dh = (g.dh_emi or "")[:10]
    controle = g.numero_guia or g.numero_recibo or ""
    obs = (
        f"{'FCP' if eh_fcp else ('ICMS DIFAL + FCP' if 'FCP' in (g.receita_descricao or '') else 'ICMS DIFAL')}"
        f" EC 87/2015 - {g.tipo} receita {g.receita_codigo} - UF {g.uf_dest}\n"
        f"NF-e {g.n_nf}" + (f" série {g.serie}" if g.serie else "") + (f" de {dh[8:10]}/{dh[5:7]}/{dh[:4]}" if dh else "") +
        f" - {g.destinatario or ''}\nChave {g.chave_nfe}\n"
        + (f"Nº controle da guia {controle}\n" if controle else "")
        + (f"Linha digitável {g.linha_digitavel}\n" if g.linha_digitavel else "")
        + f"Lançado pelo sistema de guias (guia id {g.id})"
    )
    titulo = {
        "codigoEmpresa": str(conf.get("codigo_empresa") or 1),
        "identificadorPessoa": pessoa["id"],
        "numero": numero_titulo(g),
        "descricao": (pessoa.get("nome") or f"DIFAL {g.uf_dest}")[:50],
        "dataEmissao": f"{emissao.isoformat()}T00:00:00",
        "dataReferencia": f"{(dh or emissao.isoformat())}T00:00:00",
        "dataVencimento": f"{venc.isoformat()}T00:00:00",
        "valor": float(g.valor),
        "observacao": obs,
        "previsao": False,
    }
    # Código de barras e tipo de liquidação NÃO são enviados: nenhum título da empresa usa esses
    # campos (a linha digitável vai na observação). A demora de ~2 min ao abrir títulos no Bimer
    # (07/12/2026) acontece com qualquer título, não é causada por eles.
    if conf.get("forma_pagamento"):
        titulo["identificadorFormaPagamento"] = conf["forma_pagamento"]
    if natureza:
        titulo["identificadorNaturezaLancamento"] = natureza
    return titulo


def _guias_sem_titulo(db: Session, conf: dict, guia_id: int | None = None) -> list[Guia]:
    q = db.query(Guia).filter(Guia.ambiente == "1", Guia.status == "gerada", Guia.valor > 0,
                              Guia.chave_nfe.isnot(None))
    if guia_id is not None:
        q = q.filter(Guia.id == guia_id)
    else:
        desde = datetime.strptime(conf["titulos_desde"], "%Y-%m-%d")
        q = q.filter(Guia.criado_em >= desde)
    guias = q.order_by(Guia.id).all()
    feitos = {t.guia_id: t for t in db.query(BimerTitulo).filter(BimerTitulo.guia_id.in_([g.id for g in guias])).all()} if guias else {}
    canceladas = {c for (c,) in db.query(BimerNota.chave_nfe).filter(BimerNota.cancelada.is_(True)).all()}
    out = []
    for g in guias:
        t = feitos.get(g.id)
        if t and (t.situacao == "lancado" or (guia_id is None and t.tentativas >= _MAX_TENTATIVAS)):
            continue
        if g.chave_nfe in canceladas:
            continue  # NF cancelada: não lança título (a guia não deve ser paga)
        out.append(g)
    return out


def lancar_titulo(db: Session, g: Guia, conf: dict) -> BimerTitulo:
    numero = numero_titulo(g)
    t = db.query(BimerTitulo).filter(BimerTitulo.guia_id == g.id).first() or BimerTitulo(guia_id=g.id, numero=numero, situacao="erro")
    if t.id is None:
        db.add(t)
    t.numero = numero
    t.tentativas = (t.tentativas or 0) + 1
    try:
        existente = bimer_sql.titulos_por_numero([numero], conf.get("codigo_empresa") or 1).get(numero)
        if existente:
            t.id_apagar, t.situacao, t.mensagem = existente["id"], "lancado", "título já existia no Bimer (vinculado)"
        else:
            t.id_apagar = bimer_api.criar_titulo_a_pagar(montar_titulo(g, conf)) or None
            if not t.id_apagar:
                # a API não devolveu o id: confirma pelo SQL
                achado = bimer_sql.titulos_por_numero([numero], conf.get("codigo_empresa") or 1).get(numero)
                t.id_apagar = achado["id"] if achado else None
            t.situacao, t.mensagem = "lancado", None
    except Exception as exc:  # noqa: BLE001
        t.situacao, t.mensagem = "erro", f"{exc}"[:1000]
    db.commit()
    return t


def acertar_valor_gnre(db: Session) -> dict:
    """
    Guias GNRE com o FCP no mesmo guia (RJ e outras UFs com exigeValorFecp) eram gravadas só com o
    DIFAL, mas o valor a pagar é o valorGNRE do XML enviado (DIFAL + FCP). Acerta o valor gravado
    antes de lançar o título no Bimer. Só olha os últimos 120 dias.
    """
    guias = (db.query(Guia).filter(Guia.tipo == "GNRE", Guia.gnre_xml.isnot(None),
                                   Guia.criado_em >= datetime.now() - timedelta(days=120)).all())
    acertadas = 0
    for g in guias:
        try:
            raiz = etree.fromstring(g.gnre_xml.encode("utf-8"))
        except Exception:  # noqa: BLE001
            continue
        tot = raiz.find(".//{http://www.gnre.pe.gov.br}valorGNRE")
        if tot is None or not (tot.text or "").strip():
            continue
        total = Decimal(tot.text.strip())
        if total > (g.valor or 0):
            g.valor = total
            if g.receita_descricao and "FCP" not in g.receita_descricao:
                g.receita_descricao = g.receita_descricao.replace("ICMS DIFAL", "ICMS DIFAL + FCP", 1)
            acertadas += 1
    db.commit()
    return {"acertadas": acertadas}


def lancar_titulos(db: Session, conf: dict) -> dict:
    r = {"lancados": 0, "erros": 0}
    for g in _guias_sem_titulo(db, conf):
        t = lancar_titulo(db, g, conf)
        r["lancados" if t.situacao == "lancado" else "erros"] += 1
        if t.situacao == "erro" and "Login na API" in (t.mensagem or ""):
            break  # sem login não adianta tentar as outras
    return r


def atualizar_baixas(db: Session) -> dict:
    titulos = db.query(BimerTitulo).filter(BimerTitulo.situacao == "lancado", BimerTitulo.id_apagar.isnot(None),
                                           BimerTitulo.criado_em >= datetime.now() - timedelta(days=400)).all()
    pagos = 0
    for i in range(0, len(titulos), 200):
        bloco = titulos[i:i + 200]
        info = bimer_sql.titulo_por_id([t.id_apagar for t in bloco])
        for t in bloco:
            a = info.get(t.id_apagar)
            if not a:
                continue
            t.excluido_no_bimer = a["dt_exclusao"] is not None
            t.valor_baixado = Decimal(str(a["baixado"] or 0))
            t.baixado_em = a["dt_baixa"]
            pagos += bool(a["dt_baixa"])
    db.commit()
    return {"acompanhados": len(titulos), "pagos": pagos}


async def ciclo(db: Session) -> dict:
    conf = obter_config(db)
    resumo: dict = {"inicio": datetime.now().strftime("%d/%m/%Y %H:%M:%S")}
    erros: list[str] = []
    if not bimer_sql.configurado():
        resumo["aviso"] = "SQL do Bimer não configurado"
        _gravar(db, "bimer_ultimo", resumo)
        return resumo

    async def etapa(nome: str, fn):
        try:
            resumo[nome] = await fn()
        except Exception as exc:  # noqa: BLE001
            logger.exception("Bimer: erro na etapa %s", nome)
            erros.append(f"{nome}: {exc}")

    if conf["modo"] != "desligado" and conf["data_inicio"]:
        await etapa("importacao", lambda: asyncio.to_thread(importar, db, conf))
        await etapa("fila", lambda: processar_fila(db, conf))
    await etapa("vinculo", lambda: asyncio.to_thread(vincular_guias_avulsas, db))
    await etapa("parciais", lambda: asyncio.to_thread(reabrir_parciais, db))
    await etapa("situacao", lambda: asyncio.to_thread(atualizar_situacao, db))
    await etapa("valores", lambda: asyncio.to_thread(acertar_valor_gnre, db))
    if conf["titulos"] == "automatico" and conf["pessoa_id"] and bimer_api.configurada():
        await etapa("titulos", lambda: asyncio.to_thread(lancar_titulos, db, conf))
    await etapa("baixas", lambda: asyncio.to_thread(atualizar_baixas, db))
    resumo["fim"] = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    if erros:
        resumo["erros"] = erros
    _gravar(db, "bimer_ultimo", resumo)
    return resumo
