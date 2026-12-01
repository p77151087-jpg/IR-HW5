"""Key answers for the selected, verified RAM-split experiment."""

import streamlit as st

from .ram_split_experiment import MIB
from .ram_split_total_indexing import BLOCK_AND_TERM_TABLE


def _explain_measured_stages(summary):
    labels = {"block_sort": "區塊排序", "spill": "局部寫檔", "merge": "合併", "final": "最終寫檔"}
    bsbi, spimi = summary["bsbi"], summary["spimi"]
    bsbi_work, spimi_work = bsbi["workload"], spimi["workload"]
    gaps = {step: bsbi["phases"][step]["elapsed_ns"] - spimi["phases"][step]["elapsed_ns"] for step in labels}
    largest = max(gaps, key=lambda step: abs(gaps[step]))
    gap = gaps[largest]
    if gap:
        faster = "SPIMI" if gap > 0 else "BSBI"
        bsbi_seconds = bsbi["phases"][largest]["elapsed_ns"] / 10 ** 9
        spimi_seconds = spimi["phases"][largest]["elapsed_ns"] / 10 ** 9
        st.markdown(f"逐步量測中，**{labels[largest]}的時間差最大**。BSBI {bsbi_seconds:.3f} 秒，"
                    f"SPIMI {spimi_seconds:.3f} 秒，{faster} 少 {abs(gap) / 10 ** 9:.3f} 秒。")

    if bsbi_work["merge_passes"] and spimi_work["merge_passes"]:
        posting_gap = abs(bsbi_work["partial_postings"] - spimi_work["partial_postings"])
        st.markdown(
            f"兩者共用合併程式。第一輪 BSBI 讀 {bsbi_work['merge_passes'][0]['input_files']} 檔、"
            f"處理 {bsbi_work['partial_rows']:,} 筆清單。"
            f"SPIMI 讀 {spimi_work['merge_passes'][0]['input_files']} 檔、"
            f"處理 {spimi_work['partial_rows']:,} 筆清單。"
            f"兩者的文件 ID 條目只差 {posting_gap:,} 筆。BSBI 把資料分成了更多份同詞清單，合併時要解析更多列、比較更多詞鍵。"
        )
    st.markdown(
        f"BSBI 對 {bsbi_work['sort_items']:,} 筆配對排序，SPIMI 只排 "
        f"{spimi_work['sort_items']:,} 個詞鍵（各區塊加總）。"
        "BSBI 在局部寫檔時才分組去重，SPIMI 在讀入時就完成了。"
    )


def ram_split_assignment_answers(run, medians, phase_summary=None):
    budget_mib = run["block_budget_bytes"] / MIB
    fan_in = run["merge_fan_in"]
    includes_table = run.get("block_budget_scope") == BLOCK_AND_TERM_TABLE

    st.subheader("作業問答")
    with st.expander("1. BSBI 與 SPIMI 的最大差異", expanded=True):
        st.markdown(
            "**BSBI 的核心是「排序」（Sort-based），而 SPIMI 的核心是「直接串接」（Accumulation）。**\n\n"
            "- **BSBI** 的全域字典存 `term → termID`。讀到詞就記一筆 `(termID, docID)`，排序後才建立倒排列表。\n"
            "- **SPIMI** 的區塊雜湊表（**Hash Table**）存 `term → postings list`。"
            "詞已由雜湊表的鍵表示，找到清單就直接加入新的文件 ID。"
        )
    with st.expander("2. 為什麼 BSBI 需要先產生並排序 term-document pairs？"):
        st.markdown(
            "**BSBI 的配對陣列在記憶體中無法為每個詞動態擴充倒排列表，所以要先排序再按詞建表。**\n\n"
            "每筆 `(termID, docID)` 記錄詞出現在哪篇文件。以詞編號為主鍵、文件 ID 為次鍵排序後，"
            "同詞的配對集中，重複 ID 相鄰，一趟掃描就能分組去重，產生有序的倒排列表。\n\n"
            "**哪些進展讓 SPIMI 的動態記憶體管理變得可行？**\n\n"
            "- **硬體成本下降** 使大容量 RAM 更容易取得，能負擔清單動態擴容時預留的冗餘空間。\n"
            "- **倍增與分塊機制** 透過空間倍增降低搬移頻率，讓清單每次附加的均攤成本為 `O(1)`。"
            "分塊寫檔後回收清單，將擴容預留的空間限制在單一區塊內。\n"
            "- **記憶體池（Memory Pool / Arena）** 可預先取得一大塊連續的記憶體空間供程式自行分配。"
            "寫檔後整批回收，降低配置開銷並減少記憶體碎片。"
        )
    with st.expander("3. SPIMI 如何避免大量 term-document pairs 的排序工作？"):
        st.markdown(
            "**SPIMI 用雜湊表為每個詞維護一份能擴充的倒排列表，讀到詞就完成分組。**\n\n"
            "新詞建立清單，已有的詞直接查到原清單。本專案按文件 ID 遞增讀取，附加後仍有序，"
            "比對清單末尾就能去除同篇重複詞。"
            "寫檔前只排當塊的不同詞，讓各區塊能按相同詞序合併。"
        )
    with st.expander("4. 記憶體有限時，兩種方法如何處理大型文件集合？"):
        bsbi_check = ("用配對區塊和全域詞表的合計檢查門檻。"
                      if includes_table else "用這一塊的配對與文件 ID 檢查門檻。")
        st.markdown(
            f"**兩種方法都在索引資料的估算用量達 {budget_mib:g} MiB 時寫出局部索引，最後再多路合併。**\n\n"
            f"- **BSBI** 在 RAM 累積 `(termID, docID)`，{bsbi_check}達門檻後排序、分組去重再寫檔，"
            "清掉配對陣列，保留全域詞編號表。\n"
            "- **SPIMI** 用區塊雜湊表直接更新各詞的文件清單，讀入時就去重。"
            "達門檻後只排詞鍵再寫檔，清掉當塊的雜湊表與清單。\n"
            f"- **合併** 每組同時開啟最多 {fan_in} 個有序檔，各檔依序讀取。"
            "BSBI 按詞編號、SPIMI 按詞字串，都在 RAM 裡逐詞合併去重。"
        )
    with st.expander("5. 這組實驗中哪一種方法較有效率？可能的原因是什麼？"):
        metrics = medians.set_index("方法")
        times = metrics["建置時間（秒）"]
        difference = times.max() - times.min()
        conclusion = (f"**在這組實驗中，{times.idxmin()} 的建置時間少 {difference / times.max():.1%}。**"
                      if difference else "**兩種方法的建置時間中位數相同。**")
        st.markdown(
            f"{conclusion}\n\n"
            f"同樣建置 {run['documents']:,} 篇，使用 {budget_mib:g} MiB 切塊門檻，各跑 {run['repetitions']} 次。"
            f"中位數為 BSBI {times['BSBI']:.2f} 秒、SPIMI {times['SPIMI']:.2f} 秒。"
        )
        if phase_summary is not None:
            _explain_measured_stages(phase_summary)
        bsbi_blocks = metrics.at["BSBI", "blocks"]
        spimi_blocks = metrics.at["SPIMI", "blocks"]
        if bsbi_blocks > spimi_blocks:
            reason = ("BSBI 的**未去重配對和全域詞表共用預算**。詞表越大，每塊能容納的配對越少。"
                      if includes_table else
                      f"BSBI **未去重的配對佔用較多 RAM，導致更快觸發 {budget_mib:g} MiB 寫檔上限**。")
            st.markdown(
                f"{reason}SPIMI 讀入時就去掉同篇的重複詞，每次寫檔後清空區塊詞表與清單。"
                f"這組實驗 BSBI 寫出 **{bsbi_blocks:g}** 檔局部索引，SPIMI 寫出 **{spimi_blocks:g}** 檔。"
            )
    with st.expander("6. 文件從 10,000 篇增加到 100,000 或 1,000,000 篇，會遇到哪些效能問題？"):
        st.markdown(
            "**規模擴大後，主要成本是更多區塊的讀寫、多輪合併，以及詞表和長清單占用的 RAM。**\n\n"
            "- **BSBI** 要排序更多批配對，全域詞編號表隨不同詞的數量增大。"
            "規模達百萬篇時，**BSBI 的全域字典可能超出 RAM 容量上限**。\n"
            "- **SPIMI** 每塊重建雜湊表與清單，詞鍵排序和寫檔的批次也會增加。\n"
            f"- **兩者** 超過 {fan_in} 塊就要多輪讀寫，中間檔占更多磁碟空間。"
            f"合併高頻詞時的長清單，以及建置最後的全詞彙詞典，也會增加 RAM 用量。實測範圍為 {run['documents']:,} 篇。"
        )
