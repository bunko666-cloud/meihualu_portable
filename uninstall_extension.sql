-- Removes meihualu_portable installed via CREATE EXTENSION (plain files or pg_tle).
\set ON_ERROR_STOP on
DROP EXTENSION IF EXISTS meihualu_portable;
-- If it was registered with pg_tle, also unregister it (requires pgtle_admin):
-- SELECT pgtle.uninstall_extension('meihualu_portable');
