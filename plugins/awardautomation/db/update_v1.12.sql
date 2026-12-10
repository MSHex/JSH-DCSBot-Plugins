-- awardautomation 1.12 -> 1.13
-- The server each configured name last resolved to, so a server whose DCS is
-- stopped (an agent node's instance is then in neither servers nor the bot)
-- still counts.
CREATE TABLE IF NOT EXISTS awardautomation_selectors (
    selector TEXT PRIMARY KEY,
    server_name TEXT NOT NULL,
    resolved_at TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'utc'),
    FOREIGN KEY (server_name) REFERENCES servers (server_name) ON UPDATE CASCADE ON DELETE CASCADE
);
