# 個人即時資訊看板（自動更新版）

將本資料夾中的檔案上傳到 GitHub repository 根目錄，保留 `.github/workflows/` 與 `scripts/` 目錄結構。

- `index.html`：手機版看板
- `scripts/update_data.py`：抓取公開行情、匯率及 Google News RSS
- `.github/workflows/refresh-data.yml`：每 30 分鐘執行一次，並更新 `data.json`

上傳後到 GitHub → Actions，確認允許工作流程執行；首次可在 Actions 選擇「Refresh dashboard data」→ Run workflow。之後排程會自動執行。GitHub Pages 維持 `main` / `/(root)`。
