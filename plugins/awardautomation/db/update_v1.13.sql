-- awardautomation 1.13 -> 1.14
-- Logbook awards and qualifications already announced in the channel (or
-- recorded as old news on the first run), so each is posted once.
CREATE TABLE IF NOT EXISTS awardautomation_announced (
    kind TEXT NOT NULL,                 -- 'award' or 'qualification'
    player_ucid TEXT NOT NULL,
    item_id INTEGER NOT NULL,
    granted_at TIMESTAMP NOT NULL,
    posted BOOLEAN NOT NULL DEFAULT TRUE,
    announced_at TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'utc'),
    PRIMARY KEY (kind, player_ucid, item_id, granted_at),
    FOREIGN KEY (player_ucid) REFERENCES players (ucid) ON UPDATE CASCADE ON DELETE CASCADE
);
-- A kind is listed here once its existing rows were baselined.
CREATE TABLE IF NOT EXISTS awardautomation_announce_started (kind TEXT PRIMARY KEY);
