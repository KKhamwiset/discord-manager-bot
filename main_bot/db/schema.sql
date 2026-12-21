-- Mochi Bot PostgreSQL schema. Idempotent: applied on every bot start.
-- Discord snowflakes are stored as BIGINT.

-- Per-guild channel/command access control (was Mongo `guild_config`).
CREATE TABLE IF NOT EXISTS guild_config (
    guild_id BIGINT PRIMARY KEY,
    mode     TEXT   NOT NULL DEFAULT 'all'          -- 'all' | 'whitelist'
);

CREATE TABLE IF NOT EXISTS guild_tnt_user (
    guild_id BIGINT NOT NULL REFERENCES guild_config(guild_id) ON DELETE CASCADE,
    user_id  BIGINT NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS guild_channel (
    id         BIGSERIAL PRIMARY KEY,
    guild_id   BIGINT NOT NULL REFERENCES guild_config(guild_id) ON DELETE CASCADE,
    channel_id BIGINT NOT NULL,
    cmd_mode   TEXT   NOT NULL DEFAULT 'only',       -- 'all' | 'only' | 'exclude'
    UNIQUE (guild_id, channel_id)
);

CREATE TABLE IF NOT EXISTS guild_channel_command (
    id               BIGSERIAL PRIMARY KEY,
    guild_channel_id BIGINT NOT NULL REFERENCES guild_channel(id) ON DELETE CASCADE,
    command          TEXT   NOT NULL,
    UNIQUE (guild_channel_id, command)
);

-- Dashboard on/off switches for commands (was `command_config`).
CREATE TABLE IF NOT EXISTS command_config (
    command_name TEXT PRIMARY KEY,
    enabled      BOOLEAN NOT NULL DEFAULT TRUE,
    updated_by   TEXT,
    updated_at   TIMESTAMPTZ
);

-- Users allowed to run privileged actions per guild (was `authorize_user`:
-- {guild_id, user_id: [..]}). Nothing in the bot reads it yet; kept so the data survives.
CREATE TABLE IF NOT EXISTS authorized_user (
    guild_id BIGINT NOT NULL,
    user_id  BIGINT NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);

-- KMUTNB student ID used for the exam-schedule lookup (was `std_id`).
CREATE TABLE IF NOT EXISTS student_id (
    user_id BIGINT PRIMARY KEY,
    std_id  TEXT   NOT NULL
);

-- One row per weekly class meeting (was `schedules`: one doc per user with a
-- Mon..Sun array of {name,time,room,professor}).
CREATE TABLE IF NOT EXISTS schedule_class (
    id         BIGSERIAL PRIMARY KEY,
    user_id    BIGINT NOT NULL,
    day        TEXT   NOT NULL CHECK (day IN ('Mon','Tue','Wed','Thu','Fri','Sat','Sun')),
    name       TEXT   NOT NULL,
    time_range TEXT   NOT NULL,
    room       TEXT   NOT NULL DEFAULT 'ไม่ระบุ',
    professor  TEXT   NOT NULL DEFAULT 'ไม่ระบุ'
);
-- Section of this meeting: 'S.1' lecture, 'L.1' lab, '' unknown. Added after the table
-- shipped, so it is an ALTER that existing databases pick up on the next bot start.
ALTER TABLE schedule_class ADD COLUMN IF NOT EXISTS section TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS schedule_class_user_idx ON schedule_class (user_id);

-- (was `easycard`: one doc per guild with an `easycards` array)
CREATE TABLE IF NOT EXISTS easycard (
    guild_id    BIGINT NOT NULL,
    user_id     BIGINT NOT NULL,
    card_number TEXT   NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);

-- (was `restaurant_choices`: one doc per guild with a `restaurant` array)
CREATE TABLE IF NOT EXISTS restaurant (
    id       BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    name     TEXT   NOT NULL,
    type     TEXT   NOT NULL CHECK (type IN ('sr','ssr'))
);
CREATE UNIQUE INDEX IF NOT EXISTS restaurant_unique_idx ON restaurant (guild_id, lower(name), type);
