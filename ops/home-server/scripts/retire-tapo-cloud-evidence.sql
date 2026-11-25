\set ON_ERROR_STOP on

-- Run with psql after matching the affected rows against an isolated restore.
-- The cutoff fences off any legacy ingestion that occurred after the dump.
begin;
set local lock_timeout = '3s';
set local statement_timeout = '180s';
set local timezone = 'UTC';
create temporary table retirement_cutoff on commit drop as
select :'cutoff'::timestamptz as before;

lock table consumption.tapo_collectors in share row exclusive mode;
lock table consumption.tapo_committed_batches, consumption.tapo_observations,
  consumption.tapo_reading_revisions, consumption.raw_events, consumption.readings,
  consumption.ledger_entries, consumption.documents in share row exclusive mode;

-- The digests come from the independently restored backup. Check all four
-- candidate sets under the same locks used for the mutations.
create temporary table retirement_coverage on commit drop as
with candidates as (
  select 'raw' kind, md5(to_jsonb(t)::text) digest
  from consumption.raw_events t, retirement_cutoff
  where t.source = 'tapo' and t.fetched_at < before
  union all
  select 'observations', md5(to_jsonb(t)::text)
  from consumption.tapo_observations t, retirement_cutoff where t.created_at < before
  union all
  select 'revisions', md5(to_jsonb(t)::text)
  from consumption.tapo_reading_revisions t, retirement_cutoff where t.accepted_at < before
  union all
  select 'receipts', md5(to_jsonb(t)::text)
  from consumption.tapo_committed_batches t, retirement_cutoff
  where t.committed_at < before and t.envelope ? 'observations'
)
select kind, count(*), md5(string_agg(digest, '' order by digest)) digest
from candidates group by kind;

create temporary table restored_evidence (kind text primary key, digest text not null) on commit drop;
insert into restored_evidence values
  ('raw', :'raw_digest'), ('observations', :'observation_digest'),
  ('revisions', :'revision_digest'), ('receipts', :'receipt_digest');

do $verify$
begin
  if exists (
    select 1 from restored_evidence expected
    left join retirement_coverage actual using (kind)
    where expected.digest is distinct from coalesce(actual.digest, md5(''))
  ) then
    raise exception 'Tapo evidence retirement does not match the isolated restore';
  end if;
end;
$verify$;

select * from retirement_coverage order by kind;

create temporary table canonical_before on commit drop as
select id, md5(to_jsonb(r)::text) digest from consumption.readings r;

create temporary table consumption_ledger_before on commit drop as
select id, md5(to_jsonb(r)::text) digest from consumption.ledger_entries r;

delete from consumption.tapo_reading_revisions r using retirement_cutoff c
where r.accepted_at < c.before;

delete from consumption.tapo_observations o using retirement_cutoff c
where o.created_at < c.before;

update consumption.tapo_committed_batches b
set envelope = (b.envelope - 'observations') || '{"retention":"compact-header"}'::jsonb
from retirement_cutoff c
where b.committed_at < c.before and b.envelope ? 'observations';

-- Preserve required raw-event references and every non-Tapo source.
delete from consumption.raw_events e using retirement_cutoff c
where e.source = 'tapo' and e.fetched_at < c.before
  and not exists (select 1 from consumption.tapo_observations o where o.raw_event_id = e.id)
  and not exists (select 1 from consumption.tapo_reading_revisions r where r.raw_event_id = e.id)
  and not exists (select 1 from consumption.readings r where r.raw_event_id = e.id)
  and not exists (select 1 from consumption.ledger_entries l where l.raw_event_id = e.id)
  and not exists (select 1 from consumption.documents d where d.raw_event_id = e.id);

-- Keep Tapo reading provenance and omit recoverable raw bodies when no ledger,
-- document, or surviving legacy observation or revision needs the raw event.
update consumption.raw_events e
set payload = jsonb_build_object('retention', 'compact-header')
from retirement_cutoff c
where e.source = 'tapo' and e.fetched_at < c.before
  and e.payload is distinct from '{"retention":"compact-header"}'::jsonb
  and exists (select 1 from consumption.readings r where r.raw_event_id = e.id)
  and not exists (select 1 from consumption.tapo_observations o where o.raw_event_id = e.id)
  and not exists (select 1 from consumption.tapo_reading_revisions r where r.raw_event_id = e.id)
  and not exists (select 1 from consumption.ledger_entries l where l.raw_event_id = e.id)
  and not exists (select 1 from consumption.documents d where d.raw_event_id = e.id);

do $reconcile$
begin
  if (select count(*) from canonical_before) <> (select count(*) from consumption.readings)
    or exists (
      select 1 from canonical_before b left join consumption.readings r using (id)
      where b.digest is distinct from md5(to_jsonb(r)::text)
    )
    or (select count(*) from consumption_ledger_before) <> (select count(*) from consumption.ledger_entries)
    or exists (
      select 1 from consumption_ledger_before b left join consumption.ledger_entries r using (id)
      where b.digest is distinct from md5(to_jsonb(r)::text)
    ) then
    raise exception 'Tapo evidence retirement changed canonical or ledger data';
  end if;
end;
$reconcile$;

commit;
