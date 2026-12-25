# TableJudger：你的桌遊規則裁判與教學夥伴

<p align="center">
  <a href="https://tablejudger.tailaba68e.ts.net"><img src="docs/try-online.svg" width="440" alt="立即線上試玩 TableJudger"></a>
</p>
<p align="center">
  <b><a href="https://tablejudger.tailaba68e.ts.net">tablejudger.tailaba68e.ts.net</a></b><br>
  示範遊戲「爆炸貓」，每人免費 5 次（提問和「聽不懂」合計）；填入自己的 Gemini 金鑰可以繼續用，也能上傳自己的規則書。<br>
  <sub>試用版不含教學錄音。全站的試用額度有限，用完後請改填自己的金鑰。</sub>
</p>

上傳一款桌遊的規則書（PDF 或拍照／截圖），再加上一段有人講解規則的錄音（選填），TableJudger 會：

- **5 分鐘教學**：整理成五個步驟（目標 → 準備 → 回合流程 → 重要細節 → 勝利條件）。每一步有大字重點和口語講稿，並附上錄音裡老師最好懂的講法。有「上一步／重聽／聽不懂／下一步」，按「聽不懂」會換個比喻再講一次。
- **對局裁判**：按住按鈕用語音提問，AI 先查規則書再判定。回答固定是「判定／信心／規則重點／解釋／建議」，每個依據都標出處（規則書頁碼、家規編號、錄音時間點），點出處可以看原文，或從那個時間點播放老師的原音。
- **判錯了 → 家規**：覺得判錯就按「判錯了」，可以要求重新查證，或把正確玩法存成家規。規則書沒寫到的情況可以存成「本桌約定」。家規是最高法律，之後的判定都以家規優先；家規可以停用、刪除、匯出。
- **對局常見問題**：從錄音中玩家真的問過、吵過的地方，整理出開打後最常問的問題，點一下就能問裁判。老師講得和規則書不一樣的地方，會另外列出提醒。
- **上一步紀錄**：記下每個人的動作，可以問「我的上一步有做錯嗎？」。

原則是**人決定，AI 給依據**：每個回答都附出處，規則書沒寫就直接說沒寫，不拿網路說法來補。

<p align="center">
  <img src="docs/screenshots/03-teach.jpg" width="250" alt="5 分鐘教學">
  <img src="docs/screenshots/07-verdict.jpg" width="250" alt="裁判的判定卡">
  <img src="docs/screenshots/09-transcript.jpg" width="250" alt="從出處播放教學錄音">
</p>
<p align="center"><sub>5 分鐘教學 · 裁判判定 · 從出處聽老師原音（完整操作見<a href="#操作說明">操作說明</a>）</sub></p>
<p align="center">▶ <a href="https://youtu.be/rPDuJLvfpwk"><b>觀看介紹影片（YouTube）</b></a>：功能介紹與實機 Demo</p>

> 期末專題：智慧人機互動 第 73 組。

---

## 快速開始

### 1. 安裝

需要 [uv](https://docs.astral.sh/uv/) 和 Python 3.12（uv 會自動安裝）。

```bash
uv sync                 # 一般安裝
uv sync --extra gpu     # 有 NVIDIA 顯卡：加裝 CUDA 函式庫，錄音轉文字快很多
```

第一次用到時會自動下載這兩個本機模型，之後不用再下載（沒有上傳錄音就不會下載第二個）：

| 模型 | 用途 | 大小 |
|---|---|---|
| `BAAI/bge-m3` | 規則書向量檢索（中文） | 約 2.2 GB |
| `faster-whisper large-v3` | 教學錄音轉逐字稿 | 約 3 GB |

### 2. 設定雲端模型：Gemini 或 Claude

裁判、教學、聽不懂、圖片辨識這四個功能會呼叫雲端模型，可以選 **Gemini**（`.env.example` 的預設）或 **Claude**。檢索和錄音轉文字在本機執行；語音提問由瀏覽器辨識（見「隱私與注意事項」）。先把 `.env.example` 複製成 `.env`，金鑰填在 `.env`（這個檔案不會進版本庫）：

```bash
copy .env.example .env    # Windows 命令提示字元
cp .env.example .env      # macOS、Linux
```

**Gemini**：到 [Google AI Studio](https://aistudio.google.com/apikey) 建立 API 金鑰，填進 `.env` 的 `GEMINI_API_KEY`。預設模型是 `gemini-3.8-flash`。想換模型（例如 Gemini 4 系列），先列出你的金鑰能用的模型，再在 `.env` 設定 `TJ_MODEL`：

```bash
uv run python -m app.cli models
```

**Claude**：在 `.env` 設定 `TJ_PROVIDER=claude`，再用瀏覽器登入 `ant auth login`（或填入 `ANTHROPIC_API_KEY`）。

沒有設定 `TJ_PROVIDER` 時，有 Gemini 金鑰（而且沒有 Claude 金鑰）就用 Gemini，其他情況用 Claude。目前用哪個模型，可以在網頁「規則書」頁下方的系統狀態看到。

| | Gemini | Claude |
|---|---|---|
| 出處 | 模型在句尾標出處編號，後端換成出處標籤，並從段落中挑出最相近的句子當原文 | API 原生引用，逐句對應原文 |
| 被安全機制拒答時 | 顯示錯誤 | 自動改用備援模型 |
| 免費額度 | 有（有每分鐘、每天的上限） | 無 |

> **免費額度很快用完**：2026 年 12 月實測，`gemini-3.8-flash` 的免費方案每天只能呼叫 20 次，裁判每題要 2～3 次，大約問 7～10 題就用完，太平洋時間午夜（台灣下午 4 點）才重置。展示前請先確認額度，或改用付費方案。

> **隱私**：Gemini 的免費方案，Google 可能會用送出的內容改進產品。產生教學時會送出規則書全文和**完整的**教學錄音逐字稿；裁判只送出查到的段落。錄音含私人對話的話，請改用付費方案，或先確認逐字稿內容。

### 3. 啟動

```bash
uv run main.py                    # http://localhost:8000
uv run main.py --host 0.0.0.0     # 讓同一個 Wi-Fi 的手機連進來
uv run main.py --host 0.0.0.0 --ssl   # 手機用 HTTPS 連進來（要用麥克風必須是 HTTPS）
```

伺服器啟動後，向量模型會在背景先載入（只用 CPU 時約半分鐘），載完之後提問就不用再等它。

**手機語音提問需要 HTTPS**：瀏覽器只在安全連線下開放麥克風。可以用 [mkcert](https://github.com/FiloSottile/mkcert) 產生憑證放到 `certs/cert.pem`、`certs/key.pem` 再加 `--host 0.0.0.0 --ssl`。用 ngrok、Cloudflare Tunnel 這類通道服務也可以，但網址會對外公開，請先照「[公開試用部署](#公開試用部署)」設定 `TJ_PUBLIC=1`。電腦上用 `localhost` 開不需要 HTTPS。語音辨識與朗讀使用瀏覽器內建的 Web Speech API，建議用 Chrome。

## 操作說明

以下是實際執行的畫面（手機、淺色主題）：遊戲是 Demo 用的爆炸貓，教學和回答都是 Gemini（`gemini-3.8-flash`）實際產生的結果。

### 1. 新增遊戲

<table>
  <tr>
    <td align="center" valign="top"><img src="docs/screenshots/01-new-game.jpg" width="240" alt="首頁的新增遊戲表單，已填好名稱並選好規則書"><br><sub>填名稱、選規則書</sub></td>
    <td align="center" valign="top"><img src="docs/screenshots/02-loading.jpg" width="240" alt="讀取規則書的進度：讀取規則書已完成，正在建立搜尋索引"><br><sub>讀取進度</sub></td>
  </tr>
</table>

1. 首頁「新增遊戲」：填遊戲名稱，選規則書（PDF 或照片、截圖，可多選），教學錄音可以不選。
2. 按「上傳並讀取規則書」，畫面會列出目前做到哪一步：讀取規則書 → 教學錄音轉文字（有錄音才有）→ 建立搜尋索引 → 產生 5 分鐘教學。
3. 建好索引就能到「裁判」頁提問，教學會在背景接著產生。

截圖裡新增的是範例規則書《星港商隊》（`scripts/make_sample_rulebook.py` 產生的虛構桌遊）。

### 2. 5 分鐘教學

<table>
  <tr>
    <td align="center" valign="top"><img src="docs/screenshots/03-teach.jpg" width="240" alt="5 分鐘教學第 2 步：遊戲準備"><br><sub>五個步驟：大字重點＋口語講稿</sub></td>
    <td align="center" valign="top"><img src="docs/screenshots/04-explain.jpg" width="240" alt="按「聽不懂」後出現的「換個說法」"><br><sub>按「聽不懂」換個說法</sub></td>
    <td align="center" valign="top"><img src="docs/screenshots/05-corrections.jpg" width="240" alt="錄音裡要注意的地方：錄音的說法和規則書不一致"><br><sub>錄音和規則書不一致時提醒</sub></td>
  </tr>
</table>

- 「上一步／下一步」走完五個步驟，「重聽」把講稿念出來；右上角的喇叭打開後，換步驟和回答完成時都會自動朗讀。
- 「聽不懂」：AI 換個更簡單的說法、打個比方再講一次，可以連按好幾次。
- 每一步下方是出處：綠色的「規則書 p.1」打開那一頁的文字，紫色有播放符號的「講解與規則 8:25」打開錄音逐字稿（見第 4 段）。
- 往下捲還有「對局常見問題」：從錄音裡大家真的問過、吵過的地方整理出來，點「問 AI 裁判」直接問。最後是「錄音裡要注意的地方」：錄音的講法和規則書不一樣時會列出來，以規則書為準。截圖中錄音說攻擊卡是「乘上去」，規則書寫的是「相加」。

### 3. 對局中問裁判

<table>
  <tr>
    <td align="center" valign="top"><img src="docs/screenshots/06-thinking.jpg" width="240" alt="裁判思考中：已查規則書、找到 6 段，正在整理判定"><br><sub>思考中：查了什麼、找到哪些段落</sub></td>
    <td align="center" valign="top"><img src="docs/screenshots/07-verdict.jpg" width="240" alt="判定卡：不行，信心高，附規則重點、解釋、建議"><br><sub>判定卡</sub></td>
    <td align="center" valign="top"><img src="docs/screenshots/08-sources.jpg" width="240" alt="判定卡下方的依據原文，以及 OK、判錯了按鈕"><br><sub>依據原文與回饋按鈕</sub></td>
  </tr>
</table>

1. 在「裁判」頁按住「按住提問」說話，放開就送出（用鍵盤操作時按住空白鍵）；也可以打字，或點上方的常見問題。
2. 裁判先查規則書。畫面只列出實際做過的步驟：查了哪些關鍵字、找到哪幾頁或錄音的哪個時間點。
3. 判定卡依序是判定、信心（高／中／低，卡片頂端的色帶跟著變色）、規則重點、解釋、建議。開始回答後，思考過程會收合成一行，點開可以再看。
4. 點句尾的出處（例如 p.2），會跳到卡片下方「依據原文」裡的那一句；引用錄音的原文下方有「聽老師原音」按鈕。
5. 沒問題就按「OK，照這樣玩」，記為正確判定；有疑問就按「判錯了」（見第 5 段）。

### 4. 查證出處：老師原音與檢索測試

<table>
  <tr>
    <td align="center" valign="top"><img src="docs/screenshots/09-transcript.jpg" width="240" alt="教學錄音逐字稿，錄音定位在 8:25 那一句"><br><sub>從出處打開逐字稿與錄音</sub></td>
    <td align="center" valign="top"><img src="docs/screenshots/10-search.jpg" width="240" alt="規則書頁的檢索測試結果，列出段落與分數"><br><sub>檢索測試</sub></td>
  </tr>
</table>

- 點錄音出處會打開逐字稿，錄音定位在引用的那一句，按播放就能聽；點任何一句就從那裡播放。逐字稿是本機語音辨識的結果，可能有錯字。
- 「規則書」頁列出上傳的檔案和錄音（按「逐字稿」可以從頭看），也可以加入新檔案、重建索引。
- 「檢索測試」不經過 AI，直接看系統會從規則書和逐字稿找到哪些段落、分數多少。判定怪怪的時候，可以用來分辨是沒查到，還是查到了但模型判錯。最下方的「系統狀態」顯示段落數、檢索方式和目前使用的模型。

### 5. 判錯了、家規與對局紀錄

<table>
  <tr>
    <td align="center" valign="top"><img src="docs/screenshots/11-house.jpg" width="240" alt="家規頁：一條啟用中的本桌約定"><br><sub>本桌家規</sub></td>
    <td align="center" valign="top"><img src="docs/screenshots/12-match.jpg" width="240" alt="對局紀錄：玩家順序與每一步的紀錄"><br><sub>對局紀錄</sub></td>
  </tr>
</table>

- 「判錯了」有兩種處理方式：寫下哪裡不對、請 AI 重新查證；或直接輸入正確的規則，存成家規。規則書沒寫到的情況，回答下方會出現「規則書沒寫？存成本桌約定」。
- 「家規」頁列出所有家規和來源（手動新增、糾正 AI、規則書沒寫），可以停用、刪除、匯出，也可以直接在這裡新增。啟用中的家規每次提問都會一起送給裁判，而且優先於規則書。截圖中的家規是錄音裡大家討論過的玩法：拆除卡也可以被休想卡取消。
- 對局紀錄：點遊戲名稱下方的「設定玩家與對局紀錄」，依座位順序填玩家，記下每個人做了什麼，按「下一位」換人，遊戲名稱下方會顯示現在輪到誰。之後問「我的上一步有做錯嗎？」，裁判會拿最近的紀錄對照規則檢查。

## Demo：爆炸貓

`rule_book/`（市售規則書）和 `references/`（含私人對話的教學錄音）不在版本庫裡，請向組員拿。手邊沒有的話，可以先產生一份虛構桌遊《星港商隊》的規則書來試，檔案會存在 `data/sample/星港商隊規則書.pdf`：

```bash
uv run python scripts/make_sample_rulebook.py
```

1. 首頁「新增遊戲」：名稱填「爆炸貓」，規則書選 `rule_book/炸彈貓規則書_重製版.pdf`，教學錄音選 `references/` 裡的兩個 m4a。
2. 等待讀取。這份規則書是沒有文字層的圖片頁，會交給雲端模型辨識文字；兩段錄音（共約 70 分鐘）在本機轉成逐字稿，有 NVIDIA 顯卡約數分鐘，只用 CPU 會要一個小時以上。
3. 「教學」頁跑完五個步驟，試試「聽不懂」，展開下方的「對局常見問題」。
4. 「裁判」頁按住按鈕問：「休想卡可以擋拆除卡嗎？」，點回答裡的出處看規則書原文。回答有引用錄音時，可以按「聽老師原音」；這一題在「教學」頁「對局常見問題」裡的錄音出處（講解與規則 23:48），就是錄音裡大家爭論這條規則的地方。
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

## 系統架構

系統分成三塊：瀏覽器裡的網頁、在自己電腦上執行的 FastAPI 伺服器，以及雲端大型語言模型。讀 PDF、錄音轉文字、檢索都在本機完成，雲端模型只負責看懂與產生文字。

### 技術架構圖

```mermaid
flowchart TB
    subgraph device["使用者裝置：手機或電腦的 Chrome"]
        ui["網頁介面<br/>HTML、CSS、JavaScript"]
        speech["Web Speech API<br/>語音提問、朗讀回答"]
        player["audio 播放器<br/>從出處播放錄音"]
        ui ~~~ speech ~~~ player
    end

    subgraph server["本機伺服器：Python 3.12、FastAPI、Uvicorn"]
        api["REST API<br/>SSE 串流回答"]
        worker["背景工作執行緒<br/>建立索引、產生教學"]
        api ~~~ worker
    end

    subgraph local["本機 AI 與文件處理"]
        pdf["PyMuPDF<br/>讀 PDF、頁面轉圖片"]
        asr["faster-whisper<br/>錄音轉逐字稿"]
        bm25["jieba 斷詞＋BM25<br/>關鍵字檢索"]
        emb["bge-m3<br/>向量檢索"]
        pdf ~~~ bm25
        asr ~~~ emb
    end

    subgraph cloud["雲端模型：TJ_PROVIDER 擇一"]
        gemini["Google Gemini<br/>預設 gemini-3.8-flash"]
        claude["Anthropic Claude<br/>預設 claude-opus-5-5"]
    end

    disk[("data/<br/>JSON、向量<br/>原始檔案")]

    device <-->|"HTTP／HTTPS"| server
    server --> local
    server <-->|"文字與圖片頁<br/>音檔不上傳"| cloud
    server <--> disk

    style cloud stroke-dasharray: 6 4
```

- **音檔不離開這台電腦**：錄音在本機轉成逐字稿，送到雲端的只有文字和規則書的圖片頁。
- **雲端模型用在四件事**：辨識圖片頁的文字、產生 5 分鐘教學、「聽不懂」時換個講法、裁判問答。兩家後端提供同樣的介面（`app/llm.py`），換模型只要改 `TJ_PROVIDER`。
- **檢索同時用關鍵字和向量**：卡牌名稱這類專有名詞靠 BM25 比對字面，換句話說的問題靠 bge-m3 找意思相近的段落，再用 RRF 合併兩邊的排名。

### 前後端架構圖

```mermaid
flowchart TB
    subgraph fe["前端 static/：不用建置的單頁網頁"]
        view["index.html、style.css<br/>shiba.js<br/>畫面、主題、吉祥物"]
        app["app.js<br/>路由、狀態、畫面<br/>呼叫 API、讀 SSE"]
        browser["瀏覽器 API<br/>Web Speech、audio<br/>localStorage"]
    end

    subgraph be["後端 app/：FastAPI"]
        main["main.py<br/>API 路由、上傳檢查<br/>裁判 session"]
        jobs["jobs.py<br/>背景工作佇列"]
        ingest["ingest.py<br/>PDF 解析、切段"]
        transcribe["transcribe.py<br/>錄音轉逐字稿"]
        models["llm.py → llm_gemini.py<br/>或 llm_claude.py<br/>裁判、教學、重講、辨識"]
        prompts["prompts.py<br/>llm_common.py<br/>提示詞、出處格式"]
        retrieval["retrieval.py<br/>BM25＋bge-m3<br/>RRF 融合"]
        store["store.py<br/>讀寫遊戲資料"]
    end

    data[("data/games/<br/>遊戲 ID/")]
    cloudapi(["Gemini API<br/>Claude API"])

    app <-->|"REST API（JSON）<br/>SSE：裁判回答、聽不懂重講"| main
    main --> jobs
    main --> models
    main --> store
    jobs --> ingest
    jobs --> transcribe
    jobs -->|"建立索引"| retrieval
    jobs -->|"圖片辨識、產生教學"| models
    models --> prompts
    models -->|"search_rules"| retrieval
    models --> cloudapi
    retrieval --> data
    store --> data
```

- **前端**是純 HTML／CSS／JavaScript，不用建置。`app.js` 依網址（`#/` 是首頁，`#/g/遊戲 ID/分頁` 是遊戲頁）切換畫面，主題、朗讀開關和對局紀錄存在瀏覽器的 localStorage。
- **裁判回答和「聽不懂」重講用 SSE 串流**，邊產生邊顯示；其他都是一般的 JSON API。
- **讀規則書、產生教學這類要跑很久的工作**，由 `jobs.py` 的背景執行緒排隊處理，前端定時查詢進度並畫出步驟。

### 裁判問答流程

```mermaid
sequenceDiagram
    autonumber
    actor P as 玩家
    participant F as 前端<br/>app.js
    participant B as 後端<br/>main.py、judge_turn
    participant R as 檢索<br/>retrieval.py
    participant C as 雲端模型<br/>Gemini／Claude

    P->>F: 按住說話<br/>語音轉成文字
    F->>B: POST /api/chat<br/>問題、對局紀錄
    Note over B: 附上啟用中的家規
    loop 每一趟，最多 TJ_MAX_TOOL_ROUNDS 趟
        B->>C: 串流請求<br/>對話紀錄、search_rules 工具
        alt 要查規則書
            C-->>B: 呼叫 search_rules<br/>可以一次好幾個
            B->>R: 每個關鍵字查一次
            R-->>B: 各回傳最相關的 6 段
            B-->>F: SSE search
            Note over B,R: 段落附上出處，下一趟送回模型
        else 開始回答
            C-->>B: 串流回答文字
            B-->>F: SSE text、cite（出處）
        end
    end
    B-->>F: SSE done
    F->>P: 顯示判定卡<br/>判定、信心、規則重點<br/>解釋、建議
```

- 模型自己決定要查什麼、查幾次；要查好幾件事時會在同一趟一起查，少等幾趟。
- 每個問題都附上目前啟用的家規與對局紀錄，家規優先於規則書。
- 出處：Claude 用 `search_result` 讓 API 產生逐句引用；Gemini 則是每個段落標上編號 [S1]，模型在句尾寫【S1】，後端在串流中把記號換成出處。

### 讀取規則書的流程

上傳後檔案先存進 `data/games/<遊戲 ID>/`，再由背景工作依序處理（就是讀取畫面上的步驟）：

1. **讀取規則書**：PyMuPDF 讀出每一頁的文字並偵測標題；沒有文字層的頁面轉成圖片，交給雲端模型辨識。辨識結果依檔案內容快取，重建索引不會重複付費。
2. **教學錄音轉文字**（有錄音才有這一步）：本機 faster-whisper 轉成附時間戳的逐字稿，再用 OpenCC 轉成台灣用字。結果依音檔內容快取。
3. **建立搜尋索引**：規則書和逐字稿切成約 500 字一段，建立 BM25 關鍵字索引和 bge-m3 向量。
4. **產生 5 分鐘教學**：把規則書全文和逐字稿交給雲端模型，依 JSON schema 產生五個步驟、對局常見問題和卡牌名稱。

### API 一覽

下表的 `…` 代表 `/api/games/{id}`。

| 功能 | 方法與路徑 | 說明 |
|---|---|---|
| 遊戲 | `GET /api/games`、`POST /api/games` | 列出遊戲；新增遊戲並上傳規則書與錄音 |
| | `GET …`、`DELETE …` | 遊戲資料與讀取進度；刪除遊戲 |
| 檔案 | `POST …/files`、`DELETE …/files/{name}`、`DELETE …/media/{name}`、`POST …/reindex` | 加入或刪除檔案，之後自動重建索引 |
| 出處 | `GET …/pages/{label}/{page}`、`GET …/media/{name}`、`GET …/media/{name}/transcript` | 規則書原文頁；播放錄音（可拖曳進度）；逐字稿 |
| 檢索測試 | `GET …/search?q=` | 不經過 AI，直接看找到哪些段落 |
| 教學 | `GET …/tutorial`、`POST …/tutorial` | 取得教學；重新產生教學 |
| | `POST …/tutorial/explain` | 「聽不懂」重講（SSE） |
| 裁判 | `POST /api/chat` | 裁判問答（SSE）；事件有 `session`、`checkpoint`、`status`、`search`、`text`、`cite`、`rollback`、`done`、`error` |
| 回饋 | `POST /api/feedback` | 記錄判對或判錯 |
| 家規 | `GET …/house_rules`、`POST …/house_rules`、`PATCH …/house_rules/{rule_id}`、`DELETE …/house_rules/{rule_id}`、`GET …/house_rules/export` | 新增、停用、刪除、匯出家規 |
| 系統 | `GET /api/health` | 目前的模型、金鑰是否設定、向量模型狀態 |
| | `GET /api/access` | 是不是公開試用版、試用還剩幾次 |

### 資料存放

所有資料都在 `data/`（不會進版本庫）：

```
data/
├─ games/<遊戲 ID>/
│  ├─ meta.json          遊戲名稱、檔案清單、讀取狀態與進度
│  ├─ files/             規則書 PDF（截圖會先合併成一份 PDF）
│  ├─ media/             教學錄音
│  ├─ ocr/               圖片頁的辨識結果快取
│  ├─ pages.json         每一頁的文字（點出處時顯示）
│  ├─ chunks.json        切好的段落
│  ├─ embeddings.npy     段落向量（embed_model.txt 記錄用哪個向量模型）
│  ├─ tutorial.json      5 分鐘教學
│  ├─ house_rules.json   家規
│  └─ feedback.jsonl     判對、判錯紀錄
├─ cache/transcripts/    錄音逐字稿快取
├─ visitors/             公開試用版：每位訪客自己的家規與回饋
└─ usage.db              公開試用版：試用額度的帳本
```

### 專案結構

```
main.py                 啟動伺服器（uv run main.py）
app/
├─ main.py              FastAPI 路由、上傳檢查、裁判 session
├─ jobs.py              背景工作：建立索引 → 產生教學
├─ ingest.py            PDF 解析、標題偵測、切段；截圖合併成 PDF
├─ transcribe.py        教學錄音 → faster-whisper 逐字稿（GPU／CPU 自動選擇）
├─ retrieval.py         BM25（jieba 斷詞）＋ bge-m3 向量，RRF 融合排序
├─ llm.py               依 TJ_PROVIDER 選擇 Gemini 或 Claude 後端
├─ llm_gemini.py        Gemini：出處編號【S1】→ 出處標籤
├─ llm_claude.py        Claude：原生引用、備援模型
├─ llm_common.py        兩邊共用：送給模型的內容、出處格式
├─ prompts.py           所有提示詞與教學 JSON 格式
├─ store.py             data/games/ 的讀寫
├─ access.py            公開試用版：訪客識別、自備金鑰、請求限制、安全標頭
├─ usage.py             公開試用版：試用額度的帳本（data/usage.db）
├─ config.py            設定（環境變數與 .env）
└─ cli.py               命令列工具
static/
├─ index.html           畫面骨架
├─ app.js               前端邏輯
├─ shiba.js             柴犬吉祥物
├─ style.css            樣式、深淺主題、動畫
└─ logo.svg 等圖示
tests/                  離線測試（不需要 API 金鑰）
scripts/                make_sample_rulebook.py：產生虛構桌遊的測試規則書
deploy/                 install-mac.sh：Mac 自動啟動
docs/                   README 的操作畫面截圖與試玩按鈕
```

## 設定

都寫在 `.env`，全部選填，說明見 `.env.example`：

| 變數 | 預設 | 說明 |
|---|---|---|
| `GEMINI_API_KEY` | 無 | Gemini 金鑰 |
| `ANTHROPIC_API_KEY` | 無 | Claude 金鑰；用 `ant auth login` 登入就不用填 |
| `TJ_PROVIDER` | 自動 | `gemini` 或 `claude` |
| `TJ_MODEL` | `gemini-3.8-flash` / `claude-opus-5-5` | 模型名稱 |
| `TJ_EFFORT_JUDGE` / `_TUTORIAL` / `_EXPLAIN` / `_OCR` | medium / medium / low / low | 思考深度，越高越準但越慢越貴；Gemini 對應 thinking_level（xhigh、max 視為 high；設成 `off` 交給模型預設） |
| `TJ_MAX_TOOL_ROUNDS` | `8` | 一個問題最多和模型來回幾趟 |
| `TJ_EMBED_MODEL` | `BAAI/bge-m3` | 向量模型；`TJ_USE_EMBEDDINGS=0` 只用關鍵字檢索 |
| `TJ_TOP_K` / `TJ_CHUNK_CHARS` | `6` / `500` | 每次查詢回傳幾段；每段大約幾個字 |
| `TJ_WHISPER_MODEL` / `TJ_WHISPER_DEVICE` | `large-v3` / `auto` | 錄音轉文字模型與裝置 |
| `TJ_DATA_DIR` | `./data` | 資料位置 |

**回答速度**：每個問題至少要和雲端模型來回兩趟（先決定查什麼，查完再回答），每趟都會先思考。想更快可以把 `TJ_EFFORT_JUDGE` 設成 `low`，但遇到複雜的規則互動可能判得差一點。

## 公開試用部署

放到網路上給別人用時，**一定要先設 `TJ_PUBLIC=1`**。沒有設的話是單機版，任何連得進來的人都能改你的資料、花你的額度。

打開後：

- 沒有金鑰的人可以試用**示範遊戲**，花 `TJ_TRIAL_API_KEY` 的額度，並受下面的上限管制。
- 填自己 Gemini 金鑰的人不受試用上限，也可以上傳規則書（只有自己看得到，14 天後自動刪除）。金鑰只在記憶體裡用，不存檔、不寫紀錄。
- 公開版只支援 Gemini，不收教學錄音。

| 變數 | 預設 | 說明 |
|---|---|---|
| `TJ_TRIAL_API_KEY` | 無 | 試用專用的金鑰，不會沿用 `GEMINI_API_KEY`；留空就不開放試用 |
| `TJ_TRIAL_PER_VISITOR` | `5` | 每個瀏覽器總共幾次（提問、聽不懂都算） |
| `TJ_TRIAL_PER_IP_DAY` | `20` | 每個 IP 每天幾次 |
| `TJ_TRIAL_DAILY_TWD` / `TJ_TRIAL_TOTAL_TWD` | `15` / `80` | 全站每天、累計最多花多少台幣 |

清掉 cookie 可以重拿次數，真正保住錢的是後兩項和 Google 端的花費上限。花費依 `app/config.py` 的單價表估算；換模型要先補上單價，否則試用會停用。

### 用 Mac 當主機（Tailscale Funnel）

需要 Apple 晶片的 Mac（`uname -m` 顯示 `arm64`），記憶體建議 8GB 以上。

1. **金鑰**：在 [Google AI Studio](https://aistudio.google.com/) 另開一個專案，建立試用金鑰，設定每月花費上限，並關閉自動儲值。
2. **示範遊戲**：在原本的電腦建立一款**沒有錄音**的遊戲，教學做好後設成示範：
   ```bash
   uv run python -m app.cli add "爆炸貓" 規則書.pdf
   uv run python -m app.cli tutorial <game_id>
   uv run python -m app.cli demo <game_id>
   ```
3. **安裝**：在 Mac 裝好 [uv](https://docs.astral.sh/uv/) 和 [Tailscale](https://tailscale.com/download)，clone 專案後執行 `uv sync`。
4. **資料**：只複製示範遊戲那一個資料夾到 Mac 的 `data/games/<game_id>/`。不要複製整個 `data/`，裡面有你自己的錄音和逐字稿。
5. **設定**：建立 `.env`：
   ```
   TJ_PROVIDER=gemini
   TJ_PUBLIC=1
   TJ_TRIAL_API_KEY=你的試用金鑰
   ```
6. **啟動**：`bash deploy/install-mac.sh`，之後登入 Mac 就會自動啟動。第一次會下載約 2.2GB 的向量模型。
7. **公開**：`tailscale funnel --bg 8000`，第一次照畫面指示開啟 Funnel，就會得到 `https://….ts.net` 的網址。
8. **保持上線**：到「系統設定」關閉自動睡眠。有開 FileVault 的話，重開機後要手動登入一次。

```bash
uv run python -m app.cli usage         # 看試用花了多少
tailscale funnel --https=443 off       # 緊急關閉網站
bash deploy/install-mac.sh --remove    # 移除自動啟動
```

只想停試用、不關網站的話，到 AI Studio 停用試用金鑰即可。

## 測試與其他指令

```bash
uv run python tests/test_gemini_mock.py               # Gemini 後端離線測試（不需要 API 金鑰）
uv run python tests/test_judge_mock.py                # Claude 後端離線測試（不需要 API 金鑰）
uv run python tests/test_public.py                    # 公開試用版的權限與額度測試（不需要 API 金鑰）
uv run python -m app.cli add "遊戲名稱" 規則書.pdf      # 不開網頁，直接匯入規則書並建立索引
uv run python -m app.cli list                         # 列出遊戲
uv run python -m app.cli search <game_id> "攻擊卡"     # 不經過 AI，直接看檢索結果
uv run python -m app.cli tutorial <game_id>           # 重新產生教學
uv run python -m app.cli models                       # 列出你的金鑰能用的模型
```

網頁「規則書」頁也有檢索測試，可以檢查 RAG 找到哪些段落。

## 提案項目對照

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

## 隱私與注意事項

- 只處理使用者自行上傳的規則書與錄音，資料都存在本機 `data/`。送到雲端模型的是：問題、規則書文字與圖片頁、錄音逐字稿（產生教學時是完整逐字稿，裁判與「聽不懂」只送相關段落）。上傳的教學錄音檔本身不會送到雲端。
- 語音提問用的是瀏覽器內建的語音辨識：在 Chrome 上，按住提問時說的話會送到 Google 的伺服器轉成文字。不想這樣的話，請改用打字提問。
- 使用線上試用版時，資料存在架設者的伺服器上，不在你的電腦；上傳的規則書 14 天後自動刪除。
- 這些不會進版本庫（見 `.gitignore`）：`.env`（金鑰）、`data/`（使用者資料）、`certs/` 與 `*.pem`（HTTPS 憑證與私鑰）、`references/` 與所有錄音檔、`rule_book/`（市售規則書）、根目錄的 PDF（課程文件）。
- 語音轉文字有同音錯字（例如「洗混卡」被聽成「洗魂卡」）。系統會以規則書的名稱為準，逐字稿頁面也會標示「可能有錯字」。
- 回答標「信心：低」時，請先看出處原文再決定。AI 只提供依據，最後由玩家決定。
