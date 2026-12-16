"""Coleta de uma data e um escopo por execução."""

import os
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import psycopg
import requests
from psycopg.types.json import Jsonb

import auditoria_iilex_diaria as api
from auditoria_operacional import (
    FUSO,
    coletar_escopo,
    interpretar_configuracao,
    normalizar,
    selecionar_usuarios,
)

ESCOPOS = ("operacional", "auxiliar", "geral")
REF = date(2026, 10, 7)


class Inconsistente(Exception):
    pass


class Irrecuperavel(Inconsistente):
    """Defeito do iiLex (HTTP 500 mesmo isolando o menor conjunto possível)."""


class ListaAusente(api.ErroServidorTemporario):
    pass


class Fonte:
    propagar = (api.LimiteIILEX, api.ErroAutenticacao)

    def __init__(self):
        self.s = api.criar_sessao_http()
        self.logada = False
        self.chamadas = 0
        self.limite_chamadas = int(os.getenv("IILEX_MAX_CHAMADAS") or 32)
        # Na coleta por grupos um 500 é determinístico (conjunto com registro
        # problemático): não repete, divide. A conferência dos totais continua valendo.
        self.agrupando = False

    def pedir(self, operacao):
        for tentativa in range(2):
            if self.chamadas >= self.limite_chamadas:
                raise Inconsistente("orçamento esgotado")
            if self.chamadas:
                time.sleep(120 if tentativa else 30)
            self.chamadas += 1
            etapa = "login"
            try:
                if not self.logada:
                    api.fazer_login(self.s)
                    self.logada = True
                etapa = operacao.__name__
                return operacao()
            except (
                requests.Timeout,
                requests.ConnectionError,
                api.ErroServidorTemporario,
            ) as exc:
                print(etapa, type(exc).__name__, self.chamadas)
                if tentativa or (
                    self.agrupando and isinstance(exc, api.ErroHTTP500Temporario)
                ):
                    raise
            except Exception as exc:
                print(etapa, type(exc).__name__, self.chamadas)
                raise

    def usuarios(self):
        def filtro():
            r = self.s.get(api.URL_PAGINA_AUDITORIA, timeout=60)
            api.validar_http(r)
            p = api.ParserUsuarios()
            p.feed(r.text)
            if p.usuarios:
                # A lista de usuários só existe na página autenticada. Um campo de
                # senha em outro ponto da página (ex.: troca de senha) não é logout.
                return p.usuarios
            if r.history or 'type="password"' in r.text.lower():
                raise api.ErroAutenticacao()
            raise ListaAusente()

        return self.pedir(filtro)

    def consultar(self, data_referencia, usuarios=None, limite=1000, descricao="", acao=""):
        payload = api.montar_payload(data_referencia, usuarios, limite)
        if acao:
            payload = [(k, acao) if k == "acao" else (k, x) for k, x in payload]

        def auditoria():
            r = self.s.post(
                api.URL_AUDITORIA,
                timeout=90,
                data=payload,
            )
            if r.history:
                raise api.ErroAutenticacao()
            return api.interpretar_resposta(r)

        return self.pedir(auditoria)


def nao_informado(fonte, dia, usuario):
    """Isola o identificador especial quando o limite máximo provoca HTTP 500.

    Consulta com limite 1 e depois com o limite exato. Só aceita contagem
    explícita e coerente; nunca presume zero a partir de falha."""
    n, amostra = fonte.consultar(dia, [usuario], 1)
    if n == 0 and not amostra:
        return []
    if not 0 < n < api.LIMITE_REQUISICAO or len(amostra) != 1:
        raise Inconsistente("nao informado")
    if n == 1:
        return amostra
    total, regs = fonte.consultar(dia, [usuario], n)
    if (
        total != n
        or len(regs) != n
        or api.canonicalizar(amostra[0]) not in set(map(api.canonicalizar, regs))
    ):
        raise Inconsistente("nao informado")
    return regs


def dividir(fonte, dia, usuarios, total=None):
    if len(usuarios) < 2:
        raise Inconsistente("limite individual")
    meio = len(usuarios) // 2
    a = geral(fonte, dia, usuarios[:meio], False)
    b = geral(fonte, dia, usuarios[meio:], False)
    if (total is not None and len(a) + len(b) != total) or set(
        map(api.canonicalizar, a)
    ).intersection(map(api.canonicalizar, b)):
        raise Inconsistente("partições")
    return a + b


def particao_acao(fonte, dia, usuario, acao):
    """Registros de um usuário para uma ação exata (o filtro de ação é exato)."""
    try:
        total, regs = fonte.consultar(dia, [usuario], 1000, acao=acao)
        if total >= api.LIMITE_REQUISICAO or len(regs) != total:
            raise Inconsistente("particao por acao")
        return regs
    except api.ErroHTTP500Temporario:
        total, amostra = fonte.consultar(dia, [usuario], 1, acao=acao)
        if total == 0 and not amostra:
            return []
        if not 0 < total < api.LIMITE_REQUISICAO or len(amostra) != 1:
            raise Inconsistente("particao por acao")
        if total == 1:
            return amostra
        t2, regs = fonte.consultar(dia, [usuario], total, acao=acao)
        if t2 != total or len(regs) != total or api.canonicalizar(amostra[0]) not in set(map(api.canonicalizar, regs)):
            raise Inconsistente("particao por acao")
        return regs


def nao_informado_esperado(fonte, dia, usuario, esperado, acoes):
    """Registros de "[Não informado]" cujo total é conhecido por diferença: total
    global menos o que os demais usuários somam. Se o iiLex responder 500 mesmo com
    limite 1, coleta por ação exata e só aceita se a soma fechar com o esperado."""
    try:
        regs = nao_informado(fonte, dia, usuario)
        if len(regs) != esperado:
            raise Inconsistente("nao informado difere do esperado")
        return regs
    except api.ErroHTTP500Temporario:
        pass
    regs, vistos, falhas = [], set(), []
    for i, acao in enumerate(acoes):
        try:
            particao = particao_acao(fonte, dia, usuario, acao)
        except api.ErroHTTP500Temporario:
            # Partição que responde 500 não impede as demais: se a soma das outras
            # fechar com o total esperado, ela não tinha registros (partições são
            # disjuntas porque o filtro é exato); se não fechar, a data é irrecuperável.
            print(f"DIAGNOSTICO 500: acao #{i} falhou mesmo com limite 1 em {dia}", flush=True)
            falhas.append(i)
            continue
        for r in particao:
            c = api.canonicalizar(r)
            if c in vistos:
                raise Inconsistente("particoes por acao se sobrepoem")
            vistos.add(c)
            regs.append(r)
        if len(regs) > esperado:
            raise Inconsistente("nao informado excede o esperado")
        if len(regs) == esperado:
            return regs
    if falhas:
        raise Irrecuperavel(
            f"IRRECUPERAVEL sem_nome acoes_500={falhas[:6]} coletados={len(regs)} esperado={esperado}"
        )
    raise Inconsistente("nao informado por acao nao fecha o total")


def geral(fonte, dia, usuarios, raiz=True):
    """Só aceita divisão reconciliada com o total global sem filtro.

    HTTP 500 persistente em um grupo (sem total do pai) divide o grupo; cada
    folha precisa conferir seu próprio total e o chamador confere o total
    global. Um usuário isolado com falha só é aceito para [Não informado]."""
    try:
        total, regs = fonte.consultar(dia, None if raiz else usuarios)
    except api.ErroHTTP500Temporario:
        if raiz:
            raise
        if len(usuarios) == 1:
            # Mesmo recurso do usuário sem nome: total com limite 1 e depois limite
            # exato, com conferência. Nunca assume zero quando o iiLex falha.
            try:
                return nao_informado(fonte, dia, usuarios[0])
            except api.ErroHTTP500Temporario:
                # Só o identificador interno do cadastro; sem nome, sem conteúdo.
                print(f"DIAGNOSTICO 500: usuario id={usuarios[0]['id']} falhou isolado em {dia}", flush=True)
                raise
        return dividir(fonte, dia, usuarios)
    if total <= 1000:
        if len(regs) != total:
            raise Inconsistente("contagem")
        return regs
    return dividir(fonte, dia, usuarios, total)


def configuracao():
    op = interpretar_configuracao(os.environ["IILEX_OPERACAO_USUARIOS"])
    aux = interpretar_configuracao(os.environ["IILEX_AUXILIARES"], None)
    if op.keys() & aux.keys() or aliases(op) & aliases(aux):
        raise Inconsistente("sobreposição")
    return {"operacional": op, "auxiliar": aux}


def aliases(grupo):
    return set().union(*grupo.values())


def extrair(fonte, dia, escopo, grupos):
    usuarios = fonte.usuarios()
    if escopo == "geral":
        if len({u["id"] for u in usuarios}) != len(usuarios):
            raise Inconsistente("filtro duplicado")
        regs = geral(fonte, dia, usuarios)
        filtro = None
    else:
        grupo = grupos[escopo]
        filtro = selecionar_usuarios(usuarios, grupo)
        for u in filtro:
            if normalizar(u["nome"]) not in grupo[str(u["id"])]:
                raise Inconsistente("nome do filtro")
        resultado = coletar_escopo(fonte, dia, usuarios, grupo, api.construir_linha)
        if not resultado.completa:
            print(
                "Partição pendente", next(p.erro for p in resultado.particoes if p.erro)
            )
        regs = resultado.registros
    if not regs:
        n, amostra = fonte.consultar(REF, filtro, 1)
        if n <= 0 or len(amostra) != 1:
            raise Inconsistente("zero sem prova temporal")
        api.construir_linha(amostra[0], REF, "teste")
    return regs


def banco(fn):
    for i in range(3):
        try:
            with psycopg.connect(
                os.environ["IILEX_DATABASE_URL"],
                connect_timeout=10,
                prepare_threshold=None,
            ) as c:
                c.execute("set local lock_timeout='4s'")
                c.execute("set local statement_timeout='40s'")
                c.execute("set local timezone='America/Recife'")
                return fn(c)
        except psycopg.Error as exc:
            code = exc.sqlstate or ""
            if i == 2 or not (
                code in ("55P03", "57014", "40001", "40P01", "57P01")
                or code.startswith("08")
                or (not code and isinstance(exc, psycopg.OperationalError))
            ):
                raise
            print("Retentativa PostgreSQL", code or "conexao", i + 1)
            time.sleep(5 * (i + 1))


def pausa(exc):
    valor = str(exc)
    agora = datetime.now(timezone.utc)
    minimo = agora + timedelta(hours=1)
    try:
        ate = (
            agora + timedelta(seconds=int(valor))
            if valor.isdecimal()
            else parsedate_to_datetime(valor)
        )
        return max(minimo, ate)
    except (TypeError, ValueError, OverflowError):
        return minimo


def reservar(c, dia, escopo, chave):
    c.execute("select pg_advisory_xact_lock(731902)")
    if c.execute("select 1 from coleta_iilex.pausa where ate>now()").fetchone():
        raise Inconsistente("pausa iiLex")
    anterior = c.execute(
        "select estado,tentativa,atualizado>now()-interval '50 minutes' "
        "from coleta_iilex.cargas where dia=%s and escopo=%s",
        (dia, escopo),
    ).fetchone()
    if anterior and anterior[0] == "concluido":
        return False
    if (
        anterior
        and anterior[0] == "executando"
        and anterior[2]
        and anterior[1] != chave
    ):
        raise Inconsistente("reserva ocupada")
    c.execute(
        """insert into coleta_iilex.cargas(dia,escopo,estado,tentativa)
                 values (%s,%s,'executando',%s) on conflict(dia,escopo) do update
                 set estado='executando',tentativa=excluded.tentativa,atualizado=now(),erro=null""",
        (dia, escopo, chave),
    )
    return True


def origem(c):
    rows = c.execute(
        "select hash_log,payload_raw from public.logs_auditoria_raw where data_referencia=%s",
        (REF,),
    ).fetchall()
    for inicio in (0, 1):
        hashes = [
            r["hash_log"]
            for r in api.linhas_do_iilex([p for _, p in rows], REF, inicio)
        ]
        if rows and sorted(hashes) == sorted(h for h, _ in rows):
            return inicio
    raise Inconsistente("referência de hash")


def publicar(c, dia, escopo, chave, linhas, grupos):
    c.execute("select pg_advisory_xact_lock(731902)")
    atual = c.execute(
        "select estado,tentativa,atualizado from coleta_iilex.cargas where dia=%s and escopo=%s for update",
        (dia, escopo),
    ).fetchone()
    if atual and atual[:2] == ("concluido", chave):
        return
    if not atual or atual[:2] != ("executando", chave):
        raise Inconsistente("reserva obsoleta")
    esperados = {r["hash_log"]: r["payload_raw"] for r in linhas}
    if len(esperados) != len(linhas):
        raise Inconsistente("hash repetido")
    colunas = (
        "hash_log",
        "data_referencia",
        "id_original",
        "idregistro",
        "idmodulo",
        "idtabela",
        "data_evento",
        "usuario",
        "acao",
        "modulo",
        "dados",
        "payload_raw",
        "carregado_em",
    )
    with c.cursor() as cur:
        for i in range(0, len(linhas), 200):
            cur.executemany(
                "insert into public.logs_auditoria_raw ("
                + ",".join(colunas)
                + ") values ("
                + ",".join(["%s"] * len(colunas))
                + ") on conflict(hash_log) do nothing",
                [
                    tuple(Jsonb(r[k]) if k == "payload_raw" else r[k] for k in colunas)
                    for r in linhas[i : i + 200]
                ],
            )
    rows = c.execute(
        "select hash_log,payload_raw,usuario from public.logs_auditoria_raw where data_referencia=%s",
        (dia,),
    ).fetchall()
    manifestos = dict(
        c.execute(
            "select escopo,hashes from coleta_iilex.cargas where dia=%s and estado='concluido'",
            (dia,),
        ).fetchall()
    )
    manifestos[escopo] = sorted(esperados)
    for nome, hashes in manifestos.items():
        nomes = aliases(grupos[nome]) if nome != "geral" else None
        encontrados = sorted(
            h for h, p, u in rows if nomes is None or normalizar(u or "") in nomes
        )
        if encontrados != hashes:
            raise Inconsistente("conjunto divergente")
    if any(p != esperados[h] for h, p, u in rows if h in esperados):
        raise Inconsistente("conteúdo divergente")
    c.execute(
        """update coleta_iilex.cargas set estado='concluido',hashes=%s,atualizado=now()
                 where dia=%s and escopo=%s""",
        (sorted(esperados), dia, escopo),
    )
    if escopo == "geral":
        c.execute(
            """insert into public.logs_auditoria_cargas
        (data_referencia,status,total_informado,total_coletado,limite_consulta,mensagem,
         iniciado_em,concluido_em,atualizado_em,carregado_em)
        values (%s,'concluido',%s,%s,1000,'v2 conferida',%s,now(),now(),now())
        on conflict(data_referencia) do update set status='concluido',total_informado=excluded.total_informado,
        total_coletado=excluded.total_coletado,mensagem=excluded.mensagem,iniciado_em=excluded.iniciado_em,
        concluido_em=now(),atualizado_em=now(),carregado_em=now()""",
            (dia, len(linhas), len(linhas), atual[2]),
        )
    elif {"operacional", "auxiliar"} <= manifestos.keys():
        c.execute(
            "insert into coleta_iilex.fila(dia,versao) values (%s,%s) on conflict do nothing",
            (dia, chave),
        )


def pendente(c, inicio, ontem, escopo):
    return c.execute(
        """select d::date from generate_series(%s::date,%s::date,interval '1 day') d
    left join coleta_iilex.cargas t on t.dia=d::date and t.escopo=%s
    left join public.logs_auditoria_cargas g on g.data_referencia=d::date
    where (t.estado is null or t.estado='erro' or
           (t.estado='executando' and t.atualizado<now()-interval '50 minutes'))
    and (%s!='geral' or g.status is distinct from 'concluido')
    order by coalesce(t.atualizado,d),d limit 1""",
        (inicio, ontem, escopo, escopo),
    ).fetchone()


def executar():
    escopo = os.environ["ESCOPO"]
    if escopo not in ESCOPOS or not api.user or not api.senha:
        raise ValueError()
    grupos = configuracao()
    ontem = datetime.now(FUSO).date() - timedelta(days=1)
    dia = ontem
    if os.environ["MODO"] == "recuperar":
        if os.getenv("DIA"):
            dia = date.fromisoformat(os.environ["DIA"])
        else:
            inicio = date.fromisoformat(os.environ["INICIO_RECUPERACAO"])
            if inicio > ontem:
                raise ValueError()
            alvo = banco(lambda c: pendente(c, inicio, ontem, escopo))
            if not alvo:
                print("Sem pendências", escopo)
                return
            dia = alvo[0]
    if dia > ontem:
        raise ValueError()
    print(dia, escopo)
    chave = uuid.uuid4()
    if not banco(lambda c: reservar(c, dia, escopo, chave)):
        print("Já concluída")
        return
    try:
        inicio = banco(origem)
        fonte = Fonte()
        try:
            regs = extrair(fonte, dia, escopo, grupos)
        finally:
            fonte.s.close()
        linhas = api.linhas_do_iilex(regs, dia, inicio)
        banco(lambda c: publicar(c, dia, escopo, chave, linhas, grupos))
        print("Concluída", dia, escopo, len(linhas))
    except Exception as exc:
        if isinstance(exc, api.LimiteIILEX):
            ate = pausa(exc)
            banco(
                lambda c: c.execute(
                    """insert into coleta_iilex.pausa values(true,%s)
                on conflict(id) do update set ate=greatest(coleta_iilex.pausa.ate,excluded.ate)""",
                    (ate,),
                )
            )
        motivo = type(exc).__name__
        if isinstance(exc, Inconsistente):
            motivo += " " + str(exc)
        print("::error::", dia, escopo, motivo)
        banco(
            lambda c: c.execute(
                """update coleta_iilex.cargas set estado='erro',erro=%s,atualizado=now()
             where dia=%s and escopo=%s and tentativa=%s and estado='executando'""",
                (motivo, dia, escopo, chave),
            )
        )
        raise


if __name__ == "__main__":
    try:
        executar()
    except Exception as exc:
        print("::error::Falha", type(exc).__name__, getattr(exc, "sqlstate", ""))
        raise SystemExit(1)
