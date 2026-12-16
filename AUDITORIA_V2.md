# Auditoria iiLex em produção

A entrada do Actions é producao_iilex.py. Usa SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY,
IILEX_USERNAME e IILEX_PASSWORD. A conexão REST executa a função jc_coleta_v3
como service_role. O módulo coleta_v2.py fornece o transporte e os validadores.
Não agendar a CLI antiga nem a versão direta com psycopg em paralelo.

## Agenda e operação

Às 03h17 de Recife a rotina consulta apenas ontem. Às 06h17, 09h17, 12h17,
15h17, 18h17 e 21h17 procura pendências a partir de 01/06/2026.
Um push na main alterando producao_iilex.py também dispara recuperação.
Cada rodada tenta até três datas por escopo, começando pelas mais recentes sem
tentativa, depois as tentativas mais antigas. Uma falha interrompe o job daquele
escopo. Reservas expiram após 50 minutos e erros aguardam ao menos três horas.
O limite é 32 tentativas de consulta por job. Pausas de 30 segundos entre
consultas e 120 segundos para uma única repetição transitória. HTTP 429
interrompe e estabelece pausa compartilhada de pelo menos uma hora.
A trava do Actions não abrange outros repositórios. Investigar logouts
comparando horários com outros serviços que usem a mesma conta.

Executar workflow_dispatch para uma data específica e um escopo. Vazio coleta
ontem. IILEX_PAUSAR=sim nas variáveis do Actions impede novos jobs de coleta.
Para reversão, pausar e reverter o merge sem remover registros.

## Banco

Em ambiente novo, aplicar auditoria_v2.sql em transação. Cadastrar em
coleta_iilex.atores os cinco nomes operacionais e os nomes auxiliares em
minúsculas, sem espaços nas pontas. O script resolve IDs pelo nome exato
normalizado e recusa ambiguidades. Conferir dados de referência de 07/10/2026
para a convenção do hash. Nunca versionar nomes reais ou credenciais.

Consultar datas incompletas e a última tentativa por escopo.

    select * from coleta_iilex.cobertura
    where dia >= date '2026-06-01' and not completa order by dia;

    select dia,escopo,estado,atualizado,erro,cardinality(hashes)
    from coleta_iilex.cargas order by atualizado desc limit 50;

A cobertura legada compara contagens de controle e RAW. Não prova equivalência
com o conteúdo histórico da fonte. A rotina pula dias gerais já conferidos.
Um dia individual acima de 1000 eventos sem paginação confirmada, HTTP 500
persistente, divergências de data, alias ou hashes extras precisam de análise
se persistirem. A ausência de registros não vira zero sem confirmação temporal.

## Integração

A coleta operacional e as evidências ficam em coleta_iilex.parciais.
Somente a coleta geral conferida publica em logs_auditoria_raw e
logs_auditoria_cargas, em uma transação, sem apagar registros.
A view coleta_iilex.prontas indica cobertura de ambas as partições ou geral.
Antes de usar RAW exigir cobertura geral. Quando só houver partições, ler as
linhas isoladas por dia e escopo. O consumidor deve ainda conferir as outras
fontes e reconhecer a versão na fila ao concluir o cálculo. Nenhuma fórmula
ou execução de indicadores faz parte deste workflow.

## Testes

Em Linux com Python 3.12 e sockets locais disponíveis, executar

    python -m pip install -r requirements.txt pgserver==0.1.4
    python -m unittest test_auditoria_operacional test_coleta_v2 test_producao

## Indicadores, recuperação histórica e monitoramento

- Após a coleta, o job `indicadores` roda `indicadores_iilex.py`, que consome a fila `coleta_iilex.fila` com `operacao_processar_fila`, reprocessa pendências dentro da janela e confere `operacao_verificar_integridade`. O job falha se o dia anterior não estiver calculado ou se houver falha de integridade. Carga incompleta nunca é tratada como sucesso.
- A coleta diária (03:17 em Recife) e a recuperação recente (últimos 14 dias) são separadas da recuperação histórica (`recuperacao_historica_iilex.yml`, escopo `geral`, com limite de tempo). A reserva aceita `janela_ini` e `janela_fim`; o piso padrão é 01/06/2026 (escopo definido pelo usuário; datas anteriores não são recuperadas).
- Fallback do HTTP 500: um grupo que retorna 500 é dividido ao meio; o identificador especial `-` ("[Não informado]") é consultado com limite 1 e depois com o limite exato. Um 500 em usuário isolado usa o mesmo recurso (limite 1, depois exato) com conferência; nunca vira total zero.
- Total zero em dia útil que não seja feriado é rejeitado como inconsistente, a menos que a data conste na variável de repositório `ZERO_CONFIRMADO` (AAAA-MM-DD separados por vírgula).
- Variáveis de ajuste: `MAX_DATAS`, `MAX_MINUTOS`, `IILEX_MAX_CHAMADAS`, `PARAR_APOS_CHAMADAS`, `JANELA_RECENTE_DIAS`, `RECUPERACAO_HISTORICA`. `IILEX_PAUSAR=sim` suspende a coleta.
- Monitoramento no Supabase: view `operacao_monitor_dias` e função `operacao_resumo_monitor()`.
- Usuário sem nome com HTTP 500: se a consulta de "[Não informado]" falhar até com limite 1, seu total é obtido por diferença (total global menos o que os demais usuários somam) e os registros são coletados por ação exata (`acoes_iilex.json`, filtro exato confirmado em 07/12). A data só é aceita se a soma das partições fechar com o total esperado; caso contrário continua pendente, sem estimativa. Um valor de ação novo exige atualizar `acoes_iilex.json`.
- Partição por ação que responde 500 não interrompe as demais: se a soma das outras partições fechar exatamente com o total esperado, a partição com falha não tinha registros (o filtro é exato e as partições são disjuntas). Se não fechar, a data fica `IRRECUPERAVEL` com as ações que falharam, a contagem coletada e a esperada.
