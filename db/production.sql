-- =============================================================================
-- Research Resource Manager - date inițiale pentru producție (fără date de test)
-- Laboratorul 11, §4.5, KAN-207 - Homiuc Daniel
--
-- Conține exclusiv datele necesare funcționării aplicației:
--   1. categoriile de resurse (`resource_categories`);
--   2. setările globale implicite (`app_settings`).
-- Nu conține utilizatori de test, echipe, proiecte, resurse sau rezervări.
-- Contul inițial `SYSTEM_ADMIN` se creează separat cu `scripts/create_admin.py`.
--
-- Scriptul este idempotent (se poate rula repetat fără erori):
--   psql -d rrm -f db/schema.sql -f db/production.sql
--   # sau după migrările Alembic:
--   uv run alembic upgrade head
--   psql -d rrm -f db/production.sql
-- =============================================================================

BEGIN;

-- Categorii de resurse ---------------------------------------------------------
INSERT INTO resource_categories (id, code, name) OVERRIDING SYSTEM VALUE VALUES
 (1, 'HARDWARE',               'Echipamente hardware'),
 (2, 'HPC',                    'Calcul de înaltă performanță'),
 (3, 'ROOM',                   'Săli și spații'),
 (4, 'MEASUREMENT_INSTRUMENT', 'Instrumente de măsură')
ON CONFLICT (code) DO NOTHING;

SELECT setval(
    pg_get_serial_sequence('resource_categories', 'id'),
    COALESCE((SELECT max(id) FROM resource_categories), 1)
);

-- Setări globale implicite -----------------------------------------------------
INSERT INTO app_settings (key, value, updated_by) VALUES
 ('reminders.hoursBefore',            '[24, 1]'::jsonb,     NULL),
 ('auth.trustedDeviceDays',           '5'::jsonb,           NULL),
 ('auth.accessTokenMinutes',          '15'::jsonb,          NULL),
 ('calendar.maxRangeDays',            '31'::jsonb,          NULL),
 ('reservations.maxAdvanceDays',      '365'::jsonb,         NULL),
 ('notifications.emailRetryMinutes',  '[5, 15, 60]'::jsonb, NULL)
ON CONFLICT (key) DO NOTHING;

COMMIT;
