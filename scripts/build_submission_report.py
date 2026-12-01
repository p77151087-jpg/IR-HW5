"""Generate the HW5 system report from verified, immutable experiment outputs."""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
from statistics import median
import sys
import xml.etree.ElementTree as ET


METHODS = ("basic", "bsbi", "spimi")
NUMERIC_METRICS = (
    "build_seconds", "peak_rss_bytes", "baseline_rss_bytes", "rss_delta_bytes",
    "blocks", "intermediate_files", "intermediate_bytes", "final_index_bytes",
    "merge_passes",
)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def digest(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def mib(value):
    return f"{value / 1048576:.2f}"


def integer(value):
    return f"{value:,.0f}"


def metric_range(row, key, convert=lambda value: f"{value:.4f}"):
    return f"{convert(row[f'median_{key}'])} [{convert(row[f'min_{key}'])}, {convert(row[f'max_{key}'])}]"


def aggregate(runs):
    grouped = defaultdict(list)
    for run in runs:
        config = run["config"]
        condition = tuple(config[key] for key in ("document_limit", "block_docs", "capacity", "merge_fan_in"))
        for method in METHODS:
            grouped[(*condition, method)].append(run["methods"][method])
    result = {}
    for key, rows in grouped.items():
        result[key] = {"repeats": len(rows)}
        for metric in NUMERIC_METRICS:
            values = [row[metric] for row in rows]
            result[key].update({f"median_{metric}": median(values),
                               f"min_{metric}": min(values), f"max_{metric}": max(values)})
    return result


def check_saved_summary(summary, aggregated):
    observed = set()
    for row in summary["rows"]:
        key = (row["documents"], row["block_docs"], row["capacity"], row["merge_fan_in"], row["algorithm"])
        if key in observed or key not in aggregated:
            raise ValueError("Benchmark summary has an unexpected or duplicate condition")
        observed.add(key)
        computed = aggregated[key]
        for field, value in row.items():
            if field in computed and not math.isclose(value, computed[field], rel_tol=1e-12, abs_tol=1e-9):
                raise ValueError(f"Benchmark summary is stale: {key} {field}")
    if observed != set(aggregated):
        raise ValueError("Benchmark summary does not cover all verified reference runs")


def test_evidence(root):
    candidates = list((root / "reports" / "tests").glob("pytest-*.xml"))
    if not candidates:
        raise ValueError("No pytest XML evidence")
    path = max(candidates, key=lambda item: item.stat().st_mtime_ns)
    tree = ET.parse(path).getroot()
    suites = [tree] if tree.tag == "testsuite" else list(tree.iter("testsuite"))
    totals = {field: sum(int(suite.get(field, "0")) for suite in suites)
              for field in ("tests", "errors", "failures", "skipped")}
    if not totals["tests"] or totals["errors"] or totals["failures"]:
        raise ValueError("Latest pytest evidence is not passing")
    totals["passed"] = totals["tests"] - totals["skipped"]
    totals["seconds"] = sum(float(suite.get("time", "0")) for suite in suites)
    totals["path"] = path
    return totals


def build_report(root, check_only=False):
    root = Path(root).resolve()
    sys.path.insert(0, str(root))
    from ir_hw5.catalog import PRODUCER_FILES, available_runs, load_queries, load_run, run_path
    from ir_hw5.data import ROOT, corpus_manifest, corpus_summary

    if ROOT.resolve() != root:
        raise ValueError("Imported project differs from the requested report root")
    source_paths = set(PRODUCER_FILES)
    generator = Path(__file__).resolve()
    generator_sha256 = digest(generator)
    for name in ("reports/benchmark_summary.json", "reports/benchmark_summary.csv", "reports/verification.json",
                 "reports/hw4-protection-before.json", "reports/hw4-protection-after.json",
                 "reports/reuse-provenance.json", "data/reuters-21578/summary.json",
                 "data/reuters-21578/manifest.json"):
        source_paths.add(name)
    candidates = [item for item in available_runs() if item["run_id"].startswith("reference-")]
    if not candidates:
        raise ValueError("No completed reference runs")
    runs = [load_run(item["run_id"]) for item in candidates]
    runs.sort(key=lambda row: (row["config"]["document_limit"], row["config"]["capacity"], row["run_id"]))
    for run in runs:
        source_paths.add(f"artifacts/runs/{run['run_id']}/manifest.json")
    summary = read_json(root / "reports/benchmark_summary.json")
    aggregated = aggregate(runs)
    check_saved_summary(summary, aggregated)
    verification = read_json(root / "reports/verification.json")
    if verification.get("status") != "passed" or not verification.get("all_equal"):
        raise ValueError("Independent source verification did not pass")
    selected = next((run for run in runs if run["run_id"] == verification["run_id"]), None)
    if selected is None:
        raise ValueError("Independent verification does not name a verified reference run")
    if any(signature != verification["canonical_signature"]
           for signature in selected["validation"]["semantic_sha256"].values()):
        raise ValueError("Independent verification semantic signature is stale")
    if not all(case["consistent"] for case in verification["query_cases"]):
        raise ValueError("A verification query is inconsistent")
    corpus = corpus_manifest()
    corpus_stats = corpus_summary()
    if verification["source"]["files"]["documents.jsonl"] != corpus["documents_sha256"]:
        raise ValueError("Independent verification corpus signature is stale")
    for key in ("documents", "vocabulary", "postings"):
        if verification["summary"][key] != selected["methods"]["basic"][key]:
            raise ValueError(f"Independent verification count is stale: {key}")
    protection = read_json(root / "reports/hw4-protection-after.json")
    if not protection.get("unchanged") or protection.get("differences"):
        raise ValueError("HW4 protection evidence contains changes")
    provenance = read_json(root / "reports/reuse-provenance.json")
    if not all(item.get("exact_copy") for item in provenance["copies"]):
        raise ValueError("A reused source file was not an exact copy")
    background_path = root / "reports/background-job-verification.json"
    background = read_json(background_path)
    if background.get("status") != "passed" or background.get("final_status") != "complete" or not background.get("all_equal"):
        raise ValueError("Real background job verification did not pass")
    source_paths.add(background_path.relative_to(root).as_posix())
    background_manifest_path = root / background["artifacts"] / "manifest.json"
    background_manifest = read_json(background_manifest_path)
    if background_manifest.get("status") != "complete":
        raise ValueError("Background job index manifest is incomplete")
    source_paths.add(background_manifest_path.relative_to(root).as_posix())
    tests = test_evidence(root)
    source_paths.add(tests["path"].relative_to(root).as_posix())
    run_id = selected["run_id"]
    selected_relative = f"artifacts/runs/{run_id}"
    selected_path = run_path(run_id)
    traces, blocks = {}, {}
    for method in ("bsbi", "spimi"):
        traces[method] = read_json(selected_path / method / "trace.json")
        blocks[method] = read_json(selected_path / method / "blocks.json")
        for name in ("trace.json", "blocks.json", "stats.json", "measurement.json"):
            source_paths.add(f"{selected_relative}/{method}/{name}")
    fingerprints = {name: digest(root / name) for name in sorted(source_paths)}
    config = selected["config"]
    condition = tuple(config[key] for key in ("document_limit", "block_docs", "capacity", "merge_fan_in"))
    main = {method: aggregated[(*condition, method)] for method in METHODS}
    b, s = main["bsbi"], main["spimi"]
    faster = "SPIMI" if s["median_build_seconds"] < b["median_build_seconds"] else "BSBI"
    speed_reduction = (b["median_build_seconds"] - s["median_build_seconds"]) / b["median_build_seconds"] * 100
    memory_reduction = (b["median_peak_rss_bytes"] - s["median_peak_rss_bytes"]) / b["median_peak_rss_bytes"] * 100
    conditions = sorted({key[:-1] for key in aggregated})
    orders = sorted({tuple(run["method_order"]) for run in runs})
    queries = load_queries()
    generation_time = datetime.now(timezone.utc).isoformat()
    lines = [
        "# IR HW5 系統與實驗報告", "",
        "本專案實作基本倒排索引、BSBI 與 SPIMI，使用相同 Reuters 文件與前處理，展示分塊、排序、落盤、合併及 Boolean 查詢，並比較實際建置成本。", "",
        f"目前共驗證 **{len(runs)} 個 reference runs、{len(conditions)} 個實驗條件、{len(runs) * len(METHODS)} 個獨立方法程序**。各條件重複三次的實際次數列於下表；統計值由各 run 原始 manifest 重新計算，並核對保存的 benchmark summary。", "",
        f"獨立來源驗證：**{verification['checked_terms']:,} 個詞、{verification['checked_postings']:,} 個唯一 term-document 關聯、{verification['checked_queries']} 個查詢案例全部通過**。最新測試證據為 **{tests['passed']} passed、{tests['failures']} failures、{tests['errors']} errors、{tests['skipped']} skipped**。", "",
        "## 1. 系統與作業範圍", "",
        "- 專案與獨立 Python 3.12 環境位於 `C:\\成大專案\\IR-HW5`，網站使用本機 `http://127.0.0.1:8505`。雙擊 `start_hw5.cmd` 啟動，`stop_hw5.cmd` 停止本專案身分相符的程序。",
        "- 四頁介面依序為「資料概況」「索引建置」「效能比較」「查詢驗證」。一般瀏覽讀取已完成且指紋相符的成品；只有明確按下「開始建置索引」才啟動新背景工作，既有 run 不可覆寫。",
        "- 沿用 HW4 的固定語料與前處理規則，另存於本專案；執行時不依賴 HW4 程式、活動資料或虛擬環境。移除詞向量模型、近鄰分析、PCA/t-SNE、模型訓練、loss 與檢索品質指標。",
        f"- HW4 保護記錄核對 **{len(protection['files']):,} 個檔案**，`unchanged=true` 且差異清單為空。雜湊與 metadata 的核對範圍以 `reports/hw4-protection-before.json`、`reports/hw4-protection-after.json` 的 policy 為準。",
        f"- 正式 run 的環境記錄：Python `{selected['host']['python']}`；`{selected['host']['platform']}`；logical CPUs `{selected['host']['logical_cpus']}`；套件版本 `{json.dumps(selected['versions'], ensure_ascii=False, sort_keys=True)}`。", "",
        "## 2. 資料與文字前處理", "",
        f"完整 Reuters-21578 為 **{corpus['documents']:,} 篇**；原 ModApte 標籤為 train {corpus['counts']['train']:,}、test {corpus['counts']['test']:,}、unused {corpus['counts']['unused']:,}。索引按數字 NEWID 的原始順序取前 N 篇；全量實驗使用全部文件，topics 與 split 不用來篩選候選。", "",
        f"完整語料前處理後為 **{corpus_stats['tokens']:,} tokens、{corpus_stats['vocabulary']:,} 個唯一詞、{corpus_stats['empty_documents']} 篇空 token 文件**。空文件保留在文件數中，對 postings 沒有貢獻。", "",
        "文字僅取 TITLE 加 BODY。原始無結構 TEXT 的回退結果已由資料解析保存；日期、ID、topics 不進入索引。Unicode tokenization、NFC、casefold、撇號與連字號正規化、固定停用詞規則與 HW4 一致；保留 no/not/without，不做 stemming。文件與查詢使用相同 tokenizer。", "",
        "Boolean 索引表示 membership：同一 term 在同篇文件重複出現仍只保留一個 docID；最終 postings 以數字 docID 排序並去重。詞典依本次索引範圍建立，未沿用 HW4 的 train-only 詞表或測試 TF-IDF 矩陣。", "",
        f"資料 SHA256：`{corpus['documents_sha256']}`。原 archive、官方 README、22 個 SGML、JSONL 與 manifest 來源證據位於 `data/reuters-21578/`、`reports/reuse-provenance.json`；獨立驗證重新核對來源檔指紋。", "",
        "## 3. Dictionary、Postings 與三種建置方法", "",
        "**Dictionary** 提供 term 到索引位置與 DF 的映射；本實作 `dictionary.json` 保存每個 term 的 byte offset 及文件頻率。**Postings List** 保存含有該 term 的完整文件 ID；`index.jsonl` 每列為 `[term, [docID, ...]]`。查詢透過 offset 讀取所需詞的 postings，不必載入整個索引檔。", "",
        "**基本倒排索引**逐篇讀取，直接於記憶體建立完整 term 到文件集合，最後輸出排序且去重的 postings。它作為可讀的正確性與小型資料效能基準，沒有受 block capacity 限制。", "",
        "**BSBI**：逐篇 tokenize，為詞分配跨 block 一致的全域 termID；每次 token 出現產生 `(termID, docID)`。容量或 block 文件上限達到時，排序整塊 pairs、依 termID 分組、去除重複 docID，輸出局部索引。所有局部索引按數字 termID 合併；最終以 term 字串保存。", "",
        "**SPIMI**：讀取 token 時直接更新當塊的 term Dictionary 與 Postings，不預先建立完整 token-level pairs。當塊同詞同文件去重，達容量或文件上限即按 term 排序輸出、清空該批緩衝。最後以詞序合併，去除跨塊重複 docID。", "",
        "兩種方法皆可在單篇大文件途中落盤；相同 docID 可能出現在多個局部索引，最終 merge 再去重。合併每輪限制同時開啟的輸入數量，超過 fan-in 便進行多輪。", "",
        "## 4. 流程與中間證據", "",
        f"示範來源為 `{run_id}`，文件數 {config['document_limit']:,}，block 文件上限 {config['block_docs']:,}，capacity {config['capacity']:,}，fan-in {config['merge_fan_in']}。以下資料直接讀自已驗證 run，未修改原 run。", "",
        f"- BSBI：`{selected_relative}/bsbi/trace.json`、`blocks.json`、`partial/`、`merge/`。",
        f"- SPIMI：`{selected_relative}/spimi/trace.json`、`blocks.json`、`partial/`、`merge/`。",
        f"- 最終結果：`{selected_relative}/<algorithm>/index.jsonl`、`dictionary.json`、`stats.json`、`measurement.json`。", "",
        "BSBI 全域 termID 對照（前八個）：", "", "| termID | term |", "|---:|---|"]
    for row in traces["bsbi"]["term_id_examples"][:8]:
        lines.append(f"| {row['term_id']} | {row['term']} |")
    lines += ["", "以下分別擷取第一塊排序前與排序後的前十二筆；排序實際處理整塊 pairs，重複 pairs 在彙整 postings 時去除。", "",
              "排序前：", "", "```json", json.dumps(traces["bsbi"]["raw_pairs"][:12], ensure_ascii=False), "```", "",
              "排序後：", "", "```json", json.dumps(traces["bsbi"]["sorted_pairs"][:12], ensure_ascii=False), "```", "",
              "局部索引樣本（各方法前兩塊）：", "", "| 方法 | Block | 文件數 | Token pairs | 唯一 postings | 詞數 | bytes | 落盤原因 |", "|---|---:|---:|---:|---:|---:|---:|---|"]
    for method in ("bsbi", "spimi"):
        for row in blocks[method][:2]:
            lines.append(f"| {method.upper()} | {row['block']} | {row['documents']:,} | {row['pairs']:,} | {row['postings']:,} | {row['vocabulary']:,} | {row['bytes']:,} | {row['reason']} |")
    lines += ["", "上表的文件數是各塊實際接觸的文件數；大文件跨塊時不可將它們直接相加當成去重文件總數。", "",
              "合併階段：", "", "| 方法 | Pass | 輸入檔數 | 輸出檔 | bytes |", "|---|---:|---:|---|---:|"]
    for method in ("bsbi", "spimi"):
        for row in traces[method]["merge_stages"]:
            lines.append(f"| {method.upper()} | {row['pass']} | {len(row['input_files'])} | `{row['output_file']}` | {row['bytes']:,} |")
    lines += ["", "最終 postings 樣本：", "", "| term | 完整 DF | 前十個 docIDs |", "|---|---:|---|"]
    for row in traces["bsbi"]["postings_sample"][:5]:
        lines.append(f"| {row['term']} | {row['df']:,} | `{row['postings'][:10]}` |")
    lines += ["", "## 5. 實驗設計與五組條件的重複結果", "",
              f"五組參考條件使用文件數與容量的組合；各方法均以新的 Python 子程序執行。實際方法順序包含 `{'; '.join(','.join(order) for order in orders)}`，輪替先後以減少固定順序影響；作業系統 page cache 未清空，因此屬熱／未指定快取條件。", "",
              "容量單位為 BSBI 的 token-level pair 或 SPIMI 的局部唯一 posting entry。相同 entry capacity 不是相同 byte budget；兩法仍使用相同文件數、相同前處理、相同 block 文件上限及 fan-in。", "",
              "表中格式為 **median [min, max]**；RSS 為 MiB，1 MiB = 1,048,576 bytes。記憶體欄為總程序 peak working set，包含 Python、imports、詞典與緩衝；建置時間包含 JSONL 讀取、斷詞、局部寫入及合併，不含新程序啟動、事前指紋與事後獨立驗證。", "",
              "| 文件數 | capacity | block docs | fan-in | 方法 | 次數 | 秒數 median [min, max] | Peak RSS MiB median [min, max] | Blocks | 中間檔案數 | 中間 MiB | 最終 MiB |",
              "|---:|---:|---:|---:|---|---:|---|---|---:|---:|---:|---:|"]
    for condition_key in conditions:
        docs, block_docs, capacity, fan = condition_key
        for method in METHODS:
            row = aggregated[(*condition_key, method)]
            lines.append(f"| {docs:,} | {capacity:,} | {block_docs:,} | {fan} | {method.upper()} | {row['repeats']} | {metric_range(row, 'build_seconds')} | {metric_range(row, 'peak_rss_bytes', mib)} | {integer(row['median_blocks'])} | {integer(row['median_intermediate_files'])} | {mib(row['median_intermediate_bytes'])} | {mib(row['median_final_index_bytes'])} |")
    lines += ["", "完整數值保存在 `reports/benchmark_summary.csv`、`reports/benchmark_summary.json`；各 run 的 `comparison.csv`、manifest 與 measurement.json 保存逐次原始結果。上表的 Blocks／檔案數／容量也是各條件三次的 median。", "",
              "## 6. 相同文件下 BSBI 與 SPIMI 的六項比較", "",
              f"主比較條件：{config['document_limit']:,} 篇、capacity {config['capacity']:,}、block docs {config['block_docs']:,}、fan-in {config['merge_fan_in']}；採該條件所有重複 run 的 median。", "",
              "| 比較項目 | BSBI | SPIMI |", "|---|---|---|",
              f"| Index construction time | {metric_range(b, 'build_seconds')} 秒 | {metric_range(s, 'build_seconds')} 秒 |",
              f"| Memory usage | Peak RSS {metric_range(b, 'peak_rss_bytes', mib)} MiB；增量 median {mib(b['median_rss_delta_bytes'])} MiB | Peak RSS {metric_range(s, 'peak_rss_bytes', mib)} MiB；增量 median {mib(s['median_rss_delta_bytes'])} MiB |",
              f"| Number of blocks | {integer(b['median_blocks'])} | {integer(s['median_blocks'])} |",
              f"| Intermediate files | {integer(b['median_intermediate_files'])} 檔；{integer(b['median_intermediate_bytes'])} bytes | {integer(s['median_intermediate_files'])} 檔；{integer(s['median_intermediate_bytes'])} bytes |",
              f"| Final index size | {integer(b['median_final_index_bytes'])} bytes | {integer(s['median_final_index_bytes'])} bytes |",
              "| Implementation complexity | 全域 termID 對照、token pairs、數字鍵排序、去重與多輪 merge；需維持跨塊 termID 一致 | 當塊 Dictionary/Postings、即時去重、詞典鍵排序與多輪 merge；容量計數與跨塊去重需一致 |", "",
              f"此條件的 SPIMI 建置時間 median 相對 BSBI 減少 {speed_reduction:.2f}%，peak RSS median 減少 {memory_reduction:.2f}%。這是本機此設定的觀察；capacity 所計單位不同，block 數也不同，不能只將差異歸因於排序或直接宣稱相同記憶體預算。", "",
              "基本索引在這批小型語料較快，原因是省去局部索引與多輪磁碟合併；它將完整索引保留在記憶體，不能以此推論有限記憶體的大型資料不需要 BSBI/SPIMI。全量較大 capacity 時兩法都受每塊文件上限影響，能用相近 block 數觀察排序與 Dictionary 更新成本，但仍沒有硬性 byte budget 的控制。", "",
              "## 7. 六個作業問題", "",
              "### 7.1 建立倒排索引最大的差異是什麼？", "",
              "BSBI 先把每次 token 出現轉成全域 termID/docID pair，對每塊 pair 陣列排序，再組成 postings；SPIMI 讀到 term 就直接更新當塊 Dictionary/Postings，不建立完整 pair 陣列。SPIMI 輸出前仍須排序詞典鍵，使局部索引能循序合併。", "",
              "### 7.2 BSBI 為何需要先排序 pairs？", "",
              "按 termID、docID 排序使同詞的文件相鄰且有序，能以分組掃描產生 postings、去除同篇重複詞，並讓多路合併循序處理各局部索引。全域 termID 必須跨 block 一致；否則不同詞可能錯誤合併。本專案保存 termID 對照、排序樣本及部分索引以核對這些步驟。", "",
              "### 7.3 SPIMI 如何避免大量 pairs 排序？", "",
              "SPIMI 直接以 term 作 dictionary key，逐 token 更新 postings；同塊同文件的重複出現不增加 posting entry。它只在落盤時排序當塊詞典鍵，不必排序所有 token-level term-document pairs；跨塊同 docID 再於 merge 去除。", "",
              "### 7.4 記憶體有限時如何處理大型文件集合？", "",
              "兩法都流式讀取文件，容量或文件上限達到便寫出 partial index，清空當塊緩衝後繼續；合併採有界 fan-in 的多輪處理。這控制的是局部緩衝條目數。全域 term map、文件 ID 驗證集合、單篇 token list、最終 dictionary 與單詞合併 postings 仍成長，因此本實作沒有宣稱 OS 層硬性記憶體上限。", "",
              "### 7.5 本次實驗哪種方法較有效率，原因可能是什麼？", "",
              f"在主比較條件下，{faster} 的 median 建置時間較低；詳見第 6 節。SPIMI 不保留重複 token-level pairs，當塊直接去重，因此同一 entry capacity 下往往產生較少 blocks；BSBI 另有全域 term map 與 pair 排序成本。磁碟 merge 檔數、詞分布與 OS cache 也影響結果。較小 capacity 增加 blocks 與 merge 工作；較大 capacity 的收益受到 block 文件上限限制，需以第 5 節實測共同解讀。", "",
              "### 7.6 增至 100,000 或 1,000,000 篇時可能遇到什麼問題？", "",
              "以下是依結構與目前趨勢的外推，並非這兩個規模的實測。文件增加會帶來更多 blocks、I/O、合併輪次與暫存空間；詞典及全域 term map、seen docID 集合也會成長。單篇長文件、極高頻詞 postings 與最終 dictionary 可能成為記憶體瓶頸。可進一步使用壓縮整數 postings、逐 docID 串流 merge、磁碟詞典、外部 docID 檢查及實際 byte-budget 管理，再量測冷／熱快取與更大型語料。不能由本次約兩萬篇結果直接保證百萬篇的時間或記憶體需求。", "",
              "## 8. 五組查詢與索引一致性", "",
              "至少五組固定查詢均執行 SINGLE（第一個正規化 term）、AND 與 OR。AND 取交集，含 OOV 時結果為空；OR 取聯集並保留已知詞結果；SINGLE 經前處理最多一個唯一 term，空查詢返回空。結果按數字 docID 升冪，不是相關性排名。", "",
              "| 組別 | 查詢 | 說明 |", "|---|---|---|"]
    for query in queries:
        lines.append(f"| {query['id']} | {query['text']} | {query.get('label', '')} |")
    lines += ["", f"以下為獨立驗證 run `{run_id}` 的完整固定查詢結果；三方法與直接掃描來源的 set-based oracle 一致。", "",
              "| 組別 | 查詢 | 模式 | Basic | BSBI | SPIMI | Oracle | 一致 |", "|---|---|---|---:|---:|---:|---:|---|"]
    for row in verification["query_cases"]:
        if row["query_id"] not in {query["id"] for query in queries}:
            continue
        counts = row["counts"]
        lines.append(f"| {row['query_id']} | {row['text']} | {row['mode']} | {counts['basic']:,} | {counts['bsbi']:,} | {counts['spimi']:,} | {row['expected_count']:,} | 是 |")
    lines += ["", f"另驗證空 AND、空 OR、SINGLE OOV、已知詞混合 OOV 的 AND/OR、重複詞 AND；總計 {verification['checked_queries']} 個案例。完整回傳 ID 的一致性由程式檢查，表中的相同筆數不是唯一正確性證據。", "",
              f"完整語義 SHA256：`{verification['canonical_signature']}`。它依排序後 term 與完整 postings 計算，與實體檔案排序無關。BSBI 最終按全域 termID 排列，SPIMI 按詞序排列，dictionary 的 offset 位數也可不同，因此實體索引大小與檔案 SHA 不必完全一致。", "",
              "## 9. 測試、獨立驗證與成品保護", "",
              f"測試證據：`{tests['path'].relative_to(root).as_posix()}`，{tests['passed']} passed，執行時間 {tests['seconds']:.3f} 秒。涵蓋小容量跨塊與多輪 merge、大文件跨塊、去重、Boolean/OOV 邊界、四頁 Streamlit AppTest，以及來源／資料／成品指紋不符的拒絕路徑。", "",
              f"背景流程另以網站相同的 job API 真正啟動 Popen，完成 {background_manifest['config']['document_limit']:,} 篇文件的建置，狀態由 `{background['initial_status']}` 轉為 `{background['final_status']}`，三法索引一致。證據為 `reports/background-job-verification.json`；成品保存在 `{background['artifacts']}`，工作記錄位於 `{background['job_evidence']}`，與正式效能選單的 reference runs 分開。", "",
              f"獨立驗證 `reports/verification.json` 直接掃描來源 JSONL，以獨立 set-based oracle 核對三方法各 {verification['checked_terms']:,} 個詞與 {verification['checked_postings']:,} 個 postings；檢查 DF、排序、docID 範圍、所有實體索引列、byte offset、最終檔案大小、canonical SHA 與查詢，不只讓三方法互相比對。", "",
              "每個 run 的 manifest 綁定資料與 producer source SHA256，以及索引、統計、中間檔案、報告的 artifact SHA256。介面讀取時拒絕來源或資料已變更、成品損壞、未完成及未通過一致性驗證的 run。新建置使用新名稱，不覆寫既有 run。", "",
              "## 10. 限制與量測邊界", "",
              "- entry capacity 是受控緩衝容量，不是 OS 硬性 MB 上限；BSBI pairs 與 SPIMI 唯一 posting entry 的單位不同。",
              "- RSS 包含整個方法程序；增量僅為 peak 減建置前 RSS，不是精確物件配置大小。Windows 使用 OS process peak working set；其他平台的 5 ms 抽樣可能漏掉短暫峰值。",
              "- 一篇文件的 token list、BSBI 全域 term map、seen docID set、最終 dictionary、各 merge input 當前詞 postings 與合併後單詞 list 仍可能占用大量記憶體。",
              "- 中間檔案 bytes 是保留的 partial 與所有 merge pass 檔案總量，並非實際 I/O bytes 或瞬間最高磁碟使用；本實作保留中間檔案供展示。",
              "- reference 條件有三次重複並輪替方法順序，但共享 OS page cache；沒有冷磁碟控制或統計顯著性推論。文件數變化使用語料前綴，詞分布也可能跟著變化。",
              "- 所有輸出採未壓縮 JSONL 與 JSON dictionary，便於核對，不代表工業搜尋引擎的最佳空間效率。",
              "- 本次驗證的是文件 membership 與兩種建置方法的一致性，沒有用 topics、詞近鄰、PCA、loss 或 P@10 宣稱本作業檢索正確率。", "",
              "## 11. 重現與證據位置", "", "```powershell",
              "Set-Location -LiteralPath 'C:\\成大專案\\IR-HW5'",
              ".\\.venv\\Scripts\\python.exe -B -m ir_hw5.cli build my-run --document-limit 21578 --block-docs 1000 --capacity 50000 --merge-fan-in 16",
              "powershell -NoProfile -ExecutionPolicy Bypass -File scripts\\test_hw5.ps1",
              f".\\.venv\\Scripts\\python.exe -B scripts\\verify_hw5.py --run {run_id}",
              ".\\.venv\\Scripts\\python.exe -B -m ir_hw5.cli summarize",
              ".\\.venv\\Scripts\\python.exe -B scripts\\build_submission_report.py", "```", "",
              "- 系統總報告：`reports/SYSTEM_REPORT.md`。",
              "- 總報告來源與輸出指紋：`reports/system-report-manifest.json`。",
              "- 所有 reference runs：`artifacts/runs/reference-*/`；各 run 有 `REPORT.md`、`comparison.csv`、`query_validation.csv`、`validation.json` 與 `manifest.json`。",
              "- 重複實驗統計：`reports/benchmark_summary.csv`、`reports/benchmark_summary.json`。",
              "- 獨立來源驗證：`reports/verification.json`。",
              "- HW4 保護與沿用來源：`reports/hw4-protection-before.json`、`reports/hw4-protection-after.json`、`reports/reuse-provenance.json`。", "",
              f"本報告生成器 SHA256：`{generator_sha256}`。報告僅讀取已驗證 run，重新生成只更新本總報告與自身 manifest，沒有修改既有 run。", ""]
    report = "\n".join(lines)
    for name, expected in fingerprints.items():
        if digest(root / name) != expected:
            raise ValueError(f"Report source changed during generation: {name}")
    if digest(generator) != generator_sha256:
        raise ValueError("Report generator changed during generation")
    manifest = {
        "status": "complete", "created_at_utc": generation_time,
        "generator": {"path": "scripts/build_submission_report.py", "sha256": generator_sha256},
        "source_sha256": fingerprints,
        "reference_runs": [run["run_id"] for run in runs],
        "reference_run_count": len(runs), "condition_count": len(conditions),
        "algorithm_process_count": len(runs) * len(METHODS),
        "independent_verification_run": run_id,
        "tests": {key: value for key, value in tests.items() if key != "path"},
        "output_sha256": {"reports/SYSTEM_REPORT.md": hashlib.sha256(report.encode("utf-8")).hexdigest()},
        "policy": "Read verified immutable runs; independently recompute aggregates; update only this system report and its own manifest.",
    }
    if not check_only:
        (root / "reports").mkdir(parents=True, exist_ok=True)
        (root / "reports/SYSTEM_REPORT.md").write_text(report, encoding="utf-8")
        (root / "reports/system-report-manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"report_bytes": len(report.encode("utf-8")), "reference_runs": len(runs),
            "conditions": len(conditions), "tests_passed": tests["passed"],
            "checked_terms": verification["checked_terms"],
            "report_sha256": manifest["output_sha256"]["reports/SYSTEM_REPORT.md"],
            "check_only": check_only}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--check", action="store_true", help="Validate all inputs and generate in memory without writing outputs")
    args = parser.parse_args()
    print(json.dumps(build_report(args.project_root, args.check), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
