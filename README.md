<p align="center">
  <img src="assets/meihualu-logo.png" alt="meihualu（台灣梅花鹿）logo" width="200" />
</p>

[![PostgreSQL 14-19 tests](https://github.com/bunko666-cloud/meihualu_portable/actions/workflows/test.yml/badge.svg)](https://github.com/bunko666-cloud/meihualu_portable/actions/workflows/test.yml)

# meihualu_portable 0.1.0 — 台灣梅花鹿（meihualu）的純 SQL / PL/pgSQL 可攜版

> **English summary.** `meihualu_portable` is a pure SQL / PL/pgSQL re-implementation of the
> [meihualu](https://github.com/bunko666-cloud/meihualu) extension (Rust/pgrx): ClickHouse-style event funnels
> (`windowFunnel`, text and int4, four modes), funnel step times and counts, retention,
> sessionization (session ids, counts, durations, `tstzrange[]` bounds, bounce rate), path transitions,
> compact paths, sequence matching and time between events. It targets managed PostgreSQL services such as
> Amazon RDS and GCP Cloud SQL, where user-compiled Rust extensions cannot be installed and PL/Python / PL/R
> are not offered. All 14 public functions keep the same names, signatures, defaults, return types, IMMUTABLE and
> PARALLEL SAFE labels and STRICT/non-STRICT behaviour as Rust meihualu 0.1.0.
> It can be installed three ways: a plain `.sql` script that creates a `meihualu_portable` schema,
> `CREATE EXTENSION` from the filesystem, or `pg_tle`. Verified on PostgreSQL 14.25, 15.20, 16.16, 17.12, 18.7
> and 19.0 (Debian GNU/Linux 13, x86_64) with pg_tle 1.5.3. A 3,203-case test set: Rust vs portable 3203/3203
> identical outputs (PostgreSQL 19.0, all three install modes); Python reference (exact arithmetic) vs portable
> and vs Rust 3086/3203 — all 117 differences are cases with `infinity` / `-infinity` timestamps, where both
> editions show the same int64 wrap-around behaviour (see below). Functional verification only — no performance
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

- 測試環境：Debian GNU/Linux 13 (trixie)、x86_64、PostgreSQL 19.0 (Debian 19.0-2.pgdg13+1)，以及 PGDG 的 14.25、15.20、16.16、17.12、18.7；Rust meihualu 0.1.0 以 rustc 1.100.1、cargo-pgrx 0.19.5 為 PG 19 編譯。
- `tests/oracle_meihualu.py`：純 Python 參考實作（以精確的整數微秒計算），對照 Rust meihualu 與 portable，共 3,203 個案例。
  涵蓋隨機事件序列、亂序事件、相同時間戳、NULL 陣列元素、NULL 參數、空陣列、長度不等的陣列、多維陣列、非 1 起始的陣列下標、
  四種漏斗模式與無效模式、負值／NaN／±Infinity 參數、微秒級時間差、不同時區位移、無時區字串、BC 日期、遠未來日期、
  含逗號／引號／空白／中文的事件名稱，以及含 `infinity` / `-infinity` 時間戳的案例。
- meihualu 原有的 526 案例對照測試沒有隨原始碼公開，因此這裡重新建立了獨立的 Python 參考與案例集。
- `tests/ci_check.sh`：在單一 PG 版本上安裝三種方式、執行對照並檢查解除安裝，GitHub Actions 使用同一個腳本。
- 每個 SQL 測試都先設定 `SET statement_timeout` 與 `SET temp_file_limit`。

PG 19.0 結果（三種安裝方式的逐函式比較表完全相同，見 `results/compare_*_pg19_by_function.tsv`）：

| 函式 | 案例 | Python vs Rust | Python vs portable | Rust vs portable 輸出相同 |
|---|---|---|---|---|
| `meihualu_window_funnel` | 1168 | 1130 | 1130 | 1168 |
| `meihualu_funnel_step_times` | 99 | 91 | 91 | 99 |
| `meihualu_window_funnel_i32` | 97 | 89 | 89 | 97 |
| `meihualu_retention` | 192 | 192 | 192 | 192 |
| `meihualu_session_ids` | 147 | 138 | 138 | 147 |
| `meihualu_session_count` | 145 | 136 | 136 | 145 |
| `meihualu_session_durations` | 145 | 130 | 130 | 145 |
| `meihualu_session_bounds` | 145 | 136 | 136 | 145 |
| `meihualu_session_bounce_rate` | 145 | 136 | 136 | 145 |
| `meihualu_path_transitions` | 191 | 185 | 185 | 191 |
| `meihualu_path_compact` | 187 | 187 | 187 | 187 |
| `meihualu_sequence_match` | 285 | 281 | 281 | 285 |
| `meihualu_time_between_events` | 235 | 233 | 233 | 235 |
| `meihualu_funnel_counts` | 22 | 22 | 22 | 22 |
| **合計** | **3203** | **3086** | **3086** | **3203** |

PG 14–19 本機矩陣（`results/local_matrix_pg14_19.tsv`）：6 個版本 × 3 種安裝方式共 18 組，全部安裝成功，Python vs portable 都是 3086/3203，
差異全部是上述 117 個無限時間戳案例；18 組的 portable 輸出逐案例完全相同。

## 已知差異與 Rust 版 0.1.0 的問題

1. **`infinity` / `-infinity` 時間戳**：Rust meihualu 把時間戳轉成 int64 微秒，`infinity` 變成 int64 最大值、`-infinity` 變成 int64 最小值，
   之後的時間差用 int64 相減會溢位繞回。結果例如：
   - `meihualu_session_durations(ARRAY['-infinity','infinity']::timestamptz[], 30)` 回傳 `{-1e-06}`（負的持續時間）。
   - `meihualu_session_ids(ARRAY['-infinity','2026-03-01 00:00+08']::timestamptz[], 30)` 回傳 `{1,1}`（兩筆被當成同一個 Session）。
   - `meihualu_time_between_events(ARRAY['-infinity','infinity']::timestamptz[], ARRAY['a','b'], 'a', 'b')` 回傳 `-1e-06`。

   可攜版刻意重現同樣的 int64 繞回，所以 Rust vs portable 3203/3203 相同；與精確計算的 Python 參考不同的 117 個案例全部屬於這一類。
   是否改成明確報錯（例如 lanque 0.1.1 的做法）需要另行決定。
2. **`meihualu_funnel_counts` 的超大 `max_steps`**：Rust 版 `meihualu_funnel_counts(2147483647, ARRAY[1])` 會因記憶體配置失敗而中止後端程序
   （伺服器記錄：`memory allocation of 17179869176 bytes failed`，client backend terminated by signal 6）。
   可攜版在 `max_steps > 10000000` 時改為回報可攔截的錯誤（SQLSTATE `54000`）。這個輸入不在對照案例集內。
3. **PL/pgSQL 錯誤多了 CONTEXT 行**：錯誤訊息本身與 SQLSTATE 相同，PL/pgSQL 會另外附上呼叫堆疊。
4. **效能**：未做任何效能測試，也不宣稱速度。

## 相關連結

- 原版 Rust 擴充：[github.com/bunko666-cloud/meihualu](https://github.com/bunko666-cloud/meihualu)
- 其他可攜版：[shihu_portable](https://github.com/bunko666-cloud/shihu_portable)、[heixiong_portable](https://github.com/bunko666-cloud/heixiong_portable)、[lanque_portable](https://github.com/bunko666-cloud/lanque_portable)

## 作者

見 [CONTRIBUTORS.md](CONTRIBUTORS.md)。授權：Apache License 2.0（見 [LICENSE](LICENSE)），與 meihualu 相同。
