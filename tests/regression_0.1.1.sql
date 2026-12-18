-- meihualu 0.1.1 regression: infinite timestamps, result-size limits, NULL arguments of non-STRICT functions
SET statement_timeout = '60s';
SET temp_file_limit = '1GB';
\set VERBOSITY verbose

-- 1. +/-infinity timestamps: SQLSTATE 22008
SELECT meihualu_session_count(ARRAY['2026-03-01 00:00+08','infinity']::timestamptz[], 60);
SELECT meihualu_window_funnel(600, ARRAY['-infinity','2026-03-01 00:01+08']::timestamptz[], ARRAY['view','cart'], ARRAY['view','cart']);
SELECT meihualu_session_bounds(ARRAY['-infinity','infinity']::timestamptz[], 60);

-- 2. result-size limits: SQLSTATE 54000
SELECT array_length(meihualu_funnel_counts(10000000, ARRAY[1]), 1);
SELECT meihualu_funnel_counts(10000001, ARRAY[1]);
SELECT meihualu_funnel_counts(2147483647, ARRAY[1]);
SELECT meihualu_retention(ARRAY['2026-03-01 00:00+08']::timestamptz[], ARRAY['view'], 'view', 'cart', 60, 10000001);

-- 3. NULL arguments of the non-STRICT functions: SQLSTATE 22004
SELECT meihualu_path_transitions(NULL, ARRAY['a']);
SELECT meihualu_path_transitions(ARRAY['2026-03-01 00:00+08']::timestamptz[], ARRAY['a'], NULL, NULL);
SELECT meihualu_sequence_match(ARRAY['2026-03-01 00:00+08']::timestamptz[], ARRAY['a'], NULL);

-- NULL is checked before infinity
SELECT meihualu_path_transitions(ARRAY['infinity']::timestamptz[], NULL);
