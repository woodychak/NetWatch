# NetWatch MVP — 架構、技術選擇及目錄結構

> 本文件為開工前提出的設計，對應 `SPEC.md` 第 3 節的 MVP 範圍，以及第 5 節新增的網站可用性監測（Website / URL Monitoring）。
> 所有元件只在本機 `docker compose up` 運行，只連接模擬設備（simulated devices）。

## 1. 總覽

```
                         ┌──────────────────────── 中央平台 (Zen IT) ────────────────────────┐
  瀏覽器 ──HTTP:8080──▶  │  web (nginx)                                                      │
  (127.0.0.1 only)       │   ├─ /            → React SPA (靜態檔)                             │
                         │   ├─ /api, /api/ws → central-api (FastAPI)  ◀──▶ PostgreSQL (設定) │
                         │   └─ :8443 (TLS)                               ◀──▶ ClickHouse (logs)│
                         │        ├─ /agent/v1/enroll   server-TLS（enrolment token）          │
                         │        └─ /agent/v1/*        mTLS（client cert 必須由內部 CA 簽發）  │
                         │  central-api ──SMTP:1025──▶ Mailpit（本地假 SMTP，UI :8025）        │
                         └───────────────────────────────▲───────────────────────────────────┘
                                                         │ 出站 (outbound-only) HTTPS + mTLS
                 ┌──────────── Site Collector (每個客戶 DC 一部) ────────────┐
                 │ collector                                                  │
                 │  ├─ syslog UDP/TCP :5514, TLS :6514   （絕不使用 514）        │
                 │  ├─ SNMP v2c/v3 poller   ──UDP:161──▶ 模擬 Cisco/FortiGate   │
                 │  ├─ Redfish poller       ──HTTP──▶   模擬 iDRAC/iLO/XCC      │
                 │  ├─ URL checker (HTTP/HTTPS + SSL 到期) ──▶ mock websites     │
                 │  ├─ SQLite 本地緩衝 (斷線不丟 log)                            │
                 │  └─ forwarder / heartbeat / config pull                      │
                 └────────────────────────────▲───────────────────────────────┘
                                              │ syslog / SNMP / Redfish（只在 docker 內部網絡）
                 ┌─────────────── simulator 容器（每部模擬設備一個固定 IP） ───────────────┐
                 │ sim-cisco-sw  sim-fortigate  sim-idrac  sim-ilo  sim-xcc  sim-cisco-rtr │
                 │ mock-web（多個 mock websites，可切換 up/down；含 SSL 快將到期網站）    │
                 └────────────────────────────────────────────────────────────────────────┘
```

MVP 用 **兩個 tenant / 兩個 site / 兩部 collector** 示範多租戶隔離：

| Tenant      | Site    | Collector     | 模擬設備                                             |
|-------------|---------|---------------|------------------------------------------------------|
| Acme Corp   | HK-DC1  | collector-hk  | Cisco switch、FortiGate、Dell iDRAC、HPE iLO        |
| Globex Ltd  | SG-DC1  | collector-sg  | Cisco router、Lenovo XCC                             |

## 2. 技術選擇

| 範疇 | 選擇 | 理由 |
|------|------|------|
| 中央後端 | **Python 3.12 + FastAPI**（async）、SQLAlchemy 2（asyncpg） | 開發快、async I/O 適合 WebSocket 及大量 ingest；SPEC 建議之一 |
| Collector | **Python 3.12 asyncio** | 與中央共用語言；asyncio 原生支援 UDP/TCP/TLS server；pysnmp、httpx 成熟 |
| 設定資料 | **PostgreSQL 16** | Tenant/Site/Device/User/Rule 等關聯資料 |
| Log 儲存 | **ClickHouse 24.8** | 比 OpenSearch 輕（Mac 8GB RAM 可輕鬆跑），列式壓縮、大量 log 寫入快；`ngrambf` 索引支援關鍵字搜尋；按日 partition 方便按 tenant 刪除過期資料 |
| 前端 | **React 18 + Vite + TypeScript**（SPA），由 nginx 提供 | 比 Next.js 輕，純靜態，無需 Node runtime |
| 反向代理 / mTLS | **nginx** | `ssl_verify_client` 驗證 agent client cert，將 cert fingerprint/DN 以 header 傳給後端 |
| PKI | 內部 CA（`certs-init` 容器用 openssl 生成）；中央以 `cryptography` 簽發 agent CSR | Agent 私鑰從不離開 collector |
| 實時推送 | WebSocket（`/api/ws`），後端 in-process pub/sub，按 tenant 過濾 | MVP 單實例足夠；日後可換 Redis pub/sub |
| 認證 / RBAC | JWT (HS256) + bcrypt；角色 `admin`（Zen IT，全部 tenant）及 `viewer`（客戶唯讀，限單一 tenant） | 簡單、無狀態 |
| Email | `aiosmtplib`；SMTP 設定存 DB（密碼以 Fernet 加密）；開發環境 **SMTP host 鎖定 Mailpit** | 防止誤發真實電郵 |
| 模擬設備 | 自寫 Python simulator：SNMP v2c agent（pysnmp 低階 API，動態 CPU/溫度/介面；collector poller 同時支援 v2c/v3）、Redfish（FastAPI）、syslog sender（RFC3164/RFC5424/FortiGate key=value，UDP/TCP/TLS） | 完全可控、可注入故障（"HA failover"、"PSU failure"、離線） |
| 測試 | pytest（syslog 解析、緩衝、告警規則、PKI、API）、`scripts/smoke.sh` 端到端 | |

## 3. 主要資料流

### 3.1 Agent 註冊（Enrolment）及 mTLS
1. Admin 在 UI 為某 site 產生 enrolment token（預設單次使用、24 小時過期；開發 seed token 可重用）。
2. ✅ Collector 首次啟動：生成 EC P-256 私鑰 + CSR → `POST https://web:8443/agent/v1/enroll`（只驗證 server cert，信任 CA 由 `ca.crt` 提供）。
3. 中央驗證 token → 用內部 CA 簽發 client cert（CN=`agent-<id>`），記錄 fingerprint → 回傳 cert + CA。
4. 之後所有 `/agent/v1/*` 請求均用 mTLS；nginx 驗證 cert，後端再以 fingerprint 對應 agent 及其 site（防止冒充其他 site）。
5. 憑證存於 collector volume，重啟不需重新註冊。Admin 可在 UI 撤銷 agent（fingerprint 失效）。

### 3.2 Log
`設備 → syslog → collector 解析 (PRI/facility/severity/host/app/msg) → SQLite 緩衝 → 批次 POST /agent/v1/ingest (mTLS) → 中央以 (site, source_ip) 對應 device → ClickHouse → 告警引擎 → WebSocket 推送`

（以上為 `upload_logs = true` 的 site；local-only site 見 §3.7。）

- 中央離線時，collector 持續寫入 SQLite（上限可設），恢復後按順序補傳；成功 ACK 後才刪除。
- ClickHouse 表 `logs` 以 `(tenant_id, site_id, ts)` 排序，`toYYYYMMDD(ts)` partition，`lower(message)` 加 ngram bloom filter 索引。
- **保留期**：每個 tenant 設定 `retention_days`；背景工作每小時對過期資料執行 `ALTER TABLE ... DELETE`，另設全域 TTL 上限。

### 3.3 狀態 / 指標
- Collector 從中央拉取設定（設備清單、SNMP/Redfish 參數），每 30 秒 polling。
- SNMP：`sysUpTime`、`sysName`、`sysObjectID`、`ifOperStatus`，其餘按廠商 profile（§3.11）。
- Redfish：System（PowerState、Health rollup、CPU／記憶體健康、BIOS、序號／service tag）、Chassis Thermal／Power（PSU、電壓），每 2 分鐘 Storage（controller、drive、volume）及 Manager 韌體（§3.11）。
- 中央更新 device 狀態（`up` / `down` / `degraded` / `unknown`）及最新指標；狀態變化即推送 WebSocket，並觸發「設備離線」告警。
- Collector 每 15 秒 heartbeat（版本、緩衝深度、uptime）；回應附 `config_version`，有變更即重新拉取設定（遠端設定下發）。超過 60 秒無 heartbeat → agent 標為 offline，其下設備標為 unknown。

### 3.4 告警及通知
- 規則類型：`device_offline`（設備由 up 轉 down）、`keyword`（訊息包含關鍵字，可設最低嚴重性）、`agent_offline`、`website_down`、`ssl_expiry`、`component_health`（硬件元件 Warning／Critical，§3.11）。
- 規則可為全域或限某 tenant；每條規則有 cooldown（預設 300 秒，同一規則＋設備不重覆發送）。
- 收件人可設於 **tenant / site / rule** 三個層級，每層可多個地址；觸發時取聯集。
- SMTP 設定頁（host、port、TLS 模式 none/starttls/ssl、帳號、密碼、寄件人）＋「發送測試電郵」。
- **安全**：`SMTP_ALLOWED_HOSTS=mailpit`（開發預設）— 後端拒絕任何非 allowlist 的 SMTP host，所以即使 UI 輸入其他 host，郵件也只會到本地 Mailpit。Seed 資料只用 `example.com`／`*.test` 保留網域。
- **Telegram**（`telegram.py`）：Bot API `sendMessage`（HTTPS，HTML parse mode，內容全部 escape）。`telegram_settings`（單列，Token 以 Fernet 加密、API 只回傳 `token_set`）及 `telegram_recipients`（與 email 收件人相同的 tenant／site／rule 路由）。cooldown 在告警引擎內、事件產生之前，因此兩個 channel 共用。`notify.notify_event` 並行送 email 及 Telegram，互不影響；結果分別記於 `alert_events.notified_to／notify_error` 及 `telegram_notified_to／telegram_error`。Token 在 URL 內，所以 `httpx` 的 request log 已關閉，所有錯誤訊息遮罩 Token。全部在中央執行，collector 不涉及。

### 3.5 網站可用性監測（SPEC 第 5 節）
- **資料模型**：`url_monitors`（屬於某 site）：`url`（http/https）、`interval_seconds`（預設 60）、`timeout_seconds`、`expected_status`、可選 `keyword`、`down_threshold_seconds`（預設 300）、`ssl_warn_days`（預設 14）、`verify_tls`、`enabled`；狀態欄位：`status`（up / failing / down / unknown）、`down_since`、`down_alerted`、`last_response_ms`、`last_error`、`ssl_expires_at`、`ssl_alerted_for`。
- **由 collector 執行**：URL 清單隨 site 設定下發（與設備同一 `config_version` 機制），所以客戶內部網站也可監測。每個 URL 按自己的 interval 檢查：發 HTTP(S) 請求 → 比對 status code 及 keyword → 記錄 response time；HTTPS 另做一次 TLS handshake 讀取 certificate `notAfter`（即使憑證無效亦可讀取）。結果放入同一 SQLite 緩衝，以 mTLS 回傳。
- **中央狀態機**（防誤報）：
  1. 檢查失敗 → `failing`，記錄 `down_since`（第一次失敗時間），儀表板即時顯示，但**不發告警**。
  2. 連續失敗持續 ≥ `down_threshold_seconds` → `down`，觸發 `website_down` 告警（email）。
  3. 之後首次成功 → `up`；若之前已發 down 告警，發送 **"recovered" 通知**，內容包括 downtime 時長（`now - down_since`）。短暫中斷（未達門檻）不發任何通知。
- **SSL 到期提醒**：`ssl_expires_at - now ≤ ssl_warn_days` 時觸發 `ssl_expiry` 告警；每個到期日只提醒一次（`ssl_alerted_for`），憑證更新後自動重置。
- **歷史及統計**：每次檢查寫入 ClickHouse `url_checks`（ts、monitor、ok、status_code、response_ms、error）；API 提供 response time 時間序列及 24h / 7d uptime %。
- **通知**：沿用現有 email 引擎及 tenant / site / rule 三層收件人；新增規則類型 `website_down`（含 recovered）及 `ssl_expiry`，seed 預設各一條全域規則。
- **Dashboard**：「Websites」頁顯示每個網站 up/down、response time 圖表、uptime %、SSL 剩餘日數；狀態變化經 WebSocket 推送。
- **模擬環境**：`mock-web` 容器（固定 IP，在 `simnet` 內）提供多個 mock websites：
  - `shop`（HTTP）、`portal`（HTTPS，憑證有效期長）、`api`（HTTP，回傳含關鍵字的 JSON，可切換為「內容錯誤」）— 均可切換 up / down / slow；
  - `expiring`（HTTPS，啟動時生成**7 日後到期**的憑證）。
  - 控制頁面 / API 綁定 `127.0.0.1:8090`（例如 `curl -X POST localhost:8090/api/sites/shop/down`）。

### 3.6 審計日誌
登入（成功/失敗）、所有新增/修改/刪除、SMTP／Telegram 設定變更（不記 Token）、測試電郵／訊息、token 產生、agent 撤銷等，寫入 PostgreSQL `audit_logs`，admin 可在 UI 查看。Log 模式變更另記錄原值（`upload_logs_from`）。

### 3.7 Log 上傳選項：upload_logs / Local-only（SPEC 第 6 節）

```
                         effective_upload_logs = true（Upload）           effective_upload_logs = false（Local-only）
syslog → collector ──►  SQLite 上傳緩衝 → /agent/v1/ingest → ClickHouse    local_logs.db（本地保留期＋行數上限）
                         中央比對關鍵字 → email                              collector 本地比對關鍵字 → 告警事件（無 log 內容）
                                                                              → 上傳緩衝 → /agent/v1/alerts → email
SNMP / Redfish / URL 檢查 / heartbeat ──► 兩種模式都照常上傳中央
```

- **資料模型**：`tenants.upload_logs BOOLEAN NOT NULL`（新 tenant 預設 false）；`sites.upload_logs BOOLEAN NULL`（null = 繼承）；`alert_events.origin`（`central` / `collector`）。生效值 `Site.effective_upload_logs(tenant)`；`/api/sites` 及 `/api/agents` 回傳 `effective_upload_logs`。
- **Remote config**：`GET /agent/v1/config` 加入 `upload_logs`（生效值）及 `keyword_rules`（該 site 啟用中的全域＋tenant 關鍵字規則：id、keyword、max_severity、cooldown）。改 tenant／site 模式或新增／修改／刪除關鍵字規則都會 bump 受影響 site 的 `config_version`，collector 於下一次 heartbeat（≈15 秒）套用。
- **Collector**（`logmode.LogRouter`）：
  - 依設定把每批 syslog 送往上傳緩衝或 `LocalLogStore`（`/data/local_logs.db`，WAL）。保留期 `LOCAL_LOG_RETENTION_DAYS`（預設 30 日）、上限 `LOCAL_LOG_MAX_ROWS`（預設 200 萬行）；每 5 分鐘清理一次，寫入時亦保證不超出上限 5%。
  - **未知模式**（首次啟動、尚未取得設定，或中央版本較舊、設定中沒有該欄位）一律當作 local-only —— 寧可暫存本地也不外洩。設定會快取到 `/data/config.json`，重啟後立即知道模式。
  - 由 upload 切換到 local-only 時，上傳緩衝內尚未送出的原始 log 會移到本地 store（並作本地關鍵字比對）。
  - `LocalAlerter`：與中央相同語意（不分大小寫子字串、可設最高嚴重性、每條規則＋來源 IP 的 cooldown；同一批多次命中合併為一個事件並記 `match_count`）。事件只含 `event_id`、`rule_id`、`ts`、`source_ip`、`hostname`、`app_name`、`severity`、`match_count`。
  - 告警事件經同一個持久緩衝送 `POST /agent/v1/alerts`（mTLS），中央離線時不會遺失。
  - `python -m collector.locallogs search|stats`：在 collector 上搜尋本地 log。
  - **中央即時查詢**（見下方「Remote search」）。
- **中央**：
  - `/agent/v1/alerts`：只接受上述欄位（schema 無 message 欄位）；檢查規則屬於該 site 的 tenant 且啟用；以 `agent_id:event_id` 去重（at-least-once 重傳）；建立 `origin=collector` 告警並沿用 tenant／site／rule 收件人發 email。Email 註明 log 原文留在客戶端。
  - **縱深防禦**：`/agent/v1/ingest` 對 local-only site 丟棄 `logs`（不寫 ClickHouse、不推送 WebSocket、不作中央關鍵字比對），metrics／URL 檢查照常處理，回傳 `logs_dropped` 及說明；collector 收到後把該批 log 存回本地並重新拉取設定。
- **Remote search（中央 UI 即時查詢 collector 本地 log，不存中央）**：
  ```
  UI ──POST /api/sites/{id}/local-logs/query──► central（記憶體 broker，TTL 60 s）
                                                   ▲  │ 交出查詢
           collector RemoteQueryWorker ──GET /agent/v1/log-queries（long-poll 25 s，mTLS）
                     │ LocalLogStore.query()（SQLite，本地）
                     └──POST /agent/v1/log-queries/{id}/result──► broker 喚醒 UI 請求 → 回應 → 丟棄
  ```
  - `central/app/remote_logs.py`：單一 uvicorn process 內的 in-memory broker；查詢發給建立時 **online** 的該 site 所有 agent，全部回覆或逾時（`NETWATCH_LOCAL_LOG_QUERY_TIMEOUT`，預設 15 秒）即回應 UI，部分回覆亦會顯示。結果從不寫入 ClickHouse／Postgres。
  - Long-poll 期間釋放 DB 連線；nginx `/agent/v1/log-queries` 設 `proxy_read_timeout 75s`，`/api/` 設 90 秒。
  - 篩選：關鍵字（多字 AND、不分大小寫）、IP（exact／prefix*／CIDR）、時間（since 或 from/to，以 collector 接收時間計）、max_severity、limit ≤ 500；回傳 `total`（最多數到 10,000）、`truncated`。只回傳 ts、source_ip、hostname、app_name、severity、message（不含 raw）。
  - 權限：`ensure_tenant`（admin 全部；viewer 只限自己 tenant）。審計 `logs.local_query`：使用者、site、篩選、outcome、row_count、回覆的 agent —— 不含 log 內容。
  - 相容性：舊版 collector 不會 long-poll → UI 逾時並提示升級 collector；新 collector 遇舊中央（404）每 5 分鐘重試。無 schema 變更。
- **本地 log 保留期（中央按 site 管理）**：
  - `sites.local_log_retention_days INTEGER NULL`（1–3650）、`sites.local_log_max_rows BIGINT NULL`（10,000–100,000,000）；NULL = collector env 預設。
  - API：`GET /api/sites/{id}/local-log-retention`（admin 全部；viewer 只限自己 tenant）、`PUT` 同路徑（只限 admin；省略欄位 = 不變，null = 回復預設）；亦可經 `PUT /api/sites/{id}`（Settings 表單）。`/api/sites` 回傳設定值及 `local_log_retention_reported`。審計：`site.local_log_retention`／`site.update` 記錄 `{"old":…, "new":…}`。
  - 下發：`GET /agent/v1/config` 的 `local_log_retention: {days, max_rows}`；變更會 bump `config_version`，collector 於下一次 heartbeat（≈15 秒）拉取。
  - Collector（`local_store.resolve_retention`／`apply_retention`）：中央值（範圍外的值忽略）優先，否則 env 預設；`LocalLogStore.set_retention()` 即時更改，下一次清理（每 5 分鐘，或寫入超出上限 5% 時）使用新值。Heartbeat stats 回報 `local_log_retention_days`、`local_log_max_rows`、`local_log_retention_source`（`central`／`default`）。舊 collector 忽略該 key；舊中央沒有該 key → env 預設。
- **Schema migration**（`central/app/migrate.py`，每次啟動於 `create_all` 之後執行）：只做加欄位，全部 idempotent：
  ```sql
  ALTER TABLE tenants ADD COLUMN IF NOT EXISTS upload_logs BOOLEAN NOT NULL DEFAULT TRUE;  -- 既有 tenant 回填 true
  ALTER TABLE tenants ALTER COLUMN upload_logs SET DEFAULT FALSE;                          -- 之後新增的預設 false
  ALTER TABLE sites ADD COLUMN IF NOT EXISTS upload_logs BOOLEAN;                          -- null = 繼承
  ALTER TABLE alert_events ADD COLUMN IF NOT EXISTS origin VARCHAR(16) NOT NULL DEFAULT 'central';
  ALTER TABLE sites ADD COLUMN IF NOT EXISTS local_log_retention_days INTEGER;             -- null = collector 預設
  ALTER TABLE sites ADD COLUMN IF NOT EXISTS local_log_max_rows BIGINT;
  ```
  既有 tenant 回填 **true**：升級後行為與升級前完全相同（log 繼續上傳），不會無聲地停止客戶的 log 收集；要轉為 local-only 需由 admin 明確切換（有審計記錄）。全新安裝時 `create_all` 已建立欄位（預設 false），`ADD COLUMN IF NOT EXISTS` 不會再回填。

### 3.8 Host mappings（hostname → IP，按 site；SPEC 第 7 節）

```
Settings → Sites → Host mappings ──► /api/sites/{id}/hosts ──► site_host_mappings（Postgres）
                                                                  │ bump host_map_version + config_version
collector ◄── GET /agent/v1/config  "host_mappings": {version, entries:[{hostname, ip}]}
   hostmap.HostMap（process 內） ──► URL 監測 / SSL 到期檢查 / Redfish / SNMP 設備位址
   heartbeat stats: host_map_version, host_map_count ──► UI「applied vN」
```

- **資料模型**：新表 `site_host_mappings`（`site_id` FK cascade、`hostname` 小寫無尾點、`ip` 標準化、`note`、`created_at`／`updated_at`；`UNIQUE(site_id, hostname)`），由 `create_all` 建立（只建缺少的表）；`sites.host_map_version INTEGER NOT NULL DEFAULT 0` 經 `migrate.py` 加入。皆為加法，既有資料不變。
- **驗證**（`central/app/hostmap.py`）：RFC 1123 hostname（每段 1–63 字元、字母數字及 `-`、總長 ≤ 253、不可是 IP、最後一段不可全數字）；IPv4／IPv6（`ipaddress`，不接受 scoped IPv6）；同一 site hostname 不重覆；每 site 最多 500 條。
- **API**（`routers/hosts.py`）：
  - `GET /api/sites/{id}/hosts`：`version`、`entries`、各 collector 回報（`host_map_version`、`host_map_count`、`applied`）；admin 全部，viewer 只限自己 tenant。
  - `POST /api/sites/{id}/hosts`、`PUT|DELETE /api/sites/{id}/hosts/{hid}`：只限 admin；重覆 → 409，超過 500 → 400。
  - `POST /api/sites/{id}/hosts/import`：`{text | entries, mode: merge|replace, dry_run}`；伺服器解析 hosts 檔（`IP host [host…] [# 備註]`，忽略註解／空行；同一 hostname 第一次出現為準，之後的列為 problem），`dry_run` 回傳 added／updated／unchanged／removed／problems 預覽。
  - 審計：`site.hosts.create|update|delete|import`，每項變更記錄 `old`／`new`。
- **Collector**（`collector/collector/hostmap.py`）：
  - `HostMap.apply(config["host_mappings"])`：每次 config pull 即時替換（啟動時先用快取設定）；沒有該 key（舊中央）= 無 override。
  - httpx：自訂 httpcore network backend（`MappedBackend`）只改 TCP **connect 目標**；TLS 由 httpcore 之後以 URL 的 hostname 作 `server_hostname` 開始，所以 **SNI、憑證 hostname 驗證、Host header 都是原 hostname**。只在有 mapping 時才換 transport，否則與以前完全相同。
  - SSL 到期檢查：連線到 mapping 的 IP，`server_hostname` = 原 hostname。
  - Redfish（httpx）及 SNMP（設備位址如為 hostname）同樣經 host map；未對應的名稱照常經 DNS／`/etc/hosts`／Docker `extra_hosts` 解析。**從不寫入 /etc/hosts。**
  - Heartbeat stats：`host_map_version`、`host_map_count`。
  - 依賴 httpx 0.28／httpcore 1.0 的內部屬性 `_pool._network_backend`（requirements 已固定版本，有測試保護）。

### 3.9 IT 資產登記（SPEC 第 8 節）

- **資料模型**：新表 `assets`（`tenant_id` FK cascade、`site_id` FK SET NULL、`device_id` → `devices` FK SET NULL、`asset_tag`（`UNIQUE(tenant_id, asset_tag)`，API 另作不分大小寫檢查）、`name`、`asset_type`、`status`、品牌／型號／序號、`ip`、`mac`（標準化為 `AA:BB:CC:DD:EE:FF`）、`hostname`（RFC 1123，小寫）、位置、使用者、`purchase_date`／`warranty_expiry`（DATE）、供應商、`cost NUMERIC(12,2)`、備註、`created_at`／`updated_at`）。由 `create_all` 建立（只建缺少的表），不改動既有表。
- **列舉**：類型 `server|switch|firewall|ap|nas|pc|printer|ups|phone|other`；狀態 `in_use|spare|repair|retired`（`central/app/assets.py` 有顯示名稱，匯入時代碼或顯示名稱都接受）。
- **保養狀態**：`expired`（< 今日）、`expiring`（今日至 90 日內）、`ok`、`none`（無日期）；以 UTC 日期計算。
- **API**（`routers/assets.py`）：
  - `GET /api/assets?q&tenant_id&site_id&type&status&warranty&sort&order&limit&offset` → `{total, items}`；`type`／`status` 可逗號分隔多值；`sort` 白名單（tag、name、type、status、tenant、site、brand、model、ip、location、assigned_user、purchase_date、warranty_expiry、cost、updated_at），NULL 排最後。
  - `GET /api/assets/{id}`；`POST`、`PUT /api/assets/{id}`、`DELETE /api/assets/{id}`：只限 admin；site／連結設備必須屬於同一 tenant；不可轉移 tenant。
  - `GET /api/assets/export.csv`、`GET /api/assets/export.xlsx`：與列表相同的篩選、排序及 tenant 範圍（viewer 只匯出自己 tenant），上限 50,000 行。CSV 含 UTF-8 BOM。Excel（openpyxl）：粗體表頭、凍結第一列（`A2`）、自動篩選、按內容自動欄寬（上限 60）、日期為 Excel 日期（`yyyy-mm-dd`）、成本為數字（`#,##0.00`）。
  - `POST /api/assets/import`：`{format: csv|xlsx, content, tenant_id?, dry_run}`（xlsx 以 base64 傳送，因中央未安裝 multipart）；以 (tenant, asset tag) 對應：新 tag 建立、已有則只更新檔案內有的欄位；先驗證全部列，任何一列錯誤則全部不寫入（400，逐列錯誤）。Tenant／Site／Linked device 欄以名稱對應。
  - 權限：viewer 讀取／匯出只限自己 tenant（其他 tenant 的資產回 404），寫入 403。
  - 審計：`asset.create`（`old: null, new`）、`asset.update`（每個改動欄位 `{old, new}`）、`asset.delete`（`old, new: null`）、`asset.import`（每項新增／更新）。
- **UI**（`web/src/pages/Assets.tsx`）：側欄 *Assets*；搜尋（防抖）、篩選、可點擊排序的表頭、每頁 50；已過期（紅）／90 日內到期（橙）以徽章及列左邊色條標示；詳細資料視窗；新增／編輯表單（site／設備按 tenant 過濾）；Export CSV／Export Excel（跟隨目前篩選）；Import（CSV／.xlsx，先 Preview 再 Import）。

### 3.10 自動發現設備（SPEC 第 9 節）

```
Settings → Sites → Network discovery ──► site_discovery（Postgres；community 以 Fernet 加密）
   │ bump config_version；Scan now = 新的 scan_request_id
collector ◄── GET /agent/v1/config  "discovery": {enabled, subnets, interval_minutes, ports, snmp_community, scan_request_id}
   DiscoveryRunner（每 20 s 檢查：到期 或 新的 scan_request_id）→ Scanner
      ping sweep（ICMP）→ 未回應者 TCP 443/80/22 → /proc/net/arp（MAC）→ OUI 廠商
      → 每部存活主機：TCP 常用 port、反向 DNS、SNMP v2c GET（只在有設定 community 時）→ 估計類型
   POST /agent/v1/discovery/results（mTLS；送出前先存 /data/discovery_state.json，成功才刪）
central: 去重 → discovered_devices；配對資產 → last_seen + 建議／自動套用 → 審計
```

- **Collector**（`collector/collector/discovery.py`）：
  - **ICMP**：先用非特權 ICMP datagram socket（需 `net.ipv4.ping_group_range` 包含 uid 10001；Docker bridge 預設已允許），否則 raw socket（需 CAP_NET_RAW），都不行則只用 TCP + ARP 判斷存活。
  - **MAC**：讀 kernel ARP 表（`/proc/net/arp`，ping 後自動填入），不送 raw ARP 封包；只有與 collector 同一 layer-2 網段的主機才有 MAC。Docker bridge 模式下 ARP 表只有 docker 網絡 → 客戶端要 `network_mode: host`。
  - **OUI**：`collector/collector/data/oui.tsv.gz`（IEEE MA-L registry，約 40,700 筆，離線）；locally administered MAC 標示為隨機／本地。
  - **安全**：每個 subnet 最大 /22，每次最多 4,096 個位址；只接受 IPv4 LAN 範圍（拒絕 loopback／multicast／link-local）；同時最多 32 個主機、每秒最多 100 個探測（token bucket）；ping 逾時 1 s、TCP 0.5 s；SNMP 只用中央設定的 community（不會嘗試 public 等預設值）。
  - **類型估計**：SNMP sysObjectID／sysDescr → port 9100 → MAC 廠商 → RDP／SMB／SSH+web → other（附原因）。
  - **排程**：`interval_minutes`（0 = 只在 Scan now）；狀態（上次時間、上次 request id、未送出的結果）存於 `/data/discovery_state.json`，重啟不會重覆掃描。舊中央（無 `discovery` 區段或 results 回 404）= 不掃描／不重送。
  - 「Scan now」經 config pull（約 15 秒內）而非 log-query long-poll：request id 存於 Postgres，中央重啟不會遺失，collector 離線時亦會在重連後執行。
- **中央**（`routers/discovery.py`）：
  - 新表 `site_discovery`（site 設定）、`discovered_devices`；`assets.last_seen`（migrate.py 加欄位）。
  - `GET|PUT /api/sites/{id}/discovery`、`POST /api/sites/{id}/discovery/scan`、`DELETE /api/sites/{id}/discovery/devices`；`GET /api/discovery`（篩選 tenant／site／status／type／q，回傳各狀態數目）；`POST /api/discovery/{id}/ignore|restore|link|apply`、`POST /api/discovery/bulk-add`、`DELETE /api/discovery/{id}`；`POST /agent/v1/discovery/results`。
  - Community：`snmp_community` 省略／null = 不變、"" = 清除、文字 = 更換；回應只有 `snmp_community_set`，admin 另有遮罩 `••••••••`；審計只記 `"replaced"`／`"cleared"`；只在 `/agent/v1/config`（mTLS）解密給該 site 的 collector。
  - 去重：同一 tenant 內 MAC 相同 = 同一記錄；沒有 MAC 時用 site + IP（如該 IP 現屬另一 MAC 則新增記錄）。
  - 配對資產：已連結的資產；否則 MAC 相同的資產；否則 IP 相同、沒有 MAC、同 site（或無 site）的資產 → 狀態 `added`。配對後更新 `assets.last_seen`；IP／hostname 不同（或資產沒有 MAC）時：`auto_update_assets` = 直接更新並寫 `asset.update`（`source: discovery`，使用者 `discovery:<collector>`），否則存為建議並寫 `discovery.suggest`；admin 可按「Apply changes」。
  - Bulk add：每部 pending 設備建立一項資產（tag 為 `<prefix>0001`… 跳過已用），預填名稱、類型、廠商、型號、序號、IP、MAC、hostname、site；審計 `asset.create`（`source: discovery`）。
- **UI**：*Assets → Discovery* 分頁（`DiscoveryView.tsx`），*Settings → Sites* 的 Network discovery（`DiscoverySettings.tsx`）。

### 3.11 廠商 profile 及硬件健康（SPEC 第 10 節）

```
collector snmp_poller.poll(dev)
   GET sysDescr/sysObjectID/sysUpTime/sysName/ifNumber (+ 特徵 OID，只在未偵測時)
   profile = snmp_profiles.profile_for(vendor, sysObjectID, sysDescr, probes)   ← 按設備快取
   snmp_profiles.collect(client, profile)
      modules：廠商 module + HOST-RESOURCES／ENTITY-SENSOR／ENTITY-MIB（fallback：只補空缺欄位）
      純量：一次 GET（每 PDU 16 個 OID）；表格：多欄 GETBULK walk（RFC 3416 交錯排列，tooBig 時減半）
      ENTITY-MIB 表 15 分鐘快取；每次 poll 時間預算 20 s；某表逾時 → 該區塊不出現（poll_warnings）
   → metrics {source: "snmp", data: {正規化欄位, profile, profile_label, vendor_detected, …}}
collector redfish_poller.poll(dev) → metrics {source: "redfish", data: {同一套欄位}}
central status.process_metrics
   components.merge_metrics()   ← devices.metrics，每個欄位屬一個來源（_owners）；兩邊都有的欄位 SNMP 優先，
                                   Redfish 只補空缺；來源 15 分鐘無資料即移除其欄位
   components.diff()            ← devices.component_state[source]：本次故障 vs 上次
   status.evaluate(合併資料, 所有來源的故障) ← health、元件 Warning／Critical、電源、介面 → up／degraded
   alerting.on_components()     ← component_health 規則
```

- **Profile**（`collector/collector/snmp_profiles.py`）：`Profile(key, label, vendor, modules, sys_oids, descr, probe)`；`Module(scalars, tables, parse, fallback, needs)`；`Table(base, cols, ttl)`。每個 OID 旁註明 MIB 物件名稱；只用已確認的 OID（Lenovo XCC、Supermicro 只用標準 MIB）。偵測：sysObjectID 最長前綴 → sysDescr regex → 特徵 OID（Synology modelName、QNAP modelName、APC upsBasicIdentModel、UPS-MIB upsIdentModel、hrPrinterStatus.1）→ generic。手動 vendor 限制候選 profile（例如 `dell` 一定用 iDRAC profile）。
- **正規化欄位**：`health`、`power_state`、`model`、`serial`、`service_tag`、`firmware`、`bios_version`、`cpu_pct`、`mem_pct`、`mem_total_bytes`、`storage[]`（name、size_bytes、used_bytes、pct）、`temperatures[]`（c）、`fans[]`（rpm）、`psus[]`（watts、state）、`voltages[]`（volts）、`sensors[]`、`disks[]`（state、model、serial、size_bytes）、`volumes[]`（raid、state、size_bytes）、`controllers[]`、`dimms[]`、`cpus[]`、`memory_health`／`cpu_health`／`storage_health`、`ups{}`（battery_pct、runtime_minutes、load_pct、input_v、output_v、on_battery、battery_status、replace_battery、health）、`supplies[]`（level_pct、kind）、`printer_status`、`sessions`、`ha_mode`、`ha_members[]`；舊欄位（`cpu_pct`、`temp_c`、`if_*`、`uptime_seconds`…）不變。元件 health 只有 `OK`／`Warning`／`Critical`／`Unknown`。
- **元件告警**（`central/app/components.py`、`alerting.on_components`）：故障 key = `<section>:<name>`，按來源分開存於 `devices.component_state`（JSON，可為 NULL）。NULL／該來源第一次 = 基準，不告警。新故障或升級（Warning→Critical）→ 每設備每次 poll 一個 alert event；cooldown 以（規則、設備、元件 key）計，所以 SNMP 及 Redfish 同時看到同一磁碟只發一次；只對已告警的元件發 RECOVERED。本次 poll 沒有某區塊（表格逾時）→ 保留該區塊之前的故障。
- **SNMPv3**：`devices.snmp_v3` JSON（username、auth_protocol SHA／MD5／SHA256、priv_protocol AES／DES／NONE、`auth_key_enc`、`priv_key_enc` Fernet）；NONE 時刪除已存的 priv key；authPriv 必須有 auth key。collector：有 auth key → authNoPriv／authPriv（pysnmp `usmHMACSHAAuthProtocol`、`usmHMACMD5AuthProtocol`、`usmHMAC192SHA256AuthProtocol`；`usmAesCfb128Protocol`、`usmDESPrivProtocol`），否則 noAuthNoPriv。
- **相容性**：vendor 欄位是字串，`auto` 不需 migration；舊 collector 對未知 vendor 用 `hrProcessorLoad`（與以前的 `other` 相同）。新 collector 只讀 config 既有欄位。中央只加 `devices.component_state` 欄位（第一次加欄位時同時插入預設 `component_health` 規則）。
- **模擬器**：`sim-idrac` 同時有 IDRAC-MIB SNMP 及 Redfish（Storage／Managers／BIOS／SKU）；`sim-apc-ups`（10.89.0.15，PowerNet＋UPS-MIB）；Cisco 加 ENVMON／ENTITY；FortiGate 加 sysObjectID、感應器、HA 表。`sim.ctl psu-fail|psu-ok|disk-fail|disk-ok|on-battery|on-mains`。模擬 SNMP agent 的 GETBULK 已改為 RFC 3416 交錯次序。
- **UI**：`/devices/:id`（`web/src/pages/DeviceDetail.tsx`）；Devices 表及 Dashboard 方塊連到此頁。

## 4. RBAC

| 功能 | admin (Zen IT) | viewer (客戶) |
|------|:---:|:---:|
| 查看設備 / 狀態 / logs / 告警 | 全部 tenant | 只限自己 tenant |
| CSV 匯出 | ✓ | ✓（自己 tenant） |
| 管理 tenant/site/device/agent/token | ✓ | ✗ |
| 告警規則、收件人、SMTP、Telegram | ✓ | ✗ |
| 用戶管理、審計日誌 | ✓ | ✗ |

後端所有查詢強制加上 tenant scope（viewer 無法透過改參數讀取其他 tenant）。

## 5. 網絡及 Port（全部只綁 127.0.0.1）

| 服務 | Host port | 說明 |
|------|-----------|------|
| web (UI + API) | `127.0.0.1:8080` | 瀏覽器入口 |
| Mailpit UI | `127.0.0.1:8025` | 查看測試電郵 |
| mock-web 控制頁 | `127.0.0.1:8090` | 切換 mock websites up/down |
| collector-hk syslog | `127.0.0.1:5514/udp`、`127.0.0.1:5514/tcp`、`127.0.0.1:6514/tcp`(TLS) | 可從 Mac 用 `logger` 發測試 syslog |
| 其他（Postgres、ClickHouse、8443 mTLS、SNMP 161、Redfish） | 不對外 | 只在 docker 內部網絡 |

**絕不使用 514。** 模擬設備使用固定 IP 網段 `10.89.0.0/24`（docker bridge `simnet`），只存在於 Docker 內。

## 6. 目錄結構

```
NetWatch/
├── SPEC.md / ARCHITECTURE.md / README.md
├── docker-compose.yml          # 一鍵啟動全部服務
├── .env.example                # 可調整的 port / 密碼（只供本機開發）
├── Makefile                    # make up / down / test / logs / smoke
├── deploy/
│   └── certs/gen-certs.sh      # certs-init：生成內部 CA、nginx server cert、syslog TLS cert
├── central/                    # 中央平台後端 (FastAPI)
│   ├── Dockerfile, requirements.txt
│   ├── app/
│   │   ├── main.py             # app factory、startup（建表、migration、seed、背景工作）
│   │   ├── migrate.py          # idempotent 加欄位 migration（upload_logs、origin）
│   │   ├── config.py           # 環境變數設定
│   │   ├── db.py / models.py   # SQLAlchemy models
│   │   ├── schemas.py          # Pydantic schemas
│   │   ├── security.py         # JWT、bcrypt、RBAC dependency、tenant scope
│   │   ├── crypto.py           # Fernet（SMTP／Telegram／設備密碼加密）
│   │   ├── pki.py              # CSR 簽發、fingerprint
│   │   ├── clickhouse.py       # log 寫入/查詢、schema
│   │   ├── realtime.py         # WebSocket hub
│   │   ├── alerting.py         # 告警引擎（keyword / offline / component / cooldown）
│   │   ├── components.py       # 硬件元件故障、SNMP＋Redfish 指標合併、故障 diff
│   │   ├── webmon.py           # URL 監測狀態機（down 門檻、recovered、SSL 提醒）
│   │   ├── notify.py           # 通知分派、SMTP 發送、收件人解析、allowlist
│   │   ├── telegram.py         # Telegram Bot API 發送、chat 路由、訊息格式、重試
│   │   ├── audit.py, seed.py, jobs.py
│   │   └── routers/            # auth, tenants, sites, devices, agents, agent_api,
│   │                           # logs, alerts, settings, users, audit, dashboard, ws,
│   │                           # monitors (URL monitoring)
│   └── tests/
├── collector/                  # Site collector/agent
│   ├── Dockerfile, requirements.txt
│   ├── collector/
│   │   ├── main.py             # 啟動各 task
│   │   ├── config.py, enroll.py, central_client.py
│   │   ├── buffer.py           # SQLite 持久緩衝（上傳佇列）
│   │   ├── logmode.py          # 按 upload_logs 分流：上傳 or 本地
│   │   ├── local_store.py      # local-only 模式的本地 log 庫（保留期／上限）
│   │   ├── local_alerts.py     # collector 端關鍵字比對 → 告警事件
│   │   ├── locallogs.py        # CLI：python -m collector.locallogs search|stats
│   │   ├── syslog_parse.py     # RFC3164 / RFC5424 / octet-counting
│   │   ├── syslog_server.py    # UDP/TCP/TLS listeners
│   │   ├── snmp_poller.py, snmp_profiles.py, redfish_poller.py
│   │   ├── url_checker.py      # 網站可用性 + SSL 到期檢查
│   │   └── forwarder.py        # 批次上傳 + heartbeat + config pull
│   └── tests/
├── simulator/                  # 模擬設備
│   ├── Dockerfile, requirements.txt
│   └── sim/
│       ├── main.py, profiles.py   # 各型號（cisco/fortigate/idrac/ilo/xcc）行為
│       ├── snmp_agent.py          # 動態 SNMP responder
│       ├── redfish.py             # Redfish API
│       └── syslog_sender.py       # UDP/TCP/TLS 發送、故障注入
├── mockweb/                    # mock websites（可切換 up/down、SSL 快將到期）
│   ├── Dockerfile
│   └── mockweb/main.py
├── web/                        # 前端
│   ├── Dockerfile (node build → nginx), nginx.conf
│   └── src/ (pages: Login, Dashboard, Devices, Websites, Logs, Alerts, Agents, Settings, Users, Audit)
└── scripts/
    ├── smoke.sh                # 端到端檢查
    └── send-test-syslog.sh     # 從 Mac 發測試 syslog 到 5514
```

## 7. 模組計劃（每完成一個模組 git commit 一次）

1. ✅ ARCHITECTURE.md
2. ✅ Compose 骨架＋內部 PKI（certs-init、Postgres、ClickHouse、Mailpit）
3. ✅ 中央後端核心：models、認證、RBAC、tenant/site/device CRUD、審計日誌、seed
4. ✅ Agent 註冊＋mTLS ingest API＋nginx（ClickHouse 寫入、heartbeat、設定下發）
5. ✅ Log 搜尋＋CSV 匯出、實時 WebSocket、設備狀態追蹤
6. ✅ 告警引擎＋Email（SMTP 設定、測試電郵、tenant/site/rule 收件人、Mailpit 鎖定）
7. ✅ **網站監測（中央）**：url_monitors CRUD、狀態機、recovered 通知、SSL 提醒、uptime / response time API
8. ✅ Collector：enrol、syslog UDP/TCP/TLS、SQLite 緩衝、forwarder、heartbeat
9. ✅ Collector：SNMP + Redfish poller、**URL checker**
10. ✅ 模擬設備（SNMP / Redfish / syslog）
11. ✅ **mock-web**（可切換 mock websites、SSL 快將到期網站）
12. ✅ 前端 React（含 Websites 儀表板）
13. ✅ 測試、smoke script、README
14. ✅ **upload_logs（中央）**：資料模型＋idempotent migration、tenant/site API、config 下發模式及關鍵字規則、ingest 縱深防禦、`/agent/v1/alerts`
15. ✅ **upload_logs（collector）**：LogRouter、本地 log 庫＋保留期、本地關鍵字告警、`locallogs` CLI
16. ✅ **upload_logs（前端）**：Tenant 開關、Site 三選一、Sites／Collectors 顯示生效模式；smoke 檢查兩種模式
17. ✅ 文件：SPEC §6、本文件 §3.7、README

## 8. MVP 刻意不做（日後階段）

- SNMP traps、IPMI 後備、FortiGate REST API、Teams webhook（資料模型已預留 channel 欄位）。
- Local-only site 的 log 可由中央 UI 即時查詢（每次最多 500 行、需 collector 在線）；未做 collector 本地 web UI、未做查詢結果分頁／直方圖。Remote search broker 在記憶體內，需單一 central-api process（現時設定如此）。
- 高可用、多後端實例（WebSocket 需改 Redis pub/sub；`/agent/v1/alerts` 去重目前在記憶體）、Alembic migration（MVP 用 `create_all` ＋ `migrate.py` 的加欄位 migration）。
- 生產環境 secrets 管理（MVP 用 `.env` 開發預設值）、SSO。
