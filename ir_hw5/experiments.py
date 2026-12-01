"""Explicit construction, comparison and reproducible run manifests."""
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from importlib.metadata import version
import os
import platform
import subprocess
import sys
import time

from .catalog import available_runs, load_queries, run_path, source_hashes
from .data import ROOT, preprocessing_hashes, verify_data
from .indexing import BuildConfig
from .io import read_json, sha256, write_csv, write_json
from .search import IndexReader
from .text import terms

METHODS = ("basic", "bsbi", "spimi")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _report(manifest):
    rows = manifest["methods"]
    b, s = rows["bsbi"], rows["spimi"]
    faster = "BSBI" if b["build_seconds"] < s["build_seconds"] else "SPIMI"
    less = "BSBI" if b["peak_rss_bytes"] < s["peak_rss_bytes"] else "SPIMI"
    config = manifest["config"]
    lines = [f"# Reuters HW5 索引實驗：{manifest['run_id']}", "",
             f"文件 {config['document_limit']:,} 篇；block 文件上限 {config['block_docs']:,}；容量 {config['capacity']:,} 條目；merge fan-in {config['merge_fan_in']}。", "",
             "三種方法使用完全相同的前處理、文件順序與文件範圍，分別在新的 Python 子程序建置。語料讀取與斷詞包含於計時。", "",
             "| 方法 | 建置秒數 | Peak RSS MiB | RSS增量 MiB | Blocks | 中間檔案數 | 中間檔案 bytes | 最終索引 bytes |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for method in METHODS:
        row = rows[method]
        lines.append(f"| {method.upper()} | {row['build_seconds']:.4f} | {row['peak_rss_bytes']/1048576:.2f} | {row['rss_delta_bytes']/1048576:.2f} | {row['blocks']} | {row['intermediate_files']} | {row['intermediate_bytes']} | {row['final_index_bytes']} |")
    lines += ["", f"本次三個索引的 {b['vocabulary']:,} 個詞與 {b['postings']:,} 個唯一 term-document 關聯完全一致；五組查詢 × 三種模式全部一致。",
              "", "## 實測判讀", "",
              f"在這次設定與機器上，{faster} 的建置時間較短，{less} 的總程序 peak RSS 較低。單次結果不代表所有語料、容量與機器皆如此；請搭配多次執行及其他容量的實測表。",
              "最終 JSONL + dictionary 的實體大小可能因排序與 offset 位數不同而略有差異；正確性以逐詞 postings 與 canonical 語義 SHA256 比對。",
              "", "## 六個作業問題", "",
              "1. **最大的差異**：BSBI 先將 token 轉成全域 termID/docID pairs，分塊排序後彙整；SPIMI 讀到 term 直接更新當塊 dictionary/postings，寫出前只排序詞典鍵。兩者都需要合併磁碟局部索引。",
              "2. **BSBI 為何排序 pairs**：使相同 termID 相鄰，且 docID 有序，以建立去重 postings，並讓多路合併可以循序讀取局部索引。本實作保留第一塊排序前後 pairs 與 termID 對照作為證據。",
              "3. **SPIMI 如何避免大量 pairs 排序**：每個 token 直接進入其 term 的 postings；同塊同文件重複詞不重複加入。輸出時排序 dictionary keys；這不等於排序全部 token-level pairs。跨塊重複 docID 在 merge 去除。",
              "4. **有限記憶體如何處理大集合**：流式逐篇讀取，容量或文件數達限即寫出 partial index，清空當塊緩衝；merge 每輪只開啟 fan-in 個輸入。此處是受控緩衝實驗，並非 OS 硬性記憶體封頂。",
              f"5. **本次哪種較有效率**：本 run 的時間由 {faster} 較低，RSS 由 {less} 較低。原因需結合 blocks、中間檔案與容量分析：BSBI 每次詞出現皆產生 pair，SPIMI 計去重 posting，因此相同 entry capacity 不等於相同 byte budget 或相同 block 數；不能只將差異歸因於排序。",
              "6. **文件增至 100,000 或 1,000,000 的可能問題**：以下是外推而非實測。更多 blocks 增加 I/O、merge 輪次與磁碟空間；BSBI 全域 term map、docID 驗證集合與最終 dictionary 會成長；高頻詞 postings 與單篇 token 仍可能很大。可再採壓縮 postings、串流逐 docID 合併、磁碟詞典、外部 docID 驗證及更精確的 byte budget。未聲稱這份 Reuters 實驗已驗證百萬篇可擴展性。",
              "", "## 量測範圍與限制", "",
              "- capacity 是 BSBI token-level pairs 或 SPIMI 局部唯一 posting 的條目數；不是 MB，不能當作精確相同的記憶體預算。另有相同文件數 block 上限。",
              "- Peak RSS 為全新子程序的總 working set，包含 Python、imports、詞典及各種緩衝；RSS增量只是 peak 減建置前 RSS。Windows 使用 OS peak working set；其他平台為 5ms 抽樣，可能漏掉短暫峰值。",
              "- 一篇文件的 tokens、BSBI global term map、seen docID set、final dictionary、每個 merge input 當前詞的 postings 與合併後單詞 list 均不受 entry capacity 封頂。",
              "- 保留 partial 與所有 merge pass 以供教學核對，中間檔案 bytes 是保留檔案總大小，不是磁碟 I/O bytes 或瞬間最高磁碟使用。",
              "- 基本索引是一次記憶體參考實作；BSBI/SPIMI 的 corpus、前處理及查詢規則相同，檔案無壓縮，布林檢索以數字 docID 升冪返回，並非相關性排名。",
              f"- 全語料共 21,578 篇，本 run 依設定索引前 {config['document_limit']:,} 篇；原 ModApte split 與 topics 僅保留作資料欄位，不參與文字或篩選。詞表依索引範圍重新建立，未沿用 HW4 train-only 詞表。",
              "- 多次執行共享 OS page cache，並非冷磁碟測試；參考批次輪替方法順序。時間及記憶體是本機觀察值。",
              "", "## 查詢一致性", "", "| 查詢 | 模式 | Basic | BSBI | SPIMI | 一致 |", "|---|---|---:|---:|---:|---|"]
    for case in manifest["validation"]["query_cases"]:
        counts = case["counts"]
        lines.append(f"| {case['query']} | {case['mode']} | {counts['basic']} | {counts['bsbi']} | {counts['spimi']} | {'是' if case['consistent'] else '否'} |")
    return "\n".join(lines) + "\n"


def build_run(run_id, document_limit=21578, block_docs=1000, capacity=50000,
              merge_fan_in=32, method_order=METHODS, progress=None):
    if isinstance(document_limit, bool) or not isinstance(document_limit, int) or not 1 <= document_limit <= 21578:
        raise ValueError("文件數必須介於 1 與 21,578")
    cfg = BuildConfig(block_docs, capacity, merge_fan_in)
    if sorted(method_order) != sorted(METHODS):
        raise ValueError("Method order must contain basic, bsbi, spimi exactly once")
    output = run_path(run_id)
    dataset = verify_data(include_raw=True)
    sources = source_hashes()
    output.mkdir(parents=True, exist_ok=False)
    config = {"document_limit": document_limit, "block_docs": block_docs, "capacity": capacity, "merge_fan_in": merge_fan_in}
    manifest = {"status": "building", "run_id": run_id, "created_at_utc": _now(), "config": config,
                "dataset_sha256": dataset["documents_sha256"],
                "dataset_manifest_sha256": sha256(ROOT / "data/reuters-21578/manifest.json"),
                "preprocessing_sha256": preprocessing_hashes(), "source_sha256": sources,
                "versions": {name: version(name) for name in ("regex", "psutil", "streamlit")},
                "host": {"platform": platform.platform(), "python": platform.python_version(), "logical_cpus": os.cpu_count()},
                "method_order": list(method_order), "methods": {}}
    write_json(output / "manifest.json", manifest)
    try:
        for i, method in enumerate(method_order):
            if progress:
                progress(stage="building", method=method, completed_methods=i)
            print(f"[{i+1}/3] {method} — {document_limit} documents", flush=True)
            command = [sys.executable, "-B", "-X", "utf8", "-m", "ir_hw5.worker", method,
                       str(output / method), "--document-limit", str(document_limit), "--block-docs", str(block_docs),
                       "--capacity", str(capacity), "--merge-fan-in", str(merge_fan_in)]
            subprocess.run(command, cwd=ROOT, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                           check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            stats = read_json(output / method / "stats.json")
            stats.update(read_json(output / method / "measurement.json"))
            if stats["documents"] != document_limit:
                raise ValueError("Unexpected indexed document count")
            manifest["methods"][method] = stats
            write_json(output / "manifest.json", manifest)
        if progress:
            progress(stage="validating", method="", completed_methods=3)
        readers = {method: IndexReader(output / method) for method in METHODS}
        signatures = {method: reader.signature() for method, reader in readers.items()}
        cases = []
        for query in load_queries():
            words = terms(query["text"])
            for mode in ("SINGLE", "AND", "OR"):
                text = words[0] if mode == "SINGLE" else query["text"]
                results = {method: reader.query(text, mode) for method, reader in readers.items()}
                cases.append({"query_id": query["id"], "query": text, "mode": mode,
                              "terms": results["basic"]["terms"],
                              "counts": {method: len(result["ids"]) for method, result in results.items()},
                              "consistent": results["basic"]["ids"] == results["bsbi"]["ids"] == results["spimi"]["ids"]})
        validation = {"all_equal": len(set(signatures.values())) == 1 and all(c["consistent"] for c in cases),
                      "semantic_sha256": signatures, "query_cases": cases,
                      "note": "Full semantic comparison against the basic index; scripts/verify_hw5.py separately checks a direct corpus oracle."}
        if not validation["all_equal"]:
            raise ValueError("Index semantic comparison failed")
        if source_hashes() != sources or verify_data()["documents_sha256"] != dataset["documents_sha256"]:
            raise ValueError("Source or data changed during indexing")
        manifest["validation"] = validation
        manifest["status"] = "complete"
        manifest["completed_at_utc"] = _now()
        manifest["measurement_policy"] = "Fresh process per algorithm; streamed corpus read and preprocessing included; shared OS cache; no compression."
        write_json(output / "validation.json", validation)
        columns = ("documents", "vocabulary", "postings", "build_seconds", "peak_rss_bytes", "baseline_rss_bytes", "rss_delta_bytes", "blocks", "intermediate_files", "intermediate_bytes", "final_index_bytes")
        write_csv(output / "comparison.csv", [{"algorithm": method, **{key: manifest["methods"][method][key] for key in columns}} for method in METHODS])
        write_csv(output / "query_validation.csv", [{"query": c["query"], "mode": c["mode"], **c["counts"], "consistent": c["consistent"]} for c in cases])
        (output / "REPORT.md").write_text(_report(manifest), encoding="utf-8")
        manifest["artifacts_sha256"] = {path.relative_to(output).as_posix(): sha256(path) for path in sorted(output.rglob("*"))
                                        if path.is_file() and path.name != "manifest.json"}
        write_json(output / "manifest.json", manifest)
        print(f"Complete: {run_id}; semantic SHA256 {signatures['bsbi']}", flush=True)
        return manifest
    except BaseException as error:
        manifest.update(status="failed", error=str(error), failed_at_utc=_now())
        write_json(output / "manifest.json", manifest)
        raise


def summarize_runs():
    from .catalog import load_run
    groups = {}
    for item in available_runs():
        if not item["run_id"].startswith("reference-"):
            continue
        row = load_run(item["run_id"])
        cfg = row["config"]
        for method, stats in row["methods"].items():
            key = (cfg["document_limit"], cfg["block_docs"], cfg["capacity"], cfg["merge_fan_in"], method)
            groups.setdefault(key, []).append(stats)
    rows = []
    for (docs, block, capacity, fan, method), items in sorted(groups.items()):
        rows.append({"documents": docs, "block_docs": block, "capacity": capacity, "merge_fan_in": fan,
                     "algorithm": method, "repeats": len(items),
                     **{f"median_{key}": median(x[key] for x in items) for key in ("build_seconds", "peak_rss_bytes", "blocks", "intermediate_bytes", "final_index_bytes")},
                     "min_build_seconds": min(x["build_seconds"] for x in items), "max_build_seconds": max(x["build_seconds"] for x in items)})
    write_csv(ROOT / "reports/benchmark_summary.csv", rows)
    write_json(ROOT / "reports/benchmark_summary.json", {"created_at_utc": _now(), "rows": rows,
               "note": "Reference experiments only; medians and range of repeated fresh-process runs, warm/unspecified OS cache."})
    return rows
