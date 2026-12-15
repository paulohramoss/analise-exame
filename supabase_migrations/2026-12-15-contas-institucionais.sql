-- Three Health AI — contas institucionais (universidades com vários campi)
--
-- Uma instituição contrata o acesso para os alunos e professores dela. A franquia
-- de laudos é somada (alunos ativos × franquia por aluno, por mês) e o uso é
-- contado por campus, para a coordenação acompanhar e para a cobrança do excedente.
--
--   instituicoes        contrato: vigência, preço por aluno, franquia, excedente
--   instituicao_membros quem tem acesso (aluno, professor, coordenador) e o campus
--   uso_institucional   laudos e custo de IA por instituição, mês e campus
--
-- O uso fica numa tabela própria, sem dado pessoal: sobrevive à exclusão de conta
-- de um aluno (LGPD) e à retenção dos laudos, porque é base de faturamento.
--
-- Acesso só pela service_role (a aplicação). Idempotente.

create table if not exists public.instituicoes (
    id                  uuid primary key default gen_random_uuid(),
    nome                text not null,
    cnpj                text,
    franquia_por_aluno  integer not null default 10 check (franquia_por_aluno >= 0),
    preco_aluno_mes     numeric(10, 2) not null default 0 check (preco_aluno_mes >= 0),
    preco_excedente     numeric(10, 2) not null default 0 check (preco_excedente >= 0),
    -- true: acabou a franquia do mês, novas análises param até o mês seguinte.
    -- false (padrão): segue analisando e o excedente é cobrado.
    bloquear_excedente  boolean not null default false,
    vigencia_inicio     date not null default current_date,
    vigencia_fim        date not null,
    ativa               boolean not null default true,
    created_at          timestamptz not null default now(),
    constraint instituicoes_vigencia_check check (vigencia_fim >= vigencia_inicio)
);

create table if not exists public.instituicao_membros (
    id              uuid primary key default gen_random_uuid(),
    instituicao_id  uuid not null references public.instituicoes (id) on delete cascade,
    email           text not null,
    nome            text,
    papel           text not null default 'aluno',
    campus          text not null default '',
    ativo           boolean not null default true,
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now(),
    constraint instituicao_membros_papel_check check (papel in ('aluno', 'professor', 'coordenador')),
    constraint instituicao_membros_email_unico unique (instituicao_id, email)
);

-- Login: "este e-mail é membro ativo de alguma instituição?"
create index if not exists instituicao_membros_email_ativo_idx
    on public.instituicao_membros (email) where ativo;

create table if not exists public.uso_institucional (
    instituicao_id  uuid not null references public.instituicoes (id) on delete cascade,
    mes             date not null,             -- primeiro dia do mês (horário de Brasília)
    campus          text not null default '',
    laudos          integer not null default 0,
    custo_usd       numeric(14, 6) not null default 0,
    updated_at      timestamptz not null default now(),
    primary key (instituicao_id, mes, campus),
    constraint uso_institucional_mes_check check (extract(day from mes) = 1)
);

-- Incremento atômico: duas análises terminando juntas não perdem contagem.
create or replace function public.registrar_uso_institucional(
    p_instituicao uuid, p_mes date, p_campus text, p_laudos integer, p_custo numeric
)
returns void
language sql
security invoker
set search_path = ''
as $$
    insert into public.uso_institucional as u (instituicao_id, mes, campus, laudos, custo_usd)
    values (p_instituicao, p_mes, coalesce(p_campus, ''), p_laudos, p_custo)
    on conflict (instituicao_id, mes, campus)
    do update set laudos = u.laudos + excluded.laudos,
                  custo_usd = u.custo_usd + excluded.custo_usd,
                  updated_at = now();
$$;

revoke all on function public.registrar_uso_institucional(uuid, date, text, integer, numeric)
    from public, anon, authenticated;

-- RLS: mesma convenção de 2026-10-13-rls-tabelas.sql.
do $$
declare
    tabela text;
begin
    foreach tabela in array array['instituicoes', 'instituicao_membros', 'uso_institucional']
    loop
        execute format('alter table public.%I enable row level security', tabela);
        if not exists (
            select 1 from pg_policies
            where schemaname = 'public' and tablename = tabela and policyname = 'service_role_all'
        ) then
            execute format(
                'create policy service_role_all on public.%I for all using (auth.role() = ''service_role'')',
                tabela
            );
        end if;
    end loop;
end $$;
