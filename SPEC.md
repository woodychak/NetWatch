# NetWatch 專案規格（MVP）

> 多客戶（Multi-tenant）網絡設備監控及日誌平台，供 MSP（Zen IT）使用。

## 1. 目標（Goal）

- 網頁介面實時監控已加入的網絡設備：IBM/Lenovo、Dell、HP 伺服器，Cisco router/switch，FortiGate 防火牆等。
- 保存設備 logs，支援按時間範圍、IP、關鍵字篩選搜尋。
- 可部署到客戶數據中心（Data Centre）；Zen IT 有一個中央管理系統，管理各客戶 site 的 agent。

## 2. 架構（預設，Claude Code 可建議調整）

### 2.1 Site Collector／Agent（每個客戶數據中心一部）

- 部署方式：Docker Compose，或 Linux VM。
- **Syslog 接收**：UDP/TCP 及 TLS。
  - 生產環境用 514（UDP/TCP）/ 6514（TLS）。
  - **開發環境用 5514（UDP/TCP）/ 6514（TLS），絕不可使用 514。**
  - Cisco、FortiGate、iDRAC/iLO/XCC 都可以發 syslog。
- **SNMP**：v2c/v3 polling 及 traps（狀態、介面、CPU/溫度）。
- **伺服器帶外管理（Out-of-band）**：Redfish API（Dell iDRAC、HPE iLO、Lenovo XCC），IPMI 作後備。
- **FortiGate REST API**（HA 狀態、CPU/session）；Cisco 用 SNMP + syslog。
- **本地緩衝（Local buffering）**：斷線時不會丟失 log。
- **出站（Outbound-only）mTLS/HTTPS 回傳中央**，客戶防火牆不需開 inbound port。
- **可選本地保存及搜尋**：部分客戶要求 log 不出數據中心時使用。

### 2.2 中央管理平台（Zen IT）

- **多租戶**：Tenant（客戶）→ Site → Device。
- **RBAC**：Zen IT 管理員／客戶唯讀用戶。
- **Agent 管理**：Agent 註冊（enrolment token）、心跳（heartbeat）、版本回報、遠端設定下發。
- **實時儀表板**：設備 up/down、告警、最新 logs（WebSocket 推送）。
- **Log 搜尋**：時間範圍、來源 IP、設備、嚴重性（severity）、關鍵字全文搜尋；可匯出 CSV。
- **告警規則**：例如設備離線、關鍵字如 "HA failover"、"PSU failure"。
- **通知**：email／Telegram Bot／Teams webhook。
- **Log 保留期**按客戶（tenant）設定；**審計日誌（Audit log）**。

#### 2.2.1 Email 告警需求

- 收件人由 system admin 在 UI 設定。
- 可按客戶（tenant）、site 或告警規則分開設定，每處可設多個收件地址。
- **SMTP 設定頁**：host、port、TLS、帳號等欄位。
- 有「發送測試電郵（Send test email）」按鈕。
- MVP 測試用 docker compose 內的 **Mailpit**（或 MailHog）。**只使用本地 Mailpit/MailHog，絕不發送到真實電郵地址。**

### 2.3 技術建議

- 後端：Go 或 Python FastAPI。
- 前端：React/Next.js。
- Log 儲存：OpenSearch 或 ClickHouse（大量 log 用）。
- 設定資料：PostgreSQL。
- 全部 Docker 化，附 docker-compose 及安裝文件。

## 3. MVP 範圍

- 中央平台＋一個 collector：
  - syslog 接收
  - SNMP polling
  - Redfish 健康檢查
- 多租戶設備清單。
- 實時狀態頁。
- Log 搜尋（時間／IP／關鍵字）。
- Agent 註冊（enrolment）及 mTLS 回傳。
- Email 告警：SMTP 設定、測試按鈕、Mailpit。
- 模擬設備（simulated devices），產生測試 syslog、SNMP 及 Redfish 資料。

## 4. 工作規則（硬性規定）

- 一切在本機用 `docker compose up` 運行，使用模擬設備。
- Syslog 開發用 port 5514（UDP/TCP）及 6514（TLS），**絕不使用 514**。
- 不連接真實客戶設備、不修改設備設定、不在本地 Docker 以外開 port、不部署到任何客戶環境。
- 不發送電郵到真實地址；測試電郵只到本地 Mailpit。
- Git：每完成一個模組就 commit；**不設 remote，不 push**。
- 開工前先提出架構、技術選擇及目錄結構，寫入 `ARCHITECTURE.md`，然後開始建置。
- 完成後寫 `README.md`：如何在 Mac 本機運行、測試帳戶、如何查看模擬 logs。

## 5. 網站可用性監測（Website / URL Monitoring）

> Woody 新增的 MVP 需求。

- **新增監測 URL**：管理員（admin）可在 UI 新增要監測的 URL，支援 HTTP 或 HTTPS。
- **由 Site Collector 執行檢查**：檢查由客戶 site 的 collector 執行（而不是只由中央執行），因此客戶內部（internal）網站也可以監測。
- **每個 URL 獨立設定**：
  - 檢查間隔（check interval），例如 60 秒
  - 逾時時間（timeout）
  - 預期 HTTP status code
  - 可選的 response 關鍵字（keyword），用來確認回傳內容正確
- **Down 持續時間門檻（down-duration threshold）**：每個 URL 可獨立設定。網站必須連續 down 達到該時間（例如 5 分鐘）才發出告警，避免短暫中斷（brief blips）造成誤報。
- **恢復通知（Recovered notice）**：網站恢復時發送 "recovered" 通知，內容包括 down 了多久（downtime duration）。
- **通知方式**：沿用現有 email 通知功能；收件人由 system admin 設定，可按 tenant／site／rule 分開設定。
- **Dashboard**：顯示每個網站的狀態（up/down）、response time 圖表，以及 uptime %。
- **SSL 憑證到期追蹤**：記錄 HTTPS 網站的 SSL certificate 到期日，並在到期前發送提醒（reminder）。
- **模擬環境（Simulated environment）**：需要幾個 mock websites，可切換 up／down；另外要有一個 SSL certificate 快將到期的 mock website。

## 6. Log 上傳選項（upload_logs／Local-only 模式）

> Woody 新增需求（2026-12）：NetWatch 已部署於 OCI VM，有客戶要求 log 只留在客戶端本地，中央只看設備狀態、網站狀態及告警。

- **設定層級**：
  - **Tenant**：`upload_logs`（boolean）。**新 Tenant 預設 `false`**（privacy-first：未開啟則 log 留在客戶端）。
  - **Site**：`upload_logs` 可為 null —— `null` = 繼承 Tenant；`true` = 強制上傳中央；`false` = 強制只留本地。
  - 實際生效值 `effective_upload_logs` = Site 值（如非 null），否則 Tenant 值。
- **`effective_upload_logs = false`（Local-only）**：
  - Collector 把收到的 syslog 存於本地 SQLite，設本地保留期／行數上限並自動清理，避免磁碟爆滿；**不轉發原始 log 到中央**。
  - 設備健康（SNMP／Redfish）、網站可用性／response time／SSL 檢查、heartbeat 照常上傳中央。
  - Collector 在本地比對該 Site 啟用中的關鍵字告警規則，只把**觸發的告警事件**（規則、設備 IP、時間、嚴重性、次數；不含 log 內容）以 mTLS 傳到中央；中央照常發 email，但永遠收不到原始 log。
- **`effective_upload_logs = true`**：維持原本行為（本地緩衝＋轉發到中央 ClickHouse；中央比對關鍵字）。
- **縱深防禦**：中央 log ingest endpoint 亦檢查 Site 的生效值；若為 false，丟棄原始 log、不寫入 ClickHouse，並回傳清楚說明。
- **Remote config**：下發給 collector 的設定包含生效後的 `upload_logs` 及該 Site 啟用中的關鍵字告警規則；變更 Tenant／Site 模式或關鍵字規則會即時推送（下一次 heartbeat）。
- **UI**：Tenant 表單設開關（Local-only／Upload logs）；Site 表單設選擇（Inherit tenant／Upload logs／Local-only）；Sites 及 Collectors 畫面清楚顯示實際生效模式。
- **升級**：既有部署（OCI 上的 Postgres 已有資料）必須可用 `git pull && docker compose up -d --build` 無縫升級，不可刪 pgdata；啟動時執行 idempotent schema migration。升級時**既有 Tenant 回填 `upload_logs = true`**，保持原有行為；之後新增的 Tenant 預設 `false`。
- **中央即時查詢 Local-only log（2026-12 追加）**：Woody 需要在中央 Web UI（netwatch.zenit.hk）查看／搜尋 Local-only site 的 log，但原始 log 仍**不可儲存於中央**（不寫 ClickHouse、不在 Postgres 存 log 內容）。
  - Collector 只作外連（mTLS），中央不能主動連 collector：collector 以 long-poll（`GET /agent/v1/log-queries`，約 25 秒）領取查詢，在本地 SQLite 執行，再以 `POST /agent/v1/log-queries/{id}/result` 回傳結果。
  - UI：`POST /api/sites/{id}/local-logs/query`（q、source IP、since／from／to、max_severity、limit ≤ 500）；查詢及結果只存於中央記憶體（TTL 60 秒），回應後即丟棄。
  - 權限：admin 可查任何 site；客戶 viewer 只可查自己 tenant 的 site。每次查詢寫審計記錄（誰、site、篩選條件、行數），**不記錄 log 內容**。
  - Collector 離線、版本過舊或逾時（預設 15 秒）時，UI 顯示清楚訊息；不需資料庫 migration。
- **中央管理 collector 本地 log 保留期（2026-12 追加）**：
  - 每個 Site 新增可為 null 的 `local_log_retention_days`（1–3650）及 `local_log_max_rows`（10,000–100,000,000）；null = 使用 collector 預設（`LOCAL_LOG_RETENTION_DAYS`／`LOCAL_LOG_MAX_ROWS`）。DB migration 必須可安全套用於現有生產 Postgres（只加 nullable 欄位，不丟資料）。
  - API：只限 admin 修改；viewer 只可讀自己 tenant 的 site。每次修改寫審計記錄（舊值／新值）。
  - UI：*Settings → Sites* 加 **Local log retention (days)**、**Max local log rows**（留空 = collector 預設），並顯示 collector 最近回報的實際生效值。
  - 經現有 config pull 下發；collector 即時套用（不需重啟），下一次清理即用新值；中央送 null 則回落到 env 預設。Collector 在 heartbeat 回報實際生效值。
  - 相容：舊 collector 忽略新欄位；新 collector（0.3.0）配舊中央時使用 env 預設。

## 7. 中央管理 Host mappings（hostname → IP，按 site）

> 2026-12 追加：客戶內部網站／設備常用沒有 DNS 的主機名稱，collector 需要 hosts 式對應，但不可改動 collector 主機。

- **中央**：每個 Site 一份 host mappings（hostname、IPv4／IPv6、可選備註）。驗證：合法 hostname（RFC 1123）、合法 IP、同一 site 不可重覆 hostname（不分大小寫）、每 site 最多 500 條。對現有生產 Postgres 自動、安全地 migration（新表＋加欄位，不丟資料）。
- **API**：只限 admin 新增／修改／刪除；viewer 只可讀自己 tenant 的 site。每次變更寫審計記錄（舊值／新值）。
- **UI**：*Settings → Sites* 的「Host mappings」：表格新增／編輯／刪除；「Paste hosts file」解析 Windows hosts 格式（IP 後接一個或多個 hostname，忽略註解及空行）。顯示 collector 是否已回報套用目前版本。
- **下發**：經現有 `/agent/v1/config`（bump `config_version`）。Collector 不重啟即時套用，以 **process 內的 resolver override** 用於自己的檢查（網站／URL 監測，以及使用 hostname 的設備／TCP 檢查）；**不可修改 /etc/hosts**。HTTPS 仍以原 hostname 作 SNI 及 Host header，憑證驗證及 SSL 到期檢查照常。中央 mapping 優先；否則照常用 DNS 及 Docker `extra_hosts`。
- **回報**：collector 在 heartbeat 回報已套用的 mapping 數目及版本。
- **相容**：舊 collector 忽略新欄位；新 collector（0.4.0）配舊中央時行為與現在相同。

## 8. IT 資產登記（Asset register）

> 2026-12 追加：在 NetWatch 內記錄客戶的 IT 資產（硬件、保養、分配），沿用現有 tenant／site 架構及權限。

- **權限**：admin = 所有 tenant、完全編輯；viewer = 只限自己 tenant、唯讀（不可新增／修改／刪除／匯入，看不到其他 tenant 的資產）。
- **資料**：資產屬於一個 tenant，可選屬於一個 site，並可選連結到現有受監測的設備（Device）。欄位：asset tag（同一 tenant 內唯一）、名稱、類型（server、switch、firewall、AP、NAS、PC/laptop、printer、UPS、phone、other）、品牌、型號、序號、IP、MAC、hostname、位置、使用者、購買日期、供應商、成本（可選）、保養／支援到期日、狀態（in use、spare、repair、retired）、備註、建立／更新時間。驗證 IP／MAC 格式及列舉值。
- **API**：`/api/assets`，按 tenant 範圍及角色檢查；每次變更寫審計記錄（舊值／新值）。列表支援搜尋、篩選（tenant、site、類型、狀態、保養狀態）、排序、分頁。
- **UI**：側欄 *Assets* 頁：列表、搜尋／篩選、排序、新增／編輯／刪除、詳細資料；保養 90 日內到期及已過期要醒目顯示。
- **匯入／匯出**：CSV 匯出及匯入；Excel（.xlsx）匯出須跟隨目前篩選及 tenant 範圍，表頭清楚、日期為真正 Excel 日期（日期格式）、凍結表頭列、自動欄寬；.xlsx 匯入為可選。
- **Migration**：只新增資料表，可安全套用於現有生產 Postgres，不丟資料。

## 9. 自動發現設備（Discovery → 資產登記）

> 2026-12 追加：由客戶端 collector 掃描 LAN，把找到的設備交給資產登記。

- **中央設定（按 site）**：啟用、CIDR subnets、排程、可選 port 清單、可選 SNMP v2c community（加密儲存；永不以明文回傳給 viewer，永不寫入 log 或審計值；admin 只見遮罩並可更換）。經現有 `/agent/v1/config` 下發（bump `config_version`）。
- **Collector**：按排程掃描：ICMP ping sweep 加 ARP 取 IP 及 MAC；以內置離線 OUI 資料查 MAC 廠商；反向 DNS；輕量 TCP 探測常用 port（22、23、80、443、445、3389、9100、8443 及設定的 port）及 SNMP UDP 161 以估計設備類型；SNMP v2c GET sysName、sysDescr、sysObjectID 及 ENTITY-MIB 型號／序號。須限速，每個 subnet 最大 /22，確保在客戶 LAN 上安全。結果經現有 mTLS agent 通道回報。支援中央「Scan now」。
- **中央資料**：`discovered_devices`（site、ip、mac、hostname、vendor、估計類型、SNMP 資料、開放 port、first_seen、last_seen、狀態 pending/ignored/added、連結資產）。以 MAC 去重，否則用 IP + site。如配對到現有資產，更新 last_seen，並建議或套用 IP／hostname 變更，寫入審計記錄。
- **UI**：*Assets* 下的「Discovery」分頁：列出發現的設備並可篩選；admin 動作：加入資產（預填表單及批次加入）、忽略、連結到現有資產；每個 site 的「Scan now」；site 設定內的 discovery 設定。viewer 只可唯讀查看自己 tenant。
- **部署**：ARP 需要 layer-2 可見性：collector compose 範例改用 `network_mode: host`（或說明 `cap_add` 方案）；host 模式下不再有 514→5514 port mapping，須說明如何處理 514（host iptables REDIRECT 或設備改送 5514）。跨 VLAN／專線的 subnet 只有 IP、沒有 MAC（除非有 SNMP）。
- **版本**：collector 0.5.0；migration 只可加法。

## 10. 廠商 profile 及硬件健康（SNMP／Redfish）

> 2026-12 追加：例如以 SNMP 加入的 Dell PowerEdge R440 iDRAC 只見狀態／uptime／介面，因 SNMP polling 只有 Cisco、Fortinet OID，其他廠商落到 `hrProcessorLoad`（iDRAC 沒有）。

- **SNMP profile**：每個廠商一個 profile（純量 OID＋表格 walk），以 `sysObjectID`（其次 sysDescr、特徵 OID）自動偵測。設備 vendor 下拉保留手動覆蓋並新增 `auto`（新設備預設 `auto`；既有設備保留原值）。只用已確認的 MIB OID，不確定的寧缺。
- **Profile**：Dell iDRAC（IDRAC-MIB-SMIv2）、HPE iLO（CPQ MIBs）、Lenovo XCC／IMM、Supermicro（盡力）、Cisco（加 ENTITY-MIB／CISCO-ENVMON 環境、風扇、PSU）、FortiGate（擴充）、HPE Aruba／ProCurve、Juniper、MikroTik、Ubiquiti、Palo Alto、Huawei、Synology、QNAP、APC UPS（PowerNet＋UPS-MIB）、打印機（Printer-MIB 耗材）、通用 HOST-RESOURCES（Linux／Windows／ESXi）及 ENTITY-SENSOR 後備。
- **正規化模型**：UI 可顯示整體健康、CPU／記憶體／儲存、溫度、風扇、PSU、磁碟／RAID、UPS 電池、打印機耗材；元件故障／降級的告警規則配合現有告警（cooldown，第一次 poll 不發大量告警）。
- **Redfish**：加 Storage（drive、volume／RAID 健康）、記憶體及 CPU 健康、韌體／BIOS 版本、service tag／序號；iDRAC、iLO、XCC 皆適用。
- **UI**：設備詳情頁顯示各健康／感應器區塊；設備表單 vendor 有 `auto` 及完整清單，SNMP v3 auth protocol（MD5／SHA／SHA256）及 priv protocol（DES／AES／NONE）選擇，前後端貫通，SNMP 憑證永不以明文回傳。
- **模擬及測試**：最少 Dell iDRAC 及 APC UPS 模擬 profile；每個 profile 的解析、數值對應及 sysObjectID 自動偵測測試；擴充 smoke.sh。
- **相容性**：migration 只可加法、對現有生產 Postgres 安全；舊 collector 配新中央、新 collector 配舊中央都要正常。collector 0.6.0。

