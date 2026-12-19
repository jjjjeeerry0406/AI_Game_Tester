# 遊戲攻略 Prompt（playbooks）

每款遊戲一份 Markdown 檔，是給 AI 用的系統提示。內容包括安全規則、畫面座標、操作方式、規則、策略和輸出格式。
攻略會隨實戰持續更新，任何多模態 AI 讀完都能馬上開始玩，不需要重新摸索。

| 檔案 | 遊戲 |
|---|---|
| [clash_royale.md](clash_royale.md) | 皇室戰爭（Clash Royale），只打訓練營人機 |

## 部署到其他 AI：最快上手的方法

1. **輸出完整 prompt。** 這一步會把攻略加上本機知識庫學到的筆記：

   ```bash
   python -m ai_game_tester.playbook export clash_royale --out prompt.md
   ```

2. **把 prompt.md 當系統提示**（system prompt，或叫 instructions）。不要當成一般聊天訊息貼進去，否則長對話後會被擠出記憶。
3. **每一步給一張截圖。** 附上實際解析度，例如「1080x2400」，AI 才能換算座標。
4. **要求它只回攻略第 8 節的 JSON。** 你的程式解析 `action` 後再執行：
   - `drag`：從手牌格拖到 `to`，在落點停 0.15～0.2 秒再放開；
   - `tap`：點一下；
   - `wait`：等 1～2 秒再截圖。
5. **把它回傳的 `learned` 寫回攻略**，下一個 AI 就能直接用：

   ```bash
   python -m ai_game_tester.playbook add clash_royale "新發現的內容"
   ```

### 省錢的做法

- 攻略內容不會一直變，放在系統提示開頭就能吃到 prompt caching（Claude、GPT、Gemini 都支援），重複的部分費用大幅降低。
- 不必每一步都問 AI。本工具的作法是分兩層：
  - 即時的出牌決策交給本機規則（`ai_game_tester/autoplay/clash.py`），不花 token；
  - AI 只負責看不懂的畫面、檢討戰局、更新策略。
- 截圖可以縮到寬 540 左右，座標照樣用 1080×2400 基準回答。

## 攻略怎麼持續更新

| 時機 | 誰更新 | 寫到哪裡 |
|---|---|---|
| 每批自動對戰打完 | `autoplay/clash.py` 自動寫入 | 「戰績紀錄」表 |
| 實戰發現新情況（新畫面、新互動、bug、策略修正） | AI 或人用 `playbook add` | 「實戰發現」 |
| 策略大改（新版本） | 人或 AI 直接編輯第 7 節，並在「實戰發現」記一筆原因 | 第 7 節 |

「實戰發現」跟通用策略衝突時，以實戰發現為準。重複的內容會自動略過。

## 新增一款遊戲

複製 `clash_royale.md` 改寫，保留 `<!-- AUTO:FINDINGS:START -->`、`<!-- AUTO:RESULTS:START -->` 這兩組標記。
再到 `ai_game_tester/playbook.py` 的 `PACKAGES` 加上「檔名 → 套件名稱」，export 時才會帶入知識庫筆記。

攻略裡**不要放遊戲美術、截圖或個人資料**。這個資料夾會公開在 GitHub 上。
