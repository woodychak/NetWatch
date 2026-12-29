# NetWatch (MVP)

多客戶（multi-tenant）網絡設備監控及日誌平台 — 供 Zen IT（MSP）使用。
本 repo 是可在 Mac 本機一鍵運行的 MVP：中央平台 + 兩部 site collector + 模擬設備 + mock websites，**全部在 Docker 內**，不連接任何真實設備，也不會發出真實電郵。

- 規格：[`SPEC.md`](SPEC.md)
- 架構、技術選擇、目錄結構及模組計劃：[`ARCHITECTURE.md`](ARCHITECTURE.md)

---

## 1. 在 Mac 本機運行

### 需要
- macOS（Apple Silicon 或 Intel）
- **Docker Desktop**（已測試 27.x，Compose v2）；建議分配 ≥ 4 GB RAM
- （可選）`python3`、`nc`：用來從 Mac 發測試 syslog 及跑 smoke test（macOS 已內建）
- （可選）Node 20+：只在本機開發前端時需要

### 啟動

```bash
cd NetWatch
docker compose up -d --build      # 或：make up
```

第一次 build 約 2–4 分鐘。啟動後約 **1 分鐘** 內：collector 自動註冊（enrolment）、開始接收 syslog 及 polling。

| 用途 | 網址 |
|------|------|
| **NetWatch UI** | http://127.0.0.1:8080 |
| **Mailpit**（查看所有告警／測試電郵） | http://127.0.0.1:8025 |
| **Mock websites 控制頁**（切換網站 up/down） | http://127.0.0.1:8090 |

所有對外 port 只綁定 `127.0.0.1`。資料庫、collector 的 mTLS API (8443)、SNMP、Redfish 等只存在於 Docker 內部網絡。

> 預設 port 衝突時，複製 `.env.example` 為 `.env` 再修改（例如 `NETWATCH_HTTP_PORT=8081`）。

### 停止／重置

```bash
docker compose down        # 停止，保留資料           (make down)
docker compose down -v     # 停止並刪除所有資料，下次啟動重新 seed (make reset)
```

### 升級既有部署（例如 OCI VM，保留資料）

```bash
git pull && docker compose up -d --build     # 不要加 -v，pgdata／chdata 會保留
```

中央啟動時自動執行 idempotent schema migration（`central/app/migrate.py`，只加欄位、可重覆執行），log 會顯示 `schema migration: added column ...`（只在第一次）。**既有 Tenant 升級後 `upload_logs = true`**（與升級前行為相同，log 繼續上傳）；Site 為「繼承 tenant」。之後新增的 Tenant 預設 **Local-only**。要把某客戶改為 log 只留本地，到 *Settings → Tenants & sites* 切換（見 §5「Log 模式」）。

**Local-only 即時查詢（collector 0.2.0）**：中央及 collector 都要升級。中央按上面重建（nginx 設定隨 `web` image 更新）；客戶端 collector 用 GHCR image（`ghcr.io/woodychak/netwatch-collector:latest`，push 到 master 時由 GitHub Actions 重建）：
```bash
docker compose pull && docker compose up -d      # 在客戶端 collector 主機；/data volume 保留，local_logs.db 不變
```
舊版 collector 仍正常運作（狀態、告警、本地存 log），只是不能被中央查詢 —— UI 約 15 秒後顯示「did not answer… older than remote log search」。不需資料庫 migration。

**本地 log 保留期（collector 0.3.0）**：中央升級時自動加兩個 nullable 欄位（log：`schema migration: added column sites.local_log_retention_days` 及 `sites.local_log_max_rows`，只第一次）；既有 site 為 NULL = 沿用 collector 預設，行為不變。客戶端 collector 同樣 `docker compose pull && docker compose up -d`；未升級的 collector 照常運作，只是忽略中央設定（UI 顯示 *not reported (collector < 0.3.0)*）。

**自動發現（collector 0.5.0）**：中央升級時自動建立 `site_discovery`、`discovered_devices` 表並加 `assets.last_seen`（log：`schema migration: added column assets.last_seen`，只第一次）；不動既有資料，預設所有 site 的 discovery 為關閉。要取得 MAC，客戶端 collector 須改用 host networking，見 §4.9「客戶端 collector 改用 host networking」。

**廠商 profile／硬件健康（collector 0.6.0）**：中央升級時自動加 `devices.component_state`（log：`schema migration: added column devices.component_state`，只第一次），並**在同一次**加入預設告警規則 *Hardware component failure*（`component_health`，critical，cooldown 1 小時；之後如刪除不會再加回）。既有設備的 vendor 值不變（新設備預設 `auto`）。客戶端 collector `docker compose pull && docker compose up -d` 後才有廠商 profile 及 Redfish storage；舊 collector 繼續送原本的指標，中央照常處理（只是沒有元件清單）。新 collector 配舊中央亦可：舊中央把 `auto` 以外的值照舊下發，新增的指標欄位只會被存起來。詳見 §4.10。

**SNMP + Redfish 狀態（collector 0.6.1）**：同時開 SNMP 及 Redfish 的設備，中央按來源分開計算連續失敗次數；只要其中一個來源仍有回應，設備就不會被判 DOWN（失敗的來源會顯示在狀態原因，例如 `redfish unreachable: …`），所有已啟用來源都連續失敗 `device_down_after_failures` 次才判 DOWN。Collector 對 Redfish 更有耐性：每個 HTTP 請求 timeout 20 秒、每台設備最多 2 個並發請求（iDRAC 不喜歡並發 Basic Auth）、storage／韌體細節每 5 分鐘刷新一次，刷新失敗或不完整時沿用上次結果，不會令整次 Redfish poll 失敗。每台設備獨立排程，慢的 Redfish 不會拖慢 SNMP 或其他設備。

**Telegram 告警**：只需升級中央（`git pull && docker compose up -d --build`），**collector 不用更新**。啟動時自動建立 `telegram_settings`、`telegram_recipients` 表，並加 `alert_events.telegram_notified_to`、`alert_events.telegram_error` 兩個 nullable 欄位（log：`schema migration: added column alert_events.telegram_…`，只第一次）；不動既有資料，預設停用。**沒有必須新增的環境變數**。中央（OCI VM）須可**出站 HTTPS（TCP 443）到 `api.telegram.org`**：OCI 預設 egress 全開，若 Security List／NSG 或主機防火牆限制了 egress，請加上此規則；不需開任何 inbound port。設定步驟見 §5「Telegram」。

**資產登記**：中央升級時自動建立新表 `assets`（不改動既有資料），中央 image 新增 `openpyxl`，`up -d --build` 會重建；不涉及 collector。

**Host mappings（collector 0.4.0）**：中央升級時自動建立 `site_host_mappings` 表並加 `sites.host_map_version`（log：`schema migration: added column sites.host_map_version`，只第一次）；不動既有資料。客戶端 collector `docker compose pull && docker compose up -d` 後才會套用 mapping；未升級的 collector 忽略之（UI 顯示 *not reported (collector < 0.4.0)*）。

### 驗證

```bash
./scripts/smoke.sh   # 94 項端到端檢查（登入、RBAC、syslog UDP/TCP/TLS、搜尋、CSV、mTLS、URL 監測、upload_logs 兩種模式、Local-only 即時查詢、本地 log 保留期、host mappings、資產登記（CSV／Excel 匯出）、自動發現（掃描模擬 LAN）、廠商 profile 自動偵測（iDRAC／APC）＋硬件故障告警＋SNMPv3、Mailpit、Telegram 設定（只用假 Token，不發訊息）…）
make test            # 單元測試（central、collector 在容器內跑 pytest；前端 TypeScript 檢查）
```

---

## 2. 測試帳戶

| 角色 | Email | 密碼 | 可見範圍 |
|------|-------|------|----------|
| Zen IT 管理員 (admin) | `admin@netwatch.example.com` | `Admin123!` | 所有 tenant；可管理設備、URL、告警、SMTP／Telegram、用戶、agent |
| 客戶唯讀 (viewer) | `viewer@acme.example.com` | `Viewer123!` | 只限 **Acme Corp**（HK-DC1） |
| 客戶唯讀 (viewer) | `viewer@globex.example.com` | `Viewer123!` | 只限 **Globex Ltd**（SG-DC1；Local-only：*Logs* 頁可即時查詢 collector，中央不儲存 log） |

登入頁亦有一鍵登入按鈕。所有帳戶及告警收件人只用 `example.com` 保留網域。

**開發用 enrolment token**（seed 建立，可重用）：`dev-enroll-hk-dc1`、`dev-enroll-sg-dc1`。UI 的 *Collectors → New enrolment token* 可產生正式的一次性 token。

---

## 3. 模擬環境一覽

**Log 模式（seed 預設）**：Acme Corp = **Upload logs**（log 上傳中央，可在 UI 搜尋）；Globex Ltd = **Local-only**（log 留在 collector-sg，中央只有設備／網站狀態及告警）。

| Tenant / Site | 模擬設備 | IP（Docker 內） | 資料來源 |
|---|---|---|---|
| Acme Corp / HK-DC1（collector-hk） | `hk-core-sw01` Cisco Catalyst 9300 | 10.89.0.11 | SNMP v2c + syslog UDP |
| | `hk-fw01` FortiGate 200F | 10.89.0.12 | SNMP v2c + syslog **TLS 6514** |
| | `hk-esx01-idrac` Dell iDRAC9 | 10.89.0.13 | Redfish + syslog UDP (RFC 5424)；亦有 SNMP（IDRAC-MIB，community `public-sim`，預設未啟用 polling） |
| | `hk-esx02-ilo` HPE iLO 5 | 10.89.0.14 | Redfish + syslog **TCP** |
| | `hk-ups01` APC Smart-UPS SRT 3000（**未在 inventory**，smoke 測試時暫時加入） | 10.89.0.15 | SNMP（PowerNet-MIB + UPS-MIB） |
| Globex Ltd / SG-DC1（collector-sg） | `sg-edge-rtr01` Cisco ISR 4331 | 10.89.0.21 | SNMP v2c + syslog UDP |
| | `sg-db01-xcc` Lenovo XCC | 10.89.0.22 | Redfish + syslog UDP |

自動注入的事件（觸發告警並發電郵到 Mailpit）：
- FortiGate 約每 15 分鐘 **"HA failover"**；iDRAC／XCC 定期 **"PSU failure"**（Redfish PSU 亦轉為 Critical → 設備 *degraded*）。
- Cisco switch 介面 flap；Cisco router 每約 25 分鐘**完全離線 2.5 分鐘** → *Device DOWN* 及 *RECOVERED* 告警。

Mock websites（URL 監測，由 collector 從 site 內部檢查）：

| 網站 | URL（Docker 內） | 備註 |
|---|---|---|
| Acme Shop | `http://shop.acme.test:8081/` | 30 秒檢查；down 持續 2 分鐘才告警 |
| Acme Orders API | `http://api.acme.test:8082/health` | 檢查關鍵字 `healthy` |
| Acme Staff Portal | `https://portal.acme.test:8443/` | 憑證 1 年有效 |
| Globex Intranet | `https://intranet.globex.test:8444/` | **憑證 7 日後到期** → SSL 到期提醒 |

---

## 4. 如何查看模擬 logs

### 4.1 在 UI
（只限 **Upload logs** 的 site，即 seed 的 HK-DC1；Local-only site 的 log 見 §4.5。）
- **Dashboard**：設備實時狀態、網站狀態、最新告警、即時滾動的最新 logs（WebSocket 推送）。
- **Logs**：按時間範圍（15m/1h/6h/24h/7d 或自訂）、關鍵字（多字 AND）、來源 IP（精確、`10.89.0.*` 前綴或 `10.89.0.0/24` CIDR）、site、設備、嚴重性篩選；**Export CSV** 匯出。
  - 試試：關鍵字 `HA failover`、`PSU failure`、`LINK-3-UPDOWN`、`IPS`。
- **Devices → 點選設備**：SNMP/Redfish 指標（CPU、溫度、介面、PSU、功耗）及該設備最近 logs。

### 4.2 容器輸出（原始資料流）

```bash
docker compose logs -f sim-fortigate sim-cisco-sw      # 模擬設備發出甚麼
docker compose logs -f collector-hk collector-sg        # collector：註冊、緩衝深度、設定下發
docker compose logs -f central-api                      # 中央：告警、狀態變化
make sim-logs                                           # 所有模擬設備 + mock-web
```

### 4.3 直接查 ClickHouse

```bash
docker compose exec clickhouse clickhouse-client -u netwatch --password netwatch-dev -d netwatch \
  -q "SELECT ts, source_ip, app_name, message FROM logs ORDER BY ts DESC LIMIT 20"
```

### 4.4 從 Mac 自己發 syslog（只用 5514／6514，絕不用 514）

```bash
python3 scripts/send-syslog.py "PSU failure on test box"                 # UDP 5514
python3 scripts/send-syslog.py --proto tcp "HA failover drill"            # TCP 5514
python3 scripts/send-syslog.py --proto tls --severity 2 "hello over TLS"  # TLS 6514
echo "<13>hello via netcat" | nc -u -w1 127.0.0.1 5514                     # 或用 nc（UDP）
```

（macOS 內建的 `logger` 只能寫本機日誌，不支援遠端 syslog，所以用上面的腳本或 `nc`。）

訊息會進入 collector-hk（HK-DC1），含 "PSU failure"／"HA failover" 的會觸發告警電郵。

### 4.5 Local-only site 的 log（只在 collector 上）

**在中央 UI 即時查詢（不存中央）**：*Logs* 頁 → Site 選 **Globex Ltd / SG-DC1 (local-only)** → 自動勾選 **Search on collector (Local-only)** → 輸入關鍵字／IP（exact、prefix*、CIDR）／時間範圍／嚴重性 → **Search**。中央經 mTLS long-poll 叫 collector 在本地搜尋，結果（最多 500 行，最新優先）只顯示在畫面，標示 **Live from collector — not stored centrally**；**Export CSV** 在瀏覽器內產生，不經伺服器。Collector 離線／版本過舊時約 15 秒後顯示清楚訊息。每次查詢寫審計記錄（誰、site、篩選、行數；不含 log 內容）。客戶 viewer 只可查自己 tenant 的 site。

API：
```bash
curl -s -X POST localhost:8080/api/sites/2/local-logs/query -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' -d '{"q":"PSU failure","ip":"10.89.0.0/24","since_minutes":1440,"max_severity":3,"limit":100}'
```

**在 collector 上用 CLI**：

```bash
docker compose exec collector-sg python -m collector.locallogs stats                  # 行數、最舊一筆、保留設定
docker compose exec collector-sg python -m collector.locallogs search "PSU failure"   # 關鍵字（多字 AND）
docker compose exec collector-sg python -m collector.locallogs search --ip 10.89.0.21 --since 1h --limit 20
```

本地 log 存於 collector volume 的 `/data/local_logs.db`。**保留期可在中央按 site 設定**：*Settings → Sites* → 編輯 site → **Local log retention (days)**（1–3650）及 **Max local log rows**（10,000–100,000,000），留空 = collector 預設（`LOCAL_LOG_RETENTION_DAYS` 預設 30 日、`LOCAL_LOG_MAX_ROWS` 預設 200 萬行，於 collector 的 `docker-compose.yml` 設定）。Collector 約 15 秒內即時套用（毋須重啟，`docker compose logs collector-sg | grep "local log retention"`），下一次清理（每 5 分鐘）即按新值刪除；Sites 表顯示每部 collector 最近 heartbeat 回報的實際生效值（舊於 0.3.0 的 collector 顯示 *not reported*）。只限 admin 修改，每次修改有審計記錄（舊值／新值）。API：`GET|PUT /api/sites/{id}/local-log-retention`。確認中央沒有收到：

```bash
docker compose exec clickhouse clickhouse-client -u netwatch --password netwatch-dev -d netwatch \
  -q "SELECT site_id, count() FROM logs GROUP BY site_id"     # SG-DC1 (site_id 2) 不會出現
```

---

### 4.6 Host mappings（hostname → IP，按 site）

*Settings → Sites* → 編輯 site → **Host mappings**：新增／編輯／刪除 `hostname → IP`（IPv4 或 IPv6，可加備註），或按 **Paste hosts file** 貼上 Windows hosts 檔內容（`IP hostname [hostname…]  # 備註`，註解及空行會略過），選 **Merge** 或 **Replace all** → **Preview** → **Import**。每 site 最多 500 條；hostname 不可重覆。只限 admin 修改；每次修改有審計記錄（舊值／新值）。

Collector 約 15 秒內即時套用（`docker compose logs collector-hk | grep "host mappings"`），只影響 collector **自己**的檢查（網站監測、SSL 到期、Redfish／SNMP 設備位址），**不改 /etc/hosts**。HTTPS 仍用原 hostname 作 SNI、驗證憑證及 Host header。中央 mapping 優先；沒有 mapping 的名稱照常經 DNS／Docker `extra_hosts`。Sites 表及編輯畫面顯示每部 collector 是否已套用目前版本（*applied vN*／*pending*／*not reported (collector < 0.4.0)*）。

試試（mapping 優先於 Docker alias）：
```bash
# 把 api.acme.test 指向不存在的 IP → 約 30 秒後 Websites 頁 "Acme Orders API" 變 failing；刪除 mapping 後回復 up
curl -s -X POST localhost:8080/api/sites/1/hosts -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"hostname":"api.acme.test","ip":"10.89.0.99","note":"demo"}'
```
API：`GET|POST /api/sites/{id}/hosts`、`PUT|DELETE /api/sites/{id}/hosts/{hid}`、`POST /api/sites/{id}/hosts/import`（`{"text": "...", "mode": "merge|replace", "dry_run": true}`）。

---

### 4.7 IT 資產登記（Assets）

側欄 **Assets**：按 tenant／site 記錄硬件、序號、IP／MAC、使用者、購買日期、成本及保養／支援到期日；可連結到已受監測的設備。

- 搜尋（tag、名稱、序號、IP、MAC、使用者…）、篩選（tenant、site、類型、狀態、保養）、點擊表頭排序、分頁；保養**已過期**（紅）及 **90 日內到期**（橙）會醒目顯示。
- **Export CSV**／**Export Excel**：跟隨目前的篩選及排序；Excel 有凍結表頭、自動欄寬，日期為真正的 Excel 日期。
- **Import**（只限 admin）：CSV 或 .xlsx，欄位與匯出相同（最少要 *Asset tag*、*Name*）；以 Tenant + Asset tag 對應，新的建立、已有的更新；先 **Preview**，任何一列有錯就整批不匯入。
- admin 可編輯所有 tenant；客戶 viewer 只可查看及匯出自己 tenant 的資產。每次修改有審計記錄（舊值／新值）。
- API：`GET|POST /api/assets`、`GET|PUT|DELETE /api/assets/{id}`、`GET /api/assets/export.csv`、`GET /api/assets/export.xlsx`、`POST /api/assets/import`（見 `ARCHITECTURE.md` §3.9）。

---

### 4.8 自動發現設備（Assets → Discovery）

1. *Settings → Sites* → 編輯 site → **Network discovery**：勾選 Enabled，填 subnets（CIDR，每行一個，每個最大 /22）、排程（Manual only／每小時…每週）、額外 TCP port、可選 SNMP v2c community（加密儲存，之後只顯示遮罩，可更換或清除），可選「自動更新已配對資產的 IP／hostname」→ **Save discovery settings**。
2. 按 **Scan now**（或等排程）。Collector 約 15 秒內收到要求，掃描後回報。
3. *Assets* → **Discovery** 分頁：Pending／In assets／Ignored；每行有 IP、MAC＋廠商、hostname、估計類型（及原因）、SNMP 名稱／型號／序號、開放 port。admin 可 **Add**（預填資產表單）、勾選多行 **Add N to assets**（自動 tag）、**Link** 到現有資產、**Ignore**／**Restore**、**Apply changes**（套用建議的 IP／hostname）。viewer 只可查看自己 tenant。

掃描內容：ping sweep ＋ ARP（MAC）、MAC 廠商（內置 IEEE OUI 資料，離線）、反向 DNS、TCP 22／23／80／443／445／3389／9100／8443 ＋ 設定的 port、SNMP（只用設定的 community）。限速（每秒最多 100 個探測、同時 32 部主機），每次最多 4,096 個位址。

**只有 IP、沒有 MAC 的情況**：MAC 來自 collector 的 ARP 表，只有與 collector **同一 VLAN／layer-2 網段**的設備才有。跨 VLAN（經路由器）、專線或 VPN 另一端的 subnet 只會有 IP、hostname、port（及 SNMP 資料，如設備有開 SNMP 並設定了 community）；去重改用 site + IP。

本機示範（SG-DC1 掃描模擬網絡 `10.89.0.0/27`，SNMP community 為模擬器的 `public-sim`）：
```bash
TOKEN=$(curl -s localhost:8080/api/auth/login -H 'content-type: application/json' \
  -d '{"email":"admin@netwatch.example.com","password":"Admin123!"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
curl -s -X PUT localhost:8080/api/sites/2/discovery -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"enabled":true,"subnets":["10.89.0.0/27"],"interval_minutes":0,"snmp_community":"public-sim"}'
curl -s -X POST localhost:8080/api/sites/2/discovery/scan -H "Authorization: Bearer $TOKEN"
docker compose logs -f collector-sg | grep discovery     # 約 15–30 秒後：discovery scan done: 10 live host(s) of 30
```

### 4.9 客戶端 collector 改用 host networking（discovery 需要）

Collector 要讀到 LAN 設備的 MAC，必須與它們在同一 layer-2 網段。Docker 預設 bridge 網絡下，容器的 ARP 表只有 docker 網絡，所以客戶端 collector 要改用 `network_mode: host`。完整範例：`deploy/collector/docker-compose.yml`。

**改動前**（bridge，典型寫法，port mapping 把 514 轉到 5514）：
```yaml
services:
  collector:
    image: ghcr.io/woodychak/netwatch-collector:latest
    restart: unless-stopped
    ports:
      - "514:5514/udp"
      - "514:5514/tcp"
      - "6514:6514/tcp"
    environment:
      CENTRAL_URL: https://netwatch.example.com:8443
      AGENT_NAME: collector-site1
      CENTRAL_CA_CERT: /certs/ca.crt
    volumes:
      - ./certs:/certs:ro
      - collector-data:/data
volumes:
  collector-data:
```

**改動後**（host networking；刪除整個 `ports:`，加 `network_mode: host`，其餘不變）：
```yaml
services:
  collector:
    image: ghcr.io/woodychak/netwatch-collector:latest
    restart: unless-stopped
    network_mode: host            # layer-2 visibility for discovery; listens on host 5514/udp+tcp, 6514/tcp
    environment:
      CENTRAL_URL: https://netwatch.example.com:8443
      AGENT_NAME: collector-site1
      CENTRAL_CA_CERT: /certs/ca.crt
      SYSLOG_UDP_PORT: "5514"
      SYSLOG_TCP_PORT: "5514"
      SYSLOG_TLS_PORT: "6514"
    volumes:
      - ./certs:/certs:ro
      - collector-data:/data      # keep the SAME volume name (and project directory): it holds the agent identity
volumes:
  collector-data:
```
**保持相同的 service、volume 名稱及目錄**（compose project 名稱），`/data` 內的 collector 憑證、緩衝及本地 log 才會保留；不要用 `down -v`。

**Port 514 怎樣處理**：host 模式沒有 port mapping，collector 直接監聽 host 的 **5514/udp、5514/tcp、6514/tcp**（collector 本身拒絕使用 514）。6514（TLS）不用改。仍然送到 514 的設備有兩個做法：

1. **設備改送 5514**（最簡單，可行的話首選）。
2. **在 host 用 iptables 把 514 轉到 5514**（設備不用改）。**先加規則，再切換 compose**，避免中斷：
   ```bash
   # 從網絡進來的 syslog 514 → 5514（UDP 及 TCP）
   sudo iptables -t nat -A PREROUTING -p udp --dport 514 -j REDIRECT --to-ports 5514
   sudo iptables -t nat -A PREROUTING -p tcp --dport 514 -j REDIRECT --to-ports 5514
   # 重開機後保留（Debian／Ubuntu）
   sudo apt-get install -y iptables-persistent && sudo netfilter-persistent save
   # 檢查／移除
   sudo iptables -t nat -L PREROUTING -n --line-numbers
   sudo iptables -t nat -D PREROUTING -p udp --dport 514 -j REDIRECT --to-ports 5514
   sudo iptables -t nat -D PREROUTING -p tcp --dport 514 -j REDIRECT --to-ports 5514
   ```
   RHEL／Oracle Linux（firewalld）：
   ```bash
   sudo firewall-cmd --permanent --add-forward-port=port=514:proto=udp:toport=5514
   sudo firewall-cmd --permanent --add-forward-port=port=514:proto=tcp:toport=5514
   sudo firewall-cmd --permanent --add-port=5514/udp --add-port=5514/tcp --add-port=6514/tcp
   sudo firewall-cmd --reload
   ```
   如 host 有 ufw：`sudo ufw allow 5514/udp && sudo ufw allow 5514/tcp && sudo ufw allow 6514/tcp`（REDIRECT 在 filter 之前發生，所以要開 5514，不是 514）。REDIRECT 只影響從網絡進來的封包，host 本身送到 127.0.0.1:514 的不會被轉。Host 上不能有其他程式佔用 5514／6514（例如設定了 imudp 的 rsyslog）。

切換步驟：
```bash
cd /path/to/collector                     # 原來的目錄
# (如用 iptables) 先加上面的 REDIRECT 規則
docker compose pull
docker compose up -d                      # 用新的 compose；容器會重建，/data volume 保留
docker compose logs --tail 50 collector   # 應見：NetWatch collector 0.6.1 starting … syslog listening udp/5514 tcp/5514 / tls/6514
logger -n <collector-host-ip> -P 514 -d "netwatch 514 redirect test"   # 由另一部機測試（util-linux logger, UDP）
```

**Ping 權限**：collector 以 uid 10001 執行，用非特權 ICMP socket。`sysctl net.ipv4.ping_group_range` 要包含 10001（Ubuntu／Debian 預設 `0 2147483647`）。如不包含：
```bash
echo 'net.ipv4.ping_group_range = 0 2147483647' | sudo tee /etc/sysctl.d/90-netwatch-ping.conf && sudo sysctl --system
```
不設也可以：collector 會改用 TCP 探測 ＋ ARP 判斷存活（log：`ICMP not permitted … using TCP and ARP`）。

**不想用 host networking？** 保留 bridge 模式（及原有 port mapping）也可掃描：ping／TCP／反向 DNS／SNMP 經 Docker NAT 照常運作，但 **所有設備都沒有 MAC 及廠商**（容器的 ARP 表看不到 LAN）。`cap_add: [NET_RAW, NET_ADMIN]` 不會改變這點，只在 ICMP socket 被禁止時讓 raw ping 可用；真正要 layer-2 而不用 host 模式，只能用 macvlan 網絡（另外設定，不在本範例內）。

### 4.10 硬件健康：SNMP／Redfish 廠商 profile

設備的 **Vendor** 決定用哪個 SNMP profile（純量 OID＋表格 walk）。新設備預設 **Auto-detect**：collector 第一次 poll 時讀 `sysObjectID`（最長前綴）→ `sysDescr` → 特徵 OID（Synology／QNAP／APC／UPS-MIB／Printer-MIB）→ 都不中則用 *Generic*；結果按設備快取，`sysObjectID` 改變才重新偵測。亦可手動指定（覆蓋偵測）。所有 profile 都輸出同一套正規化欄位（`health`、`cpu_pct`、`mem_pct`、`storage[]`、`temperatures[]`、`fans[]`、`psus[]`、`voltages[]`、`disks[]`、`volumes[]`、`controllers[]`、`dimms[]`、`cpus[]`、`ups{}`、`supplies[]`、`ha_members[]`…，每個元件 `{name, health: OK|Warning|Critical|Unknown, …}`），所以中央及 UI 不需按廠商改動。

| 廠商（Vendor 值） | 偵測（sysObjectID 前綴／其他） | SNMP 取得 | Redfish |
|---|---|---|---|
| Dell iDRAC（`dell`） | `1.3.6.1.4.1.674.10892.5` | 整體／storage 狀態、電源狀態、型號、service tag、iDRAC 韌體；PSU、風扇、溫度、電壓、DIMM、CPU、RAID controller、實體磁碟、虛擬磁碟（RAID level）— IDRAC-MIB-SMIv2 | ✔ |
| HPE iLO／ProLiant（`hpe`） | `1.3.6.1.4.1.232` | 整體狀態、型號、序號；風扇、溫度、PSU（含瓦數）、Smart Array controller、實體磁碟、logical drive — CPQHLTH／CPQSINFO／CPQIDA | ✔（DMTF Storage，或 iLO 4/5 SmartStorage） |
| Lenovo XCC／IBM IMM（`lenovo`／`ibm`） | `1.3.6.1.4.1.19046`、`1.3.6.1.4.1.2.3.51.3` | IMM-MIB：整體狀態、溫度、風扇、PSU；XCC 只取標準 MIB（ENTITY-SENSOR／HOST-RESOURCES）— **XCC 建議用 Redfish** | ✔ |
| Supermicro BMC（`supermicro`，盡力） | `1.3.6.1.4.1.21317`、`10876` | 只有標準 MIB（ENTITY-SENSOR／ENTITY／HOST-RESOURCES）— **建議用 Redfish** | ✔（標準 Redfish） |
| Cisco（`cisco`） | `1.3.6.1.4.1.9.` | CPU（1 分鐘平均）、記憶體、CISCO-ENVMON 溫度／風扇／PSU；沒有 ENVMON PSU 時用 CISCO-ENTITY-FRU-CONTROL；ENTITY-MIB 型號／序號／版本 | — |
| Fortinet FortiGate（`fortinet`） | `1.3.6.1.4.1.12356.` | CPU、記憶體、log disk、sessions、版本、序號、HA 模式及成員同步狀態、硬件感應器（溫度／風扇／PSU／電壓，含 alarm） | — |
| HPE Aruba／ProCurve（`aruba`） | `1.3.6.1.4.1.11.2.3.7.11`、`47196`、`14823` | ProCurve CPU、記憶體、hpicfSensor（風扇／PSU／溫度）；Aruba CX／ArubaOS 用標準 MIB | — |
| Juniper（`juniper`） | `1.3.6.1.4.1.2636` | Routing Engine CPU／記憶體、jnxOperating 溫度、風扇、PEM／PSU、紅／黃 alarm、型號、序號 | — |
| MikroTik（`mikrotik`） | `1.3.6.1.4.1.14988` | RouterOS 7 gauge（溫度、風扇、電壓）、RouterOS 6 溫度、序號、韌體；CPU／記憶體／儲存用 HOST-RESOURCES | — |
| Ubiquiti UniFi／EdgeOS（`ubiquiti`） | `1.3.6.1.4.1.41112` 或 sysDescr（EdgeOS、UniFi、USW…） | HOST-RESOURCES＋UCD（CPU、記憶體、儲存）、ENTITY-SENSOR | — |
| Palo Alto（`paloalto`） | `1.3.6.1.4.1.25461` | 版本、序號、sessions（數量／使用率）、HA 本機／對端狀態；CPU／感應器用標準 MIB | — |
| Huawei（`huawei`） | `1.3.6.1.4.1.2011` | HUAWEI-ENTITY-EXTENT：CPU、記憶體、溫度、風扇狀態 | — |
| Synology（`synology`） | `1.3.6.1.4.1.6574` 或特徵 OID | 系統／電源／風扇狀態、溫度、型號、序號、DSM 版本；每個磁碟（狀態、溫度）；RAID／volume（狀態、容量） | — |
| QNAP（`qnap`） | `1.3.6.1.4.1.24681` 或特徵 OID | CPU、記憶體、系統溫度、型號、磁碟（SMART、溫度）、風扇 | — |
| APC UPS（`apc`） | `1.3.6.1.4.1.318` | 電池 %、剩餘時間、負載、輸入／輸出電壓、on battery、電池狀態、需要更換電池、電池溫度（PowerNet-MIB，另有 UPS-MIB 後備） | — |
| 其他 UPS（`ups`） | 特徵 OID（RFC 1628 UPS-MIB） | 電池 %、剩餘時間、輸出來源（on battery）、輸入／輸出電壓、負載、alarm 數 | — |
| 打印機（`printer`） | HP／Brother／Canon／Kyocera／Ricoh／Xerox／Lexmark／Epson／Konica／Sharp 前綴或 Printer-MIB | 碳粉／耗材百分比（≤10 % Warning、0 % Critical；廢粉盒 ≥90 % Warning）、打印機狀態、序號 | — |
| 通用（`other`） | 以上都不是 | HOST-RESOURCES（CPU、記憶體、檔案系統；Linux／Windows／ESXi）、ENTITY-SENSOR 後備、ENTITY-MIB 型號／序號 | — |

**Redfish**（iDRAC、iLO、XCC 都適用）：每次 poll 取 system health、電源、CPU／記憶體健康 rollup、BIOS 版本、序號（Dell 另取 service tag＝`SKU`）、Thermal、Power（PSU、電壓）；每 2 分鐘取一次 Storage（controller、每個 drive、volume／RAID）及 BMC 韌體版本（`Managers`）。同一設備可同時用 SNMP 及 Redfish：中央合併兩者的指標，同一欄位兩邊都有時以 **SNMP 為準**（每次 poll 都更新），Redfish 補上 SNMP 沒有的欄位（BIOS、BMC 韌體、Redfish storage…），頁面不會兩邊來回跳；故障則按來源分別追蹤，設備狀態及「Hardware faults」列出所有來源的故障。

**告警**：規則類型 *Hardware component failure / degraded*（`component_health`）。任何元件（PSU、風扇、溫度、電壓、磁碟、volume、controller、DIMM、CPU、UPS、耗材、HA 成員…）變成 Warning／Critical → 每部設備每次 poll **一封**電郵列出所有新故障（有 Critical 時用規則嚴重性，只有 Warning 時用 warning）；同一元件在 cooldown（預設 1 小時）內不重覆；已告警的元件回復 OK → 一封 *Hardware RECOVERED*（info）。**第一次 poll（新設備或剛升級）只記錄基準，不發告警**，避免升級後大量電郵；某個表格逾時沒回應時保留之前的故障狀態，不會誤報回復。設備狀態另顯示 *degraded* 及原因。

**設備頁**：*Devices*（或 Dashboard 方塊）→ 點設備 → `/devices/<id>`：整體健康、CPU／記憶體／溫度／功耗、型號／序號／service tag／韌體／BIOS、未解決的硬件故障、PSU、風扇、溫度、電壓、RAID controller、實體磁碟、虛擬磁碟、記憶體／CPU、檔案系統、UPS、打印機耗材及最近 log。viewer 只見自己 tenant 的設備。

**SNMP v3**：設備表單可選 auth protocol（SHA、SHA-256、MD5）及 privacy protocol（AES-128、DES、None = authNoPriv）；key 最少 8 個字元，只寫不讀（API 只回 `snmp_v3_auth_key_set`／`snmp_v3_priv_key_set`，審計只記 `"replaced"`），只經 mTLS 下發給該 site 的 collector。

**本機示範**（iDRAC 模擬器有 SNMP＋Redfish；UPS 模擬器 10.89.0.15）：
```bash
# Devices → hk-esx01-idrac → Edit：Vendor = Auto-detect，勾 Poll via SNMP（v2c，community public-sim）→ Save
# 約 15 秒（設定下發）＋30 秒（一次 poll）後設備頁顯示 "Auto → Dell iDRAC"、PSU／風扇／磁碟／RAID…
docker compose exec sim-idrac python -m sim.ctl disk-fail     # Physical Disk 0:1:2 failed、VD degraded → Hardware FAULT 電郵
docker compose exec sim-idrac python -m sim.ctl disk-ok       # → Hardware RECOVERED
docker compose exec sim-idrac python -m sim.ctl psu-fail      # psu-ok
docker compose exec sim-apc-ups python -m sim.ctl on-battery  # on-mains（UPS 要先加為設備：IP 10.89.0.15，vendor auto）
```

#### 為 NetWatch 建立唯讀 iDRAC 帳戶（Redfish 及 SNMP）

只需要讀取權限：iDRAC 的 **Read Only** 角色（只有 *Login* 權限）已可讀取所有 Redfish GET 資源；iDRAC 的 SNMP agent 本身只支援 GET。

網頁介面（iDRAC9）：*iDRAC Settings → Users → Local Users → Add*：使用者名稱（例如 `netwatch`）、強密碼、**User Role = Read Only**；如要 SNMP v3，在同一頁啟用 *SNMP v3*，Authentication = **SHA**，Privacy = **AES**。

RACADM（例子用空置的 user slot 3；先用 `racadm get iDRAC.Users.3` 確認未被使用）：
```bash
racadm set iDRAC.Users.3.UserName netwatch
racadm set iDRAC.Users.3.Password '<strong-password>'
racadm set iDRAC.Users.3.Privilege 0x1              # 0x1 = Login only = Read Only
racadm set iDRAC.Users.3.Enable 1
# SNMP v3（可選；iDRAC 以該帳戶密碼作為 auth 及 privacy pass phrase）
racadm set iDRAC.Users.3.SNMPv3Enable 1
racadm set iDRAC.Users.3.SNMPv3AuthenticationType SHA
racadm set iDRAC.Users.3.SNMPv3PrivacyType AES
racadm set iDRAC.SNMP.AgentEnable 1
racadm set iDRAC.SNMP.SNMPProtocol SNMPv3           # 只容許 v3；要用 v2c 則設 All 並改 iDRAC.SNMP.AgentCommunity
```
（屬性名稱以 iDRAC9 RACADM 為準；舊版 iDRAC7/8 介面名稱略有不同，請以 `racadm help iDRAC.Users` 核對。）

NetWatch 設定：*Devices → Add device*：IP = iDRAC 管理 IP，Vendor = Auto-detect（或 Dell）；
- **Redfish**：URL `https://<iDRAC IP>`、帳戶 `netwatch`／密碼；iDRAC 用自簽憑證時不勾 *Verify TLS*（或先把 iDRAC 憑證換成內部 CA 簽發）。
- **SNMP v3**：version v3、username `netwatch`、Auth = SHA、Auth key = 該密碼、Privacy = AES、Privacy key = 同一密碼。
- 防火牆：collector → iDRAC **TCP 443**（Redfish）及 **UDP 161**（SNMP）。建議兩者都開：Redfish 有 storage／BIOS 詳情，SNMP 較輕及有 RAID level、電壓等。

---

## 5. 示範腳本（Demo）

**設備離線告警**
```bash
docker compose exec sim-ilo python -m sim.ctl offline   # 約 1 分鐘內：Device DOWN 電郵
docker compose exec sim-ilo python -m sim.ctl online    # Device RECOVERED 電郵
docker compose exec sim-fortigate python -m sim.ctl fault   # 立即注入 HA failover
```
（同一設備的告警有 5 分鐘 cooldown；設備需連續 2 次 poll 失敗才判定 down。）

**網站 down 門檻及 recovered 通知**：打開 http://127.0.0.1:8090 ，把 *Acme Shop* 切到 `down` 或 `offline`：
1. UI Websites 頁即時顯示 **down · alert pending**（未發電郵 — 短暫中斷不誤報）；
2. 連續 down 滿 2 分鐘 → *Website DOWN* 電郵；
3. 切回 `up` → *Website RECOVERED (down Xm Ys)* 電郵，含 downtime 時長。

`bad_content`（HTTP 200 但內容不含關鍵字）及 `slow`（超過 timeout）亦會判為 down。

**本地緩衝（斷線不丟 log）**
```bash
docker compose stop web          # 中央不可達；collector 日誌顯示 "buffering locally"
sleep 60
docker compose start web         # collector 補傳緩衝內容，Collectors 頁 buffer 歸零
```

**Log 模式（upload_logs）**：*Settings → Tenants & sites*
- Tenant：**Local-only**（預設）／**Upload logs**；Site：**Inherit tenant**／**Upload logs**／**Local-only**（Site 設定優先）。Sites 表及 *Collectors* 頁顯示實際生效模式（inherited／override），collector 約 15 秒內套用（`docker compose logs collector-sg | grep "log mode"`）。
- Local-only 時：設備健康、網站檢查、heartbeat 照常；關鍵字規則在 collector 本地比對，中央只收到「哪條規則、哪部設備、何時、幾次」，照常發電郵（*Alerts* 頁標示 **matched on collector**），電郵不含 log 原文。
- 試試：`docker compose exec sim-xcc python -m sim.ctl fault` → Mailpit 收到 *PSU failure on sg-db01-xcc*（同一規則＋設備 5 分鐘 cooldown）。
- 縱深防禦：即使舊版／設定過時的 collector 仍送 log，中央對 local-only site 一律丟棄（不寫 ClickHouse），collector 會把該批 log 存回本地並重新拉取設定。
- 切到 Upload 後只上傳之後收到的 log；之前留在本地的 log 不會補傳。
- Collector 第一次啟動、尚未取得中央設定前（通常數秒），收到的 log 一律先存本地（privacy-first）；設定會快取，之後重啟即時知道模式。

**Agent 註冊／撤銷**：UI *Collectors* 可撤銷 collector（其 mTLS 憑證即時失效），亦可產生新的一次性 enrolment token。

**Email**：*Settings → E-mail & Telegram* 可修改 host/port/TLS/帳號，並按 **Send test email**。開發環境後端只允許 SMTP host `mailpit`（`NETWATCH_SMTP_ALLOWED_HOSTS`），輸入其他 host 會被拒絕；Mailpit 不會轉發任何郵件。收件人可於 *Alerts → Recipients* 按 tenant／site／告警規則分別設定。

**Telegram**（只限 admin；預設停用）
1. **建立 bot**：在 Telegram 找 **@BotFather** → `/newbot` → 輸入名稱及以 `bot` 結尾的 username → 取得 Bot Token（格式 `123456789:AA…`）。Token 等同密碼；外洩時用 @BotFather 的 `/revoke` 換新。
2. **讓 bot 可以發訊息**：個人 → 開啟 bot 對話並按 **Start**；群組 → 把 bot 加入群組；頻道 → 把 bot 加為管理員（可發訊息）。
3. **取得 chat ID**：在該對話／群組發一則訊息（群組可發 `/start@你的bot`），然後在自己的電腦用瀏覽器開 `https://api.telegram.org/bot<TOKEN>/getUpdates`，讀 `"chat":{"id":…}`（網址含 Token，用後請清除瀏覽記錄）。個人 ID 是正數，群組是負數，supergroup／頻道以 `-100` 開頭；公開頻道可直接用 `@channelusername`。群組升級為 supergroup 後 ID 會變，告警的 Telegram error 會顯示新的 chat ID。
4. **輸入 Token**：*Settings → E-mail & Telegram → Telegram bot*，貼上 Token、勾選 *Send Telegram notifications*、Save。Token 以 Fernet 加密存於 PostgreSQL（與 SMTP 密碼相同，金鑰由 `NETWATCH_SECRET` 衍生；更改 `NETWATCH_SECRET` 後要重新輸入），API／UI 不會再顯示；留空 = 保留，勾 *Remove the stored token* = 清除。
5. **測試**：同頁輸入 chat ID 按 **Send test Telegram message**（用已儲存的 Token，未啟用通知亦可測試）。
6. **收件對象**：*Alerts → Recipients*，Channel 選 *Telegram*，按 tenant／site／告警規則加入 chat ID；與 email 一樣取三層聯集，同一 chat 只收一次。

- 每個告警事件（包括 RECOVERED）在 email 以外同時發 Telegram；沿用同一套連續失敗判定及規則 cooldown，所以狀態反覆的設備不會洗版。
- 逾時、網絡錯誤、HTTP 429／5xx 最多試 4 次（backoff 1／3／9 秒，429 依 `retry_after`，上限 60 秒）。Telegram 失敗不影響 email 及告警記錄；錯誤顯示在 *Alerts* 頁（已遮罩 Token）。中央在重試期間重啟，該則訊息不會補發（與 email 相同）。
- 告警內容（設備名稱、IP，Upload 模式的關鍵字告警亦包括命中的 log 行，最多 1000 字元）會經 Telegram 的伺服器；客戶不接受時不要為該 tenant 加 chat ID。與 SMTP 不同，本機開發環境沒有 Telegram 的假伺服器，輸入真 Token 就會發真訊息。
- 可選環境變數 `NETWATCH_TELEGRAM_API_BASE`（預設 `https://api.telegram.org`）：自建 Bot API server 時才需要，必須是 https。

---

## 6. 安全及開發規則（本 repo 已落實）

- Syslog 只用 **5514 (UDP/TCP)** 及 **6514 (TLS)**；collector、模擬器及測試腳本都會拒絕 514。
- 所有 host port 只綁 `127.0.0.1`；模擬設備只在 Docker `simnet` 網絡內。
- 不連接真實設備；電郵只到本地 Mailpit；Telegram 預設停用，測試只用假 Token 及 mock Bot API；seed 只用 `example.com` 及 `.test` 保留網域。
- Collector → 中央為**出站 mTLS**（內部 CA 簽發 client cert，私鑰不離開 collector）；collector 無法直接接觸中央 API／資料庫。
- `.env.example` 內的密碼及 `NETWATCH_SECRET` 只供本機開發。

## 7. 前端本機開發（可選）

```bash
cd web && npm install && npm run dev    # http://127.0.0.1:5173 ，API 代理到 127.0.0.1:8080
```

## 8. 已知限制（MVP）

Discovery 不做主動 ARP 掃描（用 kernel ARP 表）、不支援 SNMP v3 discovery、不掃描 IPv6（設備 polling 支援 SNMP v3）。廠商 profile：Lenovo XCC 及 Supermicro 的 SNMP 只取標準 MIB（建議用 Redfish）；沒有 CPU／記憶體使用率、溫度等的門檻告警（只有元件 Warning／Critical 狀態告警）；SNMP poll 結果不存歷史（只保留最新一次）。見 `ARCHITECTURE.md` §8：未做 SNMP traps、IPMI、FortiGate REST、Teams webhook、HA、完整 DB migration 工具（現為啟動時加欄位 migration）。Local-only site 的 log 可在 *Logs* 頁即時查詢 collector（每次最多 500 行，collector 需在線）或在 collector 上以 CLI 搜尋。ClickHouse 預設會使用約 1–2 GB RAM 作快取。
