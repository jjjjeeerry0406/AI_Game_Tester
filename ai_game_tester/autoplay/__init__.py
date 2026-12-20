"""即時遊戲自動駕駛（MOBA 類）：兩層架構。

- 本機高頻層（這個套件）：每秒判斷多次畫面——自己血量、敵我血條、塔的警告、小地圖位置、
  技能是否冷卻——並立刻操作走位、普攻、放技能、撤退、回城。
- 指揮層（Claude）：每隔幾秒讀 state.json、寫 ctl.json 下戰術（模式、路線、積極度）。

模組：
  layout.py  各遊戲的畫面配置（按鈕、血條、小地圖位置；以比例表示，任何解析度都能用）
  vision.py  純畫面判讀（numpy 陣列進、數值出），可用合成圖做單元測試
  pilot.py   決策與操作（注入 capture / 觸控介面，可用假裝置測試）
  __main__   命令列：python -m ai_game_tester.autoplay --index 2 --game aov --lane bottom
"""
