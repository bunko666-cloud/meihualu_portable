-- Compare public function catalog of Rust meihualu (schema public) and meihualu_portable (schema given by :ps)
SET statement_timeout = '60s';
SET temp_file_limit = '1GB';
WITH r AS (
  SELECT p.proname, pg_get_function_arguments(p.oid) args, pg_get_function_result(p.oid) res, p.provolatile v, p.proparallel par, p.proisstrict st
  FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'public' AND p.proname LIKE 'meihualu\_%'),
q AS (
  SELECT p.proname, pg_get_function_arguments(p.oid) args, pg_get_function_result(p.oid) res, p.provolatile v, p.proparallel par, p.proisstrict st, l.lanname lang
  FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace JOIN pg_language l ON l.oid = p.prolang
  WHERE n.nspname = :'ps' AND p.proname LIKE 'meihualu\_%' AND p.proname NOT LIKE 'meihualu\_portable\_%')
SELECT coalesce(r.proname, q.proname) AS function, r.args = q.args AS args_same, r.res = q.res AS result_same,
       r.v = q.v AS volatility_same, r.par = q.par AS parallel_same, r.st = q.st AS strict_same, q.lang,
       r.proname IS NOT NULL AS in_rust, q.proname IS NOT NULL AS in_portable
FROM r FULL JOIN q USING (proname) ORDER BY 1;
SELECT (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname=:'ps' AND p.proname LIKE 'meihualu\_portable\_%') AS helper_functions;
