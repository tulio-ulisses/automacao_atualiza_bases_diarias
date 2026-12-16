import unittest
import uuid
from pathlib import Path
from tempfile import mkdtemp
from unittest.mock import Mock

import pgserver
import psycopg
from psycopg.types.json import Jsonb

import producao_iilex as p
from test_coleta_v2 import D, DDL, linhas


class Transporte(unittest.TestCase):
    def test_ambiguidade(self):
        with self.assertRaises(p.v.Inconsistente):
            p.resolver(
                ["a"], [{"id": "1", "nome": "a"}, {"id": "2", "nome": "A"}], "auxiliar"
            )

    def test_global_sem_filtro(self):
        f = Mock()
        f.consultar.return_value = (1, [{}])
        self.assertEqual(p.coletar(f, D, "geral", None), [{}])
        f.consultar.assert_called_once_with(D)

    def test_global_incompleto(self):
        f = Mock()
        f.consultar.return_value = (3, [{}])
        with self.assertRaises(p.v.Inconsistente):
            p.coletar(f, D, "geral", None)


class Producao(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pg = pgserver.get_server(Path(mkdtemp()))
        cls.c = psycopg.connect(cls.pg.get_uri(), autocommit=True)
        cls.addClassCleanup(cls.c.close)
        cls.c.execute(
            "create role anon;create role authenticated;create role service_role"
        )
        cls.c.execute(DDL)
        cls.c.execute(Path("auditoria_v2.sql").read_text())
        cls.c.execute(
            "insert into coleta_iilex.atores values ('a','operacional'),('b','auxiliar')"
        )

    def setUp(self):
        self.c.execute(
            "truncate coleta_iilex.cargas,coleta_iilex.fila,coleta_iilex.parciais,logs_auditoria_raw,logs_auditoria_cargas"
        )
        self.k = str(uuid.uuid4())

    def rpc(self, ac, e="geral", nomes="", dia=str(D)):
        payload = dict(
            acao=ac,
            escopo=e,
            dia=dia,
            chave=self.k,
            linhas=linhas(nomes),
            total=len(nomes),
        )
        return self.c.execute(
            "select public.jc_coleta_v3(%s)", (Jsonb(payload),)
        ).fetchone()[0]

    def count(self, t):
        return self.c.execute("select count(*) from " + t).fetchone()[0]

    def test_escopos(self):
        for e, nomes in [("operacional", "aa"), ("auxiliar", "b")]:
            self.rpc("reserva", e)
            self.rpc("publicar", e, nomes)
        self.assertEqual(self.count("logs_auditoria_raw"), 0)
        self.assertEqual(self.count("coleta_iilex.prontas"), 1)
        self.rpc("reserva")
        self.rpc("publicar", nomes="aabc")
        self.rpc("publicar", nomes="aabc")
        self.assertEqual(self.count("logs_auditoria_raw"), 4)
        self.assertTrue(self.rpc("reserva")["pular"])

    def test_rollback(self):
        self.rpc("reserva", "operacional")
        self.rpc("publicar", "operacional", "a")
        self.rpc("reserva")
        with self.assertRaises(psycopg.Error):
            self.rpc("publicar", nomes="bc")
        self.assertEqual(self.count("logs_auditoria_raw"), 0)
        self.assertEqual(self.count("logs_auditoria_cargas"), 0)

    def test_fila(self):
        r = self.rpc("reserva", dia=None)
        self.assertEqual(r, self.rpc("reserva", dia=None))
        self.rpc("erro", dia=r["dia"])
        self.k = str(uuid.uuid4())
        self.assertNotEqual(r, self.rpc("reserva", dia=None))

    def test_permissoes(self):
        for role in ["anon", "authenticated"]:
            self.assertFalse(
                self.c.execute(
                    "select has_function_privilege(%s,'public.jc_coleta_v3(jsonb)','execute')",
                    (role,),
                ).fetchone()[0]
            )
