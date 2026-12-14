-- Google projection/sync state. Links are one row per (provider, remote event) and per
-- (provider, local event); remote snapshots are kept verbatim so a changed remote copy can be
-- reviewed instead of overwriting local data (no last-write-wins).
CREATE TABLE external_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    provider TEXT NOT NULL,
    external_id TEXT NOT NULL,
    etag TEXT,
    last_synced_at TEXT NOT NULL,
    remote_snapshot_json TEXT NOT NULL DEFAULT '{}',
    conflict_state TEXT,
    UNIQUE (provider, external_id),
    UNIQUE (provider, event_id)
);

CREATE INDEX ix_external_links_conflicts
    ON external_links (provider, conflict_state)
    WHERE conflict_state IS NOT NULL;

CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
