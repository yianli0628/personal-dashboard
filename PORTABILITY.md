# LCY 金融資訊網｜平台搬遷與備援說明

## 目前架構

- `index.html`：靜態前端，讀取同一目錄的 `data.json`。
- `data.json`：行情、新聞與 AI 摘要資料；網站前端需要公開讀取。
- `update_data.py`：更新行情與新聞資料，使用 Python 3.12 與 `requests`。
- `.github/workflows/refresh-data.yml`：目前由 GitHub Actions 每 30 分鐘更新資料。
- `.github/workflows/pages-deploy.yml`：目前由 GitHub Actions 部署 GitHub Pages。

## 搬遷到 Cloudflare Pages（靜態網站）

1. 在 Cloudflare 建立 Pages 專案，連接此 Git repository。
2. Framework preset 選擇 `None`；Build command 留空；Build output directory 設為 `/`（repository root）。
3. 確認輸出目錄內同時有 `index.html` 與 `data.json`。
4. 部署後測試首頁、`/data.json`、新聞連結、黃金圖表及五個 AI 摘要區。
5. 若使用自有網域，先在 Cloudflare 完成 DNS 與 HTTPS 驗證，再切換公開網址。

## 排程更新的搬遷注意事項

Cloudflare Pages 只負責靜態網站託管；目前資料更新仍由 GitHub Actions 執行。若 GitHub Actions 不可用，必須另行遷移 `update_data.py` 的執行排程與資料寫回流程（例如 Cloudflare Workers Cron + R2/KV，或其他排程主機）。不能只搬 `index.html` 就視為完整遷移。

目前 `update_data.py` 可在 Python 3.12 環境執行：

```bash
python -m pip install -r requirements.txt
python update_data.py
```

執行前請先備份現有 `data.json`。執行後檢查 `generated_at`、市場欄位、黃金欄位及三類新聞是否合理；資料來源失敗時不可用空資料覆蓋最後一次成功資料。

## 備份內容

至少保存以下項目：

- `index.html`、`data.json`、`update_data.py`
- `.github/workflows/` 內的兩個 workflow
- `README.md`、`LICENSE`、`requirements.txt`、本文件
- Git commit 歷史（建議另外保留完整 Git mirror）

## 安全與公開範圍

`index.html` 與 `data.json` 因公開網站需要而可被訪客讀取。不要把 API 私鑰、密碼、個人聯絡資訊或任何 GitHub token 放入前端或公開 repository。若未來增加需要保密的資料處理邏輯，應移至伺服器端或 Worker，前端只取得必要的公開結果。

## 還原原 GitHub Pages

將 repository 推送到 GitHub 的 `main` branch，確認 Pages publishing workflow 可執行；再檢查 GitHub Actions 中的部署與資料更新狀態。若使用其他平台，依上方 Cloudflare Pages 步驟設定靜態部署，並另行恢復資料更新排程。
