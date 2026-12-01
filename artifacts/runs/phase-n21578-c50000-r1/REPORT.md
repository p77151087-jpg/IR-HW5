# Reuters HW5 索引實驗：phase-n21578-c50000-r1

文件 21,578 篇；block 文件上限 1,000；容量 50,000 條目；merge fan-in 16。

三種方法使用完全相同的前處理、文件順序與文件範圍，分別在新的 Python 子程序建置。語料讀取與斷詞包含於計時。

| 方法 | 建置秒數 | Peak RSS MiB | RSS增量 MiB | Blocks | 中間檔案數 | 中間檔案 bytes | 最終索引 bytes |
|---|---:|---:|---:|---:|---:|---:|---:|
| BASIC | 5.7712 | 178.42 | 150.55 | 1 | 0 | 0 | 12076412 |
| BSBI | 13.3383 | 93.26 | 65.80 | 39 | 43 | 26509096 | 12092153 |
| SPIMI | 10.2996 | 89.25 | 61.59 | 27 | 30 | 27833040 | 12076412 |

本次三個索引的 66,599 個詞與 1,317,470 個唯一 term-document 關聯完全一致；五組查詢 × 三種模式全部一致。

## 實測判讀

在這次設定與機器上，SPIMI 的建置時間較短，SPIMI 的總程序 peak RSS 較低。單次結果不代表所有語料、容量與機器皆如此；請搭配多次執行及其他容量的實測表。
最終 JSONL + dictionary 的實體大小可能因排序與 offset 位數不同而略有差異；正確性以逐詞 postings 與 canonical 語義 SHA256 比對。

## 六個作業問題

1. **最大的差異**：BSBI 先將 token 轉成全域 termID/docID pairs，分塊排序後彙整；SPIMI 讀到 term 直接更新當塊 dictionary/postings，寫出前只排序詞典鍵。兩者都需要合併磁碟局部索引。
2. **BSBI 為何排序 pairs**：使相同 termID 相鄰，且 docID 有序，以建立去重 postings，並讓多路合併可以循序讀取局部索引。本實作保留第一塊排序前後 pairs 與 termID 對照作為證據。
3. **SPIMI 如何避免大量 pairs 排序**：每個 token 直接進入其 term 的 postings；同塊同文件重複詞不重複加入。輸出時排序 dictionary keys；這不等於排序全部 token-level pairs。跨塊重複 docID 在 merge 去除。
4. **有限記憶體如何處理大集合**：流式逐篇讀取，容量或文件數達限即寫出 partial index，清空當塊緩衝；merge 每輪只開啟 fan-in 個輸入。此處是受控緩衝實驗，並非 OS 硬性記憶體封頂。
5. **本次哪種較有效率**：本 run 的時間由 SPIMI 較低，RSS 由 SPIMI 較低。原因需結合 blocks、中間檔案與容量分析：BSBI 每次詞出現皆產生 pair，SPIMI 計去重 posting，因此相同 entry capacity 不等於相同 byte budget 或相同 block 數；不能只將差異歸因於排序。
6. **文件增至 100,000 或 1,000,000 的可能問題**：以下是外推而非實測。更多 blocks 增加 I/O、merge 輪次與磁碟空間；BSBI 全域 term map、docID 驗證集合與最終 dictionary 會成長；高頻詞 postings 與單篇 token 仍可能很大。可再採壓縮 postings、串流逐 docID 合併、磁碟詞典、外部 docID 驗證及更精確的 byte budget。未聲稱這份 Reuters 實驗已驗證百萬篇可擴展性。

## 量測範圍與限制

- capacity 是 BSBI token-level pairs 或 SPIMI 局部唯一 posting 的條目數；不是 MB，不能當作精確相同的記憶體預算。另有相同文件數 block 上限。
- Peak RSS 為全新子程序的總 working set，包含 Python、imports、詞典及各種緩衝；RSS增量只是 peak 減建置前 RSS。Windows 使用 OS peak working set；其他平台為 5ms 抽樣，可能漏掉短暫峰值。
- 一篇文件的 tokens、BSBI global term map、seen docID set、final dictionary、每個 merge input 當前詞的 postings 與合併後單詞 list 均不受 entry capacity 封頂。
- 保留 partial 與所有 merge pass 以供教學核對，中間檔案 bytes 是保留檔案總大小，不是磁碟 I/O bytes 或瞬間最高磁碟使用。
- 基本索引是一次記憶體參考實作；BSBI/SPIMI 的 corpus、前處理及查詢規則相同，檔案無壓縮，布林檢索以數字 docID 升冪返回，並非相關性排名。
- 全語料共 21,578 篇，本 run 依設定索引前 21,578 篇；原 ModApte split 與 topics 僅保留作資料欄位，不參與文字或篩選。詞表依索引範圍重新建立，未沿用 HW4 train-only 詞表。
- 多次執行共享 OS page cache，並非冷磁碟測試；參考批次輪替方法順序。時間及記憶體是本機觀察值。

## 查詢一致性

| 查詢 | 模式 | Basic | BSBI | SPIMI | 一致 |
|---|---|---:|---:|---:|---|
| crude | SINGLE | 432 | 432 | 432 | 是 |
| crude oil | AND | 379 | 379 | 379 | 是 |
| crude oil | OR | 1528 | 1528 | 1528 | 是 |
| wheat | SINGLE | 469 | 469 | 469 | 是 |
| wheat grain | AND | 173 | 173 | 173 | 是 |
| wheat grain | OR | 664 | 664 | 664 | 是 |
| trade | SINGLE | 1940 | 1940 | 1940 | 是 |
| trade deficit | AND | 335 | 335 | 335 | 是 |
| trade deficit | OR | 2240 | 2240 | 2240 | 是 |
| company | SINGLE | 5083 | 5083 | 5083 | 是 |
| company acquisition | AND | 434 | 434 | 434 | 是 |
| company acquisition | OR | 5478 | 5478 | 5478 | 是 |
| net | SINGLE | 3364 | 3364 | 3364 | 是 |
| net income | AND | 342 | 342 | 342 | 是 |
| net income | OR | 3727 | 3727 | 3727 | 是 |

## 逐步量測

這組實驗用同設定的參考實驗核對索引，再以全新子程序逐一執行三種方法。逐步秒數累計同一階段的所有工作。區塊排序只計整批配對或詞鍵排序，逐組文件清單的排序與去重計入局部索引整理及寫檔。Basic 的排序計入最終輸出。

各階段尖峰 RAM 是每 5 ms 與部分階段邊界取樣的程序 RSS，包括先前步驟仍保留的資料。短暫尖峰可能未取到。逐步量測有觀測開銷，與一般建置分開解讀。
