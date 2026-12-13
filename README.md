# TableJudger：你的桌遊規則裁判與教學夥伴

上傳一款桌遊的規則書（PDF 或拍照／截圖），再加上一段有人講解規則的錄音（選填），TableJudger 會：

- **5 分鐘教學**：整理成五個步驟（目標 → 準備 → 回合流程 → 重要細節 → 勝利條件）。每一步有大字重點和口語講稿，並附上錄音裡老師最好懂的講法。有「上一步／重聽／聽不懂／下一步」，按「聽不懂」會換個比喻再講一次。
- **對局裁判**：按住按鈕用語音提問，AI 先查規則書再判定。回答固定是「判定／信心／規則重點／解釋／建議」，每個依據都標出處（規則書頁碼、家規編號、錄音時間點），點出處可以看原文，或從那個時間點播放老師的原音。
- **判錯了 → 家規**：覺得判錯就按「判錯了」，可以要求重新查證，或把正確玩法存成家規。規則書沒寫到的情況可以存成「本桌約定」。家規是最高法律，之後的判定都以家規優先；家規可以停用、刪除、匯出。
- **對局常見問題**：從錄音中玩家真的問過、吵過的地方，整理出開打後最常問的問題，點一下就能問裁判。老師講得和規則書不一樣的地方，會另外列出提醒。
- **上一步紀錄**：記下每個人的動作，可以問「我的上一步有做錯嗎？」。

原則是**人決定，AI 給依據**：每個回答都附出處，規則書沒寫就直接說沒寫，不拿網路說法來補。

> 期末專題：智慧人機互動 第 73 組（提案書見專案根目錄 PDF）。

---

## 安裝

需要 [uv](https://docs.astral.sh/uv/) 和 Python 3.12（uv 會自動安裝）。

```bash
uv sync                 # 一般安裝
uv sync --extra gpu     # 有 NVIDIA 顯卡：加裝 CUDA 函式庫，錄音轉文字快幾十倍
```

第一次使用時會自動下載兩個本機模型（之後就不用網路）：

| 模型 | 用途 | 大小 |
|---|---|---|
| `BAAI/bge-m3` | 規則書向量檢索（中文） | 約 2.2 GB |
| `faster-whisper large-v3` | 教學錄音轉逐字稿 | 約 3 GB |

伺服器啟動後，向量模型會在背景先載入（只用 CPU 時約半分鐘），載完之後提問就不用再等它。

### 雲端模型：Gemini 或 Claude

裁判、教學、聽不懂、圖片辨識這四個功能會呼叫雲端模型，可以選 **Gemini**（預設）或 **Claude**，其他部分都在本機執行。先把 `.env.example` 複製成 `.env`：

**Gemini**：到 [Google AI Studio](https://aistudio.google.com/apikey) 建立 API 金鑰，填進 `.env` 的 `GEMINI_API_KEY`。預設模型是 `gemini-3.8-flash`。想換模型（例如 Gemini 4 系列），先列出你的金鑰能用的模型，再在 `.env` 設定 `TJ_MODEL`：

```bash
uv run python -m app.cli models
```

**Claude**：在 `.env` 設定 `TJ_PROVIDER=claude`，再用瀏覽器登入 `ant auth login`（或填入 `ANTHROPIC_API_KEY`）。

沒有設定 `TJ_PROVIDER` 時，有 Gemini 金鑰（而且沒有 Claude 金鑰）就用 Gemini。目前用哪個模型，可以在網頁「規則書」頁下方的系統狀態看到。

| | Gemini | Claude |
|---|---|---|
| 出處 | 模型在句尾標出處編號，後端換成出處標籤，並從段落中挑出最相近的句子當原文 | API 原生引用，逐句對應原文 |
| 被安全機制拒答時 | 顯示錯誤 | 自動改用備援模型 |
| 免費額度 | 有（有每分鐘、每天的上限） | 無 |

> **隱私**：Gemini 的免費方案，Google 可能會用送出的內容改進產品。裁判與教學會送出規則書文字與教學錄音的**逐字稿片段**；錄音含私人對話的話，請改用付費方案，或先確認逐字稿內容。

## 啟動

```bash
uv run main.py                    # http://localhost:8000
uv run main.py --host 0.0.0.0     # 讓同一個 Wi-Fi 的手機連進來
uv run main.py --ssl              # HTTPS（手機要用麥克風必須是 HTTPS）
```

**手機語音提問需要 HTTPS**：瀏覽器只在安全連線下開放麥克風。可以用 [mkcert](https://github.com/FiloSottile/mkcert) 產生憑證放到 `certs/cert.pem`、`certs/key.pem` 再加 `--ssl`，或用 ngrok、Cloudflare Tunnel 這類通道服務。電腦上用 `localhost` 開不需要 HTTPS。語音辨識與朗讀使用瀏覽器內建的 Web Speech API，建議用 Chrome。

## Demo：爆炸貓

1. 首頁「新增遊戲」：名稱填「爆炸貓」，規則書選 `rule_book/爆炸貓規則說明書.pdf`，教學錄音選 `references/` 裡的兩個 m4a。
2. 等待讀取。規則書是拍照的圖片頁，會交給雲端模型辨識文字；兩段錄音（共約 70 分鐘）在本機轉成逐字稿，有 NVIDIA 顯卡約數分鐘，只用 CPU 會要一個小時以上。
3. 「教學」頁跑完五個步驟，試試「聽不懂」，展開下方的「對局常見問題」。
4. 「裁判」頁按住按鈕問：「休想卡可以擋拆除卡嗎？」，再點回答裡紫色的「錄音」出處聽老師原音。
5. 按「判錯了」→ 存成家規（例如錄音裡大家討論過的「休想可以擋拆除」），再問一次同樣的問題，判定會改成依家規。

想先把錄音轉好，可以事先執行（結果會快取，網頁上傳同一個檔案時直接沿用）：

```bash
uv run python -m app.cli transcribe references/講解與規則.m4a references/講解與規則2.m4a
```

## 支援的檔案

| 類型 | 格式 | 怎麼處理 |
|---|---|---|
| 規則書 | PDF | 有文字層的頁面直接讀取；掃描或拍照的頁面交給雲端模型辨識文字（結果會快取） |
| 規則書截圖／照片 | JPG、PNG、WebP… | 依檔名排序合併成一份 PDF，再用同樣方式辨識 |
| 教學錄音 | m4a、mp3、wav、ogg、flac… | 本機 Whisper 轉成附時間戳的繁體中文逐字稿，**音檔不會上傳到雲端** |

至少要有一份規則書；錄音是補充用的。規則一律以規則書為準，錄音只用來學「怎麼講比較好懂」和「大家常卡在哪裡」。錄音裡的說法如果和規則書衝突，會以規則書為準並提醒；只有錄音提到、規則書沒寫的，信心最多標「中」。

## 架構

```
瀏覽器（static/：純 HTML/CSS/JS，手機優先、大字高對比）
  │  Web Speech API：按住說話 → 文字；回答 → 朗讀
  ▼
FastAPI（app/main.py）
  ├─ ingest.py      PDF 解析、標題偵測、切段；圖片頁 → 雲端模型辨識
  ├─ transcribe.py  教學錄音 → faster-whisper 逐字稿（GPU/CPU 自動選擇）
  ├─ retrieval.py   BM25（jieba 斷詞）+ bge-m3 向量，RRF 融合排序
  ├─ llm.py         依 TJ_PROVIDER 選擇後端：裁判（工具呼叫 search_rules + 出處）、教學（結構化輸出）、聽不懂、圖片辨識
  │   ├─ llm_gemini.py  Gemini：出處編號【S1】→ 出處標籤
  │   ├─ llm_claude.py  Claude：原生引用、備援模型
  │   └─ llm_common.py  兩邊共用：送給模型的內容、出處格式
  ├─ prompts.py     所有提示詞與教學 JSON 格式
  ├─ jobs.py        背景工作：建立索引 → 產生教學
  └─ store.py       data/games/<id>/：檔案、索引、教學、家規、回饋
```

裁判流程：每個問題都會附上目前啟用的家規與對局紀錄。模型自己決定要用哪些關鍵字查 `search_rules`（可以查好幾次；要查好幾件事時同一輪一起查，少等幾趟），查到的規則書段落、錄音段落、家規都附上出處傳回，前端把出處變成可點的標籤。Claude 用 `search_result` 讓 API 產生逐句引用；Gemini 則是每個段落標上編號 [S1]，模型在句尾寫【S1】，後端在串流中把記號換成出處。

| 提案項目 | 優先級 | 對應 |
|---|---|---|
| 上傳規則書、解析、附出處的問答 | P0 | PDF／截圖上傳、RAG、裁判頁 |
| 5 分鐘教學模式 | P0 | 教學頁（含聽不懂、重聽） |
| 一鍵糾正「判錯了」、家規 | P0 | 判錯了 → 重新查證／存家規；家規頁 |
| 語音提問與朗讀 | P1 | 按住提問、朗讀開關 |
| 局面輸入、上一步紀錄 | P1 | 頂部「設定玩家與對局紀錄」、記錄這一步 |
| 家規匯出 | P2 | 家規頁「匯出家規」 |
| 拍照辨識 | P2 | 規則書照片／截圖辨識（桌面局面辨識尚未實作） |
| 教學錄音歸納（額外） | — | 老師講法、對局常見問題、錄音更正、出處可播放原音 |

## 其他指令

```bash
uv run python -m app.cli list                       # 列出遊戲
uv run python -m app.cli search <game_id> "攻擊卡"   # 不經過 AI，直接看檢索結果
uv run python -m app.cli tutorial <game_id>         # 重新產生教學
uv run python -m app.cli models                      # 列出你的金鑰能用的模型
uv run python tests/test_gemini_mock.py             # Gemini 後端離線測試（不需要 API 金鑰）
uv run python tests/test_judge_mock.py              # Claude 後端離線測試（不需要 API 金鑰）
```

網頁「規則書」頁也有檢索測試，可以檢查 RAG 找到哪些段落。

## 設定

都寫在 `.env`，全部選填，說明見 `.env.example`：

| 變數 | 預設 | 說明 |
|---|---|---|
| `TJ_PROVIDER` | 自動 | `gemini` 或 `claude` |
| `TJ_MODEL` | `gemini-3.8-flash` / `claude-opus-5-5` | 模型名稱 |
| `TJ_EFFORT_JUDGE` / `_TUTORIAL` / `_EXPLAIN` / `_OCR` | medium / medium / low / low | 思考深度，越高越準但越慢越貴；Gemini 對應 thinking_level（xhigh、max 視為 high；設成 `off` 交給模型預設） |
| `TJ_EMBED_MODEL` | `BAAI/bge-m3` | 向量模型；`TJ_USE_EMBEDDINGS=0` 只用關鍵字檢索 |
| `TJ_WHISPER_MODEL` / `TJ_WHISPER_DEVICE` | `large-v3` / `auto` | 錄音轉文字模型與裝置 |
| `TJ_DATA_DIR` | `./data` | 資料位置 |

## 注意事項

- 只處理使用者自行上傳的規則書與錄音；資料都存在本機 `data/`。送到雲端模型的只有規則書文字、截圖頁面、教學錄音的逐字稿片段與問題，音檔本身不會上傳。
- 語音轉文字有同音錯字（例如「洗混卡」被聽成「洗魂卡」）。系統會以規則書的名稱為準，逐字稿頁面也會標示「可能有錯字」。
- 回答標「信心：低」時，請先看出處原文再決定。AI 只提供依據，最後由玩家決定。
