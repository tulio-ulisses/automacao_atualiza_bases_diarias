"""Atualiza os indicadores de esforço operacional após a coleta.

Usa somente SUPABASE_URL e SUPABASE_SERVICE_ROLE_KEY. Não consulta o iiLex.
Falha (código 1) quando o dia anterior não está calculado, quando há falha de
integridade ou quando uma data não pôde ser processada, para que uma carga
incompleta nunca seja tratada como sucesso.
"""

import os
import sys

import auditoria_iilex_diaria as api
from producao_iilex import repetir

SITUACOES_OK = {"CALCULADO", "CALCULADO_SEM_EVENTOS_DOS_CINCO"}


def rpc(sb, nome, **dados):
    return repetir(lambda: sb.rpc(nome, dados).execute().data)


def processar(sb, lote=5, rodadas=12):
    """Consome a fila até esvaziar. Cada chamada processa poucas datas."""
    erros = []
    total = 0
    for _ in range(rodadas):
        r = rpc(sb, "operacao_processar_fila", p_max=lote)
        itens = r.get("itens", [])
        total += len(itens)
        for i in itens:
            print("Indicador", i.get("dia") or i.get("data"), i.get("resultado"))
            if i.get("resultado") == "ERRO":
                erros.append(i.get("dia") or i.get("data"))
        if not itens or (not r.get("fila_restante") and r.get("processadas", 0) < lote):
            break
    return total, erros


def main():
    if not all((api.url_supabase, api.token_supabase)):
        raise ValueError("secrets")
    sb = api.create_client(api.url_supabase, api.token_supabase)
    total, erros = processar(sb)
    integridade = rpc(sb, "operacao_verificar_integridade")
    falhas = [x["verificacao"] for x in integridade if x["status"] == "FALHA"]
    resumo = rpc(sb, "operacao_resumo_monitor")
    print("Resumo", resumo)
    problemas = []
    if erros:
        problemas.append(f"{len(erros)} data(s) com erro no cálculo")
    if falhas:
        problemas.append("integridade: " + ", ".join(falhas))
    if resumo.get("situacao_ontem") not in SITUACOES_OK:
        problemas.append(f"dia anterior {resumo.get('situacao_ontem')}")
    if problemas:
        print("::error::" + "; ".join(problemas))
        return 1
    print("Indicadores atualizados:", total, "data(s) processada(s)")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print("::error::Falha", type(exc).__name__, str(getattr(exc, "code", ""))[:8])
        sys.exit(1)
