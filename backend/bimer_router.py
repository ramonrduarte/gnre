"""Rotas da integração com o Bimer (/api/bimer). Configuração, cadastros e ciclo manual: só administradores."""
import asyncio
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

import bimer_api
import bimer_integracao as bi
import bimer_sql
from database import BimerNota, BimerTitulo, Guia, get_db

router = APIRouter(prefix="/api/bimer", tags=["bimer"])

_lock_ciclo = asyncio.Lock()


async def rodar_ciclo(db: Session) -> dict:
    """Um ciclo por vez (agendador e botão não rodam juntos)."""
    async with _lock_ciclo:
        return await bi.ciclo(db)


class ConfigIn(BaseModel):
    modo: str | None = None
    data_inicio: str | None = None
    carencia_min: int | None = None
    titulos: str | None = None
    titulos_desde: str | None = None
    codigo_empresa: int | None = None
    pessoa_id: str | None = None
    pessoa_nome: str | None = None
    pessoas_uf: dict | None = None
    natureza_difal: str | None = None
    natureza_fcp: str | None = None
    forma_pagamento: str | None = None


def _dt(v: datetime | None) -> str | None:
    return v.strftime("%d/%m/%Y %H:%M") if v else None


def _nota_out(n: BimerNota, guias: list[Guia], titulos: dict[int, BimerTitulo]) -> dict:
    return {
        "id": n.id, "chave_nfe": n.chave_nfe, "n_nf": n.n_nf, "serie": n.serie, "dh_emi": n.dh_emi,
        "autorizada_em": _dt(n.autorizada_em), "uf_dest": n.uf_dest, "destinatario": n.destinatario,
        "valor_difal": float(n.valor_difal or 0), "valor_fcp": float(n.valor_fcp or 0),
        "situacao": n.situacao, "motivo": n.motivo, "tentativas": n.tentativas,
        "cancelada": n.cancelada, "cancelada_em": _dt(n.cancelada_em),
        "devolvida": n.devolvida, "devolucao_em": _dt(n.devolucao_em),
        "valor_devolvido": float(n.valor_devolvido) if n.valor_devolvido is not None else None,
        "lotes_devolucao": n.lotes_devolucao, "emitida_em": _dt(n.emitida_em),
        "guias": [{
            "id": g.id, "tipo": g.tipo, "receita_codigo": g.receita_codigo, "valor": float(g.valor),
            "status": g.status, "vencimento": g.vencimento.strftime("%d/%m/%Y") if g.vencimento else None,
            "titulo": titulo_out(titulos.get(g.id)),
        } for g in guias],
    }


def titulo_out(t: BimerTitulo | None) -> dict | None:
    if not t:
        return None
    return {
        "numero": t.numero, "situacao": t.situacao, "mensagem": t.mensagem, "id_apagar": t.id_apagar,
        "pago": bool(t.baixado_em), "baixado_em": t.baixado_em.strftime("%d/%m/%Y") if t.baixado_em else None,
        "valor_baixado": float(t.valor_baixado) if t.valor_baixado is not None else None,
        "excluido_no_bimer": t.excluido_no_bimer,
    }


@router.get("/estado")
async def estado(db: Session = Depends(get_db)):
    conf = bi.obter_config(db)
    contagem = dict(db.query(BimerNota.situacao, func.count()).group_by(BimerNota.situacao).all())
    alertas = {
        "canceladas_com_guia": db.query(BimerNota).filter(BimerNota.situacao == "emitida", BimerNota.cancelada.is_(True)).count(),
        "devolvidas_com_guia": db.query(BimerNota).filter(BimerNota.situacao == "emitida", BimerNota.devolvida.is_(True)).count(),
        "titulos_com_erro": db.query(BimerTitulo).filter(BimerTitulo.situacao == "erro").count(),
    }
    return {
        "config": conf,
        "sql_configurado": bimer_sql.configurado(),
        "api_configurada": bimer_api.configurada(),
        "contagem": contagem,
        "alertas": alertas,
        "ultimo_ciclo": bi.ultimo_ciclo(db),
    }


@router.put("/config")
async def salvar_config(dados: ConfigIn, db: Session = Depends(get_db)):
    try:
        return bi.salvar_config(db, dados.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/ciclo")
async def ciclo_agora(db: Session = Depends(get_db)):
    return await rodar_ciclo(db)


@router.get("/notas")
async def listar_notas(situacao: str | None = None, alerta: str | None = None, busca: str | None = None,
                       limite: int = 100, offset: int = 0, db: Session = Depends(get_db)):
    """situacao: aguardando | pendente | emitida | ignorada | erro.  alerta: cancelada | devolvida."""
    q = db.query(BimerNota)
    if situacao:
        q = q.filter(BimerNota.situacao == situacao)
    if alerta == "cancelada":
        q = q.filter(BimerNota.situacao == "emitida", BimerNota.cancelada.is_(True))
    elif alerta == "devolvida":
        q = q.filter(BimerNota.situacao == "emitida", BimerNota.devolvida.is_(True))
    if busca:
        b = busca.strip()
        dig = "".join(c for c in b if c.isdigit())
        conds = [BimerNota.destinatario.ilike(f"%{b}%")]
        if dig:
            conds += [BimerNota.n_nf == dig.lstrip("0"), BimerNota.chave_nfe.contains(dig)]
        q = q.filter(or_(*conds))
    total = q.count()
    notas = q.order_by(BimerNota.autorizada_em.desc(), BimerNota.id.desc()).offset(offset).limit(min(limite, 500)).all()
    chaves = [n.chave_nfe for n in notas]
    guias = db.query(Guia).filter(Guia.chave_nfe.in_(chaves), Guia.ambiente == "1").order_by(Guia.id).all() if chaves else []
    por_chave: dict[str, list[Guia]] = {}
    for g in guias:
        por_chave.setdefault(g.chave_nfe, []).append(g)
    titulos = {t.guia_id: t for t in db.query(BimerTitulo).filter(BimerTitulo.guia_id.in_([g.id for g in guias])).all()} if guias else {}
    return {"total": total, "itens": [_nota_out(n, por_chave.get(n.chave_nfe, []), titulos) for n in notas]}


@router.post("/notas/{nota_id}/emitir")
async def emitir(nota_id: int, db: Session = Depends(get_db)):
    n = db.get(BimerNota, nota_id)
    if not n:
        raise HTTPException(404, "Nota não encontrada.")
    if n.situacao not in ("pendente", "aguardando", "erro"):
        raise HTTPException(400, f"Nota está '{n.situacao}': nada a emitir.")
    sit = (await asyncio.to_thread(bimer_sql.situacao_notas, [n.id_documento])).get(n.id_documento) or {}
    if sit.get("cancelada"):
        n.situacao, n.motivo, n.cancelada = "ignorada", "NF-e cancelada antes da guia", True
        db.commit()
        raise HTTPException(400, "A NF-e foi cancelada no Bimer: guia não emitida.")
    await bi.emitir_nota(db, n)
    return _nota_out(n, db.query(Guia).filter(Guia.chave_nfe == n.chave_nfe, Guia.ambiente == "1").all(), {})


@router.post("/notas/{nota_id}/ignorar")
async def ignorar(nota_id: int, db: Session = Depends(get_db)):
    n = db.get(BimerNota, nota_id)
    if not n:
        raise HTTPException(404, "Nota não encontrada.")
    if n.situacao == "emitida":
        raise HTTPException(400, "A guia desta nota já foi emitida.")
    n.situacao, n.motivo = "ignorada", "ignorada manualmente"
    db.commit()
    return {"ok": True}


@router.post("/titulos/{guia_id}/lancar")
async def lancar(guia_id: int, db: Session = Depends(get_db)):
    """Lança (ou tenta de novo) o título a pagar de uma guia."""
    conf = bi.obter_config(db)
    if not conf["pessoa_id"]:
        raise HTTPException(400, "Configure o fornecedor dos títulos antes.")
    guias = bi._guias_sem_titulo(db, conf, guia_id=guia_id)
    if not guias:
        raise HTTPException(400, "Guia sem título pendente (já lançado, não gerada, homologação ou NF cancelada).")
    return titulo_out(await asyncio.to_thread(bi.lancar_titulo, db, guias[0], conf))


@router.get("/cadastros/pessoas")
async def pessoas(termo: str):
    return await asyncio.to_thread(bimer_sql.buscar_pessoas, termo)


@router.get("/cadastros/naturezas")
async def naturezas():
    return await asyncio.to_thread(bimer_sql.naturezas)


@router.get("/cadastros/formas-pagamento")
async def formas():
    return await asyncio.to_thread(bimer_sql.formas_pagamento)


@router.get("/titulos/{guia_id}/previa")
async def previa(guia_id: int, db: Session = Depends(get_db)):
    """Mostra o título que seria lançado para a guia (nada é gravado)."""
    g = db.get(Guia, guia_id)
    if not g:
        raise HTTPException(404, "Guia não encontrada.")
    return bi.montar_titulo(g, bi.obter_config(db))
