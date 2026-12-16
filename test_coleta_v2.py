import os
import tempfile
import unittest
import uuid
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import pgserver
import psycopg
import requests

import coleta_v2 as v

D = date(2026, 12, 15)
G = {"operacional": {"1": {"a"}}, "auxiliar": {"2": {"b"}}}
DDL = """create table public.logs_auditoria_raw(hash_log text primary key,data_referencia date,id_original text,
idregistro bigint,idmodulo bigint,idtabela bigint,data_evento timestamp,usuario text,acao text,modulo text,
dados text,payload_raw jsonb,carregado_em timestamptz);
create table public.logs_auditoria_cargas(data_referencia date primary key,status text,total_informado int,
total_coletado int,limite_consulta int,mensagem text,iniciado_em timestamptz,concluido_em timestamptz,
atualizado_em timestamptz,carregado_em timestamptz);"""


def linhas(nomes, dia=D):
    return v.api.linhas_do_iilex(
        [{"usuario": n, "data": str(dia) + " 10:00:00"} for n in nomes], dia, 1
    )


class Transporte(unittest.TestCase):
    def setUp(self):
        self.f = v.Fonte()
        self.addCleanup(self.f.s.close)
        self.login = patch.object(v.api, "fazer_login").start()
        self.pausa = patch.object(v.time, "sleep").start()
        self.addCleanup(patch.stopall)
        self.r = Mock(status_code=200, headers={}, history=[])
        self.r.json.return_value = {"total": 0, "resultados": []}
        self.f.s.post = Mock(return_value=self.r)

    def test_sessao(self):
        self.f.consultar(D)
        self.f.consultar(D)
        self.login.assert_called_once()
        self.pausa.assert_called_once_with(30)

    def test_desconexao(self):
        self.f.s.post.side_effect = [requests.ConnectionError(), self.r]
        self.assertEqual(self.f.consultar(D), (0, []))
        self.pausa.assert_called_once_with(120)

    def test_logout(self):
        self.r.json.return_value = {"autenticado": False}
        with self.assertRaises(v.api.ErroAutenticacao):
            self.f.consultar(D)
        self.f.s.post.assert_called_once()

    def test_pausa_particao(self):
        self.r.status_code = 429
        self.r.headers = {"Retry-After": "7200"}
        with self.assertRaises(v.api.LimiteIILEX) as resultado:
            v.coletar_escopo(
                self.f, D, [{"id": "1"}], G["operacional"], v.api.construir_linha
            )
        self.assertGreater(
            (
                v.pausa(resultado.exception) - v.datetime.now(v.timezone.utc)
            ).total_seconds(),
            7190,
        )
        self.f.s.post.assert_called_once()

    def test_limite(self):
        for status in (401, 403, 429):
            self.r.status_code = status
            with self.assertRaises((v.api.ErroServidor, v.api.ErroAutenticacao)):
                self.f.consultar(D)
        self.assertEqual(self.f.chamadas, 3)

    def test_500(self):
        self.r.status_code = 500
        with self.assertRaises(v.api.ErroServidorTemporario):
            self.f.consultar(D, [{"id": "-"}])
        self.assertEqual(self.f.chamadas, 2)

    def test_filtro(self):
        self.r.text = ""
        self.f.s.get = Mock(return_value=self.r)
        with self.assertRaises(v.ListaAusente):
            self.f.usuarios()
        self.assertEqual(self.f.chamadas, 2)

    def test_divergencias(self):
        for n in (1, 1001):
            self.r.json.return_value = {"total": n, "resultados": []}
            with self.assertRaises(v.Inconsistente):
                v.geral(self.f, D, [{"id": "-"}])

    def test_data(self):
        with self.assertRaises(ValueError):
            v.api.construir_linha({"data": "2026-12-16"}, D, "x")

    def test_transitorios(self):
        with (
            patch.dict(os.environ, IILEX_DATABASE_URL="teste"),
            patch.object(psycopg, "connect") as connect,
        ):
            for erro in (
                psycopg.errors.LockNotAvailable,
                psycopg.errors.QueryCanceled,
                psycopg.errors.SerializationFailure,
                psycopg.errors.DeadlockDetected,
            ):
                connect.side_effect = [erro(), erro(), MagicMock()]
                self.assertEqual(v.banco(lambda c: 1), 1)
            connect.side_effect = psycopg.errors.InsufficientPrivilege()
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                v.banco(lambda c: 1)
            self.assertEqual(connect.call_count, 13)


class Integracao(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = pgserver.get_server(Path(tempfile.mkdtemp()))
        cls.c = psycopg.connect(cls.p.get_uri(), autocommit=True)
        cls.c.execute("create role anon;create role authenticated;create role service_role")
        cls.c.execute(DDL)
        cls.c.execute(Path("auditoria_v2.sql").read_text())
        cls.addClassCleanup(cls.c.close)

    def setUp(self):
        self.c.execute(
            "truncate coleta_iilex.cargas,coleta_iilex.fila,logs_auditoria_raw,logs_auditoria_cargas"
        )

    def gravar(self, escopo, nomes):
        chave = uuid.uuid4()
        v.reservar(self.c, D, escopo, chave)
        with self.c.transaction():
            v.publicar(self.c, D, escopo, chave, linhas(nomes), G)
        v.publicar(self.c, D, escopo, chave, linhas(nomes), G)

    def count(self, tabela):
        return self.c.execute("select count(*) from " + tabela).fetchone()[0]

    def test_idempotencia(self):
        self.gravar("operacional", "aa")
        self.assertEqual(self.count("coleta_iilex.prontas"), 0)
        self.gravar("auxiliar", "b")
        self.assertEqual(self.count("coleta_iilex.prontas"), 1)
        self.assertEqual(self.count("logs_auditoria_cargas"), 0)
        self.gravar("geral", "aabc")
        self.assertEqual(self.count("logs_auditoria_raw"), 4)
        self.assertEqual(self.count("logs_auditoria_cargas"), 1)
        self.assertEqual(self.count("coleta_iilex.prontas"), 1)

    def test_rollback(self):
        self.gravar("operacional", "a")
        with self.assertRaises(v.Inconsistente):
            self.gravar("geral", "bc")
        self.assertEqual(self.count("logs_auditoria_raw"), 1)
        self.assertEqual(self.count("logs_auditoria_cargas"), 0)

    def test_fila(self):
        v.reservar(self.c, D, "auxiliar", uuid.uuid4())
        self.assertIsNone(v.pendente(self.c, D, D, "auxiliar"))
        self.c.execute(
            "update coleta_iilex.cargas set atualizado=now()-interval '1 hour'"
        )
        self.assertEqual(v.pendente(self.c, D, D, "auxiliar"), (D,))
        with self.assertRaises(v.Inconsistente):
            v.publicar(self.c, D, "auxiliar", uuid.uuid4(), [], G)
