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
create table if not exists coleta_iilex.atores (
 nome text primary key,
 grupo text not null check(grupo in ('operacional','auxiliar'))
);
create table if not exists coleta_iilex.parciais(
 dia date not null, escopo text not null, linhas jsonb not null,
 primary key(dia,escopo)
);
create or replace view coleta_iilex.cobertura as
with raw as (
 select data_referencia d,count(*) n from public.logs_auditoria_raw group by 1
)
select s.d::date dia,coalesce(raw.n,0) n,
 coalesce(g.status='concluido' and g.total_informado=coalesce(raw.n,0)
 and g.total_coletado=coalesce(raw.n,0),false) completa
from generate_series(date '2026-01-01',(now() at time zone 'America/Recife')::date-1,interval '1 day') s(d)
left join public.logs_auditoria_cargas g on g.data_referencia=s.d::date
left join raw on raw.d=s.d::date;

create or replace function public.jc_coleta_v3(p jsonb) returns jsonb
language plpgsql security invoker set search_path = pg_catalog,coleta_iilex
set timezone='America/Recife' set lock_timeout='4s' as $$
declare
 ac text:=p->>'acao';
 e text:=p->>'escopo';
 d date:=(p->>'dia')::date;
 k uuid:=(p->>'chave')::uuid;
 t cargas%rowtype;
 a jsonb:=p->'linhas';
 hs text[];
 n int;
 r record;

begin
 if ac='ping' then return jsonb_build_object('versao',3); end if;
 if e is null or e not in ('geral','operacional','auxiliar') or k is null then raise exception 'parametros'; end if;
 perform pg_advisory_xact_lock(731902);
 if ac='reserva' then
   if exists(select from pausa where ate>now()) then raise exception 'pausa'; end if;
   if d is null then
     select b.dia into d from cobertura b left join cargas c on c.dia=b.dia and c.escopo=e
     where not b.completa and b.dia>=coalesce((p->>'janela_ini')::date,date '2026-06-01')
     and b.dia<=coalesce((p->>'janela_fim')::date,date '9999-12-31')
     and (c.estado is null or (c.estado='erro' and c.atualizado<now()-case when c.erro like 'IRRECUPERAVEL%' then interval '3 days' else interval '3 hours' end) or c.tentativa=k or
          (c.estado='executando' and c.atualizado<now()-interval '50 minutes'))
     order by coalesce(c.tentativa=k,false) desc, c.atualizado nulls first,b.dia desc limit 1;
   end if;
   if d is null then return jsonb_build_object('pular',true); end if;
   if d<date '2026-01-01' or d>=current_date then raise exception 'data'; end if;
   select * into t from cargas where dia=d and escopo=e for update;
   if t.estado='concluido' or exists(select from cobertura b where b.dia=d and b.completa)
   then return jsonb_build_object('pular',true); end if;
   if t.estado='executando' and t.tentativa<>k and t.atualizado>now()-interval '50 minutes' then raise exception 'ocupada'; end if;
   insert into cargas(dia,escopo,estado,tentativa) values(d,e,'executando',k)
   on conflict(dia,escopo) do update set estado='executando',tentativa=k,atualizado=now(),erro=null;
   return jsonb_build_object('dia',d,'nomes',(select jsonb_agg(nome) from atores where grupo=e));
 end if;
 select * into t from cargas where dia=d and escopo=e for update;
 if not found or t.tentativa<>k then raise exception 'reserva'; end if;
 if t.estado='concluido' then return jsonb_build_object('ok',true); end if;
 if ac='erro' then
   if p->>'ate' is not null then
     insert into pausa values(true,(p->>'ate')::timestamptz) on conflict(id)
     do update set ate=greatest(pausa.ate,excluded.ate);
   end if;
   update cargas set estado='erro',erro=left(p->>'motivo',120),atualizado=now() where dia=d and escopo=e;
   return jsonb_build_object('pendente',true);
 end if;
 if ac<>'publicar' or ac is null or t.estado<>'executando' or jsonb_typeof(a) is distinct from 'array' then raise exception 'estado'; end if;
 n:=jsonb_array_length(a);
 select coalesce(array_agg(distinct x.hash_log order by x.hash_log),'{}') into hs
 from jsonb_populate_recordset(null::public.logs_auditoria_raw,a) x
 where x.data_referencia=d and x.data_evento::date=d and x.hash_log ~ '^[a-f0-9]{64}$' and x.payload_raw is not null
 and (e='geral' or exists(select from atores u where u.grupo=e and u.nome=lower(trim(x.usuario))));
 if cardinality(hs)<>n or n is distinct from (p->>'total')::int then raise exception 'contagem'; end if;
 if e='geral' then
   insert into public.logs_auditoria_raw(hash_log,data_referencia,id_original,idregistro,idmodulo,idtabela,data_evento,usuario,acao,modulo,dados,payload_raw,carregado_em)
   select x.hash_log,x.data_referencia,x.id_original,x.idregistro,x.idmodulo,x.idtabela,x.data_evento,x.usuario,x.acao,x.modulo,x.dados,x.payload_raw,x.carregado_em
   from jsonb_populate_recordset(null::public.logs_auditoria_raw,a) x on conflict(hash_log) do nothing;
   if (select count(*) from public.logs_auditoria_raw where data_referencia=d)<>n or
     exists(select from jsonb_populate_recordset(null::public.logs_auditoria_raw,a) x
     left join public.logs_auditoria_raw y on y.hash_log=x.hash_log
     where y.data_referencia is distinct from d or y.payload_raw is distinct from x.payload_raw)
   then raise exception 'divergencia raw'; end if;
   for r in select * from cargas where dia=d and estado='concluido' and escopo<>'geral' loop
     if r.hashes is distinct from array(select x.hash_log from public.logs_auditoria_raw x join atores u on u.nome=lower(trim(x.usuario)) where u.grupo=r.escopo and x.data_referencia=d order by 1)
     then raise exception 'divergencia escopo'; end if;
   end loop;
   insert into public.logs_auditoria_cargas(data_referencia,status,total_informado,total_coletado,limite_consulta,mensagem,iniciado_em,concluido_em,atualizado_em,carregado_em)
   values(d,'concluido',n,n,1000,'v3 conferida',t.atualizado,now(),now(),now())
   on conflict(data_referencia) do update set status='concluido',total_informado=n,total_coletado=n,limite_consulta=1000,mensagem='v3 conferida',iniciado_em=t.atualizado,concluido_em=now(),atualizado_em=now(),carregado_em=now();
 else
   if exists(select from public.logs_auditoria_raw x join atores u on u.nome=lower(trim(x.usuario))
      where u.grupo=e and x.data_referencia=d and not(x.hash_log=any(hs))) then raise exception 'extras'; end if;
   insert into parciais values(d,e,a) on conflict(dia,escopo) do update set linhas=a;
 end if;
 update cargas set estado='concluido',hashes=hs,atualizado=now() where dia=d and escopo=e;
 if e='geral' or (select count(*) from cargas where dia=d and estado='concluido' and escopo<>'geral')=2 then
   insert into fila(dia,versao) values(d,k) on conflict do nothing;
 end if;
 return jsonb_build_object('ok',true);
end $$;
revoke all on function public.jc_coleta_v3(jsonb) from public,anon,authenticated;
grant usage on schema coleta_iilex to service_role;
grant select on all tables in schema coleta_iilex to service_role;
grant insert,update on coleta_iilex.cargas,coleta_iilex.fila,coleta_iilex.pausa,coleta_iilex.parciais to service_role;
grant execute on function public.jc_coleta_v3(jsonb) to service_role;

create or replace view coleta_iilex.prontas as
select f.* from coleta_iilex.fila f
where f.processado is null and (
 exists(select from coleta_iilex.cargas c where c.dia=f.dia and c.escopo='geral' and c.estado='concluido')
 or 2=(select count(*) from coleta_iilex.cargas c where c.dia=f.dia and c.escopo in ('operacional','auxiliar') and c.estado='concluido')
);
alter table coleta_iilex.cargas enable row level security;
alter table coleta_iilex.fila enable row level security;
alter table coleta_iilex.pausa enable row level security;
alter table coleta_iilex.atores enable row level security;
alter table coleta_iilex.parciais enable row level security;
