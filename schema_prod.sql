-- SAJ inverter fleet -> prod_main. ALL tables prefixed `saj_`. No FKs into customer tables.

create table if not exists saj_plant (
  plant_uid      text primary key,
  plant_name     text,
  owner_name     text,
  installer_name text,
  pv_power_wp    numeric,
  running_state  text,
  type_name      text,
  customer_id    text,           -- FK -> customer(customer_id) ON DELETE SET NULL; 1 customer -> many plants
  updated_at     timestamptz default now()
);

create table if not exists saj_device (
  device_sn      text primary key,
  plant_uid      text,
  device_type    text,           -- numeric category code from the portal
  alias          text,
  -- human-readable model info (from baseInverterDetail; filled lazily on fetch)
  model          text,           -- e.g. 'C6-100K-T9'
  rated_power_kw numeric,         -- e.g. 100
  phase_name     text,           -- 'Single-Phase' | 'Three-Phase'
  firmware       text,           -- e.g. 'v6.716'
  image_url      text,           -- product photo URL
  last_seen      timestamptz,
  updated_at     timestamptz default now()
);

create index if not exists saj_plant_customer_idx on saj_plant (customer_id);

create table if not exists saj_customer_device_map (
  id           bigserial primary key,
  customer_id  text not null,
  device_sn    text not null,
  plant_uid    text,
  match_method text,           -- 'name_exact' | 'manual' | 'serial' ...
  confidence   numeric,        -- 0..1
  verified     boolean default false,
  created_at   timestamptz default now(),
  unique (customer_id, device_sn)
);

create table if not exists saj_reading (
  device_sn   text        not null,
  ts          timestamptz not null,
  ac_power_w  numeric,
  pv_power_w  numeric,
  today_kwh   numeric,
  month_kwh   numeric,
  year_kwh    numeric,
  total_kwh   numeric,
  device_temp numeric,
  raw         jsonb,
  primary key (device_sn, ts)
);

-- The portal's OWN daily kWh (SAJ month energy chart, PV_PRODUCTION series),
-- mirrored one row per device-day. This is what the app serves as the daily
-- total; the value derived from saj_reading is only a fallback. Tiny, and not
-- pruned by retention, so it outlives the 5-min feed.
create table if not exists saj_daily_portal (
  device_sn  text not null,
  day        date not null,
  kwh        numeric,
  fetched_at timestamptz not null default now(),
  primary key (device_sn, day)
);

create index if not exists saj_daily_portal_day_idx on saj_daily_portal (day);

create index if not exists saj_reading_ts_idx on saj_reading (ts);
create index if not exists saj_map_customer_idx on saj_customer_device_map (customer_id);
