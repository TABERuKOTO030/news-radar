-- 消息雷达 · 重大消息推送（幂等）。只有 Edge Function（service role）能读写。
create table if not exists public.news_push_subs (
  id uuid primary key default gen_random_uuid(),
  token_hash text not null unique,
  endpoint text not null unique check (length(endpoint) < 1000),
  p256dh text not null check (length(p256dh) < 200),
  auth text not null check (length(auth) < 100),
  prefs jsonb not null default '{}'::jsonb check (pg_column_size(prefs) < 2000),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create table if not exists public.news_push_sent (
  sub_id uuid not null references public.news_push_subs(id) on delete cascade,
  k text not null,
  sent_at timestamptz not null default now(),
  primary key (sub_id, k)
);
create index if not exists news_push_sent_at on public.news_push_sent(sub_id, sent_at);
alter table public.news_push_subs enable row level security;
alter table public.news_push_sent enable row level security;
revoke all on public.news_push_subs, public.news_push_sent from anon, authenticated;
