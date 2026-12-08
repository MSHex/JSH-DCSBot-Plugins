-- 2.2 -> 2.3: losses are remembered for the whole mission run.
-- `deaths` is now the running total since the mission started; the part
-- carried in from earlier connections is kept separately for the receipt.
ALTER TABLE hardcore_sessions ADD COLUMN IF NOT EXISTS inherited_deaths INTEGER NOT NULL DEFAULT 0;
