-- Three Health AI — prescrição de exercícios (core/exercicios.py)
--
-- programas_exercicio: o programa domiciliar que o profissional monta para o
-- paciente (um ativo por paciente). itens = [{id, nome, series, repeticoes,
-- frequencia, obs, video}]; "id" aponta para a biblioteca de exercícios com
-- referências do PubMed. token = segredo do link que o paciente abre sem login.
-- programa_registros: o paciente marca "fiz hoje" e a dor do dia (um por dia).
--
-- Sem nome nem CPF do paciente nestas tabelas. Tudo some com o paciente e com
-- a conta do profissional (cascata). Idempotente. Enquanto não for aplicada,
-- o prontuário abre normalmente e só a prescrição fica indisponível.

create table if not exists public.programas_exercicio (
    id            uuid primary key default gen_random_uuid(),
    paciente_id   uuid not null references public.pacientes (id) on delete cascade,
    cliente_id    uuid not null references public.clientes (id) on delete cascade,
    titulo        text not null default 'Programa de exercícios',
    orientacoes   text,
    itens         jsonb not null default '[]'::jsonb,
    token         text not null unique,
    ativo         boolean not null default true,
    created_at    timestamptz not null default now(),
    updated_at    timestamptz not null default now()
);

create index if not exists programas_exercicio_idx
    on public.programas_exercicio (cliente_id, paciente_id) where ativo;

create table if not exists public.programa_registros (
    id            uuid primary key default gen_random_uuid(),
    programa_id   uuid not null references public.programas_exercicio (id) on delete cascade,
    data          date not null,
    dor_eva       smallint check (dor_eva between 0 and 10),
    created_at    timestamptz not null default now(),
    unique (programa_id, data)
);

do $$
declare
    tabela text;
begin
    foreach tabela in array array['programas_exercicio', 'programa_registros']
    loop
        execute format('alter table public.%I enable row level security', tabela);
        if not exists (
            select 1 from pg_policies p
            where p.schemaname = 'public' and p.tablename = tabela and p.policyname = 'service_role_all'
        ) then
            execute format(
                'create policy service_role_all on public.%I for all using (auth.role() = ''service_role'')',
                tabela
            );
        end if;
    end loop;
end $$;

comment on column public.programas_exercicio.token is
    'Segredo do link do paciente (/p/<token>). Trocar o token desativa o link antigo.';
