<p align="center">
  <img src="assets/meihualu-logo.png" alt="meihualu（台灣梅花鹿）logo" width="200" />
</p>

[![PostgreSQL 14-19 tests](https://github.com/bunko666-cloud/meihualu_portable/actions/workflows/test.yml/badge.svg)](https://github.com/bunko666-cloud/meihualu_portable/actions/workflows/test.yml)

# meihualu_portable 0.1.1 — 台灣梅花鹿（meihualu）的純 SQL / PL/pgSQL 可攜版

> **English summary.** `meihualu_portable` is a pure SQL / PL/pgSQL re-implementation of the
> [meihualu](https://github.com/bunko666-cloud/meihualu) extension (Rust/pgrx): ClickHouse-style event funnels
> (`windowFunnel`, text and int4, four modes), funnel step times and counts, retention,
> sessionization (session ids, counts, durations, `tstzrange[]` bounds, bounce rate), path transitions,
> compact paths, sequence matching and time between events. It targets managed PostgreSQL services such as
> Amazon RDS and GCP Cloud SQL, where user-compiled Rust extensions cannot be installed and PL/Python / PL/R
> are not offered. All 14 public functions keep the same names, signatures, defaults, return types, IMMUTABLE and
> PARALLEL SAFE labels and STRICT/non-STRICT behaviour as Rust meihualu. Version 0.1.1 follows meihualu 0.1.1:
> `infinity` / `-infinity` timestamps are rejected with SQLSTATE 22008, `max_steps` / `num_buckets` above 10000000
> with SQLSTATE 54000, and NULL arguments of the two non-STRICT functions with SQLSTATE 22004 and a named-argument message.
> It can be installed three ways: a plain `.sql` script that creates a `meihualu_portable` schema,
> `CREATE EXTENSION` from the filesystem, or `pg_tle`. Verified on PostgreSQL 14.25, 15.20, 16.16, 17.12, 18.7
> and 19.0 (Debian GNU/Linux 13, x86_64) with pg_tle 1.5.3. A 3,282-case test set: Python reference, Rust meihualu 0.1.1
> and meihualu_portable 0.1.1 agree on all 3282 cases (PostgreSQL 19.0); portable agrees with the Python reference on
> all 3282 cases on PostgreSQL 14-19 in all three install modes. Functional verification only - no performance
> testing was done. License: Apache License 2.0. Supported PostgreSQL versions: 14–19 (tested).

meihualu（Rust/pgrx 0.19.5 擴充，[github.com/bunko666-cloud/meihualu](https://github.com/bunko666-cloud/meihualu)，commit `0d4cf8f`）提供事件漏斗（`windowFunnel`）、留存、Session 切分與行為路徑分析函式 `meihualu_*`。
在 Amazon RDS、GCP Cloud SQL 等託管服務上無法安裝自行編譯的 Rust 擴充，而且這些服務也沒有提供 PL/Python、PL/R。
`meihualu_portable` 只用 LANGUAGE sql 與 plpgsql 重新實作同一組 API，函式名稱、參數名稱與型別、預設值、回傳型別、
IMMUTABLE / STRICT / PARALLEL SAFE 都與 Rust 版相同，因此可以直接在託管服務上用 psql 安裝。

## 內容

| 檔案 | 用途 |
|---|---|
| `meihualu_portable--0.1.0.sql` | 擴充腳本（使用 `@extschema@`），搭配 control 檔放到伺服器的 extension 目錄 |
| `meihualu_portable.control` | `relocatable = false`（原因見下） |
| `install_plain.sql` | 不需要伺服器檔案系統權限：建立 schema `meihualu_portable` 並在其中建立函式（不註冊為 extension） |
| `pgtle_install_meihualu_portable.sql` | 以 `pgtle.install_extension('meihualu_portable','0.1.0',...)` 註冊，之後 `CREATE EXTENSION meihualu_portable` |
| `uninstall_plain.sql` | `DROP SCHEMA meihualu_portable CASCADE` |
| `uninstall_extension.sql` | `DROP EXTENSION meihualu_portable`，並附上 pg_tle 的 `pgtle.uninstall_extension` |
| `tests/` | Python 參考實作與對照程式、CI 檢查腳本、catalog 比對 SQL |
| `results/` | 三種安裝方式的逐函式比較表、PG 14–19 本機矩陣與 CI 腳本本機結果 |

## 三種安裝方式

所有 psql 都建議加 `-X`。

1. **一般 SQL 腳本**（只要有在資料庫建立 schema 的權限即可，最適合沒有 pg_tle 的託管服務）：
   ```bash
   psql -X -d DB -f install_plain.sql
   ```
   之後用 `meihualu_portable.meihualu_window_funnel(...)` 或 `SET search_path = meihualu_portable, public;`。
   解除安裝：`psql -X -d DB -f uninstall_plain.sql`。
2. **檔案系統 `CREATE EXTENSION`**（自行管理的伺服器）：把 control 與 SQL 複製到 `pg_config --sharedir`/extension/，
   ```sql
   CREATE SCHEMA mp;
   CREATE EXTENSION meihualu_portable SCHEMA mp;
   ```
3. **pg_tle**（Amazon RDS 等有提供 pg_tle 的服務）：需要 `shared_preload_libraries` 含 pg_tle，並具有 `pgtle_admin` 角色。
   ```bash
   psql -X -d DB -f pgtle_install_meihualu_portable.sql
   ```
   再執行 `CREATE EXTENSION meihualu_portable;`。

注意：

- Rust 版 `meihualu` 與 `meihualu_portable` 的公開函式同名，**不能安裝在同一個 schema**。要並存時，請把可攜版裝到另一個 schema（例如 `mp`）。
- pg_tle 註冊的擴充名稱不能和 extension 目錄中已存在的 `.control` 同名。也就是說，同一台伺服器不能同時安裝「檔案系統版」和「pg_tle 版」的 `meihualu_portable`。

### 為什麼 relocatable = false

PostgreSQL 只在 **非 relocatable** 的擴充中把 `@extschema@` 換成目標 schema；relocatable 擴充不會替換。
本腳本以 `@extschema@.` 限定內部輔助函式，所以必須 `relocatable = false`。安裝時可用 `SCHEMA` 指定 schema；若該 schema 不存在要先建立。
pg_tle 一律把擴充寫成 `relocatable = false`，所以 pg_tle 路徑也會正確替換。

## 函式清單（14 個，與 Rust 版同名同簽章）

| 函式 | 回傳 | STRICT |
|---|---|---|
| `meihualu_window_funnel(window_secs double precision, ts timestamptz[], events text[], steps text[], mode text DEFAULT 'default')` | integer | 是 |
| `meihualu_window_funnel_i32(window_secs double precision, ts timestamptz[], events integer[], steps integer[], mode text DEFAULT 'default')` | integer | 是 |
| `meihualu_funnel_step_times(window_secs double precision, ts timestamptz[], events text[], steps text[])` | double precision[] | 是 |
| `meihualu_funnel_counts(max_steps integer, reached_steps integer[])` | bigint[] | 是 |
| `meihualu_retention(ts timestamptz[], events text[], anchor_event text, return_event text, bucket_secs double precision, num_buckets integer)` | boolean[] | 是 |
| `meihualu_session_ids(ts timestamptz[], timeout_secs double precision)` | integer[] | 是 |
| `meihualu_session_count(ts timestamptz[], timeout_secs double precision)` | integer | 是 |
| `meihualu_session_durations(ts timestamptz[], timeout_secs double precision)` | double precision[] | 是 |
| `meihualu_session_bounds(ts timestamptz[], timeout_secs double precision)` | tstzrange[] | 是 |
| `meihualu_session_bounce_rate(ts timestamptz[], timeout_secs double precision)` | double precision | 是 |
| `meihualu_path_transitions(ts timestamptz[], events text[], timeout_secs double precision DEFAULT NULL, dedup_consecutive boolean DEFAULT true)` | text[] | 否 |
| `meihualu_path_compact(ts timestamptz[], events text[], max_len integer DEFAULT 10, dedup_consecutive boolean DEFAULT true)` | text | 是 |
| `meihualu_sequence_match(ts timestamptz[], events text[], pattern text[], max_gap_secs double precision DEFAULT NULL)` | boolean | 否 |
| `meihualu_time_between_events(ts timestamptz[], events text[], from_event text, to_event text, mode text DEFAULT 'first')` | double precision | 是 |

全部為 IMMUTABLE、PARALLEL SAFE，以 PL/pgSQL 實作，與 Rust 版的屬性相同。內部輔助函式 15 個，名稱以 `meihualu_portable_` 開頭。

漏斗模式 `mode`：`default`（或空字串）、`strict_order`、`strict_deduplication`、`strict_increase`；其他值回報 `invalid funnel mode ...`。
`meihualu_time_between_events` 的 `mode`：`first`、`min`、`median`。

## 範例

```sql
SET search_path = meihualu_portable, public;

-- 一個使用者的事件：瀏覽 → 加入購物車 → 結帳 → 付款
SELECT meihualu_window_funnel(
  3600,
  ARRAY['2026-03-01 10:00+08','2026-03-01 10:05+08','2026-03-01 10:20+08','2026-03-01 10:40+08']::timestamptz[],
  ARRAY['view','cart','checkout','pay'],
  ARRAY['view','cart','checkout','pay']);
-- 4

-- 30 分鐘沒有動作就切成新的 Session
SELECT meihualu_session_count(
  ARRAY['2026-03-01 10:00+08','2026-03-01 10:05+08','2026-03-01 11:00+08']::timestamptz[], 1800);
-- 2
```

## 相容性

| 項目 | 結果 |
|---|---|
| 公開函式數 | 14，與 Rust 版一致 |
| 簽章、預設值、回傳型別、IMMUTABLE / STRICT / PARALLEL | 在 PG 19.0 逐一比對一致（plain、檔案系統、pg_tle 三種安裝） |
| PostgreSQL | 支援 14–19（已測試）：14.25、15.20、16.16、17.12、18.7、19.0，三種安裝方式的對照結果完全相同；GitHub Actions 對 PG 14–19 持續測試 |
| pg_tle | 1.5.3 |

## 驗證

- 測試環境：Debian GNU/Linux 13 (trixie)、x86_64、PostgreSQL 19.0 (Debian 19.0-2.pgdg13+1)，以及 PGDG 的 14.25、15.20、16.16、17.12、18.7；Rust meihualu 0.1.1 以 rustc 1.100.1、cargo-pgrx 0.19.5 為 PG 19 編譯。
- `tests/oracle_meihualu.py`：純 Python 參考實作（以精確的整數微秒計算），對照 Rust meihualu 與 portable，0.1.0 時共 3,203 個案例；0.1.1 加入 infinity、上限與 NULL 參數案例後共 3,282 個，預期錯誤同時比對 SQLSTATE 與訊息。
  涵蓋隨機事件序列、亂序事件、相同時間戳、NULL 陣列元素、NULL 參數、空陣列、長度不等的陣列、多維陣列、非 1 起始的陣列下標、
  四種漏斗模式與無效模式、負值／NaN／±Infinity 參數、微秒級時間差、不同時區位移、無時區字串、BC 日期、遠未來日期、
  含逗號／引號／空白／中文的事件名稱，以及含 `infinity` / `-infinity` 時間戳的案例。
- meihualu 原有的 526 案例對照測試沒有隨原始碼公開，因此這裡重新建立了獨立的 Python 參考與案例集。
- `tests/ci_check.sh`：在單一 PG 版本上安裝三種方式、執行對照並檢查解除安裝，GitHub Actions 使用同一個腳本。
- 每個 SQL 測試都先設定 `SET statement_timeout` 與 `SET temp_file_limit`。

PG 19.0 結果（0.1.1）：Python vs Rust 3282/3282、Python vs portable 3282/3282、Rust vs portable 輸出相同 3282/3282。

| 函式 | 案例 | Python vs Rust | Python vs portable | Rust vs portable 輸出相同 |
|---|---|---|---|---|
| `meihualu_window_funnel` | 1174 | 1174 | 1174 | 1174 |
| `meihualu_funnel_step_times` | 103 | 103 | 103 | 103 |
| `meihualu_window_funnel_i32` | 101 | 101 | 101 | 101 |
| `meihualu_retention` | 203 | 203 | 203 | 203 |
| `meihualu_session_ids` | 151 | 151 | 151 | 151 |
| `meihualu_session_count` | 150 | 150 | 150 | 150 |
| `meihualu_session_durations` | 149 | 149 | 149 | 149 |
| `meihualu_session_bounds` | 150 | 150 | 150 | 150 |
| `meihualu_session_bounce_rate` | 149 | 149 | 149 | 149 |
| `meihualu_path_transitions` | 200 | 200 | 200 | 200 |
| `meihualu_path_compact` | 191 | 191 | 191 | 191 |
| `meihualu_sequence_match` | 293 | 293 | 293 | 293 |
| `meihualu_time_between_events` | 240 | 240 | 240 | 240 |
| `meihualu_funnel_counts` | 28 | 28 | 28 | 28 |
| **合計** | **3282** | **3282** | **3282** | **3282** |

PG 14–19 本機檢查（`tests/ci_check.sh`）：6 個版本 × 3 種安裝方式共 18 組，全部安裝成功，Python vs portable 都是 3282/3282，解除安裝後沒有殘留函式。

## 0.1.1 的變更

對應 Rust 版 meihualu 0.1.1，三項行為變更，兩邊的 SQLSTATE 與錯誤訊息完全相同：

1. **`infinity` / `-infinity` 時間戳**：13 個接受 `timestamptz[]` 的函式回報 SQLSTATE `22008`，
   例如 `meihualu_session_count: infinite timestamp is not supported (argument "ts")`（寫法同 lanque 0.1.1）。
   0.1.0 的 int64 溢位繞回不再出現。`meihualu_session_bounds` 對有限時間戳的 `tstzrange[]` 輸出不變。
2. **結果大小上限**：`meihualu_funnel_counts` 的 `max_steps > 10000000`、`meihualu_retention` 的 `num_buckets > 10000000`
   回報 SQLSTATE `54000`，訊息例如 `meihualu_funnel_counts: max_steps 10000001 is too large (limit 10000000)`。
   0.1.0 可攜版的訊息結尾是 `(portable edition limit 10000000)`，0.1.1 改為與 Rust 版共用的 `(limit 10000000)`。
3. **非 STRICT 函式的 NULL 參數**：`meihualu_path_transitions` 與 `meihualu_sequence_match` 改為回報 SQLSTATE `22004`，
   訊息為 `<函式名>: argument "<參數名>" must not be NULL`（寫法同 lanque 0.1.2）；0.1.0 是 XX000 `0 was null` 等。
   NULL 參數依參數順序檢查，並且先於 infinity 檢查。STRICT 函式的 NULL 參數仍然回傳 NULL。

從 0.1.0 升級：檔案系統安裝把 0.1.1 的檔案放進 extension 目錄後執行 `ALTER EXTENSION meihualu_portable UPDATE TO '0.1.1';`；
pg_tle 安裝先用 `pgtle.install_update_path('meihualu_portable', '0.1.0', '0.1.1', ...)` 註冊升級腳本 `meihualu_portable--0.1.0--0.1.1.sql`，
再執行同樣的 `ALTER EXTENSION`。純 SQL 腳本安裝（`install_plain.sql`）沒有版本記錄，請先執行 `uninstall_plain.sql` 再執行新的 `install_plain.sql`。

## 已知差異

1. **PL/pgSQL 錯誤多了 CONTEXT 行**：錯誤訊息本身與 SQLSTATE 相同，PL/pgSQL 會另外附上呼叫堆疊。
2. **效能**：未做任何效能測試，也不宣稱速度。

## 相關連結

- 原版 Rust 擴充：[github.com/bunko666-cloud/meihualu](https://github.com/bunko666-cloud/meihualu)
- 其他可攜版：[shihu_portable](https://github.com/bunko666-cloud/shihu_portable)、[heixiong_portable](https://github.com/bunko666-cloud/heixiong_portable)、[lanque_portable](https://github.com/bunko666-cloud/lanque_portable)

## 作者

見 [CONTRIBUTORS.md](CONTRIBUTORS.md)。授權：Apache License 2.0（見 [LICENSE](LICENSE)），與 meihualu 相同。
