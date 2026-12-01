# Reuters Index Lab - IR HW5

本專案實作基本倒排索引、Blocked Sort-Based Indexing（BSBI）與 Single-Pass In-Memory Indexing（SPIMI），並比較有限容量下的索引建置效能。作業重點為 Dictionary、Postings Lists、分塊落盤、外部合併，以及單詞與 Boolean 查詢；不包含 HW4 的 Word2Vec、詞向量投影、模型訓練或檢索品質評分。

專案位於 `C:\成大專案\IR-HW5`，有自己的資料副本、程式、實驗輸出及 `.venv`，執行時不匯入 HW4，也不讀取 HW4 的活動資料或虛擬環境。HW4 原專案保持不變；資料與前處理的來源指紋、原專案保護記錄保存於本專案報告。

## 啟動與停止

### Streamlit Community Cloud

雲端入口為 `codex/streamlit-cloud` 分支的 `cloud_app.py`，目前以 Python 3.14 執行。網站提供完整語料瀏覽、索引建置步驟、效能比較和布林查詢。效能圖表取自已驗證的本機實驗。要建立新索引，請使用本機入口 `app.py`。[開啟公開網站](https://p77151087-ir-hw5.streamlit.app/)

此分支附帶 Reuters-21578, Distribution 1.0，供資訊檢索研究與作業展示。`data/reuters-21578/README.original.txt` 保留原分發說明，資料與各實驗的 manifest 保留 SHA256 供核對。[UCI 語料來源](https://archive.ics.uci.edu/dataset/137/reuters+21578+text+categorization+collection)

### 本機版

雙擊 `start_hw5.cmd`，開啟 `http://127.0.0.1:8505`。停止時使用 `stop_hw5.cmd`。也可在專案目錄啟動前景服務：

```powershell
.\.venv\Scripts\python.exe -B -m streamlit run app.py --server.address 127.0.0.1 --server.port 8505
```

一般瀏覽只讀取已完成、來源與資料指紋相符的索引；不會自動下載資料或建置索引。只有在「索引建置」頁明確按下「開始建置索引」，才會以新 run 名稱啟動本機背景工作。既有 run 不可覆寫。

## 四個工作頁

1. **資料概況**：完整語料數、切分標籤、文字前處理、詞彙統計與新聞全文。可比較原文及斷詞結果。
2. **索引建置**：基本索引、BSBI、SPIMI 流程說明；設定文件數、block 文件上限、容量與合併 fan-in。展示 termID 對照、排序前後的 term-document pairs、局部索引及合併階段。
3. **效能比較**：實測建置時間、程序記憶體、block 數、中間檔案數與容量、最終索引大小，以及實作複雜度。比較不同 run 的條件及結果，下載報告與 CSV。
4. **查詢驗證**：單詞、AND、OR 查詢；並列 BSBI 與 SPIMI 的命中數、文件 ID 與一致性。可查單詞 postings、閱讀新聞全文，檢查固定五組查詢的驗證結果。

## 資料與前處理

採用本機完整 Reuters-21578，共 21,578 篇。保留原有 train 9,603、test 3,299、unused 8,676 的 ModApte 標籤供資料說明，但 HW5 的文件索引包含所選範圍內的所有文件，不做監督式模型擬合，也不依 topics 選擇候選。

文字使用 TITLE 加 BODY；無結構 TEXT 的回退結果已保存在解析後資料中。ID、日期與 topics 不進入索引文字。前處理沿用 HW4 的 Unicode tokenizer、NFC、casefold、撇號與連字號正規化、固定停用詞；保留 no、not、without，不做 stemming。文件與查詢使用同一前處理。Boolean postings 記錄文件是否含有該 term，同篇重複出現不重複加入。

`data/reuters-21578/` 保留 22 份原始 SGML、來源 archive、官方 README、解析後 `documents.jsonl` 與 SHA256 manifest。詞典由本次實際索引範圍建立，沒有沿用 HW4 的 train-only 詞表或 TF-IDF 測試矩陣。

## 三種索引方法

- **基本倒排索引**：直接於記憶體建立完整 term 到文件集合，作為小型資料的可讀基準。
- **BSBI**：為 term 指派跨 block 一致的 termID，產生 `(termID, docID)`，按 termID、docID 排序並去重，寫出局部索引，再透過有界 fan-in 的多輪合併產生完整索引。
- **SPIMI**：讀取文件時直接建立 Dictionary 與 Postings Lists，不預先建立完整 term-document pair 陣列；達到容量限制時寫出局部索引、清空該批結構，再合併所有局部索引。

兩種方法使用相同文件順序、文字前處理與文件 membership 規則。最終檔案的 term 排列或位元組可不同；正確性要求是每個 term 對應的排序且不重複的文件 ID 完全一致。

容量設定是 **pair／posting 條目數的軟容量**，不是作業系統的硬性 MB 記憶體限制。BSBI 的全域 termID 詞典、Python 物件及排序開銷仍占用記憶體；SPIMI 的條目數也不能直接換算為實際位元組。合併限制同時開啟的檔案數，但單一高頻 term 的完整 postings 仍可能暫存於記憶體。因此不宣稱總程序 RSS 一定小於容量數值。

## 實測與解讀

每個方法在新的子程序執行，避免前一方法的記憶體配置影響後一方法。建置計時包含讀取文件、前處理、索引處理、局部索引寫入與最終合併；資料指紋檢查及獨立驗證另行執行。程序 RSS 包含 Python、套件與索引使用，不是純索引資料結構大小；報告同時列出程序起始值與峰值差異，差值也不是精確的配置追蹤。

效能可能受磁碟快取、背景程序、block 大小及字典結構影響。參考 run 提供本機實測，不宣稱 SPIMI 在所有條件下一定較快或較省記憶體。重複實驗使用新的 run 名稱，並在同一資料與設定下比較。最終索引容量包含 `index.jsonl` 與 `dictionary.json`；中間檔案容量另列，保留供流程核對。

作業提出 100,000 或 1,000,000 篇文件時可能遇到的問題，可由目前實驗分析詞典成長、排序、I/O、合併輪數及高頻詞 postings；這些規模若未實際執行，報告會明確標為外推，不當成實測。

## 命令列與驗證

請使用本專案 Python 3.12 環境，不複製其他專案的 `.venv`：

```powershell
Set-Location -LiteralPath 'C:\成大專案\IR-HW5'
.\.venv\Scripts\python.exe -B -m ir_hw5.cli build my-run --document-limit 21578 --block-docs 1000 --capacity 50000 --merge-fan-in 32
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\test_hw5.ps1
.\.venv\Scripts\python.exe -B scripts\verify_hw5.py
.\.venv\Scripts\python.exe -B scripts\verify_hw5.py --run my-run --output reports\my-verification.json
.\.venv\Scripts\python.exe -B scripts\build_submission_report.py
```

`verify_hw5.py` 不只比較三種演算法互相相等。它直接逐行掃描來源 JSONL，以獨立的 set-based 參考實作檢查每個 term 的完整 postings、DF、文件範圍及排序去重，再核對固定至少五組查詢的 SINGLE、AND、OR 結果，另測空查詢、OOV、混合 OOV 與重複詞。它也重新計算原始來源檔的 SHA256。驗證所需時間與記憶體不混入效能數據。

實測輸出位於 `artifacts/runs/<run_id>/`，含三方法的索引與中間結果、`manifest.json`、`comparison.csv`、`query_validation.csv`、`validation.json` 及 `REPORT.md`。完整獨立驗證記錄預設寫入 `reports/verification.json`。

## 本次已完成的驗證成果

目前已完成 15 個 reference runs：五組文件數／容量條件各重複三次，三方法共 45 個獨立子程序，並輪替方法執行順序。條件涵蓋 1,000、10,000、21,578 篇文件；完整語料另比較 5,000、50,000、500,000 條目容量。逐組 median 與 min/max 保存在 `reports/benchmark_summary.csv`、`reports/benchmark_summary.json`。

最新整合測試為 98 項通過。全量 `reference-n21578-c50000-r3` 的獨立驗證核對 66,599 個詞、1,317,470 個唯一 term-document 關聯，以及 21 個固定與邊界查詢案例，全部一致。HW4 保護記錄核對 11,018 個檔案，`unchanged=true`。實際證據與量測限制整理於[完整系統與實驗報告](reports/SYSTEM_REPORT.md)。

總報告由 `scripts/build_submission_report.py` 重新讀取已驗證 run、重算彙總值並核對來源產生；另存 `reports/system-report-manifest.json` 記錄生成器、輸入與輸出的 SHA256。重新生成不改寫任何既有 run。

本次作業期限為 2026 年 11 月 24 日。展示時應使用已完成的 run 說明 Dictionary 與 Postings 的角色、BSBI 的 pair 排序、SPIMI 的直接建表、容量達限落盤、合併過程、實測差異與相同查詢的結果一致性。
