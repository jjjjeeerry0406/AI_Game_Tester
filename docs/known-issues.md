# 已知問題

開發與實測時遇到、尚未完全解決的問題。已修正的項目留著，方便遇到類似狀況時參考。

最後更新：2026-12-16

## 尚未解決

### 1. MuMu 重開後，「安裝遊戲」打開的是 MuMu 自己的應用中心，不是 Google Play

- 現象：`market://details?id=<套件>` 在某些情況（實例重開後）會被 MuMu 的應用中心接走，畫面顯示 MuMu 的推薦遊戲，找不到要裝的遊戲。
- 位置：[ai_game_tester/session.py](../ai_game_tester/session.py) 的安裝流程呼叫 `open_uri("market://…")`。
- 暫時做法：手動指定 Play 商店開啟：
  `am start -a android.intent.action.VIEW -p com.android.vending -d "https://play.google.com/store/apps/details?id=<套件>"`
- 建議修正：安裝流程改用上面這個指令（明確指定 `com.android.vending`）。

### 2. 即時對戰遊戲（MOBA）來不及反應

- 現象：Claude 每一步要截圖、判斷、再送出操作，一步約數秒到十幾秒。有引導的新手教學可以完成（傳說對決教學已實測勝利），但即時的電腦對戰會跟不上。
- ~~adb 的 `input` 只能單指~~：已改用 MuMu 內建介面（`ai_game_tester/nemu.py`），截圖約 5～15 ms、觸控約 10 ms，支援多指；背景滑動（按住搖桿）時可以同時點擊。
- 仍待解決：瓶頸是 Claude 每一步的思考時間（數秒）。方向是分兩層——Claude 低頻（每幾秒）下戰術指令，本機控制器高頻（每秒 10～30 次）讀血條／小地圖並執行走位與連招。

### 3. 沒有 Claude API 憑證時，Claude 操控模式無法使用

- 現象：沒有 `ant auth login` 或 `ANTHROPIC_API_KEY` 時，`ai`／`hybrid` 模式會自動退回隨機壓測，知識庫只會由人工或其他方式寫入。
- 處理：執行 `ant auth login`（或設定 `ANTHROPIC_API_KEY`）後再測。

### 4. Shattered Pixel Dungeon 在低階規格反覆原生閃退（待跨規格確認）

- 現象：低階機規格（GPU low）10 分鐘隨機測試中閃退 5 次，皆為 `SIGSEGV (SEGV_ACCERR)`，發生在 GLThread 繪製文字時。
- 堆疊：`libEGL_kona.so (glUtilsPackPointerData)` → `libGLESv2_enc_ext.so (GL2Encoder::syncVertexAttributes)` → `com.watabou.noosa.RenderedText.draw`。
- 判斷：崩潰位置在模擬器的 OpenGL 轉譯層，較可能是模擬器相容性問題，不一定是遊戲 bug。
- 待辦：在中階／高階 GPU 規格重跑，最後用實機確認。

### 5. 執行中的控制台不會自動載入新程式碼

- 現象：程式更新（例如新增遊戲預設）後，正在執行的控制台仍是舊版，需重開才看得到。
- 注意：控制台把 MuMu 視窗嵌在自己裡面；直接結束控制台的行程會讓被嵌入的模擬器視窗一起消失（模擬器仍在跑但沒有畫面），要重開該實例才會恢復。應從控制台正常關閉。

### 6. 原生閃退偵測的修正尚未在實際測試中驗證

- 已修正 libc 的 `Fatal signal` 行只留行程名稱最後 15 字而漏抓的問題，並改為附上 tombstone 堆疊（commit d2d0551）。
- 單元測試與 tombstone 讀取指令都已驗證，但還沒有在一次真正會閃退的測試中確認整個流程。

### 7. 傳說對決的帳號與防外掛風險

- 目前用訪客帳號。訪客帳號綁在這台模擬器上，清除遊戲資料或刪除實例後就無法找回。
- 遊戲有防外掛偵測，而測試用實例開了 root、用 adb 注入操作；自動操作也可能違反遊戲的使用條款。請只用不在意的帳號。

## 已處理（保留紀錄）

### 套用旗艦規格把 C 槽塞滿

- 經過：mumu-2 以旗艦規格（12 GB 記憶體）重開時，Windows 為了預留記憶體把 `C:\pagefile.sys` 擴大到 26 GB，C 槽剩 0 MB。
- 後果：mumu-2 開不了機；它的設定檔 `.nemu` 被寫成 0 位元組；`MuMuManager` 指令全部卡住。
- 處理：
  - 強制結束 mumu-2 的模擬器行程，從 `.nemu-prev` 還原設定，改回低階規格。
  - 把 mumu-2 的虛擬機資料夾搬到 `D:\AGT-VMs\`，原位置用目錄連結（junction）指過去，C 槽回到 40 GB 以上可用。
- 預防：`profiles.check_host_resources()` 會在重開實例套用規格前，檢查可認可記憶體與系統磁碟空間，不夠就拒絕（commit ad5c4cd）。

### 隨機測試的誤報

- 黑底遊戲畫面被判為「畫面全黑」→ 改為 99.5% 像素為黑且沒有亮點才算。
- 隨機點擊跳到 Play 商店後被判為「畫面對操作沒有反應」→ 只在遊戲位於前景時判斷畫面，並把遊戲拉回前景。
- 第一次 Roblox 測試的誤報（Warning 等級的 log、刻意斷網造成的斷線、切背景後的假凍結）→ 已修正（commit f64c4e5）。

### commit 訊息誤植

- commit d2d0551 的訊息誤用了前一個 commit 的內容；實際內容是偵測器修正。更正說明見 commit 9048a73。
