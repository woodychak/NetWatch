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
- **通知**：email／Teams webhook。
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
