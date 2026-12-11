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

- 中央離線時，collector 持續寫入 SQLite（上限可設），恢復後按順序補傳；成功 ACK 後才刪除。
- ClickHouse 表 `logs` 以 `(tenant_id, site_id, ts)` 排序，`toYYYYMMDD(ts)` partition，`lower(message)` 加 ngram bloom filter 索引。
- **保留期**：每個 tenant 設定 `retention_days`；背景工作每小時對過期資料執行 `ALTER TABLE ... DELETE`，另設全域 TTL 上限。

### 3.3 狀態 / 指標
- Collector 從中央拉取設定（設備清單、SNMP/Redfish 參數），每 30 秒 polling。
- SNMP：`sysUpTime`、`sysName`、CPU（Cisco `cpmCPUTotal5secRev` / FortiGate `fgSysCpuUsage`）、溫度、`ifOperStatus`。
- Redfish：`/Systems/1`（PowerState、Status.Health）、`/Chassis/1/Thermal`、`/Chassis/1/Power`（PSU 狀態）。
- 中央更新 device 狀態（`up` / `down` / `degraded` / `unknown`）及最新指標；狀態變化即推送 WebSocket，並觸發「設備離線」告警。
- Collector 每 15 秒 heartbeat（版本、緩衝深度、uptime）；回應附 `config_version`，有變更即重新拉取設定（遠端設定下發）。超過 60 秒無 heartbeat → agent 標為 offline，其下設備標為 unknown。

### 3.4 告警及通知
- 規則類型：`device_offline`（設備由 up 轉 down）、`keyword`（訊息包含關鍵字，可設最低嚴重性）、`agent_offline`。
- 規則可為全域或限某 tenant；每條規則有 cooldown（預設 300 秒，同一規則＋設備不重覆發送）。
- 收件人可設於 **tenant / site / rule** 三個層級，每層可多個地址；觸發時取聯集。
- SMTP 設定頁（host、port、TLS 模式 none/starttls/ssl、帳號、密碼、寄件人）＋「發送測試電郵」。
- **安全**：`SMTP_ALLOWED_HOSTS=mailpit`（開發預設）— 後端拒絕任何非 allowlist 的 SMTP host，所以即使 UI 輸入其他 host，郵件也只會到本地 Mailpit。Seed 資料只用 `example.com`／`*.test` 保留網域。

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
登入（成功/失敗）、所有新增/修改/刪除、SMTP 設定變更、測試電郵、token 產生、agent 撤銷等，寫入 PostgreSQL `audit_logs`，admin 可在 UI 查看。

## 4. RBAC

| 功能 | admin (Zen IT) | viewer (客戶) |
|------|:---:|:---:|
| 查看設備 / 狀態 / logs / 告警 | 全部 tenant | 只限自己 tenant |
| CSV 匯出 | ✓ | ✓（自己 tenant） |
| 管理 tenant/site/device/agent/token | ✓ | ✗ |
| 告警規則、收件人、SMTP | ✓ | ✗ |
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
│   │   ├── main.py             # app factory、startup（建表、seed、背景工作）
│   │   ├── config.py           # 環境變數設定
│   │   ├── db.py / models.py   # SQLAlchemy models
│   │   ├── schemas.py          # Pydantic schemas
│   │   ├── security.py         # JWT、bcrypt、RBAC dependency、tenant scope
│   │   ├── crypto.py           # Fernet（SMTP/設備密碼加密）
│   │   ├── pki.py              # CSR 簽發、fingerprint
│   │   ├── clickhouse.py       # log 寫入/查詢、schema
│   │   ├── realtime.py         # WebSocket hub
│   │   ├── alerting.py         # 告警引擎（keyword / offline / cooldown）
│   │   ├── webmon.py           # URL 監測狀態機（down 門檻、recovered、SSL 提醒）
│   │   ├── notify.py           # SMTP 發送、收件人解析、allowlist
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
│   │   ├── buffer.py           # SQLite 持久緩衝
│   │   ├── syslog_parse.py     # RFC3164 / RFC5424 / octet-counting
│   │   ├── syslog_server.py    # UDP/TCP/TLS listeners
│   │   ├── snmp_poller.py, redfish_poller.py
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

## 8. MVP 刻意不做（日後階段）

- SNMP traps、IPMI 後備、FortiGate REST API、Teams webhook（資料模型已預留 channel 欄位）。
- Collector 本地保存及搜尋模式（log 不出 DC）。
- 高可用、多後端實例（WebSocket 需改 Redis pub/sub）、Alembic migration（MVP 用 `create_all`）。
- 生產環境 secrets 管理（MVP 用 `.env` 開發預設值）、SSO。
