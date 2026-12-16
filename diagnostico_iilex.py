"""Diagnóstico somente leitura do HTTP 500 do usuário "[Não informado]".

Lista apenas valores de filtros (ação/módulo) e totais por partição. Não grava
no Supabase e não imprime conteúdo de logs, nomes ou números de processo.
"""

import os
import re
from datetime import date

import auditoria_iilex_diaria as api
import coleta_v2 as v


def opcoes(html, campo):
    m = re.search(r'<select[^>]*(?:id|name)="%s"[^>]*>(.*?)</select>' % campo, html, re.S | re.I)
    if not m:
        return None
    return [x for x in re.findall(r'<option[^>]*value="([^"]*)"', m.group(1), re.I)]


def consulta(f, dia, usuario, limite, **filtros):
    payload = api.montar_payload(dia, [usuario], limite)
    payload = [(k, filtros.get(k, val)) if k in filtros else (k, val) for k, val in payload]

    def auditoria():
        r = f.s.post(api.URL_AUDITORIA, timeout=90, data=payload)
        if r.history:
            raise api.ErroAutenticacao()
        return api.interpretar_resposta(r)

    return f.pedir(auditoria)


def main():
    dia = date.fromisoformat(os.environ["DIA"])
    f = v.Fonte()
    f.agrupando = True  # 500 não é repetido: o diagnóstico mede, não insiste
    pagina = f.pedir(lambda: f.s.get(api.URL_PAGINA_AUDITORIA, timeout=60))
    html = pagina.text
    print("selects:", re.findall(r'<select[^>]*(?:id|name)="([^"]+)"', html, re.I))
    acoes = [x for x in os.getenv("ACOES", "").split("|") if x] or opcoes(html, "acao")
    modulos = opcoes(html, "modulo")
    print("acoes:", acoes if acoes is None else acoes[:40])
    print("modulos:", None if modulos is None else (len(modulos), modulos[:60]))
    usuario = {"id": "-", "nome": "[Não informado]"}
    for nome, valores in (("acao", acoes or []), ("modulo", modulos or [])):
        for valor in valores:
            if valor == "":
                continue
            try:
                total, amostra = consulta(f, dia, usuario, 1, **{nome: valor})
                print(f"{nome}={valor!r}: total={total} amostra={len(amostra)}", flush=True)
            except api.ErroHTTP500Temporario:
                print(f"{nome}={valor!r}: HTTP500", flush=True)
            except Exception as exc:
                print(f"{nome}={valor!r}: {type(exc).__name__}", flush=True)
                if isinstance(exc, (api.LimiteIILEX, api.ErroAutenticacao)):
                    raise
            if f.chamadas >= int(os.getenv("DIAG_MAX_CHAMADAS") or 60):
                return


if __name__ == "__main__":
    main()
