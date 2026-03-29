-- ─────────────────────────────────────────────────────────────────
-- API Homelab — PostgreSQL Initialisation Script
-- Runs once when the postgres container is first created.
-- Tables are created by each FastAPI service on startup.
-- ─────────────────────────────────────────────────────────────────

-- Useful extensions
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- Verify the database is ready
SELECT 'API Homelab database initialised' AS status;
