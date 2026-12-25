# 交接：在 Mac mini 上線 TableJudger 公開試用版

> 暫時文件，做完就移出版本庫（見最後一節）。**不要把金鑰寫進這份文件。**
> 在 Mac 上用 Claude Code 接手的話，開頭可以說：「讀 HANDOFF_MAC.md，從第一個沒打勾的步驟開始帶我做。」

## 目前狀態（2026-12-25）

- 程式完成並已推上 `main`：公開模式 `TJ_PUBLIC=1`，含試用額度、自備金鑰、訪客隔離（commit `c9a5d41`）。離線測試全過。
- 示範遊戲「爆炸貓」已建好，ID 是 `f6f2531fa370`，只有規則書、沒有錄音。它在 Windows 那台的 `data` 裡，**不在 git**，要手動搬。
- 在 Windows 用真實 Gemini 問過 3 題，都答對且附出處，每題約 5–7 秒，帳本記約 NT$0.10–0.18。
- **還沒做過**：在 Mac 上執行、經過 Tailscale 連線、跟 AI Studio 核對花費。

## 步驟

### 1. Google AI Studio（用哪台電腦都可以）
- [ ] 另開一個專案，建立試用專用的金鑰
- [ ] 設定每月花費上限，並關閉自動儲值
- [ ] 核對花費：Windows 實測當天，帳本約 NT$0.7（1 次產生教學＋3 題）。Gemini 沒回報思考 token，帳本可能偏低；**實際花費若明顯較高，先不要公開**

### 2. 準備 Mac
- [ ] `uname -m` 顯示 `arm64`。若是 `x86_64`（Intel），向量檢索很可能裝不起來，先停下來，改用 Windows 當主機
- [ ] 記憶體建議 8GB 以上，硬碟至少留 10GB（向量模型就約 2.2GB）
- [ ] 安裝 [uv](https://docs.astral.sh/uv/) 和 [Tailscale](https://tailscale.com/download)，並登入 Tailscale
- [ ] 終端機執行 `tailscale version` 有反應。找不到指令的話，到 Tailscale 的設定裡安裝命令列工具（CLI）

### 3. 下載程式
clone 時可能要登入 GitHub。

```bash
git clone https://github.com/DinoDitto/TableJudger.git
cd TableJudger
uv sync
mkdir -p data/games
```

- [ ] 離線測試通過（不需要金鑰、不花錢）：`uv run python tests/test_public.py`

### 4. 搬示範遊戲
- [ ] 把 Windows 專案裡的 `data\games\f6f2531fa370` 整個資料夾（約 4MB）用隨身碟等方式放到 Mac 的 `data/games/`

**只搬這一個資料夾，不要搬整個 `data`**，裡面有私人錄音和逐字稿。

- [ ] `uv run python -m app.cli list` 只列出「爆炸貓」

### 5. 建立 `.env`
在專案資料夾建立 `.env`，內容如下。它不會進 git。

```
TJ_PROVIDER=gemini
TJ_PUBLIC=1
TJ_TRIAL_API_KEY=你的試用金鑰
```

不用填 `GEMINI_API_KEY`，公開模式不會拿它給訪客用。

### 6. 啟動
```bash
bash deploy/install-mac.sh
curl -s http://127.0.0.1:8000/api/access
```

- [ ] 第二行的結果含 `"public":true`。**沒看到就不要做第 7 步**
- [ ] `curl` 連不上的話，等一下再試，並看紀錄檔：`tail -n 50 ~/Library/Logs/tablejudger.log`

第一次使用會下載約 2.2GB 的向量模型，第一題會等比較久。

### 7. 公開
```bash
tailscale funnel --bg 8000
```

- [ ] 第一次照畫面指示開啟 Funnel，拿到 `https://….ts.net` 網址。先不要分享出去

### 8. 上線檢查（分享網址前）
手機**關掉 Wi-Fi，用行動網路**開網址：

- [ ] 問一題，答案逐字出現、有出處，剩餘次數減 1
- [ ] 按住提問，麥克風可以用
- [ ] 填自己的 Gemini 金鑰後能提問，且試用次數不減少
- [ ] 示範遊戲沒有上傳、刪除的按鈕

確認每個 IP 的限制有效（會花掉 2 次試用）。接著在 Mac 上假造來源 IP 問兩題，把網址換成你的：

```bash
URL=https://你的網址.ts.net
for ip in 1.1.1.1 2.2.2.2; do
  curl -s "$URL/api/chat" -H 'Content-Type: application/json' -H "X-Forwarded-For: $ip" \
    -d '{"game_id":"f6f2531fa370","question":"攻擊卡可以疊加嗎"}' | tail -n 3
done
sqlite3 data/usage.db "SELECT id, substr(ip,1,8), substr(visitor,1,6), kind, round(twd,3) FROM usage ORDER BY id DESC LIMIT 6"
```

- [ ] 最新兩筆的第二欄（IP 代號）**相同**：假造的 IP 沒有被採用
- [ ] 它們和手機行動網路那筆的代號**不同**：程式分得出不同訪客。若全部相同，代表程式把所有人當成同一個 IP，全站每天只能用 20 次，要先修
- [ ] `uv run python -m app.cli usage` 的金額和 AI Studio 差不多（Google 端可能會延遲）

### 9. 保持上線
- [ ] 「系統設定」關閉自動睡眠
- [ ] 重開 Mac 並登入，確認網址自動恢復。有開 FileVault 的話，每次重開都要手動登入

## 日常操作

| 要做的事 | 指令 |
|---|---|
| 看試用花了多少 | `uv run python -m app.cli usage` |
| **緊急關閉網站** | `tailscale funnel --https=443 off` |
| 只停試用、不關網站 | 到 AI Studio 停用試用金鑰 |
| 更新程式或改 `.env` 後重啟 | `git pull && uv sync && bash deploy/install-mac.sh` |
| 移除自動啟動 | `bash deploy/install-mac.sh --remove` |

## 要記得的事

- 預設上限：每個瀏覽器共 5 次、每個 IP 每天 20 次、全站每天 NT$15、累計 NT$80。要改就在 `.env` 設定，變數名稱見 README「公開試用部署」。
- **2027-01-01 起 Gemini 漲價成兩倍**，程式會自動換新單價，同樣的錢能問的題數約減半。
- 累計花費記在 `data/usage.db`。刪掉它，NT$80 的累計上限就會從零重算。
- 規則書是市售遊戲的重製版，公開展示有著作權風險，不建議大範圍宣傳。

## 全部做完後

告訴 Claude「Mac 做完了，把交接文件 ignore」，或自己執行：

```bash
echo '/HANDOFF_MAC.md' >> .gitignore
git rm --cached HANDOFF_MAC.md
git add .gitignore
git commit -m "交接完成，HANDOFF_MAC.md 不再追蹤"
git push
```

執行的這台會保留檔案；另一台 `git pull` 後，檔案會被刪除。舊的 commit 裡仍看得到內容。
