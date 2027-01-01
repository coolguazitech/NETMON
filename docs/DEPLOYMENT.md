# NETMON 部署手冊

這份文件說明怎麼把 NETMON 裝到內網（一台 Docker 主機，或 Kubernetes）、怎麼更新版本、出問題時怎麼查。
文件裡所有 `<…>` 都是佔位，請換成你環境的實際值；實際值只寫在主機上的 `.env`，不要寫回任何文件或程式碼。

## 1. 整體流程

內網主機不能上網，所以部署分成「外部」和「內網」兩段：

| 階段 | 在哪裡做 | 做什麼 |
|------|---------|--------|
| 打包 | 可上網的開發機 | 掃描原始碼 → 建 image → 掃描 image → 推到外部 registry |
| 送審 | 內部流程 | 把 image 送進內部 registry 並通過掃描 |
| 部署 | 內網主機或叢集 | 填設定、啟動（Docker Compose 見 3.2，Kubernetes 見 3.6） |

服務由兩個容器組成：

| 容器 | 用途 | 預設埠 |
|------|------|-------|
| `netmon_app` | 網頁與 API、排程撈取 | 8000 |
| `netmon_db` | MariaDB | 不對外（只有 `netmon_app` 連得到） |

## 2. 打包 image（開發機）

### 2.1 前置條件

- Docker（含 buildx）與 Trivy。
- 本機敏感字串黑名單：`~/.config/netmon/denylist.txt`，每行一個正規表示式。
  這個檔案不在專案裡，也不可以放進專案。找不到它時掃描會直接失敗，不會放行。

### 2.2 一鍵打包

```bash
DOCKERHUB_USER=<帳號> bash scripts/build-and-push.sh <版本，例如 v0.1.0>
```

腳本依序做四件事，任何一關沒過都不會推送：

1. 掃描原始碼，不得含敏感字串。
2. 建 image，平台固定 `linux/amd64`。
3. 掃描 image：平台、每一層的敏感字串、CVE 與金鑰。報告存成 `trivy-report-app-<版本>.txt`。
4. 推送 `<帳號>/netmon-base:<版本>`。

請一律用這支腳本推送，不要手動 `docker push`，否則會跳過掃描。

可調整的環境變數：

| 變數 | 預設 | 說明 |
|------|------|------|
| `IMAGE_NAME` | `netmon-base` | image 名稱 |
| `CVE_SEVERITY` | 全部等級 | 要擋下的 CVE 等級 |
| `CVE_IGNORE_UNFIXED` | `true` | 只擋已有修補版的 CVE；設 `false` 時連基底映像裡還沒有修補版的也擋 |
| `PUSH_LATEST` | `false` | 設 `true` 時同時推 `latest` |

注意：預設只擋「已有修補版」的 CVE。基底映像裡還沒有修補版的漏洞會通過本機這一關（掃描時會印出 HIGH / CRITICAL 的數量供參考），內部 registry 的掃描仍可能把它們標出來。

映像裡沒有 `pip`：執行中的容器不能再裝套件或臨時修補，要改就重新打包。

### 2.3 資料庫的 image

資料庫用的 image 也走同一支腳本（同樣會掃描），只需要在第一次部署或要更新資料庫版本時做：

```bash
DOCKERHUB_USER=<帳號> TARGET=db bash scripts/build-and-push.sh 10.11
```

### 2.4 要帶進內網的東西

程式碼、前端和資料庫升級腳本都在 image 裡，內網主機上**不需要原始碼**。要帶進去的只有兩個檔案：

- `docker-compose.production.yml`
- `.env.example`（進去後複製成 `.env` 再填）

## 3. 首次部署（內網主機）

### 3.1 主機需求

| 項目 | 需求 |
|------|------|
| Docker Engine | 20.10 以上 |
| Docker Compose | v2（`docker compose`） |
| 磁碟 | 至少 10 GB（image 加資料庫） |
| 網路 | 連得到內部 registry、要驗收的設備（SNMP）、Ping 服務；有用 AI 時還要連得到 AI 服務 |

### 3.2 步驟

```bash
# 1. 建一個目錄，把 docker-compose.production.yml 和 .env.example 放進去
mkdir -p /opt/netmon && cd /opt/netmon

# 2. 建立設定檔
cp .env.example .env
```

編輯 `.env`。下面是必填的項目，其餘可以先用預設值：

```ini
# image：指向內部 registry 掃描通過的版本（沒填不會啟動）
APP_IMAGE=<內部 registry>/<路徑>/netmon-base:<版本>
DB_IMAGE=<內部 registry>/<路徑>/netmon-mariadb:10.11

# 資料庫與登入：一定要換成自己的強密碼／隨機字串（沒填不會啟動）
DB_PASSWORD=<強密碼>
DB_ROOT_PASSWORD=<強密碼>
# 少於 32 個字元或沿用範例值，正式環境會拒絕啟動。產生方式：openssl rand -hex 32
JWT_SECRET=<至少 32 字元的隨機字串>

# 正式環境
APP_ENV=production
APP_DEBUG=false

# 設備資料來源：SNMP 為主
SNMP_COMMUNITIES=<community，多個用逗號分隔>
SNMP_MOCK=false

# SSH 登入設備：SNMP 拿不到的三項（版本、ACL、光模組）由系統自己登入設備下指令
SSH__USERNAME=<平常 SSH 登入設備的帳號（TACACS 帳號也一樣）>
SSH__PASSWORD=<密碼>
SSH__MAX_SESSIONS=<同時最多登入幾台設備，預設 50>
# 設備沒開 SSH 時：telnet，或 auto（先試 SSH，連不上再用 Telnet）。Telnet 的帳密在網路上是明碼
# SSH__PROTOCOL=telnet

# Ping 服務（每個區域一個網址）
NMSPING__TOKEN=<token>
NMSPING__BASE_URLS__<區域代碼>=http://<ping 服務位址>

# AI（選填；留空就不使用 AI，版本比對改由規則判定與人工確認）
# 也可以不寫在這裡，啟動後由管理員在畫面右上角選單的「AI 設定」填（見 3.5）
AI__BASE_URL=http://<AI 服務位址>/v1
AI__API_KEY=<金鑰，不需要就留空>
AI__MODEL=<模型名稱>
```

```bash
# 3. 啟動
docker compose -f docker-compose.production.yml up -d

# 4. 確認容器狀態（app、db 應為 healthy）
docker compose -f docker-compose.production.yml ps

# 5. 健康檢查
curl http://localhost:8000/health
```

第一次啟動時，`netmon_app` 會等資料庫就緒、自動建表，大約需要 30 秒。

### 3.3 首次登入

1. 瀏覽器開 `http://<主機位址>:8000`。
2. 用預設管理員帳號 `root` / `admin123` 登入。畫面會直接要求改密碼（至少 8 個字元），改完才能繼續操作。
3. 建立專案。建好就會開始 Ping 和撈取，不用另外啟用。
4. 到「設備」按「加入 IP」→ 貼上設備 IP（Router 另外貼進「Router IP 清單」）→ 按「撈取全部」。

`docker-compose.production.yml` 已經固定 `APP_ENV=production`，不用（也不能）在 `.env` 改掉。

版本、ACL、光模組這三項 SNMP 拿不到，由系統自己 SSH 登入設備下指令撈：`.env` 的 `SSH__USERNAME` 和 `SSH__PASSWORD` 要照實填，主機也要連得到設備的 TCP 22。其餘項目全部走 SNMP。

為了不把設備打掛：一台設備同時只開一條連線、指令一個一個下，問完閒置幾秒就登出；全部同時最多登入 `SSH__MAX_SESSIONS` 台（預設 50）。哪一台連不上、登不進去（例如換設備的空窗期）就跳過那一台，60 秒內不再登入它，其他設備照撈，下一輪再試。帳號會因為登入失敗被鎖的環境，可以設 `SSH__AUTH_FAILURE_LIMIT`：連續幾台拒絕登入就整個暫停。上線前可以先對一台設備試：`python scripts/ssh_check.py <設備 IP> <hpe|ios|nxos>`。

### 3.4 上線前檢查

- [ ] `.env` 權限設成只有部署帳號可讀：`chmod 600 .env`
- [ ] `root` 密碼已改
- [ ] 主機只有 8000 對使用者開放（資料庫不開任何埠）
- [ ] `curl http://localhost:8000/health` 回傳排程執行中
- [ ] 加一台測試設備，撈取後看得到資料

### 3.5 AI 設定（在畫面上填）

管理員登入後，右上角使用者選單 →「AI 設定」。

| 欄位 | 說明 |
|------|------|
| 網址 | AI 服務的位址（OpenAI 格式）。可以填到 `/v1`，也可以填完整的 `/chat/completions`。留空 = 不使用 AI |
| 模型名稱 | 對方指定的模型名稱，照填 |
| 金鑰 | 對方有要求才填。存了之後畫面上不會再顯示內容 |
| 兩次請求至少隔幾秒、同時最多幾個請求 | 對方限制「一次不能發太多」時，把間隔調大、同時數量調成 1 |
| 一次請求最多打包幾份、最多幾個字 | 同一種設備輸出會合併成一次請求，減少發問次數 |

- 「測試連線」會用畫面上填的值實際問一句話，不會存任何東西；結果會顯示對方回的是標準格式還是純文字（兩種系統都讀得懂）。
- 「儲存」後馬上生效，不必重啟。之後以畫面上存的為準，`.env` 裡的 `AI__*` 只在還沒存過時使用。
- 對方回「太頻繁」（HTTP 429）時系統會自己等一下再送，最多再試兩次。
- 設定存在資料庫裡（含金鑰），所以資料庫備份檔要放在有權限控管的位置。

#### 系統是怎麼呼叫 AI 的（以 ACL 為例）

AI 只在一個情況下會被用到：設備有回應，但內建的解析器從那份輸出裡讀不出資料（通常是韌體的輸出格式變了）。解析器讀得出來就完全不問 AI。

**1. 送出去的請求。** 對 AI 的網址發一個 POST（畫面上填到 `/v1` 時系統會自己接上 `/chat/completions`）：

```bash
curl -sS -X POST "<AI 服務位址>/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <金鑰>" \
  -d @request.json
```

`request.json` 的內容。固定只有 `model`、`messages`（一則 `system` 加一則 `user`）、`temperature: 0`，不串流、不帶其他參數；`Authorization` 那一行只有填了金鑰才會帶：

```json
{
  "model": "<模型名稱>",
  "temperature": 0,
  "messages": [
    {
      "role": "system",
      "content": "你是網路設備 CLI 輸出的解析器。把使用者給的原始輸出轉成結構化資料。\n\n嚴格規則：\n- 只能使用原始輸出裡真的出現的內容。介面名稱、編號、數值都要照原文，不可以推測或補值。\n- 原文沒有的欄位填 null。\n- 輸出裡沒有任何符合的資料時，回 {\"items\": []}。\n- 只回一個 JSON，不要加任何其他文字：{\"items\": [ ... ]}"
    },
    {
      "role": "user",
      "content": "設備廠牌 / 系統：HPE\n\n要取出的資料：每個介面上靜態綁定的 ACL（packet-filter / access-group）\n\nitems 裡每一筆的格式：{\"interface_name\": \"介面名稱，照原文\", \"acl_number\": \"ACL 編號或名稱（字串）；該介面沒有綁 ACL 則為 null\"}\n\n原始輸出：\n<<<\ninterface GigabitEthernet1/0/1\n port access vlan 10\n packet-filter 3001 inbound\n#\ninterface GigabitEthernet1/0/2\n port access vlan 20\n#\ninterface GigabitEthernet1/0/3\n packet-filter name GUEST inbound\n#\n>>>"
    }
  ]
}
```

`user` 那一則就是：廠牌、要取什麼、每一筆的格式，最後是設備回的原始輸出，原封不動夾在 `<<<` 和 `>>>` 中間。

**2. 應該收到的回覆。** 標準格式，系統讀的是 `choices[0].message.content` 這段文字：

```json
{
  "choices": [
    {
      "message": {
        "role": "assistant",
        "content": "{\"items\": [{\"interface_name\": \"GigabitEthernet1/0/1\", \"acl_number\": \"3001\"}, {\"interface_name\": \"GigabitEthernet1/0/2\", \"acl_number\": null}, {\"interface_name\": \"GigabitEthernet1/0/3\", \"acl_number\": \"GUEST\"}]}"
      }
    }
  ]
}
```

對方不是標準格式也可以：別的 JSON 包著這段文字、或直接回這段文字，系統都讀得懂；文字前後多了說明或包在 ``` 裡也會自己挑出 JSON。讀不懂的是回一整頁 HTML（通常是中間的閘道擋下來的錯誤頁）。

**3. 系統怎麼從回覆得到數值。**

1. 把那段文字當 JSON 讀，取出 `items`。不是合格的 JSON、或沒有 `items` 時，把錯誤告訴 AI 再問一次；還是不行，這一份就算 AI 沒有結果。
2. 每一筆照欄位檢查：`interface_name` 一定要有，`acl_number` 是字串或 null。不符的那一筆丟掉。
3. 每一筆的介面名稱和 ACL 編號都要在原始輸出裡**找得到一模一樣的字**，找不到的整筆丟掉。這一步是防 AI 自己編：例如它多回了一筆 `GigabitEthernet1/0/4` / `3002`，原文裡沒有這兩個字，就不會被採用。
4. 通過的存到那台設備名下，之後和解析器讀出來的資料走同一條路：客戶端所在的介面是 `GigabitEthernet1/0/1`，它的 ACL 就是 `3001`。

以上面的例子，最後存下來的是三筆：`1/0/1` → `3001`、`1/0/2` → 沒有綁、`1/0/3` → `GUEST`。

其他要知道的：

- 同一份輸出只問一次。之後又撈到一模一樣的輸出，直接用上次的結果。
- 同一種項目、同一個廠牌的幾份輸出會合併成一次請求（幾份、幾個字在「AI 設定」調）。合併時每一份有編號，回覆是 `{"answers": [{"id": 1, "items": [...]}, ...]}`，每一份只拿它自己的原文來檢查。
- 撈取不會等 AI：讀不出來的先排隊，背景慢慢問，畫面上那一項會標成在等 AI。
- 設備回的畫面會先整理再用：網頁的標籤拿掉、每一行尾巴補的空白和連續的空行去掉。解析器和 AI 看到的都是整理過的文字，字數上限也是照整理過的算。
- 會問 AI 解析的項目只有三種：靜態 ACL、動態 ACL、光模組。它們是登入設備下指令撈的，回來的是一段文字；其他項目（含 ARP 表、MAC 表）走 SNMP，回來就是整理好的資料，用不到 AI。
- **送出去的是設備回的原始輸出，裡面有什麼就送什麼**（介面名稱、ACL；動態 ACL 會有用戶端的 MAC），所以 AI 服務要是內部可信任的。

#### 小助手回答問題時送出去什麼

畫面右下角的小助手可以問三種問題：系統怎麼用、這個專案的設備和客戶端現在怎樣（哪一台有問題、為什麼、某個 MAC 接在哪）、以及一般的網路知識。每問一次，系統送給 AI 的是：

| 內容 | 說明 |
|------|------|
| 使用說明 | 寫在程式裡的一份固定文字 |
| 目前要注意的事項 | 面板上那幾行，例如「光模組 1 台不通過」 |
| 目前的狀況 | 各驗收項目的通過／不通過／待確認數量；每一筆不通過和待確認的設備項目（設備名稱、IP、原因）；不通過和待確認的客戶端（MAC、IP、哪裡變了、接在哪台的哪個介面）。每一段最多列幾十筆，超過的只說還有幾筆 |
| 問題裡提到的那幾個 | 問題或前幾句裡出現的設備名稱、IP、MAC，另外查出來附上（通過的也會列） |
| 對話 | 這次的問題和最近幾句 |

- 送出去的都是畫面上本來就看得到的資料，原樣送、不換代號；不含任何密碼、金鑰或 SNMP community。
- 使用者自己打在問題裡的字會原樣送出去，系統不會過濾。
- 它只看得到上面這些：沒列出來的（例如某台通過的設備的細節、過去某個時間點的狀況）它答不出來，會請使用者到畫面上看。
- 回答是 AI 寫的，設備和客戶端的部分以畫面為準。

### 3.6 用 Kubernetes 部署

範例在 [deploy/k8s/netmon.example.yaml](../deploy/k8s/netmon.example.yaml)，可以直接 `kubectl apply`，也可以當成轉寫成 Helm / Kustomize 的依據。設定項目和 3.2 的 `.env` 完全相同，只是分成兩份：

| 物件 | 放什麼 |
|------|--------|
| ConfigMap `netmon-config` | 不是機密的設定：產品名稱、時區、資料庫位址、Ping 服務的網址、AI 的網址與模型 |
| Secret `netmon-secret` | `DB_PASSWORD`、`DB_ROOT_PASSWORD`、`JWT_SECRET`、`SNMP_COMMUNITIES`、`SSH__USERNAME`、`SSH__PASSWORD`、`NMSPING__TOKEN`、`AI__API_KEY` |

範例裡的 Secret 只是列出需要哪些 key。實際的值不要寫進檔案，改由叢集的機密管理機制（Vault、External Secrets 等）產生同名的 Secret。

轉成自己的格式時，這三件事不能改：

1. **app 只能跑 1 份，更新策略用 `Recreate`。** 排程（Ping、定時撈取）在 app 的行程裡，同時有兩份就會每件事做兩次；滾動更新會讓新舊兩份短暫並存，也是同樣的問題。
2. **啟動檢查要給足時間。** app 啟動時會先等資料庫、再自動升級資料庫結構，範例的 `startupProbe` 給 5 分鐘。存活檢查只看連接埠有沒有在聽，不要用 `/health`：它在資料庫連不上時回 503，會讓 app 跟著被重啟。
3. **Pod 要連得到四個方向**：設備的 UDP 161（SNMP）、設備的 TCP 22（SSH）、Ping 服務、AI 服務。有 NetworkPolicy 或防火牆時都要開。設備自己若有限制可登入的來源位址，要放行 Pod 出去時用的位址（通常是節點的位址，不是 Pod 的）。

```bash
# 套用
kubectl -n <namespace> apply -f netmon.example.yaml

# 確認
kubectl -n <namespace> get pods
kubectl -n <namespace> logs deploy/netmon-app --tail 50
kubectl -n <namespace> port-forward svc/netmon-app 8000:80 &
curl http://localhost:8000/health
```

其餘章節的指令換成 `kubectl` 的寫法：

| 這份文件裡的指令 | Kubernetes 上的寫法 |
|------|------|
| `docker logs netmon_app` | `kubectl -n <namespace> logs deploy/netmon-app` |
| `docker exec netmon_app <指令>` | `kubectl -n <namespace> exec deploy/netmon-app -- <指令>` |
| `docker exec netmon_db <指令>` | `kubectl -n <namespace> exec netmon-db-0 -- <指令>` |
| 改 `.env` 後重啟 | 改 ConfigMap / Secret 後 `kubectl -n <namespace> rollout restart deploy/netmon-app` |
| 更新版本（改 `APP_IMAGE`） | 先備份資料庫，再改 Deployment 的 image 版本後 `apply` |

資料庫也可以不用範例裡的 StatefulSet，改接現成的 MariaDB / MySQL：拿掉 `netmon-db` 那兩個物件，把 `DB_HOST`、`DB_PORT`、`DB_NAME`、`DB_USER` 和 `DB_PASSWORD` 指過去即可（帳號需要建表的權限，升級資料庫結構時會用到）。

前面有 Ingress 時，把 `FORWARDED_ALLOW_IPS` 設成 Ingress controller 的來源網段，登入失敗的鎖定和操作紀錄才會記到真正的使用者 IP。

### 3.7 Kubernetes 的資源用量

每個容器要多少 CPU、記憶體、磁碟，都在範例裡直接改：

| 要改的 | 在範例的哪裡 |
|------|------|
| app 的 CPU、記憶體 | Deployment `netmon-app` 的 `resources` |
| 資料庫的 CPU、記憶體 | StatefulSet `netmon-db` 的 `resources` |
| 資料庫的快取大小 | StatefulSet `netmon-db` 的 `args`（`--innodb-buffer-pool-size`） |
| 資料庫的磁碟 | StatefulSet `netmon-db` 的 `volumeClaimTemplates` |
| app 的磁碟 | PersistentVolumeClaim `netmon-app-data` |

建議值（範例裡填的就是第一列）：

| 規模 | 容器 | CPU request | 記憶體 request | 記憶體 limit | 資料庫快取 | 磁碟 |
|------|------|------|------|------|------|------|
| 一個專案、幾百台設備 | app | 1 | 1Gi | 2Gi | | 1Gi |
| | 資料庫 | 500m | 1Gi | 2Gi | 1G | 20Gi |
| 三個專案、各 500 台設備和 7000 個客戶端 | app | 2 | 2Gi | 3Gi | | 1Gi |
| | 資料庫 | 1 | 2Gi | 4Gi | 2G | 50Gi |

第二列是壓力測試量出來的（三個專案同時撈取、30 到 90 個人開著畫面、設備和 Ping 服務用模擬的）：

| | 量到的 |
|------|------|
| app 的 CPU | 撈取時平均 0.5 到 0.8 顆、最高 1 顆；沒在撈的時候接近 0 |
| app 的記憶體 | 最高約 960 MB |
| 資料庫的 CPU | 平均 0.3 顆、最高 1.5 顆 |
| 資料庫的記憶體 | 約 520 MB（快取只開 128M 時） |
| 資料庫同時連線數 | 最多 23 條（資料庫預設上限 151） |
| 資料庫的磁碟 | 撈 47 輪之後約 800 MB；最大的是客戶端的快照紀錄，每筆約 0.7 KB |
| 撈一輪要多久 | 設備都正常約 4.5 分鐘；兩成設備登不進去或很慢時約 13 分鐘 |

app 是單一行程，畫面的計算和撈取共用一顆 CPU，所以 CPU 給到 2 顆以上不會更快；多出來的一顆是留給登入設備的執行緒和尖峰。資料庫連線池用預設值（`DB_POOL_SIZE=10`、`DB_MAX_OVERFLOW=20`）就夠，不要調小。

很多人同時開著同一個專案的畫面時，儀表板、清冊統計、客戶端清單算好的結果會共用 15 秒（`PAGE_SHARE_SECONDS`），不會每個人各算一次。有人改了東西、或背景更新了資料，會馬上重算，所以自己改的東西不會晚看到。

SSH 登入設備用的資源不多：一條連線一條執行緒，連同一份光模組畫面大約幾 MB 記憶體，登入一台設備約零點幾秒 CPU（加解密）；`SSH__MAX_SESSIONS` 預設 50，同時最多就是 50 條。把 CPU request 提到 1 是因為登入的加解密和畫面的解析都在 app 同一個行程裡，一次撈很多台時 CPU 不夠會讓畫面變慢。要更快就加大 `SSH__MAX_SESSIONS`，每加 20 條多算 0.25 CPU、50Mi 記憶體就夠。

調整時注意四件事：

1. **CPU 不要設上限（limit）。** 撈取是一陣一陣的，設了上限會被節流，撈取和畫面都會變慢。只設 request 就好。
2. **資料庫的記憶體和快取要一起改。** 資料庫不會因為容器記憶體變多就自己多用，要靠 `--innodb-buffer-pool-size` 指定；設成記憶體上限的一半左右。設得比上限還大，容器會因為記憶體不足被砍掉。
3. **資料庫的磁碟一開始就給夠。** StatefulSet 建立之後，`volumeClaimTemplates` 的大小不能再改；之後要放大只能改 PVC 本身，而且 storage class 要支援擴充（`allowVolumeExpansion`）。磁碟主要被客戶端的快照紀錄用掉：每次快照每個客戶端一筆，專案跑得越久越多。
4. **app 和資料庫都只跑 1 份。** 加副本數不會變快，app 跑兩份還會讓排程每件事做兩次（見 3.6）。

### 3.8 Kubernetes 部署速查

第一次部署和之後每次更新都是這幾步：

1. 把 `netmon-base:<版本>` 送進內部 registry 並通過掃描。第一次部署、或資料庫 image 有更新時，`netmon-mariadb:10.11` 也要送。
2. 不是第一次部署時：**先備份資料庫**（第 5 節）。新版可能會改資料庫結構，退版只能靠備份還原（4.2）。
3. 第一次部署時：照 3.6 準備 ConfigMap 和 Secret，資源用量照 3.7。
4. 把 Deployment `netmon-app` 的 image 改成新版本後套用。舊的 Pod 會先停、新的再起來，中間有一小段時間連不上是正常的。
5. 看日誌，出現 `Alembic migration completed` 或 `already at latest migration` 才算資料庫升級成功：
   ```bash
   kubectl -n <namespace> logs deploy/netmon-app | grep -iE "migration|alembic"
   ```
6. 確認 `/health` 回傳排程執行中，畫面左上角產品名稱旁邊的版本號是新的。
7. 第一次部署時照 3.3 登入、改密碼、建專案；要用 AI 的話照 3.5 在畫面上填。
8. 請使用者重新整理瀏覽器（Ctrl+F5）。

出問題時先對照這張表：

| 現象 | 多半是 |
|------|------|
| app 一直重啟，日誌有一行 `ERROR` 提到資料庫 | 資料庫連不上或升級失敗；修好後 Pod 會自己再試 |
| app 啟動到一半被砍掉重來 | `startupProbe` 給的時間不夠（3.6 第 2 點） |
| 資料庫被砍掉（`OOMKilled`） | 快取設得比記憶體上限大，或上限太小（3.7 第 2 點） |
| 畫面開得起來但撈不到資料 | Pod 連不到設備的 SNMP 或 SSH（3.6 第 3 點） |

## 4. 更新版本

### 4.1 步驟

每一次更新都是換一個新版本的 image（外網照第 2 節建好、掃描、推送）。升級到 v0.2.4 要先準備 SSH 帳密，步驟另見 [UPGRADE-v0.2.4.md](UPGRADE-v0.2.4.md)。

```bash
cd /opt/netmon

# 1. 先備份資料庫（見第 5 節）

# 2. 改 .env 的 APP_IMAGE 版本號

# 3. 重新啟動；資料庫升級會在 app 啟動時自動執行
docker compose -f docker-compose.production.yml up -d

# 4. 確認升級成功、版本是新的
docker logs netmon_app 2>&1 | grep -iE "migration|alembic|database"
curl http://localhost:8000/health
```

從舊的部署方式（主機上掛著 `app/` 和 `frontend/dist/`）換過來時：換上新的 `docker-compose.production.yml` 後照上面做即可，主機上原本的程式碼目錄不再使用，確認正常後可以移走。

資料庫升級失敗時 app 不會啟動（容器會一直重啟），日誌裡有一行 `ERROR` 說明原因；修好資料庫後重啟容器即可。看到 `Alembic migration completed` 或 `already at latest migration` 才算成功。

從改用 `netmon-base` 這個 image 名稱之前的舊版更新上來時，另外注意兩件事：

- 這次升級會刪掉十一張已經沒有任何功能使用的舊資料表，刪了就回不來，所以第 1 步的備份不能省。
- 物件儲存服務已經移除。舊主機上會留下一個沒人用的 volume（名稱以 `s3_data` 結尾），確認不需要後可用 `docker volume rm <名稱>` 清掉；不清也不影響運作。

更新後請使用者重新整理瀏覽器（Ctrl+F5），避免還在用舊的前端檔案。

### 4.2 退回上一版

```bash
# 1. .env 的 APP_IMAGE 改回上一個版本號
# 2. 這次更新有動到資料庫結構時，一定要先還原更新前的備份（見第 5 節）：
#    舊版的 image 不認得新版的資料庫結構，會直接拒絕啟動並在日誌裡說明
# 3. 重新啟動
docker compose -f docker-compose.production.yml up -d
```

## 5. 備份與還原

```bash
# 備份
docker exec netmon_db sh -c 'mysqldump -u root -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE"' \
  > netmon_$(date +%Y%m%d_%H%M).sql

# 還原
docker exec -i netmon_db sh -c 'mysql -u root -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE"' \
  < netmon_<日期>.sql
```

備份檔含有設備與客戶端資料，請放在有權限控管的位置。

### 需要直接查資料庫時

系統不附網頁版的資料庫管理工具。要看資料或下 SQL，在主機上進資料庫容器：

```bash
docker exec -it netmon_db sh -c 'mariadb -u root -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE"'
```

```sql
SHOW TABLES;
SELECT * FROM devices LIMIT 20;     -- 看某張表
\G                                  -- 接在查詢後面，改成一筆一筆直式顯示，方便複製
exit
```

只要一次查詢、把結果存成文字：

```bash
docker exec netmon_db sh -c 'mariadb -u root -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE" -e "SELECT COUNT(*) FROM devices"'
```

修改資料前先備份。一般的問題排查不需要進資料庫，用系統「日誌」頁的問題診斷文字即可。

資料庫不對主機外開埠，所以自己電腦上的資料庫工具連不進來；需要看資料就用上面的指令。

從舊版更新上來的主機，phpMyAdmin 的容器還會留著，請移除：

```bash
docker rm -f netmon_pma
```

## 6. 日常操作

```bash
# 看日誌
docker logs netmon_app -f --tail 100

# 重啟 app（改了 .env 之後）
docker compose -f docker-compose.production.yml up -d app

# 停止（資料保留）
docker compose -f docker-compose.production.yml down
```

`down -v` 會連同資料庫一起刪除，而且無法復原。除非確定要整個重來，否則不要加 `-v`。

## 7. 故障排查

| 症狀 | 常見原因 | 怎麼查 |
|------|---------|--------|
| app 一直重啟 | 資料庫連不上，或 `.env` 有誤 | `docker logs netmon_app --tail 50` |
| `docker compose` 說缺少 `APP_IMAGE` / `DB_PASSWORD` 之類的變數 | `.env` 沒填 | 照 3.2 把必填的項目填好 |
| 設備撈不到資料 | SNMP community 不對，或主機到設備的 UDP 161 不通 | 在容器內測試：`docker exec netmon_app snmpget -v2c -c <community> <設備 IP> 1.3.6.1.2.1.1.5.0` |
| 客戶端都沒有 IP | Router 還沒標 | 到「設備」把 Router 標出來再撈一次 |
| Ping 全部沒有結果 | Ping 服務網址或 token 不對 | 檢查 `.env` 的 `NMSPING__*`，從主機 `curl` 該網址 |
| 設備有燈、客戶端全部灰色，也不會自動撈取 | 沿用了舊版的部署檔：app 開了不只一份，或同時撈取、Ping 的工作沒在跑 | 開 `/health` 看 `scheduler_running` 和 `scheduler_idle_seconds`；照 `deploy/k8s/netmon.example.yaml` 改成 1 份、`Recreate`，「日誌」頁有「客戶端 Ping」的紀錄可以看原因 |
| 畫面上方出現「背景停擺」 | 定時工作沒有在跑 | 重啟 app；重啟後還在就看容器日誌 |
| 版本一直停在「等 AI 判定」 | AI 服務連不上 | 管理員開「AI 設定」按「測試連線」看原因；不用 AI 就把網址清空後儲存 |
| AI 設定的測試連線說「HTTP 429」 | 對方限制發問頻率 | 在「AI 設定」把間隔秒數調大、同時請求數調成 1 |
| AI 設定的測試連線說「看不懂 AI 服務的回應」 | 網址指到的不是發問用的位址（例如登入頁） | 確認網址；可以填到 `/v1` 或完整的 `/chat/completions` |
| app 起不來，日誌寫模擬資料或資料庫密碼 | 正式環境不允許開模擬資料（`SNMP_MOCK=true`），也不允許資料庫密碼留空或沿用範例值 | 改 `.env` 後重啟 |
| 版本、ACL、光模組一直沒有資料 | 這三項靠 SSH 登入設備撈：`SSH__USERNAME`／`SSH__PASSWORD` 沒填或不對，或連不到設備的 TCP 22 | 用 `python scripts/ssh_check.py <設備 IP> <hpe|ios|nxos>` 對一台設備試，它會說卡在哪一步 |
| 版本、ACL、光模組寫「SSH 連不上」，但人工可以用 Telnet 登入設備 | 設備沒開 SSH，或不讓這個來源用 SSH | 設 `SSH__PROTOCOL=telnet`（全部走 Telnet）或 `auto`（SSH 連不上的才走 Telnet）後重啟；`ssh_check.py` 也會照這個設定登入 |
| 某台設備的版本、ACL、光模組寫「先不再問」 | 那台設備沒回應或登不進去，系統 60 秒內不再登入它 | 先確認連得到那台設備的 SSH；下一輪撈取會再試 |
| 版本、ACL、光模組全部寫「帳號或密碼不對」 | `SSH__USERNAME`／`SSH__PASSWORD` 不對 | 改對後重啟 |
| 版本、ACL、光模組全部寫「先暫停 SSH」 | 設了 `SSH__AUTH_FAILURE_LIMIT`，而且連續幾台設備拒絕登入 | 確認帳密；不需要這個保護就把它設回 0 |
| 更新後 db 一直不是 healthy | 資料目錄是舊版資料庫 image 建的，缺少健康檢查用的帳號 | 在 db 服務加上環境變數 `MARIADB_AUTO_UPGRADE=1` 後重啟一次 |
| app 起不來，日誌寫 `JWT_SECRET` | 正式環境沒設、沿用範例值，或少於 32 個字元 | 在 `.env` 填一組夠長的隨機字串後重啟 |
| 登入後馬上被登出 | `JWT_SECRET` 變了、密碼被改過，或帳號被停用 | 重新登入；登不進去請找管理員 |
| 登入顯示「登入失敗太多次」 | 同一個來源對同一個帳號連續打錯 5 次密碼 | 等 5 分鐘再試 |
| 一個人打錯密碼，所有人都被鎖 | 前面有反向代理，系統看到的來源都是代理 | 在 `.env` 設 `FORWARDED_ALLOW_IPS=<代理的 IP>` 後重啟 |
| 更新後畫面還是舊的 | 瀏覽器快取，或 `APP_IMAGE` 沒改到 | Ctrl+F5；`curl http://localhost:8000/health` 看版本 |

## 8. 回報問題：診斷報告

內網的東西只能用複製文字的方式帶出來，所以系統把「現況加上最近的錯誤」整理成一段純文字，並且先把認得出現場的資訊換成代號。

### 8.1 報告裡有什麼

- 程式版本、資料庫版本是否一致、主要設定的開關（不含任何網址與密碼）。
- 每個專案的設備數、各驗收項目的通過／不通過／待確認數，以及每種原因的一個例子。
- 最近的撈取紀錄：有沒有跑完、花多久、錯在哪。
- 錯誤與警告：同樣的錯誤合併成一組並寫出次數，只附最後一筆的錯誤細節。
- 檔案日誌最後的錯誤與警告。

被換成代號的資訊：設備名稱（`dev-12`）、IP（`ip-3`）、MAC（`mac-5`）、帳號（`user-2`）、專案名稱（`mnt-1`）、網址（`http://host-1/…`）、電子郵件、網域，以及 `.env` 裡所有密碼和 token。同一個東西在整份報告裡代號相同，所以仍然看得出是不是同一台設備。

### 8.2 取得報告

**畫面能開時**：用 `root` 登入 →「日誌」→ 右上角「診斷報告」→ 選時間範圍 →「複製全部」。
文字框可以直接編輯，看到不想帶走的字就先改掉再複製。

**畫面開不了時**：在主機上執行，輸出的文字一樣已經換過代號。

```bash
# 診斷報告（後面的數字是往回看幾小時，預設 72）
docker exec netmon_app python -m app.services.diagnostics 24

# 容器的啟動日誌：先過一次同樣的代號替換再看
docker logs netmon_app --tail 200 2>&1 \
  | docker exec -i netmon_app python -m app.services.diagnostics --scrub-stdin
```

資料庫連不上時這兩個指令都跑不起來，因為代號要從資料庫查。那種情況請不要複製原始日誌，改成用自己的話描述錯誤訊息的英文部分（例如 `Can't connect to MySQL server`）。

### 8.3 現場黑名單（建議設定）

自動替換認不出「只有現場才知道」的字，例如專案代號或內部系統名稱。把這些字寫成黑名單，報告裡出現時會換成 `<redacted>`：

```bash
docker exec -i netmon_app sh -c 'cat > /app/data/diag_denylist.txt' <<'LIST'
# 每行一個正規表示式，不分大小寫
<內部網域>
<專案代號>
LIST
```

這個檔案放在資料 volume 裡，只留在內網主機上。報告最後一段會寫出各類資訊各換掉幾處，以及有沒有讀到黑名單。

### 8.4 帶走之前

- [ ] 從頭到尾看過一遍，沒有公司名稱、網域、真實的設備名稱或 IP。
- [ ] 報告最後有「去識別化」那一段（沒有的話代表報告不完整）。
- [ ] 另外用自己的話補充：做了什麼操作、預期看到什麼、實際看到什麼、大約幾點發生。

### 8.5 日誌放在哪裡

| 種類 | 位置 | 保留多久 |
|------|------|---------|
| 操作紀錄（畫面上「日誌」的第一個分頁：誰做了什麼） | 資料庫 | 180 天（`.env` 的 `LOG_RETENTION_DAYS_OPERATIONS`） |
| 系統訊息（「日誌」的第二個分頁：錯誤與警告） | 資料庫 | 14 天（`.env` 的 `LOG_RETENTION_DAYS_SYSTEM`） |
| 檔案日誌 | 容器內 `/app/data/logs/netmon.log`（在資料 volume 裡，重啟後還在） | 每個檔案 10 MB，保留 5 個 |
| 容器輸出 | `docker logs netmon_app` | 依 Docker 設定 |

檔案日誌是原始內容，沒有換過代號，不要直接複製帶走。

## 9. 資安注意事項

- 內部網域、主機名稱、SNMP community、token 這類資訊只存在內網主機的 `.env`，不寫進程式碼、文件、commit 訊息或 image。
- `.env` 不帶出內網。
- image 只透過 `scripts/build-and-push.sh` 推送；掃描沒過就不推。
- 在開發機上要把東西送出去之前（commit、push、打包），先跑：

  ```bash
  bash scripts/security_scan.sh tree
  ```

## 10. 小助手

畫面右下角的小助手有兩個功能：

- **提醒**：有還沒看過的狀況時，圖示上會亮紅點；點開是清單，點一則會跳到對應的畫面。提醒是照固定規則算的，不需要 AI。「看過了沒」記在各人的瀏覽器裡，換瀏覽器會再亮一次。
- **問答**：需要先完成 AI 設定（見 3.5）。送給 AI 的只有「哪個項目、幾台」這類數字和使用者打的問題；問題裡的設備名稱、IP、MAC 會先換成代號，回覆再換回來。每人每分鐘最多問 10 次。
