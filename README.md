# NETMON — 歲修驗收自動化平台

歲修期間自動撈取網路設備的狀態，判定每台設備是否通過驗收，並追蹤用戶端（Client）在歲修前後的變化。
使用者只需要選擇與確認，不必逐台輸入設備資料。

支援 HPE、Cisco IOS、Cisco NXOS。

## 功能

| 頁面 | 做什麼 |
|------|--------|
| 總覽 | 每台設備的驗收結果與沒過的原因、產生驗收報告 |
| 設備 | 設備清單、探索鄰居、驗收範圍、標準版本、上行鏈路確認 |
| 用戶端 | Client 清單與位置、Ping 狀態、案件追蹤 |
| 通訊錄 | 分類、匯入 CSV、從別場歲修複製 |
| 使用者 | 帳號與權限（管理員／執秘／訪客） |
| 日誌 | 操作紀錄與系統紀錄、問題診斷文字 |

## 部署

見 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)：打包 image、首次部署、更新版本、問題排查。

## 本地開發

```bash
python3 -m venv venv && source venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env            # 填入你環境的值

docker-compose -f docker-compose.dev.yaml up -d db
uvicorn app.main:app --reload --port 8000
```

前端已預先編譯到 `static/`，由 FastAPI 直接提供。要改前端：

```bash
cd frontend && npm install
npm run dev                     # 開發
npx vitest run                  # 測試
npx vite build                  # 編譯；把 dist/ 的內容放到 ../static/
```

後端測試：

```bash
python -m pytest tests -q
```

## 目錄結構

```
app/
├── main.py              # FastAPI 入口
├── api/endpoints/       # REST API
├── core/                # 設定、列舉、時區
├── db/                  # SQLAlchemy 模型
├── fetchers/            # 向外部 API 取資料
├── parsers/             # 各廠牌輸出的解析
├── snmp/                # SNMP 撈取
└── services/            # 撈取、探索、驗收判定、用戶端、案件、報告、排程、日誌
alembic/                 # 資料庫遷移
config/                  # 排程與 Parser 測試設定
frontend/                # Vue 3 + Vite + Tailwind
scripts/                 # 打包、資安掃描、Parser 驗證工具
tests/                   # 後端測試
```

## 設定

所有設定都在 `.env`，變數與說明見 `.env.example`。實際值只寫在主機上的 `.env`，不要寫進文件或程式碼。

## 發佈前

```bash
make security-scan                                            # 掃描原始碼
DOCKERHUB_USER=<帳號> bash scripts/build-and-push.sh <版本>   # 建置、掃描並推送 image
```

## 文件

| 文件 | 內容 |
|------|------|
| [DEPLOYMENT.md](docs/DEPLOYMENT.md) | 部署、更新、問題排查 |
| [PARSER_VALIDATION_SOP.md](docs/PARSER_VALIDATION_SOP.md) | 用實際 API 輸出驗證 Parser |

## 技術

後端：Python 3.11、FastAPI、SQLAlchemy 2（async）、Pydantic 2、MariaDB、Alembic
前端：Vue 3、Vite、Tailwind CSS

## 授權

[MIT](LICENSE)
