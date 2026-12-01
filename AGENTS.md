# IR HW5 工作界線

- 此專案為獨立的 Reuters 倒排索引作業，使用自己的 .venv\Scripts\python.exe；不匯入 HW4/HW3/HW2，不依賴它們的環境或活動資料，也不修改原專案。
- 資料及前處理沿用來源須保留 SHA256 與 provenance；topics、日期、文件 ID 不加入文字。
- 本作業索引完整 Reuters 21,578 篇，為布林檢索，不進行模型擬合。不得將原 HW4 train-only 詞表當作完整語料詞表。
- 新索引與評估另建 run，拒絕覆寫。網站只在明確按下「開始建置索引」時啟動本機背景程序，不自動下載。
- BSBI 真正排序 termID/docID；SPIMI 直接建 dictionary/postings；皆須容量落盤、有限 fan-in 多輪合併，查詢結果與獨立參考一致。
- capacity 為 pair/posting 條目上限，並非作業系統硬記憶體限制；實測 RSS、全域詞典及單詞合併 buffer 的限制須揭露。
- 修改索引/查詢後執行 scripts/test_hw5.ps1 與 scripts/verify_hw5.py。來源、資料或成品指紋不符須拒絕使用。
- 結構探索先查 graph project/generation，Tier 2；每個依據檔查 coverage，新碼或缺口直接讀原碼。data/artifacts/reports 刻意不進 graph。
