import os
import unittest
from datetime import date
from unittest.mock import Mock, patch

import auditoria_iilex_diaria as api
import coleta_v2 as v
import indicadores_iilex as ind
import producao_iilex as p

D = date(2026, 12, 15)


def reg(i, user="x"):
    return {"id": i, "usuario": user, "data": "2026-12-15 10:00:00"}


def usuarios(n, especial=True):
    lista = [{"id": str(i), "nome": f"u{i}"} for i in range(1, n + 1)]
    return ([{"id": "-", "nome": "[Não informado]"}] if especial else []) + lista


class Fallback500(unittest.TestCase):
    def fonte(self, respostas):
        f = Mock()
        f.consultar.side_effect = respostas
        return f

    def test_nao_informado_limite_exato(self):
        u = {"id": "-", "nome": "[Não informado]"}
        regs = [reg(1, ""), reg(2, ""), reg(3, "")]
        f = self.fonte([(3, regs[:1]), (3, regs)])
        self.assertEqual(v.nao_informado(f, D, u), regs)
        self.assertEqual(f.consultar.call_args_list[1].args, (D, [u], 3))

    def test_nao_informado_contagem_incoerente(self):
        u = {"id": "-", "nome": "[Não informado]"}
        f = self.fonte([(3, [reg(1, "")]), (3, [reg(1, "")])])
        with self.assertRaises(v.Inconsistente):
            v.nao_informado(f, D, u)

    def test_nao_informado_acima_do_limite_nao_e_aceito(self):
        u = {"id": "-", "nome": "[Não informado]"}
        f = self.fonte([(1500, [reg(1, "")])])
        with self.assertRaises(v.Inconsistente):
            v.nao_informado(f, D, u)

    def test_geral_divide_em_500_e_isola_especial(self):
        us = usuarios(1)  # "-" e "1"
        f = self.fonte(
            [
                api.ErroHTTP500Temporario(),  # grupo [-,1]
                api.ErroHTTP500Temporario(),  # "-" isolado
                (1, [reg(1, "")]),  # limite 1 do "-"
                (1, [reg(2, "u1")]),  # "1"
            ]
        )
        regs = v.geral(f, D, us, False)
        self.assertEqual(len(regs), 2)

    def test_500_em_usuario_comum_usa_limite_exato_e_confere(self):
        regs = [reg(1, "u7"), reg(2, "u7")]
        f = self.fonte([api.ErroHTTP500Temporario(), (2, regs[:1]), (2, regs)])
        self.assertEqual(v.geral(f, D, [{"id": "7", "nome": "u7"}], False), regs)

    def test_500_em_usuario_comum_nunca_vira_zero(self):
        f = self.fonte([api.ErroHTTP500Temporario(), api.ErroHTTP500Temporario()])
        with self.assertRaises(api.ErroHTTP500Temporario):
            v.geral(f, D, [{"id": "7", "nome": "u7"}], False)

    def test_500_na_raiz_continua_pendente(self):
        f = self.fonte([api.ErroHTTP500Temporario()])
        with self.assertRaises(api.ErroHTTP500Temporario):
            v.geral(f, D, usuarios(3))

    def test_particoes_acima_do_limite_conferem_total(self):
        us = usuarios(1, especial=False) + [{"id": "2", "nome": "u2"}]
        f = self.fonte([(1200, [reg(0)] * 1000), (600, [reg(i) for i in range(600)]), (600, [reg(i + 1000) for i in range(600)])])
        self.assertEqual(len(v.geral(f, D, us, False)), 1200)
        f = self.fonte([(1200, [reg(0)] * 1000), (600, [reg(i) for i in range(600)]), (500, [reg(i + 1000) for i in range(500)])])
        with self.assertRaises(v.Inconsistente):
            v.geral(f, D, us, False)


class ListaDeUsuarios(unittest.TestCase):
    def fonte(self, texto, historico=()):
        with patch.object(v.time, "sleep"):
            f = v.Fonte()
        f.logada = True
        f.s = Mock()
        f.s.get.return_value = Mock(status_code=200, headers={}, history=list(historico), text=texto)
        return f

    PAGINA = (
        '<form><input type="password" name="nova"></form>'
        '<select id="idusuario"><option value="-">[Não informado]</option>'
        '<option value="7">Fulano</option></select>'
    )

    def test_campo_de_senha_com_lista_presente_nao_e_logout(self):
        with patch.object(v.time, "sleep"):
            usuarios = self.fonte(self.PAGINA).usuarios()
        self.assertEqual([u["id"] for u in usuarios], ["-", "7"])

    def test_pagina_de_login_continua_falhando(self):
        f = self.fonte('<input type="password" name="senha">')
        with patch.object(v.time, "sleep"), self.assertRaises(api.ErroAutenticacao):
            f.usuarios()

    def test_redirecionamento_sem_lista_continua_falhando(self):
        f = self.fonte("<html></html>", historico=[Mock()])
        with patch.object(v.time, "sleep"), self.assertRaises(api.ErroAutenticacao):
            f.usuarios()


class ZeroEmDiaUtil(unittest.TestCase):
    def test_zero_plausivel(self):
        self.assertFalse(p.zero_plausivel(date(2026, 3, 10)))  # terça
        self.assertTrue(p.zero_plausivel(date(2026, 3, 14)))  # sábado
        self.assertTrue(p.zero_plausivel(date(2026, 9, 7)))  # feriado
        with patch.dict(os.environ, {"ZERO_CONFIRMADO": "2026-03-10"}):
            self.assertTrue(p.zero_plausivel(date(2026, 3, 10)))

    def test_coleta_zero_em_dia_util_exige_confirmacao(self):
        f = Mock()
        f.consultar.return_value = (0, [])
        with self.assertRaises(v.Inconsistente):
            p.coletar(f, date(2026, 3, 10), "geral", None)
        f.consultar.assert_called_once()


class GlobalCom500(unittest.TestCase):
    def test_500_global_usa_limite_exato(self):
        regs = [reg(i) for i in range(3)]
        f = Mock()
        f.consultar.side_effect = [api.ErroHTTP500Temporario(), (3, regs[:1]), (3, regs)]
        self.assertEqual(p.total_global(f, D), (3, regs, False))
        self.assertEqual(f.consultar.call_args_list[2].args, (D, None, 3))

    def test_500_global_total_divergente(self):
        f = Mock()
        f.consultar.side_effect = [api.ErroHTTP500Temporario(), (3, [reg(0)]), (4, [reg(0)] * 4)]
        with self.assertRaises(v.Inconsistente):
            p.total_global(f, D)

    def test_500_global_acima_do_limite_segue_para_grupos(self):
        f = Mock()
        f.consultar.side_effect = [api.ErroHTTP500Temporario(), (1500, [reg(0)])]
        self.assertEqual(p.total_global(f, D)[0::2], (1500, True))

    def test_500_tambem_no_limite_exato_segue_para_grupos(self):
        f = Mock()
        f.consultar.side_effect = [api.ErroHTTP500Temporario(), (300, [reg(0)]), api.ErroHTTP500Temporario()]
        self.assertEqual(p.total_global(f, D)[0::2], (300, True))

    def test_sem_500_nao_muda(self):
        f = Mock()
        f.consultar.return_value = (2, [reg(0), reg(1)])
        self.assertEqual(p.total_global(f, D)[0::2], (2, False))
        f.consultar.assert_called_once_with(D)

    def _seq(self, itens):
        it = iter(itens)

        def resp(*a, **k):
            r = next(it)
            if isinstance(r, Exception):
                raise r
            return r

        return resp

    def test_coleta_agrupa_e_confere_total_global(self):
        e = api.ErroHTTP500Temporario()
        todos = [reg(1, ""), reg(2, "u1"), reg(3, "u2")]
        f = Mock()
        f.usuarios.return_value = usuarios(2)
        f.consultar.side_effect = self._seq(
            [e, (3, todos[:1]), e, (2, todos[1:]), (1, todos[:1])]
        )
        self.assertEqual(len(p.coletar(f, D, "geral", None)), 3)

    def test_coleta_agrupada_com_total_diferente_falha(self):
        e = api.ErroHTTP500Temporario()
        f = Mock()
        f.usuarios.return_value = usuarios(1)
        f.consultar.side_effect = self._seq(
            [e, (5, [reg(1, "")]), e, (1, [reg(2, "u1")]), (1, [reg(1, "")])]
        )
        with self.assertRaises(v.Inconsistente):
            p.coletar(f, D, "geral", None)


class SemRepeticaoEmGrupos(unittest.TestCase):
    def test_500_em_grupos_nao_repete(self):
        with patch.object(v.time, "sleep") as dormir:
            f = v.Fonte()
            f.logada = True
            f.agrupando = True
            op = Mock(side_effect=api.ErroHTTP500Temporario(), __name__="op")
            with self.assertRaises(api.ErroHTTP500Temporario):
                f.pedir(op)
        self.assertEqual(op.call_count, 1)
        self.assertFalse(any(c.args == (120,) for c in dormir.call_args_list))

    def test_500_fora_de_grupos_repete_uma_vez(self):
        with patch.object(v.time, "sleep"):
            f = v.Fonte()
            f.logada = True
            op = Mock(side_effect=api.ErroHTTP500Temporario(), __name__="op")
            with self.assertRaises(api.ErroHTTP500Temporario):
                f.pedir(op)
        self.assertEqual(op.call_count, 2)


class NaoInformadoPorAcao(unittest.TestCase):
    U = {"id": "-", "nome": "[Não informado]"}

    def resp(self, itens):
        it = iter(itens)

        def f(*a, **k):
            r = next(it)
            if isinstance(r, Exception):
                raise r
            return r

        m = Mock()
        m.consultar.side_effect = f
        return m

    def test_fecha_pelo_total_esperado(self):
        e = api.ErroHTTP500Temporario()
        f = self.resp([e, e, (0, []), (2, [reg(1, ""), reg(2, "")]), ])
        # 1) "-" limite 1000 -> 500 ; 2) limite 1 -> 500 ; ações: A=0, B=2
        regs = v.nao_informado_esperado(f, D, self.U, 2, ["A", "B", "C"])
        self.assertEqual(len(regs), 2)
        self.assertEqual(f.consultar.call_count, 4)  # para ao fechar o esperado

    def test_nao_fecha_o_total(self):
        e = api.ErroHTTP500Temporario()
        f = self.resp([e, e, (1, [reg(1, "")]), (0, [])])
        with self.assertRaises(v.Inconsistente):
            v.nao_informado_esperado(f, D, self.U, 5, ["A", "B"])

    def test_particao_defeituosa_nao_vira_zero(self):
        e = api.ErroHTTP500Temporario()
        f = self.resp([e, e, e, e])  # "-" 500, 500; ação A 500, 500
        with self.assertRaises(v.Irrecuperavel):
            v.nao_informado_esperado(f, D, self.U, 3, ["A"])

    def test_particao_com_500_e_ignorada_se_a_soma_fecha(self):
        e = api.ErroHTTP500Temporario()
        # "-" 500,500; A: 500,500 (falha); B: (1) ; C: (1) -> fecha em 2
        f = self.resp([e, e, e, e, (1, [reg(1, "")]), (1, [reg(2, "")])])
        regs = v.nao_informado_esperado(f, D, self.U, 2, ["A", "B", "C"])
        self.assertEqual(len(regs), 2)

    def test_particao_com_500_e_soma_nao_fecha_e_irrecuperavel(self):
        e = api.ErroHTTP500Temporario()
        f = self.resp([e, e, (1, [reg(1, "")]), e, e])
        with self.assertRaises(v.Irrecuperavel) as c:
            v.nao_informado_esperado(f, D, self.U, 4, ["A", "B"])
        self.assertIn("IRRECUPERAVEL sem_nome acoes_500=[1] coletados=1 esperado=4", str(c.exception))

    def test_particoes_sobrepostas_falham(self):
        e = api.ErroHTTP500Temporario()
        f = self.resp([e, e, (1, [reg(1, "")]), (1, [reg(1, "")])])
        with self.assertRaises(v.Inconsistente):
            v.nao_informado_esperado(f, D, self.U, 2, ["A", "B"])

    def test_sem_500_usa_consulta_normal(self):
        regs = [reg(1, ""), reg(2, "")]
        f = self.resp([(2, regs[:1]), (2, regs)])
        self.assertEqual(v.nao_informado_esperado(f, D, self.U, 2, ["A"]), regs)

    def test_coleta_separa_nao_informado_e_confere_global(self):
        us = usuarios(1)  # "-" e "1"
        e = api.ErroHTTP500Temporario()
        f = self.resp(
            [
                e, (3, [reg(0)]), e,  # global: 500, limite 1, limite exato 500
                (2, [reg(2, "u1"), reg(3, "u1")]),  # demais usuários
                e, e,  # "-" 1000 e limite 1: 500
                (1, [reg(1, "")]),  # ação A
            ]
        )
        f.usuarios = Mock(return_value=us)
        regs = p.coletar(f, D, "geral", None)
        self.assertEqual(len(regs), 3)

    def test_acoes_conhecidas_carregam(self):
        a = p.acoes_conhecidas()
        self.assertGreater(len(a), 30)
        self.assertIn("Inclusão de histórico via publicação automática", a)


class Janela(unittest.TestCase):
    def test_janelas_nao_se_misturam(self):
        with patch.dict(os.environ, {"JANELA_RECENTE_DIAS": "14"}, clear=False):
            os.environ.pop("RECUPERACAO_HISTORICA", None)
            self.assertEqual(list(p.janela()), ["janela_ini"])
            os.environ["RECUPERACAO_HISTORICA"] = "sim"
            self.assertEqual(list(p.janela()), ["janela_fim"])


class Indicadores(unittest.TestCase):
    def sb(self, filas, integridade, resumo):
        sb = Mock()
        chamadas = {"operacao_processar_fila": list(filas)}

        def rpc(nome, dados):
            m = Mock()
            if nome == "operacao_processar_fila":
                m.execute.return_value.data = chamadas[nome].pop(0)
            elif nome == "operacao_verificar_integridade":
                m.execute.return_value.data = integridade
            else:
                m.execute.return_value.data = resumo
            return m

        sb.rpc.side_effect = rpc
        return sb

    def test_processa_fila_ate_esvaziar(self):
        sb = self.sb(
            [
                {"itens": [{"dia": "2026-12-15", "resultado": "CALCULADO"}] * 5, "processadas": 5, "fila_restante": 2},
                {"itens": [{"dia": "2026-12-14", "resultado": "CALCULADO"}], "processadas": 1, "fila_restante": 0},
            ],
            [],
            {},
        )
        total, erros = ind.processar(sb)
        self.assertEqual((total, erros), (6, []))

    def test_erro_de_calculo_e_registrado(self):
        sb = self.sb([{"itens": [{"dia": "2026-12-15", "resultado": "ERRO"}], "processadas": 1, "fila_restante": 0}], [], {})
        self.assertEqual(ind.processar(sb)[1], ["2026-12-15"])

    def test_falha_se_dia_anterior_nao_calculado(self):
        sb = self.sb(
            [{"itens": [], "processadas": 0, "fila_restante": 0}],
            [{"verificacao": "x", "status": "OK"}],
            {"situacao_ontem": "ERRO_DE_COLETA"},
        )
        with patch.object(api, "url_supabase", "u"), patch.object(api, "token_supabase", "t"), patch.object(
            api, "create_client", return_value=sb
        ):
            self.assertEqual(ind.main(), 1)

    def test_sucesso(self):
        sb = self.sb(
            [{"itens": [], "processadas": 0, "fila_restante": 0}],
            [{"verificacao": "x", "status": "OK"}],
            {"situacao_ontem": "CALCULADO"},
        )
        with patch.object(api, "url_supabase", "u"), patch.object(api, "token_supabase", "t"), patch.object(
            api, "create_client", return_value=sb
        ):
            self.assertEqual(ind.main(), 0)

    def test_falha_de_integridade(self):
        sb = self.sb(
            [{"itens": [], "processadas": 0, "fila_restante": 0}],
            [{"verificacao": "duplicidade", "status": "FALHA"}],
            {"situacao_ontem": "CALCULADO"},
        )
        with patch.object(api, "url_supabase", "u"), patch.object(api, "token_supabase", "t"), patch.object(
            api, "create_client", return_value=sb
        ):
            self.assertEqual(ind.main(), 1)


if __name__ == "__main__":
    unittest.main()
