-- Calendar-owned schema. Times are UTC RFC 3339 strings; JSON columns hold plain JSON documents.
-- A recurrence master is one row with an rrule; an exception is a child row keyed by the original
-- instance start (unique per parent). Future occurrences are expanded on read, never materialized.
CREATE TABLE events (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    all_day INTEGER NOT NULL DEFAULT 0,
    timezone TEXT NOT NULL DEFAULT 'UTC',
    status TEXT NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed', 'tentative', 'cancelled')),
    reminders_json TEXT NOT NULL DEFAULT '[]',
    importance INTEGER NOT NULL DEFAULT 3 CHECK (importance BETWEEN 1 AND 5),
    hard_deadline_at TEXT,
    timing TEXT NOT NULL DEFAULT 'fixed' CHECK (timing IN ('fixed', 'limited', 'flexible')),
    reschedulable INTEGER NOT NULL DEFAULT 1,
    scheduling_windows_json TEXT NOT NULL DEFAULT '[]',
    scheduling_notes TEXT NOT NULL DEFAULT '',
    rrule TEXT,
    recurrence_parent_id TEXT REFERENCES events(id) ON DELETE CASCADE,
    recurrence_instance_start TEXT,
    related_sources_json TEXT NOT NULL DEFAULT '[]',
    related_people_json TEXT NOT NULL DEFAULT '[]',
    extra_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX ux_events_exception
    ON events (recurrence_parent_id, recurrence_instance_start)
    WHERE recurrence_parent_id IS NOT NULL;
CREATE INDEX ix_events_start ON events (start_at);
CREATE INDEX ix_events_parent ON events (recurrence_parent_id);
