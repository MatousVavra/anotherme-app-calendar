-- Reminder delivery history owned by Calendar. One row per fired reminder, keyed by the event,
-- the occurrence start and the minutes before it; the Core idempotency key is derived the same way,
-- so a retry after a Core failure is the same notice, never a second one.
CREATE TABLE reminder_deliveries (
    event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    occurrence_start TEXT NOT NULL,
    minutes INTEGER NOT NULL,
    sent_at TEXT NOT NULL,
    PRIMARY KEY (event_id, occurrence_start, minutes)
);
