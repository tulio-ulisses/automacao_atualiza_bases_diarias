-- Executar uma vez com o proprietário do banco, antes da ativação.
create schema if not exists coleta_iilex;
revoke all on schema coleta_iilex from public;
create table if not exists coleta_iilex.cargas (
 dia date not null,
 escopo text not null check (escopo in ('operacional','auxiliar','geral')),
 estado text not null check (estado in ('executando','erro','concluido')),
 tentativa uuid not null,
 atualizado timestamptz not null default now(),
 erro text,
 hashes text[],
 primary key(dia,escopo),
 check ((estado='concluido') = (hashes is not null))
);
create table if not exists coleta_iilex.fila (
 dia date primary key,
 versao uuid not null,
 criado timestamptz not null default now(),
 processado timestamptz
);
create or replace view coleta_iilex.prontas as
select f.* from coleta_iilex.fila f
join coleta_iilex.cargas o on o.dia=f.dia and o.escopo='operacional'
join coleta_iilex.cargas a on a.dia=f.dia and a.escopo='auxiliar'
where o.estado='concluido' and a.estado='concluido' and f.processado is null;

create table if not exists coleta_iilex.pausa (
 id boolean primary key check(id),
 ate timestamptz not null
);
