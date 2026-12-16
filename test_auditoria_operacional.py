import json
import unittest
from datetime import date
from auditoria_operacional import (
    FalhaEscopo, interpretar_configuracao, selecionar_usuarios, coletar_escopo, escolher_dia,
)

DIA = date(2026, 12, 15)
CONFIG = interpretar_configuracao(json.dumps({str(i): [f'teste {i}'] for i in range(1, 6)}))
USUARIOS = [{'id': str(i), 'nome': f'Teste {i}'} for i in range(1, 6)] + [{'id': '-', 'nome': 'Não informado'}]


def reg(i):
    return {'usuario': f'teste {i}', 'data': '2026-12-15 10:00:00', 'idregistro': i}


def validar_linha(r, dia, _):
    if date.fromisoformat(r['data'][:10]) != dia:
        raise ValueError('data fora do dia')


class Fonte:
    def __init__(self, resultados=None):
        self.resultados = resultados or {}
        self.chamadas = []
    def consultar(self, **kwargs):
        uid = kwargs['usuarios'][0]['id']
        self.chamadas.append(uid)
        retorno = self.resultados.get(uid, (1, [reg(int(uid))]))
        if isinstance(retorno, Exception):
            raise retorno
        return retorno


class TesteEscopo(unittest.TestCase):
    def coletar(self, fonte):
        return coletar_escopo(fonte, DIA, USUARIOS, CONFIG, validar_linha)
    def test_cinco_usuarios_e_nenhuma_consulta_global(self):
        f = Fonte()
        r = self.coletar(f)
        self.assertTrue(r.completa)
        self.assertEqual(f.chamadas, ['1','2','3','4','5'])
        self.assertEqual(len(r.registros), 5)
    def test_zero_explicito_valido(self):
        r = self.coletar(Fonte({'2': (0, [])}))
        self.assertTrue(r.completa)
        self.assertEqual(len(r.registros), 4)
    def test_contagem_incompleta_nao_publica(self):
        f = Fonte({'3': (2, [reg(3)])})
        r = self.coletar(f)
        self.assertFalse(r.completa)
        self.assertEqual(f.chamadas, ['1','2','3'])
        with self.assertRaises(FalhaEscopo): _ = r.registros
    def test_limite(self):
        self.assertFalse(self.coletar(Fonte({'2': (1001, [reg(2)] * 1000)})).completa)
    def test_dia_errado(self):
        a = reg(4); a['data'] = '2026-12-16 10:00:00'
        self.assertFalse(self.coletar(Fonte({'4': (1,[a])})).completa)
    def test_autoria_incorreta(self):
        self.assertFalse(self.coletar(Fonte({'2': (1,[reg(1)])})).completa)
    def test_repeticao_legitima_na_mesma_particao(self):
        r = self.coletar(Fonte({'2': (2,[reg(2), reg(2)])}))
        self.assertTrue(r.completa)
        self.assertEqual(len(r.registros), 6)
    def test_desconexao_interrompe_e_preserva_pendencia(self):
        f = Fonte({'2': RuntimeError('token simulado')})
        r = self.coletar(f)
        self.assertEqual([p.status for p in r.particoes], ['validada','erro','pendente','pendente','pendente'])
        self.assertNotIn('token simulado', json.dumps(r.resumo()))
    def test_configuracao_rejeita_nao_informado(self):
        with self.assertRaises(FalhaEscopo): interpretar_configuracao(json.dumps({'-':['sem usuario'],'1':['a'],'2':['b'],'3':['c'],'4':['d']}))
    def test_rejeita_alias_ambiguo(self):
        with self.assertRaises(FalhaEscopo): interpretar_configuracao(json.dumps({str(i): ['mesmo'] for i in range(1, 6)}))
    def test_ausencia_usuario(self):
        with self.assertRaises(FalhaEscopo): selecionar_usuarios(USUARIOS[:4], CONFIG)
    def test_agendamento_dia_anterior_sem_backlog(self):
        self.assertEqual(escolher_dia('diario', None, date(2026, 12, 16)), DIA)
    def test_recuperacao_historica_independente(self):
        self.assertEqual(escolher_dia('recuperar', '2026-11-01', date(2026, 12, 16)), date(2026,11,1))
    def test_rejeita_dia_corrente(self):
        with self.assertRaises(FalhaEscopo): escolher_dia('recuperar', '2026-12-16', date(2026,12,16))
    def test_total_nao_confirmado(self):
        self.assertFalse(self.coletar(Fonte({'1': (None, [])})).completa)

# Valida a função efetiva do coletor original após a pequena correção, sem
# importar requests, supabase ou credenciais no ambiente de teste.
class TesteContadorFonte(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import ast
        from pathlib import Path
        p = Path(__file__).with_name('auditoria_iilex_diaria.py')
        original = ast.parse(p.read_text(encoding='utf-8'))
        metodo = next(n for n in original.body if isinstance(n, ast.FunctionDef) and n.name == 'interpretar_resposta')
        ns = {'validar_http': lambda _: None}
        exec(compile(ast.Module(body=[metodo], type_ignores=[]), str(p), 'exec'), ns)
        cls.interpretar = staticmethod(ns['interpretar_resposta'])
    def resposta(self, total):
        class R:
            def json(self):
                return {'total': total, 'resultados': []}
        return R()
    def test_contador_vazio_nao_vira_zero(self):
        for total in (None, '', True, 1.5, -1):
            with self.subTest(total=total), self.assertRaises(RuntimeError):
                self.interpretar(self.resposta(total))
    def test_zero_explicito_fonte(self):
        self.assertEqual(self.interpretar(self.resposta(0)), (0, []))
        self.assertEqual(self.interpretar(self.resposta('0')), (0, []))


if __name__ == '__main__':
    unittest.main()
