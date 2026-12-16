"""Validação de partições operacionais e auxiliares."""

from __future__ import annotations

import json
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

LIMITE = 1000
FUSO = ZoneInfo("America/Recife")


class FalhaEscopo(ValueError):
    pass


def normalizar(valor: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", valor).casefold().split())


def interpretar_configuracao(valor: str, quantidade=5) -> dict[str, frozenset[str]]:
    """Exige cinco IDs reais e aliases explícitos, sem aceitar o filtro global."""
    try:
        mapa = json.loads(valor)
    except (TypeError, ValueError) as exc:
        raise FalhaEscopo("Configuração não é JSON válido.") from exc
    if (
        not isinstance(mapa, dict)
        or not mapa
        or (quantidade is not None and len(mapa) != quantidade)
    ):
        raise FalhaEscopo("Quantidade de IDs incorreta.")
    resultado = {}
    usados = set()
    for chave, nomes in mapa.items():
        if (
            not chave.isascii()
            or not chave.isdecimal()
            or int(chave) <= 0
            or str(int(chave)) != chave
        ):
            raise FalhaEscopo("ID operacional inválido; filtro global proibido.")
        if (
            not isinstance(nomes, list)
            or not nomes
            or any(not isinstance(n, str) or not n.strip() for n in nomes)
        ):
            raise FalhaEscopo("Cada ID exige uma lista não vazia de aliases.")
        aliases = frozenset(normalizar(n) for n in nomes)
        if aliases & usados:
            raise FalhaEscopo("Alias ambiguamente associado a dois IDs.")
        usados |= aliases
        resultado[chave] = aliases
    return resultado


def selecionar_usuarios(usuarios: Sequence[Mapping], config: Mapping) -> list[dict]:
    por_id = {}
    for u in usuarios:
        uid = str(u.get("id", ""))
        if uid in config:
            if uid in por_id:
                raise FalhaEscopo("ID operacional duplicado no filtro remoto.")
            por_id[uid] = dict(u)
    if set(por_id) != set(config):
        raise FalhaEscopo(
            "Um ou mais IDs operacionais ausentes no filtro atual; não concluir a carga."
        )
    return [por_id[uid] for uid in config]


def canonicalizar(registro: Mapping) -> str:
    return json.dumps(
        registro, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


@dataclass
class Particao:
    usuario_id: str
    status: str = "pendente"
    total: int | None = None
    registros: list[dict] = field(default_factory=list, repr=False)
    erro: str | None = None


@dataclass
class Resultado:
    dia: date
    particoes: list[Particao]
    esperadas: int = 5

    @property
    def completa(self) -> bool:
        return len(self.particoes) == self.esperadas and all(
            p.status == "validada" for p in self.particoes
        )

    @property
    def registros(self) -> list[dict]:
        if not self.completa:
            raise FalhaEscopo(
                "Carga operacional parcial: nenhum conjunto completo pode ser publicado."
            )
        return [linha for p in self.particoes for linha in p.registros]

    def resumo(self) -> dict:
        return {
            "dia": self.dia.isoformat(),
            "escopo": "operacional",
            "completa": self.completa,
            "particoes": [
                {
                    "usuario_id": p.usuario_id,
                    "status": p.status,
                    "total": p.total,
                    "coletado": len(p.registros),
                    "erro": p.erro,
                }
                for p in self.particoes
            ],
        }


def coletar_escopo(
    auditoria,
    dia: date,
    usuarios: Sequence[Mapping],
    config: Mapping[str, frozenset[str]],
    validar_linha: Callable,
    limite: int = LIMITE,
) -> Resultado:
    """Uma partição por colaborador. Interrompe em falhas para limitar tráfego.

    A classe de transporte original administra as retentativas e pausas. Uma
    lista incompleta, data fora da janela, alias inesperado ou sobreposição
    nunca vira conclusão. Repetições legítimas *dentro* da partição são mantidas.
    """
    selecionados = selecionar_usuarios(usuarios, config)
    resultado = Resultado(
        dia, [Particao(str(u["id"])) for u in selecionados], len(config)
    )
    vistos = set()
    for u, p in zip(selecionados, resultado.particoes):
        try:
            total, regs = auditoria.consultar(
                data_referencia=dia,
                usuarios=[u],
                limite=limite,
                descricao="coleta operacional individual",
            )
            if type(total) is not int or total < 0 or not isinstance(regs, list):
                raise FalhaEscopo("Resposta sem contagem confiável.")
            p.total = total
            if total > limite:
                raise FalhaEscopo(
                    "Limite individual excedido; requer paginação/recorte oficialmente suportado."
                )
            if len(regs) != total:
                raise FalhaEscopo("Contagem e quantidade recebida não conferem.")
            canonical = Counter()
            for reg in regs:
                if not isinstance(reg, dict):
                    raise FalhaEscopo("Evento inválido.")
                valor = next(
                    (
                        reg[k]
                        for k in (
                            "usuario",
                            "nome_usuario",
                            "nomeUsuario",
                            "usuario_nome",
                        )
                        if k in reg and reg[k] is not None
                    ),
                    None,
                )
                if (
                    not isinstance(valor, str)
                    or normalizar(valor) not in config[p.usuario_id]
                ):
                    raise FalhaEscopo("Evento fora do filtro de autoria esperado.")
                validar_linha(reg, dia, "validacao-sem-gravacao")
                canonical[canonicalizar(reg)] += 1
            if vistos & canonical.keys():
                raise FalhaEscopo("Mesmo registro em duas partições; não publicar.")
            vistos.update(canonical)
            p.registros = regs
            p.status = "validada"
        except Exception as exc:
            # O orquestrador precisa do Retry-After original para pausar os demais jobs.
            if isinstance(exc, getattr(auditoria, "propagar", ())):
                raise
            # Não incluir corpo HTTP, usuário, senha, token ou payload na saída.
            # O motivo seguro do próprio validador pode ser mostrado; falhas
            # externas são resumidas pelo tipo, sem dados sensíveis.
            p.status = "erro"
            p.erro = str(exc) if isinstance(exc, FalhaEscopo) else type(exc).__name__
            break
    return resultado


def escolher_dia(modo: str, dia: str | None, hoje: date) -> date:
    ontem = hoje - timedelta(days=1)
    if modo == "diario" and dia is None:
        return ontem
    if modo != "recuperar" or not dia:
        raise FalhaEscopo(
            "O modo diário coleta apenas ontem; recuperação exige uma data fechada."
        )
    alvo = date.fromisoformat(dia)
    if alvo > ontem:
        raise FalhaEscopo("Dia atual/futuro não é carga fechada.")
    return alvo
