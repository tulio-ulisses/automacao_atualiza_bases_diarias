# Auditoria iiLex v2

A branch altera a coleta. Não executar a CLI legada com --gravar junto da v2.
O merge substitui o agendamento antigo. Configurar antes do merge, pois sem
IILEX_V2_ATIVA=sim a coleta fica parada. Usar banco de homologação no piloto.

## Preparação

1. Conferir em homologação o DDL real de public.logs_auditoria_raw e
   public.logs_auditoria_cargas, chaves únicas hash_log e data_referencia,
   payload_raw JSON e amostra íntegra de 07/10/2026 para a origem dos hashes.
   Executar auditoria_v2.sql uma vez. Manter coleta_iilex fora dos schemas
   expostos. Usar papel dedicado com USAGE no schema, SELECT nas duas tabelas
   públicas, INSERT na RAW, INSERT/UPDATE em cargas públicas e SELECT/INSERT/UPDATE
   nas tabelas de controle. Não usar senha de administrador.
2. Secrets do Actions IILEX_USERNAME, IILEX_PASSWORD, IILEX_DATABASE_URL
   (DSN PostgreSQL com TLS, não é a chave service_role), IILEX_OPERACAO_USUARIOS
   e IILEX_AUXILIARES. Cada mapa JSON segue {"123":["nome no filtro","login no log"]}.
   Exigir cinco IDs confirmados no primeiro mapa, somente evidências no segundo,
   sem aliases compartilhados. Manter os mapas estáveis durante a série.
3. Variável IILEX_INICIO_RECUPERACAO em AAAA-MM-DD delimita o histórico automático.
   Planejar a cobertura dos auxiliares, inclusive períodos com mudanças de cadastro.
   Rodar python -m pip install -r requirements.txt pgserver==0.1.4 e
   python -m unittest test_auditoria_operacional test_coleta_v2 em Linux Python 3.12.
   Para piloto local com escrita em homologação, exportar os secrets e executar
   MODO=recuperar DIA=2026-12-15 ESCOPO=operacional python coleta_v2.py
   e repetir com auxiliar e geral. Conferir a contagem geral de referência de 1809,
   idempotência, hashes, status e fila. Validar um dia sem eventos também.
4. Após o piloto, configurar as variáveis e secrets definitivos antes de integrar.
   Para reverter, interromper execuções, restaurar o workflow e script anteriores
   por revert e manter tabelas para auditoria. Conferir RAW parcial por escopo antes
   de retomar consumidores antigos.

## Operação

D-1 às 03h17 de Recife. Recuperação às 06h17, 12h17 e 18h17, uma pendência
por escopo, priorizando datas sem tentativa antiga. Não revisita dias concluídos.
A recuperação geral respeita conclusões legadas. Para coleta manual de uma
data fechada usar workflow_dispatch. Reservas vencem em 50 min, job em 42 min.
Acompanhar Actions e consultar a última tentativa por data e escopo.

    select dia, escopo, estado, atualizado, erro, cardinality(hashes)
    from coleta_iilex.cargas order by atualizado desc limit 50;

O status detalhado fica em coleta_iilex.cargas. O controle público recebe apenas
conclusões gerais. A RAW pode conter dias com cobertura parcial. Nunca inferir
conclusão por existir uma linha. Manifestos permitem selecionar hashes por escopo.
O consumidor de indicadores deve ler coleta_iilex.prontas, conferir as demais fontes
necessárias, calcular com a metodologia vigente e confirmar processado=now() na
fila pela chave (dia,versao) dentro da transação do cálculo. A fila sinaliza apenas
cobertura iiLex operacional e auxiliar. Não existe disparo de cálculo nesta versão.

Uma sessão por job reduz logins. Registrar etapa e classe da falha sem payload.
Cruzar horários de logout com outros sistemas que compartilhem a conta. Usar conta
dedicada se houver conflito confirmado. 429 ativa pausa compartilhada mínima de
uma hora, estendida por Retry-After. Autenticação rejeitada interrompe o job.
Limite de 32 tentativas lógicas incluindo retentativas por job, intervalo de 30s
e 120s em falha temporária. Outros repositórios não compartilham a trava.
O filtro geral exige total global e partições disjuntas. HTTP 500 persistente,
usuário acima de 1000 sem paginação comprovada, retorno vazio sem referência
positiva, mudança de alias ou hashes extras exigem análise se persistirem.
Não apagar dados nem presumir zero. Abrir incidente com o fornecedor se necessário.
