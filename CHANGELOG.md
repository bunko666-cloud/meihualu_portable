# Changelog

## 0.1.1 — 2026-12-18

- 對應 Rust meihualu 0.1.1。
- 13 個接受 `timestamptz[]` 的函式拒絕 `infinity` / `-infinity`，SQLSTATE `22008`。
- `meihualu_funnel_counts` 的 `max_steps > 10000000` 與 `meihualu_retention` 的 `num_buckets > 10000000` 回報 SQLSTATE `54000`，訊息與 Rust 版相同（`(limit 10000000)`）。
- `meihualu_path_transitions` / `meihualu_sequence_match` 的 NULL 參數改為 SQLSTATE `22004`，訊息 `<函式名>: argument "<參數名>" must not be NULL`。
- 新增內部輔助函式 `meihualu_portable_null_arg(text, text)`、`meihualu_portable_reject_inf_ts(timestamptz[], text, text)`。
- 升級腳本 `meihualu_portable--0.1.0--0.1.1.sql`（檔案系統與 pg_tle 升級路徑都已測試）。
- 對照案例由 3,203 個增加到 3,282 個；Python、Rust、portable 三方全部相同。

## 0.1.0 — 2026-12-18

- 首次發布：meihualu 0.1.0（commit 0d4cf8f）的純 SQL / PL/pgSQL 可攜版，14 個公開函式同名、同簽章、同預設值、同屬性。
- 三種安裝方式：`install_plain.sql`、檔案系統 `CREATE EXTENSION`、pg_tle。
- PostgreSQL 14–19 三種安裝方式對照測試；GitHub Actions PG 14–19 矩陣。
