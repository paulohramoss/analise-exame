-- Convite por e-mail dos membros institucionais (painel da coordenação + /cron/convites).
-- Nulo = convite ainda não enviado. Aplicar ANTES do deploy: o painel lê a coluna.

alter table public.instituicao_membros
    add column if not exists convite_enviado_em timestamptz;

create index if not exists instituicao_membros_convite_pendente_idx
    on public.instituicao_membros (created_at)
    where ativo and convite_enviado_em is null;
