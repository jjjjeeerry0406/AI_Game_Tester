# AI Game Tester：多開模擬器 × Claude 自動壓力測試 × 效能與 Bug 紀錄

給**獨立遊戲工作室**的免費測試工具。在一台 Windows 電腦上同時開多台 MuMu 模擬器，
每台模擬不同等級的手機（低階到旗艦、平板、訊號差），讓 **Claude 看畫面操控遊戲**：
探索所有功能、反覆壓力測試，同時記錄 FPS、CPU、記憶體，自動抓閃退、ANR、凍結、記憶體洩漏，
最後產生一份可以直接交給團隊的 HTML 報告。

預設測試對象是 **Roblox**（填 Place ID 直接進到你的體驗），也可以測**你自己的 Android 遊戲**（填套件名稱）。

> 模擬器的操控方式（MuMuManager 命令列、adb、把模擬器畫面嵌進控制台）沿用自
> [air_jerry_pikmin](https://github.com/jjjjeeerry0406/air_jerry_pikmin)。

![控制台：測試分頁](docs/images/console_test.png)

## 功能

| 功能 | 說明 |
|---|---|
| 多開管理 | 新增／複製／啟動／關閉／刪除測試用的 MuMu 實例；所有模擬器畫面嵌入同一個控制台 |
| 手機規格模擬 | CPU 核心數、記憶體、解析度／DPI、GPU 等級、FPS 上限、品牌／型號（`ro.product.model`），另有網路狀況（4G／3G／訊號差）與背景 CPU 負載 |
| Claude 操控測試 | Claude 看截圖決定操作：點擊、滑動、搖桿移動、連點、輸入文字、切背景、斷網、重開遊戲；追蹤功能覆蓋率，優先測還沒測過的功能 |
| AI 學會玩遊戲 | 每款遊戲一份知識庫：Claude 把學到的操作方式、畫面、功能入口、技巧記下來，下次測試先讀，越玩越熟 |
| 多台分工 | 同時測試的模擬器共用知識庫，各自認領還沒測過的功能，不重複測同一個地方 |
| 跨規格重現 | 一台發現的問題，自動交給另一個規格的模擬器照步驟重現，判斷是「所有手機都會」還是「只有部分規格」 |
| 回歸比較 | 每次測試的效能和上次同規格的結果比較，FPS 掉、記憶體變多會標示出來 |
| 隨機壓力測試 | 不需要 Claude 也能跑：大量隨機點擊、滑動、連點、搖桿、切背景、斷網 |
| 效能紀錄 | 每秒取樣 FPS、畫格時間（P50／最大）、卡頓畫格、遊戲 CPU%、記憶體（PSS）、網路流量；摘要含平均 FPS、1% Low、P5 |
| 自動抓 Bug | 閃退（Java／原生）、ANR、被低記憶體機制終止、行程意外結束、畫面凍結、全黑、操作沒反應、FPS 持續過低、CPU 持續過高、記憶體持續成長、遊戲錯誤訊息（例如 Roblox 的 Error Code） |
| Claude 抓 Bug | 畫面上看得到的問題：UI 被切掉／重疊、貼圖錯誤、按鈕沒反應、數值不一致、無法關閉的選單等，附重現步驟 |
| 報告 | 各規格比較表（通過／需注意／不通過）、FPS／CPU／記憶體曲線、Bug 清單（截圖、log、重現步驟） |
| 完全隔離 | 測試台只看得到、只會操作自己建立的實例（名稱 `AGT-` 開頭）。同一套 MuMu 上你平常玩遊戲的實例不會被列出、連線、改設定或重開 |
| 安全機制 | Claude 被要求不購買、不改帳號設定、不騷擾其他玩家 |

![報告範例（以系統設定 App 跑 1.5 分鐘隨機壓測示範）](docs/images/report.png)

## 需求

- Windows 10／11
- [MuMu Player 12](https://www.mumuplayer.com/)（6.8 以上，Android 15）。找不到時設定環境變數 `MUMU_MANAGER` 指向 `MuMuManager.exe`
- Python 3.9 以上
- Claude 憑證（Claude 操控模式需要；純隨機壓測不需要），擇一：
  - `ant auth login`（Claude Console 帳號以瀏覽器登入，不需要另外建金鑰）
  - 或設定環境變數 `ANTHROPIC_API_KEY`

```powershell
pip install -r requirements.txt
python console.py
```

## 快速開始

1. **建立測試用模擬器**：「模擬器」分頁 →「新增實例」，會建立一台名為 `AGT-Test-N` 的新實例。
   測試一律在這些新實例上進行；你原本就有的 MuMu 實例不會出現在清單裡，也不會被動到。
2. **安裝遊戲**：選實例 →「安裝遊戲」。
   - Roblox：會打開 Play 商店頁面，在模擬器裡登入 Google 後按安裝；接著打開 Roblox 登入**測試帳號**。
   - 自己的遊戲：把 APK（可多個分割 APK）放到 `cache/apks/<套件名稱>/`，再按「安裝遊戲」。
3. **多開**：一台裝好、登入後關機 → 選它按「複製實例」，複製出來的實例已裝好遊戲。
   每台建議登入不同的測試帳號，以免同帳號互踢。
4. **選規格**：「測試」分頁選要參與的實例 →「自動分配（低→高）」或逐台指定規格。
5. **開始測試**：填 Place ID（Roblox）、選模式與時間 →「開始測試」。
   測試前會依規格改設定並重開模擬器；測試中可以在左邊看到每台的畫面，「效能」分頁有即時曲線。
6. **看結果**：「Bug」分頁可以篩選、看截圖與重現步驟；測試完成會詢問是否開啟報告。

### 測試模式

| 模式 | 說明 | 適合 |
|---|---|---|
| Claude 操控 | 每一步截圖 → Claude 決定 1～6 個操作 → 執行 | 功能探索、找 UI／邏輯 bug |
| Claude＋隨機壓測（預設） | Claude 每一步之後接 8 秒隨機壓測 | 兼顧覆蓋率與壓力 |
| 純隨機壓測 | 不呼叫 Claude | 長時間穩定性、記憶體洩漏、閃退；不花 API 費用 |

「測試重點」欄位可以告訴 Claude 要特別測什麼，例如「重點測商店購買流程與背包整理，商店請只用遊戲內免費金幣」。

### 遊戲知識庫、多台分工、跨規格重現

AI 操控模式（Claude 操控、Claude＋隨機壓測）會用到遊戲知識庫，存在 `cache/knowledge/<套件名稱>_<目標>/`：

- `knowledge.json`：程式讀寫用。
- `knowledge.md`：給人看的版本，控制台「遊戲知識庫」按鈕可以打開。

運作方式：

1. **學習**：Claude 每一步都可以記下學到的東西（操作方式、畫面、功能入口、技巧），同名的筆記會被更新。
   下一次測試同一款遊戲時，Claude 會先讀這些筆記，不用從頭摸索。
2. **分工**：每台模擬器會認領一個「這個規格測最少、且沒有別台在測」的功能，最多花 8 步，
   完成或找不到入口後換下一個。Claude 也看得到其他台正在測什麼。
3. **跨規格重現**：某台發現問題且有 Claude 的操作步驟時，會排入重現佇列。
   其他規格的模擬器優先接手，照步驟最多試 6 步，再回報「重現」或「重現不出來」。
   報告的每個問題會標示影響範圍：

   | 判斷 | 意思 |
   |---|---|
   | 所有規格都會發生 | 遊戲本身的 bug |
   | 只在部分規格發生 | 效能或相容性問題，例如只有低階機會掉幀 |
   | 其他規格重現不出來 | 偶發，或與規格有關，待觀察 |
   | 只在一種規格觀察到 | 還沒驗證 |

4. **回歸比較**：每次測試結束，都和上次同遊戲、同規格的結果比較。
   平均 FPS 降 10%、1% Low 降 20%、記憶體峰值多 15%、CPU 多 20%、卡頓多 50% 以上，會在報告中標示「變差」。

純隨機壓測不會學習或分工，但仍會累積問題的出現規格和效能紀錄。
要讓 AI 重新學起，刪掉該遊戲的知識庫資料夾即可。

### 花費

每一步送一張縮小的截圖（長邊 1024 px）加上文字狀態，控制台與報告會顯示實際累計花費。
長時間、多台測試可以把模型換成 `claude-sonnet-5-5` 或 `claude-haiku-5-5`、把思考深度調成 `low`，
或用「純隨機壓測」。

## 手機規格

| id | 名稱 | 核心 | 記憶體 | 解析度 | GPU | FPS 上限 | 機型 | 網路／負載 |
|---|---|---|---|---|---|---|---|---|
| low | 低階手機 | 2 | 2 GB | 720×1600 | low | 30 | Galaxy A05 | 4G、背景負載 1 |
| entry | 入門手機 | 4 | 3 GB | 720×1600 | low | 60 | Redmi 12C | 4G |
| mid | 中階手機 | 4 | 4 GB | 1080×2400 | middle | 60 | Galaxy A55 | |
| high | 高階手機 | 6 | 8 GB | 1080×2400 | high | 90 | Pixel 8 | |
| flagship | 旗艦手機 | 8 | 12 GB | 1440×3120 | high | 120 | Galaxy S24 Ultra | |
| tablet | 平板 | 6 | 6 GB | 1600×2560 | middle | 60 | Galaxy Tab S9 FE | |
| weaknet | 中階＋訊號差 | 4 | 4 GB | 1080×2400 | middle | 60 | Galaxy A35 | 訊號差 |

規格定義在 [ai_game_tester/profiles.py](ai_game_tester/profiles.py)，可以自行增加。

**模擬的限制（請讀）**

- 模擬器每顆核心的速度就是你電腦 CPU 的速度，無法真的變慢；低階規格靠「少核心＋背景負載」近似，
  結果會比真實低階手機樂觀。GPU 也是你的顯卡，GPU 等級只影響遊戲偵測到的型號與畫質預設。
- 網路模擬優先用 `tc netem`（延遲＋抖動＋掉包＋頻寬）。MuMu 6.8 的核心沒有 netem，
  會自動改用 iptables：只能模擬**掉包與頻寬**，**不能模擬延遲**。
- 規格模擬、網路模擬、精確的記憶體（PSS）需要 root，測試台會在**自己建立的實例**上開啟 root。
- 嚴重問題（閃退、效能不通過）請以實機複驗。

## 自動判定規則

| 問題 | 判定方式 |
|---|---|
| 閃退 | logcat `FATAL EXCEPTION`（附完整堆疊）、`Fatal signal`（原生，以 pid 或截斷後的行程名稱比對；附 tombstone 堆疊，標題寫出崩潰的函式庫與函式；崩在模擬器繪圖轉譯層時會註明可能是模擬器相容性問題） |
| ANR | logcat `ANR in <套件>` |
| 記憶體不足被殺 | lowmemorykiller／lmkd 終止遊戲行程 |
| 畫面凍結 | 遊戲曾連續輸出畫格，之後 8 秒以上沒有新畫格（切背景、重開遊戲後 10 秒內不判定） |
| 操作沒反應 | 連續 5 次操作後畫面完全沒變 |
| 全黑 | 99.5% 以上的像素是黑的、且沒有任何亮點，持續超過 12 秒（黑底選單不算） |
| （畫面判斷的前提） | 遊戲必須在前景。操作把遊戲帶到別的 App（例如商店頁）時只記錄、不判斷畫面，並把遊戲拉回前景 |
| FPS 過低 | 有畫格輸出時，連續 15 秒平均低於 20 |
| CPU 過高 | 遊戲 CPU 連續 20 秒超過 90%（全核心合計） |
| 記憶體洩漏 | 比 60～120 秒的基準多 400 MB 以上 |
| 遊戲錯誤 | 遊戲行程 log 出現錯誤字串（Roblox：Error Code、Disconnected、Kicked…）。Warning 等級的記錄、以及測試刻意斷網後 15 秒內的斷線訊息不算 |

門檻在 [ai_game_tester/config.py](ai_game_tester/config.py)。同一個問題只記一筆，並累計出現次數。

## 測試結果

```
results/<測試時間>/
  report.html                    # 報告
  mumu-2_low/
    summary.json                 # 效能摘要、覆蓋率、Claude 用量
    metrics.csv                  # 每秒效能數據
    bugs.json                    # 問題清單
    bugs/BUG-001.png、.log       # 截圖、log 片段
    steps/0001.jpg …             # Claude 每一步看到的畫面
    agent_log.jsonl              # Claude 每一步的判斷與執行的操作
    run.log
```

## 命令列（排程／CI）

```powershell
python run_test.py create                     # 新增一台測試用實例（AGT-Test-N）
python run_test.py list                       # 列出測試台的實例
python run_test.py profiles                   # 列出手機規格
python run_test.py run 2:low 3:mid 4:flagship --target 1818 --minutes 30
python run_test.py run 2 --game custom --package com.studio.mygame --mode monkey --minutes 120
python run_test.py report results/20261213-153000   # 重新產生報告
```

## 測自己的遊戲：小建議

- 在「測試重點」寫下遊戲的操作方式與想重點測的功能，Claude 探索會快很多。
  也可以在 [ai_game_tester/games.py](ai_game_tester/games.py) 為你的遊戲加一個預設（`hints`、`error_patterns`、深層連結）。
  預設還可以設定 `default_focus`（測試重點留空時 Claude 的預設任務）和 `allow_disruptive=False`（不切背景、不斷網、不重開）。
  內建範例：`--game aov`（傳說對決）只在訓練營練習、學會玩好一隻英雄，不會進入配對真人的模式，也不會購買任何東西。
- 遊戲若有自己的錯誤 log（例如 `Debug.LogError`），把關鍵字加進 `error_patterns`，就會自動記成 bug。
- 需要登入的遊戲，先在模擬器手動登入測試帳號再複製實例。

## 注意事項

- 請只測試你自己的遊戲，或你有權測試的 Roblox 體驗；建議在私人伺服器或自己的 Place 上測試，
  不要在公開伺服器對其他玩家造成干擾。使用測試帳號，並遵守各平台的服務條款。
- Claude 被要求不購買付費內容、不更改帳號設定、不登出、聊天只用中性測試文字，但仍請用沒有綁定付款方式的測試帳號。
- 截圖會送到 Claude API 判讀；未公開的遊戲內容請確認符合你們的保密規範。

## 專案結構

| 檔案 | 用途 |
|---|---|
| `console.py` | 控制台（多開、規格、測試、Bug、即時效能、日誌） |
| `run_test.py` | 命令列 |
| `ai_game_tester/mumu.py` | MuMuManager 控制；只允許操作測試台自己的實例 |
| `ai_game_tester/device.py` | adb：截圖、觸控、App 控制；測試台自己的 MuMu 實例優先走 `nemu.py` |
| `ai_game_tester/autoplay/` | 即時遊戲自動駕駛（MOBA）：畫面判讀、決策、指揮層介面 |
| `ai_game_tester/autoplay/clash.py`、`review.py` | 皇室戰爭訓練營自動對戰、賽後錄影檢討 |
| `ai_game_tester/playbook.py`、`playbooks/` | 給 AI 的遊戲攻略 prompt：戰績與檢討自動寫回、匯出成 system prompt |
| `ai_game_tester/usage.py` | Token 用量：累加、依 API 定價估算、每局寫進總帳 |
| `ai_game_tester/recorder.py` | 把模擬器畫面錄成 mp4 |
| `ai_game_tester/nemu.py` | MuMu 內建截圖／觸控介面（`external_renderer_ipc.dll`）：截圖約 5～15 ms、觸控約 10 ms、支援多指 |
| `ai_game_tester/profiles.py` | 手機規格、網路模擬、背景負載、斷網 |
| `ai_game_tester/metrics.py` | 效能取樣（SurfaceFlinger 畫格時間、/proc） |
| `ai_game_tester/monitor.py` | logcat 監看 |
| `ai_game_tester/agent.py` | Claude 測試代理（截圖 → 結構化操作） |
| `ai_game_tester/knowledge.py` | 遊戲知識庫：學習筆記、多台分工、跨規格重現、回歸比較 |
| `ai_game_tester/monkey.py`、`actions.py` | 隨機壓測、操作執行 |
| `ai_game_tester/runner.py`、`session.py` | 單台測試流程、多台平行測試 |
| `ai_game_tester/bugs.py`、`report.py` | Bug 紀錄、HTML 報告 |
| `ai_game_tester/embed.py` | 把模擬器視窗嵌入控制台 |

## 快速截圖與多指觸控（MuMu 內建介面）

測試台自己的 MuMu 實例會自動改用 MuMu 安裝目錄裡的 `external_renderer_ipc.dll` 截圖和觸控，不經過 adb：

| | MuMu 內建介面 | adb |
|---|---|---|
| 截圖（1080x2400） | 約 5～15 ms | 約 570 ms |
| 點擊 | 約 10～40 ms | 約 300 ms |
| 多指 | 支援（例如按住搖桿同時放技能） | 只能單指 |

- 只會連「測試台自己建立的實例」，第一次連線時會比對 DLL 與 adb 的畫面，確認是同一台才使用。
- 連不上或出錯會自動退回 adb，30 秒後再試。設定環境變數 `AGT_NO_NEMU=1` 可以強制全部走 adb。
- 座標以目前方向的畫面為準（橫向遊戲就用橫向座標）。
- 其他模擬器和實體手機仍然走 adb。

## 即時遊戲自動駕駛（實驗中，目前支援傳說對決、皇室戰爭）

Claude 每一步要思考幾秒，跟不上即時對戰，所以分成兩層：

- **本機高頻層**（`ai_game_tester/autoplay/`）：每秒判斷約 8 次畫面並立即操作。
  - 判讀：自己血量、敵方（紅）／我方（藍、綠）血條、塔的警告三角形、小地圖上自己的位置、技能是否冷卻、升級「+」。
  - 行動：沿路線前進、普攻與技能、被塔鎖定就後退並記住位置（沒有兵線掩護不再靠近）、殘血撤退或回城、敵方英雄貼近時邊退邊打（搖桿和攻擊同時按＝多指）。
- **指揮層**（Claude）：每隔幾秒讀 `state.json`，寫 `ctl.json` 下戰術：

```json
{"mode": "auto", "lane": "bottom", "aggression": 0.5}
```

`mode` 可以是 `auto`（沿路線自動打）、`push`（配合 `dir` 指定方向）、`hold`、`retreat`、`recall`、`stop`。

```powershell
python -m ai_game_tester.autoplay --index 2 --game aov --lane bottom --record
```

- 只能操作測試台自己的實例，而且需要 MuMu 內建介面（adb 太慢）。
- 輸出在 `results/autoplay/<時間>/`：`autoplay.log`、`state.json`、`summary.json`，加上 `--record` 時還有 `match.mp4`。
- 畫面配置在 `autoplay/layout.py`，用比例換算，不同解析度也能用；其他遊戲要另外寫一份配置。
- 請只在人機或訓練模式使用，並留意遊戲的使用條款。

## 皇室戰爭（Clash Royale）訓練營自動對戰

`ai_game_tester/autoplay/clash.py` 只打**訓練營（對電腦）**，從不按大廳的「對戰」（那是真人天梯）。

```powershell
python -m ai_game_tester.autoplay.clash --index 2 --matches 3 --label "v3.2"
```

- **看畫面**：手牌（卡牌範本比對）、聖水條、敵方部隊（紅色血條）、雙方塔血條、結算畫面。
- **出牌策略**：
  - 敵人一過河就攔截；
  - 成群小兵用箭雨，單一大隻用迷你皮卡；
  - 部隊分散放，避免被一顆法術清掉；
  - 聖水滿時巨人從國王塔後方起手，支援跟上；
  - 火球連塔帶兵一起砸；
  - 拆掉一座塔後轉打國王塔。
  - **法術不空招**：追蹤敵人移動方向，預判落地位置；落地時範圍內沒敵人就記為空招，自動調整提前量和出手門檻，參數存在 `cache/autoplay/clash_tuning.json`，下一場沿用。
  - **聖水規劃**：進攻後至少留 3 聖水防守，推進中先留支援的錢；每波防守花費不超過敵人估計值＋1，留錢反攻（敵人快打到塔時例外）。
- **每場都錄影**，打完自動做錄影檢討（`autoplay/review.py`）：
  - 量我方與對方塔血、每波敵人的防守反應時間、巨人推進有沒有打到塔、法術有沒有空招；
  - 結果寫進 `review.md`。
- **戰績和檢討自動寫回** [playbooks/clash_royale.md](playbooks/clash_royale.md)：這份是給其他 AI 用的攻略 prompt，部署方式見 [playbooks/README.md](playbooks/README.md)。

### 遊戲紀錄（訓練營，勝/平/負）

<!-- CR-RESULTS:START -->
| 日期 | 版本 | 場數 | 勝/平/負 | 比分 | 備註 |
|---|---|---|---|---|---|
| 2026-12-18 | 原型 | 1 | 0/0/1 | 0:1 | 太早出牌、聖水存不起來 |
| 2026-12-18 | v1 | 3 | 2/0/1 | 1:0、0:1、2:1 | 輸的那場 30 張裡 24 張是防守 |
| 2026-12-18 | v2 | 3 | 0/1/2 | 1:1、0:1、0:1 | 後場落點超出場地 |
| 2026-12-18 | v2.1 | 3 | 1/2/0 | 1:1、2:1、1:1 | 修正落點 |
| 2026-12-20 | v2.1 驗證 | 3 | 0/0/3 | 0:1、0:1、0:1 | 卡牌範本顏色順序錯（BGR/RGB），常認錯牌 |
| 2026-12-20 | v2.2 | 3 | 3/0/0 | 1:0、2:1、1:0 | 範本改 RGB，認牌正確率 79% → 97% |
| 2026-12-20 | v3 | 3 | 0/0/3 | 0:1、0:1、0:1 | 訓練營 AI 隨獎盃變強（對方部隊 3 級、塔 1512 血） |
| 2026-12-20 | v3.1 | 3 | 0/0/3 | 0:1、0:1、0:1 | 加入真人建議；卡牌等級落後，整場多在防守 |
| 2026-12-20 | v3.2 | 3 | 0/0/3 | 0:1、0:1、0:1 | 用金幣升級弓箭手 1→3、騎士 2→3、火槍手與迷你皮卡 3→4；巨人推進 3/9 次打到塔，對方塔最低剩 30% |
| 2026-12-21 | v3.3 | 3 | 1/0/2 | 0:1、0:1、1:0 | 加入法術預判與空招修正、聖水規劃；勝場我方塔只掉 9% |
| 2026-12-21 | v3.4 | 3 | 1/0/2 | 0:1、0:1、1:0 | 開場不推、支援也算預算、反攻放寬；防守反應 0.1～0.7 秒，反攻一次打掉對方塔 90% |
<!-- CR-RESULTS:END -->

下一版 v3.5（已寫好、尚未實戰）：對方塔剩不到 12% 時用火球補刀；對方大波快過河時不反攻。

- 完整紀錄（含每場錄影檢討）在 [playbooks/clash_royale.md](playbooks/clash_royale.md)。
- 錄影和檢討報告存在本機 `results/autoplay/clash_<時間>/`，不上傳。
- 請只在訓練營使用，並留意遊戲的使用條款。

## Token 用量紀錄

每一局結束都會在 `results/token_usage.csv` 加一列，用 Excel 打開就能比較每局的用量。

| 來源 | 何時記錄 | 怎麼算 |
|---|---|---|
| `api` | `ai`／`hybrid` 測試結束時（每台實例一列） | 加總每次 API 回應的 `usage` |
| `claude-code` | 自動駕駛結束時 | 加總這段時間 Claude Code 對話記錄檔（`~/.claude/projects/<專案>/*.jsonl`）的 `usage`，同一則回覆只算一次 |

欄位包含呼叫次數、輸入、輸出、快取讀取、快取寫入、總數，以及依 API 定價估算的美元費用。如果用 Claude 訂閱方案，實際不會照這個金額收費。各局的 `summary.json` 裡也有 `tokens` 欄位，HTML 報告標題列會顯示總數。

回頭計算某段時間 Claude Code 的用量（本地時間）：

```powershell
python -m ai_game_tester.usage --since "2026-12-17 15:08" --until "2026-12-17 15:21" --label "5v5 人機" --save
```

實測發現：在 Claude Code 裡即時指揮時，每次呼叫都要重讀整段對話，所以用量主要是**快取讀取**，而且跟對話長度成正比。一場 13 分鐘的對戰約 1,170 萬 tokens（99% 是快取讀取），依 API 定價約 US$3.3。要省用量，指揮層可以開新的短對話，或只讀 `state.json`、少截圖。

## 測試

```powershell
python -m unittest discover -s tests
```

## 授權

MIT License，見 [LICENSE](LICENSE)。
