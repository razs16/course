-- Study Agent: accounts + persistent storage
--
-- Run the ENTIRE file in the Supabase project's SQL editor (or via
-- `supabase db push`). Safe to run on a fresh project, and safe to re-run:
-- every object creation is idempotent (IF NOT EXISTS / DROP+CREATE for the
-- objects Postgres has no native "CREATE ... IF NOT EXISTS" for, i.e.
-- policies and triggers), so a partial or repeated run never fails just
-- because something already exists.
--
-- database_service.py's table/column names must match this file exactly -
-- see the module docstring there for the mapping.

create extension if not exists pgcrypto;


-- profiles ------------------------------------------------------------------
-- One row per auth.users row, holding the app-specific profile fields that
-- Supabase Auth itself doesn't store (full name, grade). full_name/grade are
-- nullable rather than NOT NULL: the on_auth_user_created trigger below
-- creates this row automatically the moment an auth user is created, before
-- the app has had any chance to supply real values (e.g. a user created
-- directly in the Supabase dashboard has no metadata at all) - the app
-- upserts the real values in right after signup and treats a still-blank
-- full_name/grade as "profile incomplete", not as an error.

create table if not exists public.profiles (
  id uuid primary key references auth.users(id) on delete cascade,
  full_name text,
  grade text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

alter table public.profiles enable row level security;

drop policy if exists "profiles_select_own" on public.profiles;
create policy "profiles_select_own" on public.profiles
  for select using (auth.uid() = id);

drop policy if exists "profiles_insert_own" on public.profiles;
create policy "profiles_insert_own" on public.profiles
  for insert with check (auth.uid() = id);

drop policy if exists "profiles_update_own" on public.profiles;
create policy "profiles_update_own" on public.profiles
  for update using (auth.uid() = id) with check (auth.uid() = id);


-- study_plans -----------------------------------------------------------------
-- difficult_topics is stored here (not in the original spec's literal column
-- list) so the system prompt can be rebuilt faithfully after a reload without
-- asking the student to re-enter it. The schema is intentionally left with
-- room to grow (e.g. a future nullable `resource` column on study_sessions)
-- without needing a breaking migration - nothing resource-related is added
-- in this pass, per the explicitly scoped-out Google Drive integration.

create table if not exists public.study_plans (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  subject text not null,
  exam_date date not null,
  daily_minutes integer not null,
  confidence integer not null check (confidence between 1 and 5),
  difficult_topics jsonb not null default '[]'::jsonb,
  status text not null default 'active' check (status in ('active', 'completed', 'archived')),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists idx_study_plans_user_id on public.study_plans(user_id);

-- At most one active plan per student, so load_active_study_plan is always
-- unambiguous without needing an ORDER BY / LIMIT tiebreaker.
create unique index if not exists idx_study_plans_one_active_per_user
  on public.study_plans(user_id) where status = 'active';

alter table public.study_plans enable row level security;

drop policy if exists "study_plans_select_own" on public.study_plans;
create policy "study_plans_select_own" on public.study_plans
  for select using (auth.uid() = user_id);

drop policy if exists "study_plans_insert_own" on public.study_plans;
create policy "study_plans_insert_own" on public.study_plans
  for insert with check (auth.uid() = user_id);

drop policy if exists "study_plans_update_own" on public.study_plans;
create policy "study_plans_update_own" on public.study_plans
  for update using (auth.uid() = user_id) with check (auth.uid() = user_id);

drop policy if exists "study_plans_delete_own" on public.study_plans;
create policy "study_plans_delete_own" on public.study_plans
  for delete using (auth.uid() = user_id);


-- study_sessions ----------------------------------------------------------------
-- id is CLIENT-generated (uuid4, stamped at plan-build time in
-- study_agent.build_study_plan) and supplied on INSERT rather than left to a
-- DB default, so in-memory session dicts and their DB rows always share the
-- same stable identity - the agent's tools reference sessions by this id.

create table if not exists public.study_sessions (
  id uuid primary key,
  plan_id uuid not null references public.study_plans(id) on delete cascade,
  user_id uuid not null references auth.users(id) on delete cascade,
  study_date date not null,
  topic text not null,
  minutes integer not null,
  task text not null,
  session_type text not null check (session_type in ('learn', 'review', 'practice', 'quiz', 'mock_exam')),
  completed boolean not null default false,
  skipped boolean not null default false,
  feedback text,
  last_updated timestamptz
);

create index if not exists idx_study_sessions_plan_id on public.study_sessions(plan_id);
create index if not exists idx_study_sessions_user_id on public.study_sessions(user_id);
create index if not exists idx_study_sessions_study_date on public.study_sessions(study_date);

alter table public.study_sessions enable row level security;

drop policy if exists "study_sessions_select_own" on public.study_sessions;
create policy "study_sessions_select_own" on public.study_sessions
  for select using (auth.uid() = user_id);

drop policy if exists "study_sessions_insert_own" on public.study_sessions;
create policy "study_sessions_insert_own" on public.study_sessions
  for insert with check (auth.uid() = user_id);

drop policy if exists "study_sessions_update_own" on public.study_sessions;
create policy "study_sessions_update_own" on public.study_sessions
  for update using (auth.uid() = user_id) with check (auth.uid() = user_id);

-- Required even though the app never deletes a session directly: Postgres
-- still enforces RLS on cascaded child-table deletes when the statement runs
-- as the `authenticated` role (anon key + user JWT). Without this policy,
-- delete_study_plan's ON DELETE CASCADE would fail (or silently orphan rows,
-- depending on version/config) instead of cleaning up.
drop policy if exists "study_sessions_delete_own" on public.study_sessions;
create policy "study_sessions_delete_own" on public.study_sessions
  for delete using (auth.uid() = user_id);


-- chat_messages -------------------------------------------------------------------

create table if not exists public.chat_messages (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  plan_id uuid not null references public.study_plans(id) on delete cascade,
  role text not null check (role in ('user', 'assistant')),
  content text not null,
  created_at timestamptz not null default now()
);

create index if not exists idx_chat_messages_plan_id on public.chat_messages(plan_id);
create index if not exists idx_chat_messages_user_id on public.chat_messages(user_id);
create index if not exists idx_chat_messages_created_at on public.chat_messages(created_at);

alter table public.chat_messages enable row level security;

drop policy if exists "chat_messages_select_own" on public.chat_messages;
create policy "chat_messages_select_own" on public.chat_messages
  for select using (auth.uid() = user_id);

drop policy if exists "chat_messages_insert_own" on public.chat_messages;
create policy "chat_messages_insert_own" on public.chat_messages
  for insert with check (auth.uid() = user_id);

-- Same cascade-under-RLS reasoning as study_sessions above.
drop policy if exists "chat_messages_delete_own" on public.chat_messages;
create policy "chat_messages_delete_own" on public.chat_messages
  for delete using (auth.uid() = user_id);


-- updated_at maintenance ------------------------------------------------------
-- Generic trigger function, attached below to every table that has an
-- updated_at column (profiles, study_plans) - study_sessions/chat_messages
-- use last_updated/created_at instead and don't need this.

create or replace function public.set_updated_at()
returns trigger
language plpgsql
as $$
begin
  new.updated_at = now();
  return new;
end;
$$;

drop trigger if exists set_profiles_updated_at on public.profiles;
create trigger set_profiles_updated_at
  before update on public.profiles
  for each row execute function public.set_updated_at();

drop trigger if exists set_study_plans_updated_at on public.study_plans;
create trigger set_study_plans_updated_at
  before update on public.study_plans
  for each row execute function public.set_updated_at();


-- auto-create a profile row for every new auth user --------------------------
-- Fires on auth.users insert (i.e. at sign-up, or when a user is created
-- directly in the Supabase dashboard) and creates the matching profiles row
-- immediately, using full_name/grade from the auth user's metadata if
-- present (supabase_service.sign_up passes them as options.data) or NULL
-- otherwise. SECURITY DEFINER is required: this runs as part of an INSERT
-- into auth.users, a context where the inserting role has no standing
-- insert permission on public.profiles under RLS.
--
-- database_service.create_profile upserts (not plain-inserts) specifically
-- because of this trigger: by the time the app's own explicit create_profile
-- call reaches the database after sign-up, this trigger has ALREADY created
-- the row - a plain insert would hit a duplicate-key conflict every time.

create or replace function public.handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = public
as $$
begin
  insert into public.profiles (id, full_name, grade)
  values (
    new.id,
    new.raw_user_meta_data ->> 'full_name',
    new.raw_user_meta_data ->> 'grade'
  )
  on conflict (id) do nothing;
  return new;
end;
$$;

drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
  after insert on auth.users
  for each row execute function public.handle_new_user();


-- one-time backfill for auth users that predate this trigger -----------------
-- Covers any auth.users row (e.g. created manually in the dashboard before
-- this migration ever ran) that doesn't have a matching profiles row yet.
-- Naturally idempotent: reruns simply find nothing left to backfill.

insert into public.profiles (id, full_name, grade)
select u.id, u.raw_user_meta_data ->> 'full_name', u.raw_user_meta_data ->> 'grade'
from auth.users u
left join public.profiles p on p.id = u.id
where p.id is null
on conflict (id) do nothing;


-- Tell PostgREST to drop its cached schema and pick up everything above
-- immediately, instead of waiting for its next periodic reload - this is
-- exactly what fixes a stale "Could not find the table ... in the schema
-- cache" (PGRST205) error right after running this migration.
NOTIFY pgrst, 'reload schema';
