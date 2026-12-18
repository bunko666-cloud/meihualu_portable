-- meihualu_portable 0.1.1 plain psql installer (no extension directory access needed; no superuser needed if you may CREATE in the database)
-- Usage: psql -X -d YOURDB -f install_plain.sql
-- Creates schema "meihualu_portable" and creates the functions there directly (not registered as an extension).
-- To use another schema name, replace the identifier meihualu_portable below (schema name only) before running.
\set ON_ERROR_STOP on
BEGIN;
CREATE SCHEMA IF NOT EXISTS meihualu_portable;
SET LOCAL search_path = meihualu_portable, pg_catalog;

-- ===== internal helpers (prefix meihualu_portable_) =====

-- timestamptz -> microseconds since 2000-01-01 (the internal PostgreSQL representation, as used by Rust meihualu).
-- (Since 0.1.1 +/-infinity never reach this helper: the public functions reject them first.)
CREATE FUNCTION meihualu_portable.meihualu_portable_ts_us(t timestamptz) RETURNS bigint LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT AS $f$
  SELECT CASE WHEN t = 'infinity'::timestamptz THEN 9223372036854775807::bigint
              WHEN t = '-infinity'::timestamptz THEN (-9223372036854775807::bigint - 1)
              ELSE ((extract(epoch FROM t) - 946684800) * 1000000)::bigint END
$f$;

-- microseconds -> timestamptz (inverse of the above)
CREATE FUNCTION meihualu_portable.meihualu_portable_us_ts(u bigint) RETURNS timestamptz LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT AS $f$
  SELECT CASE WHEN u = 9223372036854775807::bigint THEN 'infinity'::timestamptz
              WHEN u = (-9223372036854775807::bigint - 1) THEN '-infinity'::timestamptz
              ELSE '2000-01-01 00:00:00+00'::timestamptz + u * interval '1 microsecond' END
$f$;

-- wrapping int64 subtraction, as performed by Rust meihualu (release build) when timestamps are +/-infinity
CREATE FUNCTION meihualu_portable.meihualu_portable_sub(a bigint, b bigint) RETURNS bigint LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT AS $f$
  SELECT CASE WHEN a::numeric - b::numeric > 9223372036854775807::numeric THEN (a::numeric - b::numeric - 18446744073709551616::numeric)::bigint
              WHEN a::numeric - b::numeric < -9223372036854775808::numeric THEN (a::numeric - b::numeric + 18446744073709551616::numeric)::bigint
              ELSE (a - b) END
$f$;

-- seconds (float8) -> microseconds: (s * 1e6).round() as i64 (Rust: round half away from zero, saturating cast)
CREATE FUNCTION meihualu_portable.meihualu_portable_secs_us(s double precision) RETURNS bigint LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT AS $f$
  SELECT CASE WHEN round(s::numeric * 1000000) > 9223372036854775807::numeric THEN 9223372036854775807::bigint
              WHEN round(s::numeric * 1000000) < -9223372036854775808::numeric THEN (-9223372036854775807::bigint - 1)
              ELSE round(s::numeric * 1000000)::bigint END
$f$;

-- flatten any array (multi-dimensional arrays are flattened, as the Rust/pgrx Array iterator does); NULL elements kept
CREATE FUNCTION meihualu_portable.meihualu_portable_flat_ts(a timestamptz[]) RETURNS timestamptz[] LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  SELECT coalesce(array_agg(x ORDER BY o), '{}'::timestamptz[]) FROM unnest(a) WITH ORDINALITY AS u(x, o)
$f$;
CREATE FUNCTION meihualu_portable.meihualu_portable_flat_text(a text[]) RETURNS text[] LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  SELECT coalesce(array_agg(x ORDER BY o), '{}'::text[]) FROM unnest(a) WITH ORDINALITY AS u(x, o)
$f$;
CREATE FUNCTION meihualu_portable.meihualu_portable_flat_i32(a int[]) RETURNS int[] LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  SELECT coalesce(array_agg(x ORDER BY o), '{}'::int[]) FROM unnest(a) WITH ORDINALITY AS u(x, o)
$f$;

-- non-NULL timestamps -> bigint microseconds, sorted ascending (stable)
CREATE FUNCTION meihualu_portable.meihualu_portable_sorted_us(a timestamptz[]) RETURNS bigint[] LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  SELECT coalesce(array_agg(meihualu_portable.meihualu_portable_ts_us(x) ORDER BY meihualu_portable.meihualu_portable_ts_us(x), o), '{}'::bigint[])
  FROM unnest(a) WITH ORDINALITY AS u(x, o) WHERE x IS NOT NULL
$f$;

-- (ts, event) pairs where both are non-NULL, zipped by position up to the shorter array, sorted by ts (stable).
-- Result jsonb array of [us, event].
CREATE FUNCTION meihualu_portable.meihualu_portable_sorted_events(ts timestamptz[], ev text[]) RETURNS jsonb LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  WITH t AS (SELECT x, o FROM unnest(ts) WITH ORDINALITY AS u(x, o)),
       e AS (SELECT x, o FROM unnest(ev) WITH ORDINALITY AS u(x, o)),
       p AS (SELECT meihualu_portable.meihualu_portable_ts_us(t.x) AS us, e.x AS ev, t.o
             FROM t JOIN e ON e.o = t.o WHERE t.x IS NOT NULL AND e.x IS NOT NULL)
  SELECT coalesce(jsonb_agg(jsonb_build_array(us, ev) ORDER BY us, o), '[]'::jsonb) FROM p
$f$;

-- funnel step index of each (ts, event) pair: first position of the event in steps (NULL step entries ignored), -1 if absent.
-- Returns jsonb array of [us, idx] for idx >= 0, sorted by ts (stable).
CREATE FUNCTION meihualu_portable.meihualu_portable_funnel_pairs(ts timestamptz[], ev text[], steps text[]) RETURNS jsonb LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  WITH t AS (SELECT x, o FROM unnest(ts) WITH ORDINALITY AS u(x, o)),
       e AS (SELECT x, o FROM unnest(ev) WITH ORDINALITY AS u(x, o)),
       s AS (SELECT x, row_number() OVER (ORDER BY o) - 1 AS k FROM unnest(steps) WITH ORDINALITY AS u(x, o) WHERE x IS NOT NULL),
       p AS (SELECT meihualu_portable.meihualu_portable_ts_us(t.x) AS us,
                    coalesce((SELECT min(s.k) FROM s WHERE s.x = e.x), -1) AS idx, t.o
             FROM t JOIN e ON e.o = t.o WHERE t.x IS NOT NULL AND e.x IS NOT NULL)
  SELECT coalesce(jsonb_agg(jsonb_build_array(us, idx) ORDER BY us, o), '[]'::jsonb) FROM p WHERE idx >= 0
$f$;
CREATE FUNCTION meihualu_portable.meihualu_portable_funnel_pairs_i32(ts timestamptz[], ev int[], steps int[]) RETURNS jsonb LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  WITH t AS (SELECT x, o FROM unnest(ts) WITH ORDINALITY AS u(x, o)),
       e AS (SELECT x, o FROM unnest(ev) WITH ORDINALITY AS u(x, o)),
       s AS (SELECT x, row_number() OVER (ORDER BY o) - 1 AS k FROM unnest(steps) WITH ORDINALITY AS u(x, o) WHERE x IS NOT NULL),
       p AS (SELECT meihualu_portable.meihualu_portable_ts_us(t.x) AS us,
                    coalesce((SELECT min(s.k) FROM s WHERE s.x = e.x), -1) AS idx, t.o
             FROM t JOIN e ON e.o = t.o WHERE t.x IS NOT NULL AND e.x IS NOT NULL)
  SELECT coalesce(jsonb_agg(jsonb_build_array(us, idx) ORDER BY us, o), '[]'::jsonb) FROM p WHERE idx >= 0
$f$;

-- core windowFunnel; returns jsonb [max_reached, [elapsed_us...]]
CREATE FUNCTION meihualu_portable.meihualu_portable_eval_funnel(pairs jsonb, num_steps int, window_us bigint, mode text) RETURNS jsonb
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $f$
DECLARE
  best_start bigint[];
  has_start boolean[];
  best_last bigint[];
  best_times jsonb[];
  max_reached int := 0;
  max_times jsonb := '[]'::jsonb;
  n int := jsonb_array_length(pairs);
  i int; k int;
  t bigint; s int;
  start_t bigint;
  within_window boolean; time_ok boolean; should_update boolean;
  sd boolean := (mode = 'strict_deduplication');
  so boolean := (mode = 'strict_order');
  si boolean := (mode = 'strict_increase');
BEGIN
  IF num_steps = 0 OR n = 0 OR window_us < 0 THEN
    RETURN jsonb_build_array(0, '[]'::jsonb);
  END IF;
  best_start := array_fill(0::bigint, ARRAY[num_steps]);
  has_start := array_fill(false, ARRAY[num_steps]);
  best_last := array_fill(0::bigint, ARRAY[num_steps]);
  best_times := array_fill('[]'::jsonb, ARRAY[num_steps]);
  FOR i IN 0..n - 1 LOOP
    t := (pairs -> i ->> 0)::bigint;
    s := (pairs -> i ->> 1)::int;
    CONTINUE WHEN s < 0;
    IF sd THEN
      IF s > 0 AND has_start[s + 1] THEN
        has_start[s + 1] := false;
      END IF;
    END IF;
    IF so THEN
      FOR k IN 0..num_steps - 1 LOOP
        IF has_start[k + 1] AND k + 1 <> s AND s <> 0 THEN
          has_start[k + 1] := false;
        END IF;
      END LOOP;
    END IF;
    IF s = 0 THEN
      has_start[1] := true;
      best_start[1] := t;
      best_last[1] := t;
      best_times[1] := '[0]'::jsonb;
      IF max_reached = 0 THEN
        max_reached := 1;
        max_times := '[0]'::jsonb;
      END IF;
    ELSIF has_start[s] THEN
      start_t := best_start[s];
      within_window := t >= start_t AND meihualu_portable.meihualu_portable_sub(t, start_t) <= window_us;
      IF si THEN
        time_ok := t > best_last[s];
      ELSE
        time_ok := t >= best_last[s];
      END IF;
      IF within_window AND time_ok THEN
        should_update := (NOT has_start[s + 1]) OR (start_t >= best_start[s + 1]);
        IF should_update THEN
          has_start[s + 1] := true;
          best_start[s + 1] := start_t;
          best_last[s + 1] := t;
          best_times[s + 1] := best_times[s] || to_jsonb(meihualu_portable.meihualu_portable_sub(t, start_t));
          IF s + 1 > max_reached THEN
            max_reached := s + 1;
            max_times := best_times[s + 1];
          END IF;
        END IF;
      END IF;
    END IF;
  END LOOP;
  RETURN jsonb_build_array(max_reached, max_times);
END $f$;

CREATE FUNCTION meihualu_portable.meihualu_portable_check_funnel_mode(mode text) RETURNS void LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $f$
BEGIN
  IF mode NOT IN ('default', '', 'strict_order', 'strict_deduplication', 'strict_increase') THEN
    RAISE EXCEPTION 'invalid funnel mode ''%'': expected ''default'', ''strict_order'', ''strict_deduplication'', or ''strict_increase''', mode
      USING ERRCODE = 'XX000';
  END IF;
END $f$;

CREATE FUNCTION meihualu_portable.meihualu_portable_count_steps(steps anyarray) RETURNS int LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  SELECT count(*)::int FROM unnest(steps) x WHERE x IS NOT NULL
$f$;

-- 0.1.1: NULL arguments that are not allowed raise SQLSTATE 22004 (null_value_not_allowed)
-- with the message <function_name>: argument "<param>" must not be NULL (same as Rust meihualu 0.1.1 and lanque 0.1.2).
CREATE FUNCTION meihualu_portable.meihualu_portable_null_arg(fn_name text, arg_name text) RETURNS void LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $f$
BEGIN
  RAISE EXCEPTION '%: argument "%" must not be NULL', fn_name, arg_name
    USING ERRCODE = '22004';
END $f$;
-- 0.1.1: reject +/-infinity timestamps inside a timestamptz[] argument (SQLSTATE 22008), same message as Rust meihualu 0.1.1.
-- NULL arguments are handled before this check (STRICT functions return NULL; the non-STRICT functions raise their
-- existing NULL-argument errors first), so NULL is always checked before infinity. NULL elements are ignored.
CREATE FUNCTION meihualu_portable.meihualu_portable_reject_inf_ts(ts timestamptz[], fn_name text, arg text) RETURNS void LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $f$
BEGIN
  IF ts IS NOT NULL AND EXISTS (SELECT 1 FROM unnest(ts) x WHERE x IS NOT NULL AND NOT isfinite(x)) THEN
    RAISE EXCEPTION '%: infinite timestamp is not supported (argument "%")', fn_name, arg
      USING ERRCODE = 'datetime_field_overflow',
            HINT = 'Remove ''infinity'' or ''-infinity'' from the timestamp array.';
  END IF;
END $f$;

-- ===== 1. Event funnel =====

CREATE FUNCTION meihualu_portable.meihualu_window_funnel(window_secs double precision, ts timestamptz[], events text[], steps text[], mode text DEFAULT 'default')
RETURNS int LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE AS $f$
DECLARE ns int;
BEGIN
  PERFORM meihualu_portable.meihualu_portable_reject_inf_ts(ts, 'meihualu_window_funnel', 'ts');
  PERFORM meihualu_portable.meihualu_portable_check_funnel_mode(mode);
  ns := meihualu_portable.meihualu_portable_count_steps(steps);
  IF ns = 0 OR window_secs < 0.0::float8 OR window_secs = 'NaN'::float8 OR window_secs = 'Infinity'::float8 OR window_secs = '-Infinity'::float8 THEN
    RETURN 0;
  END IF;
  RETURN ((meihualu_portable.meihualu_portable_eval_funnel(meihualu_portable.meihualu_portable_funnel_pairs(ts, events, steps), ns,
           meihualu_portable.meihualu_portable_secs_us(window_secs), mode)) ->> 0)::int;
END $f$;

CREATE FUNCTION meihualu_portable.meihualu_window_funnel_i32(window_secs double precision, ts timestamptz[], events int[], steps int[], mode text DEFAULT 'default')
RETURNS int LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE AS $f$
DECLARE ns int;
BEGIN
  PERFORM meihualu_portable.meihualu_portable_reject_inf_ts(ts, 'meihualu_window_funnel_i32', 'ts');
  PERFORM meihualu_portable.meihualu_portable_check_funnel_mode(mode);
  ns := meihualu_portable.meihualu_portable_count_steps(steps);
  IF ns = 0 OR window_secs < 0.0::float8 OR window_secs = 'NaN'::float8 OR window_secs = 'Infinity'::float8 OR window_secs = '-Infinity'::float8 THEN
    RETURN 0;
  END IF;
  RETURN ((meihualu_portable.meihualu_portable_eval_funnel(meihualu_portable.meihualu_portable_funnel_pairs_i32(ts, events, steps), ns,
           meihualu_portable.meihualu_portable_secs_us(window_secs), mode)) ->> 0)::int;
END $f$;

CREATE FUNCTION meihualu_portable.meihualu_funnel_step_times(window_secs double precision, ts timestamptz[], events text[], steps text[])
RETURNS double precision[] LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE AS $f$
DECLARE ns int; r jsonb;
BEGIN
  PERFORM meihualu_portable.meihualu_portable_reject_inf_ts(ts, 'meihualu_funnel_step_times', 'ts');
  ns := meihualu_portable.meihualu_portable_count_steps(steps);
  IF ns = 0 OR window_secs < 0.0::float8 OR window_secs = 'NaN'::float8 OR window_secs = 'Infinity'::float8 OR window_secs = '-Infinity'::float8 THEN
    RETURN '{}'::double precision[];
  END IF;
  r := (meihualu_portable.meihualu_portable_eval_funnel(meihualu_portable.meihualu_portable_funnel_pairs(ts, events, steps), ns,
         meihualu_portable.meihualu_portable_secs_us(window_secs), 'default')) -> 1;
  RETURN ARRAY(SELECT (v::text)::float8 / 1000000.0 FROM jsonb_array_elements(r) WITH ORDINALITY AS e(v, o) ORDER BY o);
END $f$;

-- max_steps chooses the length of the returned array; values above 10000000 are rejected (SQLSTATE 54000),
-- the same limit and message as Rust meihualu 0.1.1 (Rust meihualu 0.1.0 aborted the backend for very large max_steps).
CREATE FUNCTION meihualu_portable.meihualu_funnel_counts(max_steps int, reached_steps int[])
RETURNS bigint[] LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE AS $f$
DECLARE r int; m int; k int; counts bigint[];
BEGIN
  IF max_steps <= 0 THEN
    RETURN '{}'::bigint[];
  END IF;
  IF max_steps > 10000000 THEN
    RAISE EXCEPTION 'meihualu_funnel_counts: max_steps % is too large (limit 10000000)', max_steps
      USING ERRCODE = '54000';
  END IF;
  m := max_steps;
  counts := array_fill(0::bigint, ARRAY[m]);
  FOR r IN SELECT x FROM unnest(reached_steps) x LOOP
    IF r IS NOT NULL AND r > 0 THEN
      FOR k IN 1..least(r, m) LOOP
        counts[k] := counts[k] + 1;
      END LOOP;
    END IF;
  END LOOP;
  RETURN counts;
END $f$;

CREATE FUNCTION meihualu_portable.meihualu_retention(ts timestamptz[], events text[], anchor_event text, return_event text, bucket_secs double precision, num_buckets int)
RETURNS boolean[] LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE AS $f$
DECLARE
  n int; bucket_us bigint; t0 bigint; flags boolean[];
  ta timestamptz[]; ea text[]; i int; lim int; e text; u bigint; b numeric;
BEGIN
  PERFORM meihualu_portable.meihualu_portable_reject_inf_ts(ts, 'meihualu_retention', 'ts');
  IF num_buckets <= 0 OR bucket_secs <= 0.0::float8 OR bucket_secs = 'NaN'::float8 OR bucket_secs = 'Infinity'::float8 OR bucket_secs = '-Infinity'::float8 THEN
    RETURN '{}'::boolean[];
  END IF;
  n := num_buckets;
  IF num_buckets > 10000000 THEN
    RAISE EXCEPTION 'meihualu_retention: num_buckets % is too large (limit 10000000)', num_buckets
      USING ERRCODE = '54000';
  END IF;
  bucket_us := meihualu_portable.meihualu_portable_secs_us(bucket_secs);
  IF bucket_us <= 0 THEN
    RETURN array_fill(false, ARRAY[n]);
  END IF;
  ta := meihualu_portable.meihualu_portable_flat_ts(ts);
  ea := meihualu_portable.meihualu_portable_flat_text(events);
  lim := least(coalesce(array_length(ta, 1), 0), coalesce(array_length(ea, 1), 0));
  FOR i IN 1..lim LOOP
    IF ta[i] IS NOT NULL AND ea[i] IS NOT NULL THEN
      u := meihualu_portable.meihualu_portable_ts_us(ta[i]);
      IF ea[i] = anchor_event THEN
        IF t0 IS NULL THEN t0 := u; ELSE t0 := least(t0, u); END IF;
      END IF;
    END IF;
  END LOOP;
  flags := array_fill(false, ARRAY[n]);
  IF t0 IS NULL THEN
    RETURN flags;
  END IF;
  flags[1] := true;
  FOR i IN 1..lim LOOP
    IF ta[i] IS NOT NULL AND ea[i] IS NOT NULL AND ea[i] = return_event THEN
      u := meihualu_portable.meihualu_portable_ts_us(ta[i]);
      IF u >= t0 THEN
        b := floor(meihualu_portable.meihualu_portable_sub(u, t0)::numeric / bucket_us::numeric);
        IF b >= 0 AND b < n THEN
          flags[b::int + 1] := true;
        END IF;
      END IF;
    END IF;
  END LOOP;
  RETURN flags;
END $f$;

-- ===== 2. Sessionization =====

CREATE FUNCTION meihualu_portable.meihualu_portable_check_timeout(timeout_secs double precision) RETURNS void LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $f$
BEGIN
  IF timeout_secs < 0.0::float8 OR timeout_secs = 'NaN'::float8 OR timeout_secs = 'Infinity'::float8 OR timeout_secs = '-Infinity'::float8 THEN
    RAISE EXCEPTION 'timeout_secs must be non-negative and finite' USING ERRCODE = 'XX000';
  END IF;
END $f$;

CREATE FUNCTION meihualu_portable.meihualu_session_ids(ts timestamptz[], timeout_secs double precision)
RETURNS int[] LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE AS $f$
DECLARE
  a timestamptz[]; n int; timeout_us bigint;
  us bigint[]; pos int[]; m int; i int; sid int; prev bigint;
  out int[];
BEGIN
  PERFORM meihualu_portable.meihualu_portable_reject_inf_ts(ts, 'meihualu_session_ids', 'ts');
  PERFORM meihualu_portable.meihualu_portable_check_timeout(timeout_secs);
  timeout_us := meihualu_portable.meihualu_portable_secs_us(timeout_secs);
  a := meihualu_portable.meihualu_portable_flat_ts(ts);
  n := coalesce(array_length(a, 1), 0);
  IF n = 0 THEN RETURN '{}'::int[]; END IF;
  out := array_fill(NULL::int, ARRAY[n]);
  SELECT coalesce(array_agg(meihualu_portable.meihualu_portable_ts_us(x) ORDER BY meihualu_portable.meihualu_portable_ts_us(x), o), '{}'::bigint[]),
         coalesce(array_agg(o::int ORDER BY meihualu_portable.meihualu_portable_ts_us(x), o), '{}'::int[])
    INTO us, pos
    FROM unnest(a) WITH ORDINALITY AS u(x, o) WHERE x IS NOT NULL;
  m := coalesce(array_length(us, 1), 0);
  IF m = 0 THEN RETURN out; END IF;
  sid := 1;
  prev := us[1];
  out[pos[1]] := sid;
  FOR i IN 2..m LOOP
    IF meihualu_portable.meihualu_portable_sub(us[i], prev) > timeout_us THEN
      sid := sid + 1;
    END IF;
    out[pos[i]] := sid;
    prev := us[i];
  END LOOP;
  RETURN out;
END $f$;

CREATE FUNCTION meihualu_portable.meihualu_session_count(ts timestamptz[], timeout_secs double precision)
RETURNS int LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE AS $f$
DECLARE v bigint[]; m int; c int; i int; timeout_us bigint;
BEGIN
  PERFORM meihualu_portable.meihualu_portable_reject_inf_ts(ts, 'meihualu_session_count', 'ts');
  PERFORM meihualu_portable.meihualu_portable_check_timeout(timeout_secs);
  timeout_us := meihualu_portable.meihualu_portable_secs_us(timeout_secs);
  v := meihualu_portable.meihualu_portable_sorted_us(meihualu_portable.meihualu_portable_flat_ts(ts));
  m := coalesce(array_length(v, 1), 0);
  IF m = 0 THEN RETURN 0; END IF;
  c := 1;
  FOR i IN 2..m LOOP
    IF meihualu_portable.meihualu_portable_sub(v[i], v[i - 1]) > timeout_us THEN c := c + 1; END IF;
  END LOOP;
  RETURN c;
END $f$;

CREATE FUNCTION meihualu_portable.meihualu_session_durations(ts timestamptz[], timeout_secs double precision)
RETURNS double precision[] LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE AS $f$
DECLARE v bigint[]; m int; i int; timeout_us bigint; durs double precision[] := '{}'; s_start bigint; s_end bigint;
BEGIN
  PERFORM meihualu_portable.meihualu_portable_reject_inf_ts(ts, 'meihualu_session_durations', 'ts');
  PERFORM meihualu_portable.meihualu_portable_check_timeout(timeout_secs);
  timeout_us := meihualu_portable.meihualu_portable_secs_us(timeout_secs);
  v := meihualu_portable.meihualu_portable_sorted_us(meihualu_portable.meihualu_portable_flat_ts(ts));
  m := coalesce(array_length(v, 1), 0);
  IF m = 0 THEN RETURN '{}'::double precision[]; END IF;
  s_start := v[1]; s_end := v[1];
  FOR i IN 2..m LOOP
    IF meihualu_portable.meihualu_portable_sub(v[i], s_end) > timeout_us THEN
      durs := durs || (meihualu_portable.meihualu_portable_sub(s_end, s_start)::float8 / 1000000.0);
      s_start := v[i]; s_end := v[i];
    ELSE
      s_end := v[i];
    END IF;
  END LOOP;
  durs := durs || (meihualu_portable.meihualu_portable_sub(s_end, s_start)::float8 / 1000000.0);
  RETURN durs;
END $f$;

CREATE FUNCTION meihualu_portable.meihualu_session_bounds(ts timestamptz[], timeout_secs double precision)
RETURNS tstzrange[] LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE AS $f$
DECLARE v bigint[]; m int; i int; timeout_us bigint; out tstzrange[] := '{}'; s_start bigint; s_end bigint;
BEGIN
  PERFORM meihualu_portable.meihualu_portable_reject_inf_ts(ts, 'meihualu_session_bounds', 'ts');
  PERFORM meihualu_portable.meihualu_portable_check_timeout(timeout_secs);
  timeout_us := meihualu_portable.meihualu_portable_secs_us(timeout_secs);
  v := meihualu_portable.meihualu_portable_sorted_us(meihualu_portable.meihualu_portable_flat_ts(ts));
  m := coalesce(array_length(v, 1), 0);
  IF m = 0 THEN RETURN '{}'::tstzrange[]; END IF;
  s_start := v[1]; s_end := v[1];
  FOR i IN 2..m LOOP
    IF meihualu_portable.meihualu_portable_sub(v[i], s_end) > timeout_us THEN
      out := out || tstzrange(meihualu_portable.meihualu_portable_us_ts(s_start), meihualu_portable.meihualu_portable_us_ts(s_end), '[]');
      s_start := v[i]; s_end := v[i];
    ELSE
      s_end := v[i];
    END IF;
  END LOOP;
  out := out || tstzrange(meihualu_portable.meihualu_portable_us_ts(s_start), meihualu_portable.meihualu_portable_us_ts(s_end), '[]');
  RETURN out;
END $f$;

CREATE FUNCTION meihualu_portable.meihualu_session_bounce_rate(ts timestamptz[], timeout_secs double precision)
RETURNS double precision LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE AS $f$
DECLARE v bigint[]; m int; i int; timeout_us bigint; total bigint := 0; bounce bigint := 0; cur bigint := 1; prev bigint;
BEGIN
  PERFORM meihualu_portable.meihualu_portable_reject_inf_ts(ts, 'meihualu_session_bounce_rate', 'ts');
  PERFORM meihualu_portable.meihualu_portable_check_timeout(timeout_secs);
  timeout_us := meihualu_portable.meihualu_portable_secs_us(timeout_secs);
  v := meihualu_portable.meihualu_portable_sorted_us(meihualu_portable.meihualu_portable_flat_ts(ts));
  m := coalesce(array_length(v, 1), 0);
  IF m = 0 THEN RETURN NULL; END IF;
  prev := v[1];
  FOR i IN 2..m LOOP
    IF meihualu_portable.meihualu_portable_sub(v[i], prev) > timeout_us THEN
      total := total + 1;
      IF cur = 1 THEN bounce := bounce + 1; END IF;
      cur := 1;
    ELSE
      cur := cur + 1;
    END IF;
    prev := v[i];
  END LOOP;
  total := total + 1;
  IF cur = 1 THEN bounce := bounce + 1; END IF;
  RETURN bounce::float8 / total::float8;
END $f$;

-- ===== 3. Path & sequence analysis =====

CREATE FUNCTION meihualu_portable.meihualu_path_transitions(ts timestamptz[], events text[], timeout_secs double precision DEFAULT NULL, dedup_consecutive boolean DEFAULT true)
RETURNS text[] LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $f$
DECLARE timeout_us bigint; items jsonb; n int; i int; edges text[] := '{}'; prev_t bigint; prev_e text; t bigint; e text; brk boolean;
BEGIN
  IF ts IS NULL THEN PERFORM meihualu_portable.meihualu_portable_null_arg('meihualu_path_transitions', 'ts'); END IF;
  IF events IS NULL THEN PERFORM meihualu_portable.meihualu_portable_null_arg('meihualu_path_transitions', 'events'); END IF;
  IF dedup_consecutive IS NULL THEN PERFORM meihualu_portable.meihualu_portable_null_arg('meihualu_path_transitions', 'dedup_consecutive'); END IF;
  PERFORM meihualu_portable.meihualu_portable_reject_inf_ts(ts, 'meihualu_path_transitions', 'ts');
  IF timeout_secs IS NOT NULL THEN
    IF timeout_secs < 0.0::float8 OR timeout_secs = 'NaN'::float8 OR timeout_secs = 'Infinity'::float8 OR timeout_secs = '-Infinity'::float8 THEN
      RAISE EXCEPTION 'timeout_secs must be non-negative and finite' USING ERRCODE = 'XX000';
    END IF;
    timeout_us := meihualu_portable.meihualu_portable_secs_us(timeout_secs);
  END IF;
  items := meihualu_portable.meihualu_portable_sorted_events(meihualu_portable.meihualu_portable_flat_ts(ts), meihualu_portable.meihualu_portable_flat_text(events));
  n := jsonb_array_length(items);
  IF n < 2 THEN RETURN '{}'::text[]; END IF;
  prev_t := (items -> 0 ->> 0)::bigint;
  prev_e := items -> 0 ->> 1;
  FOR i IN 1..n - 1 LOOP
    t := (items -> i ->> 0)::bigint;
    e := items -> i ->> 1;
    brk := timeout_us IS NOT NULL AND meihualu_portable.meihualu_portable_sub(t, prev_t) > timeout_us;
    IF brk THEN
      prev_t := t; prev_e := e;
      CONTINUE;
    END IF;
    IF dedup_consecutive AND e = prev_e THEN
      prev_t := t;
      CONTINUE;
    END IF;
    edges := edges || (prev_e || ' -> ' || e);
    prev_t := t; prev_e := e;
  END LOOP;
  RETURN edges;
END $f$;

CREATE FUNCTION meihualu_portable.meihualu_path_compact(ts timestamptz[], events text[], max_len int DEFAULT 10, dedup_consecutive boolean DEFAULT true)
RETURNS text LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE AS $f$
DECLARE items jsonb; n int; i int; e text; prev_e text; cnt int := 0; out text := '';
BEGIN
  PERFORM meihualu_portable.meihualu_portable_reject_inf_ts(ts, 'meihualu_path_compact', 'ts');
  IF max_len <= 0 THEN RETURN ''; END IF;
  items := meihualu_portable.meihualu_portable_sorted_events(meihualu_portable.meihualu_portable_flat_ts(ts), meihualu_portable.meihualu_portable_flat_text(events));
  n := jsonb_array_length(items);
  IF n = 0 THEN RETURN ''; END IF;
  FOR i IN 0..n - 1 LOOP
    e := items -> i ->> 1;
    IF dedup_consecutive AND prev_e IS NOT NULL AND prev_e = e THEN
      CONTINUE;
    END IF;
    IF cnt > 0 THEN out := out || ' -> '; END IF;
    out := out || e;
    prev_e := e;
    cnt := cnt + 1;
    EXIT WHEN cnt >= max_len;
  END LOOP;
  RETURN out;
END $f$;

CREATE FUNCTION meihualu_portable.meihualu_sequence_match(ts timestamptz[], events text[], pattern text[], max_gap_secs double precision DEFAULT NULL)
RETURNS boolean LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $f$
DECLARE pat text[]; m int; gap_us bigint; items jsonb; n int; i int; k int; t bigint; e text;
  st bigint[]; has boolean[]; prev_t bigint; gap_ok boolean;
BEGIN
  IF ts IS NULL THEN PERFORM meihualu_portable.meihualu_portable_null_arg('meihualu_sequence_match', 'ts'); END IF;
  IF events IS NULL THEN PERFORM meihualu_portable.meihualu_portable_null_arg('meihualu_sequence_match', 'events'); END IF;
  IF pattern IS NULL THEN PERFORM meihualu_portable.meihualu_portable_null_arg('meihualu_sequence_match', 'pattern'); END IF;
  PERFORM meihualu_portable.meihualu_portable_reject_inf_ts(ts, 'meihualu_sequence_match', 'ts');
  SELECT coalesce(array_agg(x ORDER BY o), '{}'::text[]) INTO pat FROM unnest(pattern) WITH ORDINALITY AS u(x, o) WHERE x IS NOT NULL;
  m := coalesce(array_length(pat, 1), 0);
  IF m = 0 THEN RETURN true; END IF;
  IF max_gap_secs IS NOT NULL THEN
    IF max_gap_secs < 0.0::float8 OR max_gap_secs = 'NaN'::float8 OR max_gap_secs = 'Infinity'::float8 OR max_gap_secs = '-Infinity'::float8 THEN
      RAISE EXCEPTION 'max_gap_secs must be non-negative and finite' USING ERRCODE = 'XX000';
    END IF;
    gap_us := meihualu_portable.meihualu_portable_secs_us(max_gap_secs);
  END IF;
  items := meihualu_portable.meihualu_portable_sorted_events(meihualu_portable.meihualu_portable_flat_ts(ts), meihualu_portable.meihualu_portable_flat_text(events));
  n := jsonb_array_length(items);
  IF n = 0 THEN RETURN false; END IF;
  st := array_fill(0::bigint, ARRAY[m]);
  has := array_fill(false, ARRAY[m]);
  FOR i IN 0..n - 1 LOOP
    t := (items -> i ->> 0)::bigint;
    e := items -> i ->> 1;
    FOR k IN REVERSE m - 1..0 LOOP
      IF pat[k + 1] = e THEN
        IF k = 0 THEN
          st[1] := t; has[1] := true;
          IF m = 1 THEN RETURN true; END IF;
        ELSIF has[k] THEN
          prev_t := st[k];
          gap_ok := gap_us IS NULL OR meihualu_portable.meihualu_portable_sub(t, prev_t) <= gap_us;
          IF gap_ok THEN
            st[k + 1] := t; has[k + 1] := true;
            IF k + 1 = m THEN RETURN true; END IF;
          END IF;
        END IF;
      END IF;
    END LOOP;
  END LOOP;
  RETURN false;
END $f$;

CREATE FUNCTION meihualu_portable.meihualu_time_between_events(ts timestamptz[], events text[], from_event text, to_event text, mode text DEFAULT 'first')
RETURNS double precision LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE AS $f$
DECLARE items jsonb; n int; i int; t bigint; e text; deltas bigint[] := '{}'; pending bigint; d bigint; nd int;
BEGIN
  PERFORM meihualu_portable.meihualu_portable_reject_inf_ts(ts, 'meihualu_time_between_events', 'ts');
  IF mode NOT IN ('first', 'min', 'median') THEN
    RAISE EXCEPTION 'invalid mode ''%'': expected ''first'', ''min'', or ''median''', mode USING ERRCODE = 'XX000';
  END IF;
  items := meihualu_portable.meihualu_portable_sorted_events(meihualu_portable.meihualu_portable_flat_ts(ts), meihualu_portable.meihualu_portable_flat_text(events));
  n := jsonb_array_length(items);
  IF n = 0 THEN RETURN NULL; END IF;
  FOR i IN 0..n - 1 LOOP
    t := (items -> i ->> 0)::bigint;
    e := items -> i ->> 1;
    IF e = to_event AND pending IS NOT NULL THEN
      d := meihualu_portable.meihualu_portable_sub(t, pending);
      IF mode = 'first' THEN RETURN d::float8 / 1000000.0; END IF;
      deltas := deltas || d;
      pending := NULL;
    END IF;
    IF e = from_event AND pending IS NULL THEN
      pending := t;
    END IF;
  END LOOP;
  nd := coalesce(array_length(deltas, 1), 0);
  IF nd = 0 THEN RETURN NULL; END IF;
  IF mode = 'min' THEN
    SELECT min(x) INTO d FROM unnest(deltas) x;
    RETURN d::float8 / 1000000.0;
  END IF;
  SELECT array_agg(x ORDER BY x) INTO deltas FROM unnest(deltas) x;
  IF nd % 2 = 1 THEN
    RETURN deltas[nd / 2 + 1]::float8 / 1000000.0;
  END IF;
  RETURN ((deltas[nd / 2]::float8 + deltas[nd / 2 + 1]::float8) / 2.0) / 1000000.0;
END $f$;

COMMIT;
