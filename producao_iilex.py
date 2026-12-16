"""Entrada de produção com credenciais REST e transação no PostgreSQL."""

import json
import os
import time
import uuid
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

import httpx
import requests

import coleta_v2 as v
from coleta_v2 import api, normalizar


# Dias sem expediente em 2026: um total zero só é aceito nesses dias ou quando
# a data foi confirmada manualmente em ZERO_CONFIRMADO (AAAA-MM-DD,...).
FERIADOS_2026 = {
    date(2026, m, d)
    for m, d in [(1, 1), (2, 16), (2, 17), (4, 3), (4, 21), (5, 1), (6, 4)]
    + [(9, 7), (10, 12), (11, 2), (11, 20), (12, 24), (12, 25), (12, 31)]
}


def zero_plausivel(d):
    confirmados = {x.strip() for x in os.getenv("ZERO_CONFIRMADO", "").split(",")}
    return d.weekday() >= 5 or d in FERIADOS_2026 or str(d) in confirmados


def repetir(fn):
    for i in range(3):
        try:
            return fn()
        except Exception as erro:
            code = str(getattr(erro, "code", ""))
            transitorio = isinstance(
                erro, (httpx.TransportError, requests.ConnectionError, requests.Timeout)
            )
            if i >= 2 or not (
                transitorio
                or code
                in {"55P03", "57014", "40P01", "40001", "502", "503", "504", "PGRST003"}
            ):
                raise
            time.sleep(5 * (i + 1))


def rpc(sb, acao, **dados):
    result = repetir(
        lambda: sb.rpc("jc_coleta_v3", {"p": dict(acao=acao, **dados)}).execute().data
    )
    if not isinstance(result, dict):
        raise v.Inconsistente("rpc")
    return result


def resolver(nomes, usuarios, e):
    if not nomes or (e == "operacional" and len(nomes) != 5):
        raise v.Inconsistente("cadastro")
    mapa = {}
    for nome in nomes:
        ids = [
            str(u["id"]) for u in usuarios if normalizar(u["nome"]) == normalizar(nome)
        ]
        if (
            len(ids) != 1
            or not ids[0].isdecimal()
            or int(ids[0]) <= 0
            or ids[0] in mapa
        ):
            raise v.Inconsistente("filtro do cadastro")
        mapa[ids[0]] = {normalizar(nome)}
    return mapa


class Fonte(v.Fonte):
    @lru_cache(maxsize=1)
    def usuarios(self):
        return super().usuarios()


def acoes_conhecidas():
    with open(Path(__file__).with_name("acoes_iilex.json"), encoding="utf-8") as arq:
        return json.load(arq)


def total_global(f, d):
    """Retorna (total, registros, agrupar). Se a consulta global der HTTP 500, obtém o
    total com limite 1 e tenta o limite exato; se ainda falhar, o total informado
    é mantido e os registros passam a ser coletados por grupos de usuários."""
    try:
        n, regs = f.consultar(d)
        return n, regs, False
    except api.ErroHTTP500Temporario:
        pass
    n, amostra = f.consultar(d, None, 1)
    if n and len(amostra) != 1:
        raise v.Inconsistente("amostra global")
    if n <= 1:
        return n, amostra, False
    if n > api.LIMITE_REQUISICAO:
        return n, amostra, True
    try:
        total, regs = f.consultar(d, None, n)
    except api.ErroHTTP500Temporario:
        return n, amostra, True
    if (
        total != n
        or len(regs) != n
        or api.canonicalizar(amostra[0]) not in set(map(api.canonicalizar, regs))
    ):
        raise v.Inconsistente("global limite exato")
    return n, regs, False


def coletar(f, d, e, nomes):
    if e != "geral":
        grupo = resolver(nomes, f.usuarios(), e)
        return v.extrair(f, d, e, {e: grupo})
    # Sem filtro, incluindo eventos sem autor. O total global é obrigatório.
    n, regs, agrupar = total_global(f, d)
    if n > 1000 or agrupar:
        usuarios = f.usuarios()
        if len({u["id"] for u in usuarios}) != len(usuarios):
            raise v.Inconsistente("usuarios")
        # Isola o identificador especial só quando o grupo completo não cabe.
        # "[Não informado]" (id "-") é coletado à parte: seu total é o global menos
        # o que os demais usuários somam, e só se aceita o que fecha com isso.
        outros = [u for u in usuarios if str(u["id"]) != "-"]
        sem_nome = [u for u in usuarios if str(u["id"]) == "-"]
        f.agrupando = True
        try:
            regs = v.geral(f, d, outros, False) if outros else []
            esperado = n - len(regs)
            if esperado < 0 or (esperado and not sem_nome):
                raise v.Inconsistente("nao informado")
            if esperado:
                regs = regs + v.nao_informado_esperado(f, d, sem_nome[0], esperado, acoes_conhecidas())
        finally:
            f.agrupando = False
    if n != len(regs):
        raise v.Inconsistente("total global")
    if not n:
        if not zero_plausivel(d):
            raise v.Inconsistente("zero em dia útil sem confirmação")
        total, amostra = f.consultar(v.REF, None, 1)
        if not total or len(amostra) != 1:
            raise v.Inconsistente("zero sem referencia")
        api.construir_linha(amostra[0], v.REF, "teste")
    return regs


def janela():
    """Recuperação recente (padrão) ou histórica, sem misturar as duas filas."""
    hoje = datetime.now(v.FUSO).date()
    dias = int(os.getenv("JANELA_RECENTE_DIAS") or 14)
    if os.getenv("RECUPERACAO_HISTORICA") == "sim":
        return dict(janela_fim=str(hoje - timedelta(days=dias + 1)))
    return dict(janela_ini=str(hoje - timedelta(days=dias)))


def tarefa(sb, f, dia, e, inicio):
    args = dict(escopo=e, chave=str(uuid.uuid4()), dia=dia)
    res = rpc(sb, "reserva", **args, **({} if dia else janela()))
    if res.get("pular"):
        print("Sem pendência elegível", e, dia or "")
        return False
    d = date.fromisoformat(res["dia"])
    args["dia"] = str(d)
    print("Início", d, e)
    try:
        regs = coletar(f, d, e, res.get("nomes"))
        linhas = api.linhas_do_iilex(regs, d, inicio)
        if not rpc(sb, "publicar", **args, linhas=linhas, total=len(regs)).get("ok"):
            raise v.Inconsistente("confirmação")
        print("Concluída", d, e, len(regs))
        return True
    except Exception as erro:
        ate = v.pausa(erro).isoformat() if isinstance(erro, api.LimiteIILEX) else None
        motivo = type(erro).__name__
        if isinstance(erro, v.Irrecuperavel):
            motivo = str(erro)
        elif isinstance(erro, v.Inconsistente):
            motivo += " " + str(erro)
        rpc(sb, "erro", **args, motivo=motivo, ate=ate)
        print("::error::", d, e, motivo)
        raise


def main():
    if not all((api.url_supabase, api.token_supabase, api.user, api.senha)):
        raise ValueError("secrets")
    sb = api.create_client(api.url_supabase, api.token_supabase)
    if rpc(sb, "ping").get("versao") != 3:
        raise v.Inconsistente("versão")
    inicio = repetir(lambda: api.detectar_inicio_ocorrencia(sb))
    e = os.environ["ESCOPO"]
    modo = os.environ["MODO"]
    dia = os.getenv("DIA") or None
    if modo == "diario":
        dia = str(datetime.now(v.FUSO).date() - timedelta(days=1))
    elif modo != "recuperar":
        raise ValueError()
    f = Fonte()
    max_datas = 1 if dia else int(os.getenv("MAX_DATAS") or 3)
    max_min = int(os.getenv("MAX_MINUTOS") or 0)
    parar_chamadas = int(os.getenv("PARAR_APOS_CHAMADAS") or 22)
    toleradas = int(os.getenv("FALHAS_TOLERADAS") or 3) if os.getenv("RECUPERACAO_HISTORICA") == "sim" else 0
    falhas = 0
    inicio_execucao = time.monotonic()
    try:
        for _ in range(max_datas):
            if f.chamadas >= parar_chamadas:
                break
            if max_min and time.monotonic() - inicio_execucao > max_min * 60:
                print("Tempo máximo da rodada atingido")
                break
            try:
                if not tarefa(sb, f, dia, e, inicio):
                    break
            except (api.LimiteIILEX, api.ErroAutenticacao):
                raise
            except Exception:
                # Na recuperação histórica uma data com falha não impede as demais,
                # mas a rodada termina com erro para que a pendência fique visível.
                falhas += 1
                if falhas > toleradas:
                    raise
        if falhas:
            raise v.Inconsistente(f"{falhas} data(s) com falha")
    finally:
        f.s.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("::error::Falha", type(exc).__name__, str(getattr(exc, "code", ""))[:8])
        raise SystemExit(1)
