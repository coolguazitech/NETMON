# 升級到 v0.2.4／v0.2.5／v0.2.6

> **請直接用 v0.2.6。** v0.2.4 在很多台設備同時撈完時（例如全部登不進去）會把資料庫連線佔滿，畫面會卡住幾分鐘。v0.2.5 修掉了這個問題，另外多了用 Telnet 登入設備的選項，登入失敗時日誌也會寫出真正的原因。下面的步驟三版相同，image 版本號換成 v0.2.6 即可。
>
> v0.2.6 再修了四件事，已經在 v0.2.5 的只要換 image，設定不用動：
>
> - 設備不認得某個指令、或回的畫面讀不懂時，只跳過那一項，繼續問下一個指令；不會把讀不懂的畫面存成「沒有資料」
> - 登入和等指令回應的時間放寬（登入 30 秒、每個指令 120 秒），慢的設備也問得到
> - 客戶端 Ping：第一輪沒通的再確認 3 個封包；Ping 服務沒回答的 IP 沿用上一輪的結果，連續 3 輪都沒回答才算沒有結果；服務忙不過來時不再一直重送
> - 多個專案同時撈取、很多人開著畫面時不再變慢（建議資源見 [DEPLOYMENT.md](DEPLOYMENT.md) 3.7 節）

這一版最大的改變：**版本、ACL、光模組改由系統自己登入設備（SSH 或 Telnet）下指令撈取**，不再透過設備 API 服務。所以升級不只是換 image，還要先準備登入設備的帳密、決定用 SSH 還是 Telnet、打通網路。

指令以 Kubernetes 為準，`<namespace>` 換成實際的值。用 docker compose 的話見最後一節。

## 升級前要準備好的三件事

| 要準備的 | 說明 |
|------|------|
| 登入設備的帳密 | 平常登入設備用的帳號密碼（TACACS 帳號也一樣），唯讀權限就夠。系統只下 `display` / `show` 指令 |
| 網路 | app 的 Pod 要連得到設備的 **TCP 22（用 SSH）或 TCP 23（用 Telnet）**，看第 3 步選哪一種。有 NetworkPolicy 或防火牆要開；設備若限制可登入的來源位址，要放行 Pod 出去時用的位址（通常是節點的位址，不是 Pod 的） |
| image | `netmon-base:v0.2.6` 送進內部 registry 並通過掃描。資料庫的 image 這次沒有變 |

沒有登入設備的帳密就不要升級：版本、ACL、光模組會全部撈不到，系統不會退回舊的撈法。

## 步驟

### 1. 備份資料庫

```bash
kubectl -n <namespace> exec netmon-db-0 -- \
  sh -c 'mysqldump -u root -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE"' \
  > netmon_before_v0.2.4.sql
```

這一版沒有改資料庫結構，但客戶端的判定結果會照新規則重算（見「升級後會看到的變化」），要退版時用這份備份還原最乾淨。

### 2. Secret 加兩個值

在 `netmon-secret`（或你們機密管理機制產生的同名 Secret）加上：

| key | 值 |
|------|------|
| `SSH__USERNAME` | 登入設備的帳號 |
| `SSH__PASSWORD` | 密碼 |

用不到的話其餘都不必設。只有在下面的狀況才需要多加設定（放 ConfigMap 即可，`SSH__ENABLE_PASSWORD` 除外，它放 Secret）：

| 狀況 | 設定 |
|------|------|
| Cisco 設備登入後還要打 `enable` 才有權限 | `SSH__ENABLE_PASSWORD=<enable 密碼>` |
| 設備登入時是用「一問一答」的方式問密碼，一般密碼登入被拒絕 | `SSH__KEYBOARD_INTERACTIVE=true` |
| 想調整同時登入幾台設備（預設 50） | `SSH__MAX_SESSIONS=<數字>` |

### 3. 設定登入方式（用 Telnet 的話一定要設）

**預設是 SSH。設備只能用 Telnet 登入時，沒設這一項就全部撈不到。**

在 ConfigMap `netmon-config` 加上 `SSH__PROTOCOL`：

| 值 | 行為 | Pod 要連得到 |
|------|------|------|
| `ssh`（預設，不設就是這個） | 全部設備走 SSH | 設備的 TCP 22 |
| `telnet` | 全部設備走 Telnet | 設備的 TCP 23 |
| `auto` | 先試 SSH，連不上才改用 Telnet，並記住那台之後直接走 Telnet | 兩個都要 |

```yaml
# ConfigMap netmon-config
SSH__PROTOCOL: "telnet"
```

帳密不用另外設：Telnet 用的也是第 2 步的 `SSH__USERNAME` 和 `SSH__PASSWORD`。

用 Telnet 要知道的兩件事：

- 帳號密碼在網路上是明碼，建議用唯讀的專用帳號。
- 人工能用 Telnet 登入，不代表 Pod 也能：設備若限制了登入來源，要放行 Pod 出去時用的位址。第 7 步會實際驗證。

### 4. 調整 app 的資源

Deployment `netmon-app` 的 `resources` 改成：

```yaml
resources:
  requests: { cpu: 1, memory: 1Gi }
  limits: { memory: 2Gi }
```

CPU 不要設上限。SSH 登入的加解密和畫面解析都在 app 的行程裡，CPU 不夠時撈取和畫面都會變慢。

### 5. 換 image

Deployment `netmon-app` 的 image 改成 `<內部 registry>/<路徑>/netmon-base:v0.2.6` 後套用。副本數維持 1、更新策略維持 `Recreate`。

舊的 Pod 會先停、新的再起來，中間有一小段時間連不上是正常的。

### 6. 確認啟動成功

```bash
kubectl -n <namespace> get pods
kubectl -n <namespace> logs deploy/netmon-app | grep -iE "migration|alembic"
```

日誌出現 `already at latest migration`（或 `Alembic migration completed`）才算成功。畫面左上角產品名稱旁邊的版本號應該是 0.2.5。

### 7. 對真的設備試登入（不要跳過）

HPE、Cisco IOS、Cisco NX-OS 各挑一台，在 Pod 裡跑：

```bash
kubectl -n <namespace> exec deploy/netmon-app -- \
  python scripts/ssh_check.py <設備 IP> <hpe|ios|nxos>
```

它會照第 3 步設定的方式（SSH 或 Telnet）登入、每個項目下一次指令、登出，每個項目印一行：

```
✓ get_version（display install active）：12 行，0.8 秒
✗ get_static_acl（...）：<失敗原因>（10.0 秒）
已登出
```

四個項目都是 ✓ 才算通過。看到 ✗ 時照下表處理：

| 訊息 | 多半是 |
|------|------|
| 沒有設定 SSH__USERNAME / SSH__PASSWORD | 第 2 步的 Secret 沒有套進 Pod；改完 Secret 要重啟 app |
| SSH 登入被拒絕：帳號或密碼不對 | 帳密錯；或設備是用一問一答問密碼，試 `SSH__KEYBOARD_INTERACTIVE=true` |
| Telnet 登入沒有成功 | 帳密錯；或設備登入時多問了系統不認得的問題。加 `--show` 看不到登入過程，請人工 Telnet 一次，把登入時的畫面記下來 |
| Telnet 連不上 | Pod 到設備的 TCP 23 不通，或設備限制了登入來源 |
| SSH 連不上或登入後沒有拿到提示字元 | Pod 到設備的 TCP 22 不通、設備沒開 SSH、設備限制了登入來源，或設備登入後多問了系統不認得的問題（冒號後面有原因）。人工可以 Telnet 的話改設 `SSH__PROTOCOL=telnet` |
| 指令被設備拒絕 | 帳號權限不夠，或 Cisco 設備需要 `SSH__ENABLE_PASSWORD` |

加上 `--show` 會把設備回的畫面印出來，可以用來確認內容對不對。畫面裡有設備設定，不要帶出公司。

### 8. 撈一次，看結果

在畫面上對一個專案按一次撈取，然後確認：

- 「設備」頁的版本欄有結果。
- 客戶端明細裡有 ACL。
- 光模組檢查有數值。
- 「日誌」頁沒有大量 SSH 的錯誤。

500 台設備一次撈取預期在 2 分鐘內做完。明顯超過時，先看日誌裡是哪幾台設備慢或登不進去。

### 9. 收尾

- 請使用者重新整理瀏覽器（Ctrl+F5）。
- ConfigMap / Secret 裡舊的 `FETCHER_SOURCE__FAPI__*` 可以移除。留著也不會被用到。

## 升級後會看到的變化

這些是規則和畫面改了，不是壞掉：

- **客戶端的通過、不通過、待確認數量會變。** 判定改成「和基準快照比」：和基準完全一樣是通過；指標變了或不見了是不通過；指標從沒有變成有、或系統知道這一輪有東西沒撈到是待確認。升級後第一次快照會照新規則重算。
- **基準快照可以隨時換。** 在客戶端明細的快照表裡直接選，不再限定是維修前那一張。
- **「缺指標」標示。** 通過的客戶端如果基準和現在都缺同一個指標，會標出來提醒進去看一下。
- **即時 Ping 改成點一次 Ping 一次**，之後冷卻 10 秒。
- **客戶端的 Ping 燈號只顯示最近 5 次。**
- **某一台設備登不進去只影響那一台**：它休息 60 秒，下一輪再試，其他設備照常撈。

## 退回 v0.2.3

1. Deployment `netmon-app` 的 image 改回 v0.2.3 後套用。這一版沒有改資料庫結構，舊版可以直接啟動。
2. v0.2.3 是透過設備 API 服務撈版本、ACL、光模組，所以原本的 `FETCHER_SOURCE__FAPI__*` 設定要還在。
3. 想讓客戶端的判定回到升級前的樣子，再還原第 1 步的備份：

```bash
kubectl -n <namespace> exec -i netmon-db-0 -- \
  sh -c 'mysql -u root -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE"' \
  < netmon_before_v0.2.4.sql
```

## 用 docker compose 的話

步驟相同，指令換成：

| 步驟 | 作法 |
|------|------|
| 備份 | 見部署手冊第 5 節 |
| 帳密 | `.env` 加 `SSH__USERNAME`、`SSH__PASSWORD` |
| 登入方式 | 用 Telnet 的話 `.env` 加 `SSH__PROTOCOL=telnet` |
| 換 image | `.env` 的 `APP_IMAGE` 改成 v0.2.6，再 `docker compose -f docker-compose.production.yml up -d` |
| 試 SSH | `docker exec netmon_app python scripts/ssh_check.py <設備 IP> <hpe|ios|nxos>` |

其餘細節見[部署手冊](DEPLOYMENT.md)第 4 節和第 7 節的故障排查。
