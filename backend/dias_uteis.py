"""
Dias úteis para o vencimento das guias.

Vencimento padrão = próximo dia útil depois de hoje (horário de Brasília): pula sábado, domingo
e feriados nacionais/bancários (inclui Carnaval e Corpus Christi, dias sem expediente bancário).
Feriados estaduais e municipais não entram.
"""
from datetime import date, datetime, timedelta, timezone

# Brasília: UTC-3 fixo (sem horário de verão desde 2019). O container roda em UTC.
_BRT = timezone(timedelta(hours=-3))

_FIXOS = {(1, 1), (4, 21), (5, 1), (9, 7), (10, 12), (11, 2), (11, 15), (11, 20), (12, 25)}


def hoje() -> date:
    return datetime.now(_BRT).date()


def _pascoa(ano: int) -> date:
    a, b, c = ano % 19, ano // 100, ano % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mes = (h + l - 7 * m + 114) // 31
    dia = (h + l - 7 * m + 114) % 31 + 1
    return date(ano, mes, dia)


def feriados(ano: int) -> set[date]:
    p = _pascoa(ano)
    moveis = {p - timedelta(days=48), p - timedelta(days=47),  # Carnaval (segunda e terça)
              p - timedelta(days=2),                             # Sexta-feira Santa
              p + timedelta(days=60)}                            # Corpus Christi
    return {date(ano, m, d) for m, d in _FIXOS} | moveis


def eh_dia_util(d: date) -> bool:
    return d.weekday() < 5 and d not in feriados(d.year)


def proximo_dia_util(base: date | None = None) -> date:
    """Primeiro dia útil DEPOIS de `base` (padrão: hoje em Brasília)."""
    d = (base or hoje()) + timedelta(days=1)
    while not eh_dia_util(d):
        d += timedelta(days=1)
    return d
