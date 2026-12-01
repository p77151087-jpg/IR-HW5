"""Follow a term through the verified artifacts of a saved index build."""

from dataclasses import dataclass
from itertools import islice
import json
from pathlib import Path

import pandas as pd
import streamlit as st

from .block_memory import BSBITermTableMemory, estimate_block_memory, estimate_bsbi_term_table
from .catalog import run_path
from .data import get_document
from .io import read_json
from .ram_split_experiment import ram_split_path
from .ram_split_total_indexing import BLOCK_AND_TERM_TABLE
from .stage_comparison import PHASE_METHODS, format_size, summarize_merge_passes
from .text import document_text, terms
from .ui_steps import step_picker
from .view_runs import index_reader_for_artifacts


EXAMPLE_TERM = "cocoa"
EXAMPLE_DOCUMENT = 1
BUILD_STEPS = {
    "read": "讀取與斷詞",
    "collect": "在 RAM 累積",
    "threshold": "檢查切塊門檻",
    "sort": "排序與去重",
    "spill": "寫出局部索引",
    "merge": "多路合併",
    "final": "寫出最終索引",
    "query": "從索引找文件",
}
BASIC_STEPS = ("read", "collect", "sort", "final", "query")
SINGLE_METHODS = ("bsbi", "spimi", "basic")
COMPARE_METHODS = ("basic", "bsbi", "spimi")
VIEW_LABELS = {"compare": "三種方法並排", "single": "單一方法"}
FLUSH_LABELS = {
    "pair_capacity": "原始配對數達門檻",
    "posting_capacity": "去重後的文件 ID 數達門檻",
    "document_capacity": "達到每塊文件上限",
    "ram_budget": "估算用量達到 RAM 門檻",
    "end_of_input": "已讀完所有文件",
}
RAM_COMPONENTS = (
    ("pair_array", "配對陣列（含預留空位）"),
    ("pair_tuples", "配對元組（詞編號、文件 ID）"),
    ("hash_table", "詞到清單的雜湊表"),
    ("term_strings", "詞字串"),
    ("posting_lists", "各詞的倒排清單（含預留空位）"),
    ("document_ids", "文件 ID 整數物件"),
)


@dataclass(frozen=True)
class _BuildFiles:
    directory: Path
    fingerprints: dict
    stats: dict


def _build_files(root, subdirectory, run, stats):
    prefix = f"{subdirectory}/"
    fingerprints = {name.removeprefix(prefix): digest for name, digest in run["artifacts_sha256"].items()
                    if name.startswith(prefix)}
    return _BuildFiles(root / subdirectory, fingerprints, stats)


def _walkthrough_files(run, ram_run, trial):
    builds = {}
    if run is not None:
        root = run_path(run["run_id"])
        methods = ("basic",) if ram_run is not None else COMPARE_METHODS
        for method in methods:
            if method in run["methods"]:
                builds[method] = _build_files(root, method, run, run["methods"][method])
    if ram_run is not None:
        root = ram_split_path(ram_run["run_id"])
        for sample in ram_run["trials"]:
            if sample["trial"] == trial and sample["method"] in ("bsbi", "spimi"):
                method = sample["method"]
                builds[method] = _build_files(root, f"trial-{trial}/{method}", ram_run, sample)
    return builds


def _steps(method):
    return BASIC_STEPS if method == "basic" else tuple(BUILD_STEPS)


def _align_step():
    method = None
    if st.session_state.get("build-view") == "single":
        method = st.session_state.get("trace_method", st.session_state.get("build-single-method", "bsbi"))
    steps = _steps(method)
    phase = st.session_state.get("build-active-phase", "read")
    if phase not in steps:
        phase = "sort" if phase == "threshold" else "final"
    st.session_state["build-step"] = steps.index(phase)


def _show_route(steps, active):
    labels = []
    for index, phase in enumerate(steps, 1):
        current = ' aria-current="step"' if phase == active else ""
        labels.append(f"<li{current}>{index}. {BUILD_STEPS[phase]}</li>")
    st.markdown(f'<ol class="build-flow" aria-label="建置流程">{"".join(labels)}</ol>', unsafe_allow_html=True)


def _storage_columns():
    ram, disk = st.columns(2, border=True)
    ram.markdown("**記憶體 RAM**")
    disk.markdown("**磁碟**")
    return ram, disk


def _artifact(directory, fingerprints, name):
    if name not in fingerprints:
        return None
    path = (directory / name).resolve()
    if not path.is_relative_to(directory.resolve()):
        raise ValueError("建置紀錄指向實驗目錄外的檔案。")
    return path


def _local_postings(path, wanted_key):
    if path is None or wanted_key is None:
        return None
    with path.open(encoding="utf-8") as source:
        for line in source:
            key, ids = json.loads(line)
            if key == wanted_key:
                return ids
            if key > wanted_key:
                break
    return []


def _document_list(ids):
    visible = "、".join(str(doc_id) for doc_id in ids[:6])
    if len(ids) > 6:
        visible += f"…（共 {len(ids):,} 篇）"
    return visible or "沒有符合的文件"


def _show_posting(column, key, ids):
    if ids is None:
        column.info("這組紀錄沒有儲存這筆範例。")
    elif ids:
        column.code(json.dumps([key, ids[:6]], ensure_ascii=False), language="json", wrap_lines=True)
        if len(ids) > 6:
            column.caption(f"文件清單節錄前 6 個 ID，共 {len(ids):,} 個。")
    else:
        column.caption(f"這份索引沒有 `{EXAMPLE_TERM}` 的記錄。")


def _read_example(ram, disk, document, tokens, compact):
    ram.markdown(f"文件 {EXAMPLE_DOCUMENT} 斷詞後有 **{len(tokens):,} 個詞**，`{EXAMPLE_TERM}` 出現 **{tokens.count(EXAMPLE_TERM)} 次**。")
    preview_count = 6 if compact else 12
    ram.code(" · ".join(tokens[:preview_count]) or "沒有可索引的詞", language=None, wrap_lines=True)
    if len(tokens) > preview_count:
        ram.caption(f"斷詞結果節錄前 {preview_count} 個詞。")
    disk.markdown(f"**文件 {EXAMPLE_DOCUMENT}**　{document['title']}")
    if not compact:
        preview = " ".join(document.get("body", "").split())
        if preview:
            disk.write(preview[:160] + ("…" if len(preview) > 160 else ""))
    disk.caption("從 `documents.jsonl` 讀一筆 Reuters 新聞。")


def _collect_example(ram, disk, method, key, first, tokens):
    active_tokens = tokens[:first["pairs"]] if first else tokens
    count = active_tokens.count(EXAMPLE_TERM)
    if len(active_tokens) < len(tokens):
        ram.caption(f"第一塊包含文件 {EXAMPLE_DOCUMENT} 的前 {len(active_tokens):,} 個詞。")

    if method == "bsbi":
        ram.markdown("用全域字典取得詞編號，每遇到一次詞就加一筆 `(詞編號, 文件 ID)`。")
        if key is not None and count:
            pairs = ", ".join([f"({key}, {EXAMPLE_DOCUMENT})"] * min(count, 3))
            ram.code(f"{EXAMPLE_TERM} → 詞編號 {key}\n[{pairs}{', …' if count > 3 else ''}]",
                     language=None, wrap_lines=True)
            ram.caption(f"光是文件 {EXAMPLE_DOCUMENT} 的 `{EXAMPLE_TERM}` 就累積 {count} 筆配對。")
        ram.write("同一個詞編號跨區塊沿用，合併才能對齊。")
    else:
        if method == "spimi":
            ram.markdown("區塊雜湊表以詞為鍵，查到清單就附加新的文件 ID。末尾已有同一文件時就略過。")
        else:
            ram.markdown("整份索引用一張字典。每個詞對應一個文件 ID 集合（set），加入相同 ID 時集合仍只留一份。")
        if count:
            ids = f"[{EXAMPLE_DOCUMENT}]" if method == "spimi" else f"{{{EXAMPLE_DOCUMENT}}}"
            ram.code(f"{EXAMPLE_TERM} → {ids}", language=None, wrap_lines=True)
            ram.caption(f"這段讀到 {count} 次 `{EXAMPLE_TERM}`，只增加 1 個文件 ID。")
    if not count:
        ram.caption(f"第一塊的這段詞還未讀到 `{EXAMPLE_TERM}`。")

    disk.markdown("**來源新聞**　`documents.jsonl`。")
    if method == "basic":
        disk.caption("最終索引會在讀完全部文件後寫出。")
    else:
        disk.caption("第一個局部索引等到達門檻或讀完整批語料時寫出。")


def _threshold_example(ram, disk, method, config, first):
    if first is None:
        disk.info("這組實驗沒有局部索引紀錄。")
        return
    bsbi = method == "bsbi"
    count = first["pairs"] if bsbi else first["postings"]
    unit = "原始配對" if bsbi else "去重後的詞與文件關聯"
    reason = FLUSH_LABELS.get(first["reason"], first["reason"])
    ram.markdown(f"**第一塊的寫檔原因**　{reason}")
    budget = config.get("block_budget_bytes")
    if budget is not None:
        used = first.get("budget_used_bytes", first["block_bytes"])
        label = "索引資料門檻" if config.get("block_budget_scope") == BLOCK_AND_TERM_TABLE else "每塊預算"
        excess = f"，比預算多 {used - budget:,} B" if used > budget else ""
        ram.markdown(f"**{label} {budget / 1024 ** 2:g} MiB**（{budget:,} B）。"
                     f"寫檔前估算 **{used:,} B**{excess}。")
        ram.markdown(f"第一塊涉及 **{first['documents']:,} 篇文件**，累積 **{count:,} 筆{unit}**。")
        ram.caption("加入資料後才檢查預算，同一篇文件可以跨塊。")
    else:
        ram.markdown(f"累積 **{count:,} / {config['capacity']:,} 筆{unit}**，涉及 **{first['documents']:,} 篇文件**。")
        ram.write(f"每塊也有 {config['block_docs']:,} 篇的上限，讀完一篇再檢查。條目門檻逐詞檢查，同一篇可以跨塊。")
    disk.markdown("**局部索引 0 檔**。第一塊先在 RAM 整理，再寫到磁碟。")
    if budget is None:
        disk.caption("這組實驗的門檻按條目計數。")


def _show_ram_breakdown(container, builds, first_blocks, config):
    container.markdown("**第一塊寫檔前的 RAM 分項**")
    budget_includes_table = config.get("block_budget_scope") == BLOCK_AND_TERM_TABLE
    reports = {}
    term_table = None
    for method, block in first_blocks.items():
        build = builds[method]
        name = block["file"]
        path = _artifact(build.directory, build.fingerprints, name)
        components = estimate_block_memory(method, path, build.fingerprints[name], block) if path else None
        if components is None:
            container.caption(f"{PHASE_METHODS[method]} 的分項用量無法與實驗紀錄核對。")
            continue
        reports[method] = components
        if method == "bsbi":
            if budget_includes_table:
                term_table = BSBITermTableMemory(block["term_table_bytes"], block["shared_document_id_bytes"])
                continue
            index = _artifact(build.directory, build.fingerprints, "index.jsonl")
            if index is not None:
                term_table = estimate_bsbi_term_table(
                    path, build.fingerprints[name], block, index, build.fingerprints["index.jsonl"]
                )
    if not reports:
        return

    rows = []
    for component, label in RAM_COMPONENTS:
        sizes = {method: parts[component] for method, parts in reports.items() if component in parts}
        if sizes:
            rows.append((label, sizes))
    block_bytes = {method: sum(parts.values()) for method, parts in reports.items()}
    rows.append(("區塊小計（計入切塊預算）", block_bytes))

    if "bsbi" in reports:
        if budget_includes_table:
            container.markdown(
                "BSBI 用配對區塊和全域詞編號表的合計來判斷何時寫檔。"
                "寫完只清空配對，全域詞表留在 RAM，下一塊繼續占用預算。"
            )
        else:
            container.markdown(
                "這組實驗以寫檔後可清空的區塊資料判斷何時寫檔。"
                "BSBI 的全域詞編號表跨塊保留，供各塊沿用同一套詞編號。"
            )
        if term_table is None:
            container.caption("這組實驗的全域詞編號表用量無法由建置紀錄重建。")
    if term_table is not None:
        shared = term_table.shared_document_id_bytes
        table_scope = "計入切塊預算" if budget_includes_table else "切塊預算外"
        rows.append((f"全域詞編號表（{table_scope}）", {"bsbi": term_table.table_bytes, "spimi": 0}))
        if shared:
            rows.append(("扣除共用的整數物件", {"bsbi": -shared}))
        bsbi_total = block_bytes["bsbi"] + term_table.table_bytes - shared
        total_label = "估算合計（用於切塊判斷）" if budget_includes_table else "估算合計（區塊＋全域詞編號表）"
        rows.append((total_label, {**block_bytes, "bsbi": bsbi_total}))
        if budget_includes_table:
            container.markdown(
                f"第一塊寫檔前，BSBI 的全域詞表占 **{term_table.table_bytes / 1024 ** 2:.2f} MiB**，"
                f"配對區塊占 **{block_bytes['bsbi'] / 1024 ** 2:.2f} MiB**。"
            )
        elif "spimi" in reports:
            spimi_total = block_bytes["spimi"]
            container.markdown(
                f"各自第一塊寫檔前，**BSBI {bsbi_total / 1024 ** 2:.2f} MiB**、"
                f"**SPIMI {spimi_total / 1024 ** 2:.2f} MiB**，相差 "
                f"**{abs(bsbi_total - spimi_total) / 1024 ** 2:.2f} MiB**。"
            )

    container.table([
        {"RAM 用量項目": label, **{
            PHASE_METHODS[method]: f"{sizes[method]:,} B" if method in sizes else "—"
            for method in reports
        }}
        for label, sizes in rows
    ], hide_index=True, border="horizontal")

    if term_table is not None:
        vocabulary = first_blocks["bsbi"].get("global_vocabulary", first_blocks["bsbi"]["vocabulary"])
        container.caption(
            f"BSBI 全域表在這一步有 {vocabulary:,} 個詞，"
            "包含詞到編號的字典、編號到詞的陣列、詞字串和編號整數。"
        )

    if {"bsbi", "spimi"}.issubset(reports):
        bsbi = first_blocks["bsbi"]
        share = reports["bsbi"]["pair_tuples"] / bsbi["block_bytes"]
        duplicates = bsbi["tokens"] - bsbi["postings"]
        container.markdown(
            f"BSBI 的配對元組占第一塊約 **{share:.0%}**，其中 **{duplicates:,} 筆**是同一詞、同一篇文件的重複配對。"
            "SPIMI 讓同個詞共用一個詞鍵和一份清單，同詞在同篇只存一個文件 ID，因此同一預算能容納更多文件。"
        )
    source = ("合計採用建置當下記錄的估算用量。" if budget_includes_table else
              "區塊小計經實驗紀錄核對。全域詞編號表由最終索引按詞編號重建估算。")
    container.caption(source + "斷詞、排序及合併緩衝的用量另計。")


def _pair_details(trace):
    details = st.expander("查看排序前後的配對明細", key="build-pair-details", on_change="rerun")
    if not details.open:
        return
    with details:
        term_names = {entry["term_id"]: entry["term"] for entry in trace.get("term_id_examples", [])}
        before, after = st.columns(2)
        for column, title, key in ((before, "排序前的前 24 筆", "raw_pairs"), (after, "排序後的前 24 筆", "sorted_pairs")):
            rows = [{"詞": term_names.get(term_id, "—"), "詞編號": term_id, "文件 ID": doc_id}
                    for term_id, doc_id in trace.get(key, [])]
            column.markdown(f"**{title}**")
            column.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")


def _example_record(directory, fingerprints):
    names = ("index.jsonl", "dictionary.json")
    if any(_artifact(directory, fingerprints, name) is None for name in names):
        return None
    reader = index_reader_for_artifacts(directory, fingerprints)
    return reader.dictionary.get(EXAMPLE_TERM), tuple(reader.query(EXAMPLE_TERM, "SINGLE")["ids"])


def _basic_sort_example(ram, disk, stats, record):
    ram.markdown(f"讀完 **{stats['documents']:,} 篇**後，整份字典留在 RAM。"
                 "輸出時排序詞鍵，把各詞的文件 ID 集合排成清單。")
    if record is not None and record[1]:
        ram.caption(f"`{EXAMPLE_TERM}` 的有序文件清單")
        ram.code(_document_list(record[1]), language=None, wrap_lines=True)
    disk.write("最終索引準備寫出。程式按詞序逐行寫入有序的文件清單。")


def _sort_example(ram, disk, method, key, first, path, trace, *, compact, ram_split):
    if first is None:
        ram.info("這組實驗沒有區塊資料。")
        return

    if method == "bsbi":
        ram.markdown("配對先按詞編號、再按文件 ID 排序。同一詞會排在一起，掃過一遍即可分組並去重。")
        if not compact and trace.get("raw_pairs") and trace.get("sorted_pairs"):
            def preview(name):
                return "  ".join(f"({term}, {doc})" for term, doc in trace[name][:6])

            ram.code(f"排序前的前 6 筆\n{preview('raw_pairs')}\n\n排序後的前 6 筆\n{preview('sorted_pairs')}",
                     language=None, wrap_lines=True)
        ram.caption(f"第一塊把 {first['pairs']:,} 筆配對整理成 {first['postings']:,} 筆去重後的詞與文件關聯。")
        disk.write("局部索引準備寫出。程式掃過排序後的配對，把每個詞編號的文件清單逐行寫出。")
    else:
        ram.markdown(f"文件清單已在讀入時按詞分組。第一塊有 **{first['vocabulary']:,} 個不同詞**，先將這些詞鍵排序。")
        if ram_split:
            ram.write("文件按 ID 遞增讀入，加入清單時就去重並保持順序。")
        else:
            ram.write("這組實作在寫出每個詞時，也整理該詞的文件 ID 順序並去重。")
        if not compact and path is not None:
            with path.open(encoding="utf-8") as source:
                first_keys = [str(json.loads(line)[0]) for line in islice(source, 6)]
            if first_keys:
                ram.code(" · ".join(first_keys), language=None, wrap_lines=True)
                ram.caption("從第一個局部索引檔核對排序後的前 6 個詞鍵。")
        disk.write("局部索引準備寫出。程式按詞鍵順序逐行寫出詞和文件清單。")
    ids = _local_postings(path, key)
    if ids:
        ram.caption(f"第一塊中 `{EXAMPLE_TERM}` 整理後的文件清單")
        ram.code(_document_list(ids), language=None, wrap_lines=True)
    if not compact and method == "bsbi" and trace.get("raw_pairs"):
        _pair_details(trace)


def _spill_example(ram, disk, method, key, blocks, path, *, compact):
    if not blocks:
        disk.info("這組實驗沒有局部索引紀錄。")
        return
    first = blocks[0]
    if method == "bsbi":
        ram.write("第一塊寫完後清空配對陣列，保留全域詞編號表。下一塊遇到同一個詞時沿用編號。")
        if compact and key is not None:
            ram.code(f"{EXAMPLE_TERM} → 詞編號 {key}", language=None, wrap_lines=True)
    else:
        ram.write("第一塊寫完後清空當塊雜湊表和清單。後續詞在下一塊重新累積。")
        if compact:
            ram.code("區塊字典 = {}", language=None, wrap_lines=True)
    if not compact:
        ram.caption("繼續處理後續的詞，直到全部文件讀完。")
    disk.markdown(f"第一個局部索引檔 `{first['file']}`（{format_size(first['bytes'])}）。")
    if not compact:
        disk.write("JSONL 每行是一筆資料。這裡每行放一個詞鍵和該詞在這塊出現的文件 ID。")
    if method == "bsbi" and key is not None:
        disk.caption(f"詞編號 {key} 對應 `{EXAMPLE_TERM}`。")
    _show_posting(disk, key, _local_postings(path, key))
    disk.caption(f"建置過程共寫出 {len(blocks):,} 個局部索引。")
    if compact:
        return
    details = st.expander("查看各區塊的筆數、原因與檔名", key="build-block-records", on_change="rerun")
    if details.open:
        with details:
            st.dataframe(pd.DataFrame([{
                "區塊": block["block"], "涉及文件數": block["documents"], "讀到的詞次數": block["pairs"],
                "去重後的詞與文件關聯": block["postings"], "檔案大小": format_size(block["bytes"]),
                **({"寫檔前 RAM 估算（B）": block.get("budget_used_bytes", block["block_bytes"])}
                   if "block_bytes" in block else {}),
                "寫檔原因": FLUSH_LABELS.get(block["reason"], block["reason"]), "檔名": block["file"],
            } for block in blocks]), hide_index=True, width="stretch")


def _merge_example(ram, disk, directory, fingerprints, method, key, blocks, stages, *, compact):
    if not stages:
        if len(blocks) == 1:
            ram.write("只有一個區塊，直接把它當成最終輸出的來源。")
            disk.code(blocks[0]["file"], language=None, wrap_lines=True)
        else:
            disk.info("這組實驗沒有合併紀錄。")
        return

    passes = summarize_merge_passes(stages)
    group = stages[0]
    key_kind = "詞編號" if method == "bsbi" else "詞字串"
    if compact:
        ram.write(f"每檔暫存一列。用最小堆比較{key_kind}，合併同詞的文件清單並去重。")
    else:
        ram.write(f"用最小堆挑出各檔目前最小的{key_kind}。取出一列就從同一檔補讀下一列。"
                  "把同詞的有序文件清單合併，重複 ID 只留一次。")
    if method == "bsbi":
        ram.caption("全域詞編號表留在 RAM，供最後還原成詞。")
    disk.markdown(f"第一輪第一組讀 **{len(group['input_files'])} 檔**，寫成 `{group['output_file']}`。")
    examples = []
    for name in group["input_files"]:
        ids = _local_postings(_artifact(directory, fingerprints, name), key)
        if ids:
            examples.append((name, ids))
            if len(examples) == 2:
                break
    if examples:
        block_numbers = {block["file"]: block["block"] for block in blocks}
        ram.caption(f"這組含 `{EXAMPLE_TERM}` 的輸入範例（至多 2 檔）。")
        for name, ids in examples:
            number = block_numbers.get(name)
            label = f"第 {number} 塊" if number is not None else name
            ram.markdown(f"**{label}**　{_document_list(ids)}")
    combined = _local_postings(_artifact(directory, fingerprints, group["output_file"]), key)
    if combined:
        disk.caption(f"整組合併後的 `{EXAMPLE_TERM}` 文件清單")
        disk.code(_document_list(combined), language=None, wrap_lines=True)

    if compact:
        rounds = [row for _, row in sorted(passes.items())]
        counts = [rounds[0]["inputs"], *(row["outputs"] for row in rounds)]
        chain = " → ".join(f"{count:,}" for count in counts)
        disk.caption(f"共 {len(passes)} 輪，檔案數 {chain}。")
        return
    st.markdown("**每輪處理幾個檔案**")
    st.table([{
        "輪次": number, "讀入": f"{row['inputs']:,} 檔",
        "寫出": f"{row['outputs']:,} 檔", "寫出大小": format_size(row["bytes"]),
    } for number, row in sorted(passes.items())], hide_index=True, border="horizontal")
    st.caption("一輪可以分多組完成。下一輪用上一輪的輸出繼續合併，直到剩一份。")


def _final_example(ram, disk, method, record):
    if record is None:
        disk.info("這組實驗沒有可顯示的最終索引檔。")
        return
    entry, ids = record
    ram.write({
        "bsbi": "讀取整理完成的清單時，用全域詞表把詞編號還原成詞字串。",
        "spimi": "逐詞讀取整理完成的清單，直接沿用原來的詞字串。",
        "basic": "將完整字典按詞序輸出，逐詞把文件 ID 集合排序成清單。",
    }[method])
    ram.write("每寫一行，就記下這個詞的起始位置和文件數，累積成最後的詞典。")
    if entry:
        ram.code(json.dumps({EXAMPLE_TERM: entry}, ensure_ascii=False, indent=2), language="json", wrap_lines=True)
    ram.caption("offset 是索引檔的起始位元組。df 是含這個詞的文件數。")
    disk.markdown("**索引檔 `index.jsonl`**　每一行存一個詞和它的文件清單。")
    _show_posting(disk, EXAMPLE_TERM, ids)
    disk.markdown("**詞典 `dictionary.json`**　存著每個詞的 offset 和 df。")


def _query_example(ram, disk, record):
    if record is None:
        disk.info("這組實驗沒有可顯示的最終索引檔。")
        return
    entry, ids = record
    if entry:
        ram.markdown(f"用詞典查 `{EXAMPLE_TERM}`，取得位置 **{entry['offset']:,} bytes** 和文件數 **{entry['df']:,} 篇**。")
        disk.write(f"在 `index.jsonl` 從檔案開頭移動 {entry['offset']:,} 個位元組，再讀一行載入文件清單。")
    else:
        ram.write(f"詞典裡沒有 `{EXAMPLE_TERM}`，回傳空清單。")
    if ids:
        ram.markdown(f"**搜尋 `{EXAMPLE_TERM}` 找到 {len(ids):,} 篇新聞。**")
        ram.code(_document_list(ids), language=None, wrap_lines=True)
        if EXAMPLE_DOCUMENT in ids:
            ram.caption(f"結果包含起點的文件 {EXAMPLE_DOCUMENT}。")


def _basic_without_blocks(ram, disk, phase, record):
    if phase == "threshold":
        ram.write(f"繼續把 `{EXAMPLE_TERM}` 的文件 ID 加入整份字典的集合，直到讀完整批語料。")
    else:
        ram.write("整份字典留在 RAM，每個詞對應一個文件 ID 集合。")
        if record is not None and record[1]:
            ids = record[1]
            sample = ", ".join(map(str, ids[:3])) + (", …" if len(ids) > 3 else "")
            ram.code(f"{EXAMPLE_TERM} → {{{sample}}}", language=None, wrap_lines=True)
            ram.caption(f"這個集合共 {len(ids):,} 個文件 ID。")
    disk.write("局部索引與合併檔共 **0 檔**。")


def _block_records(directory, fingerprints, ram_split):
    path = _artifact(directory, fingerprints, "blocks.json")
    blocks = read_json(path) if path else []
    if isinstance(blocks, dict):
        blocks = blocks.get("blocks", [])
    if ram_split:
        return [{**block, "pairs": block["tokens"], "bytes": block["file_bytes"]} for block in blocks]
    return blocks


def _render_step(phase, method, build, ram, disk, *, config, example, compact):
    """Render a step and return its first block at the threshold step."""
    if phase in ("read", "collect") and example is None:
        ram.info("目前無法讀取示範新聞。")
        return
    if phase == "read":
        document, tokens = example
        _read_example(ram, disk, document, tokens, compact)
        return

    directory, fingerprints = build.directory, build.fingerprints
    if phase == "final":
        _final_example(ram, disk, method, _example_record(directory, fingerprints))
        return
    if phase == "query":
        _query_example(ram, disk, _example_record(directory, fingerprints))
        return
    if method == "basic":
        if phase == "collect":
            _collect_example(ram, disk, method, EXAMPLE_TERM, None, example[1])
        else:
            record = _example_record(directory, fingerprints) if phase != "threshold" else None
            if phase == "sort":
                _basic_sort_example(ram, disk, build.stats, record)
            else:
                _basic_without_blocks(ram, disk, phase, record)
        return

    ram_split = "block_budget_bytes" in config
    blocks = _block_records(directory, fingerprints, ram_split)
    first = blocks[0] if blocks else None
    if phase == "threshold":
        _threshold_example(ram, disk, method, config, first)
        return first

    needs_trace = phase == "merge" or (method == "bsbi" and not ram_split)
    trace_path = _artifact(directory, fingerprints, "trace.json") if needs_trace else None
    trace = read_json(trace_path) if trace_path else {}
    key = EXAMPLE_TERM
    if method == "bsbi":
        if ram_split:
            # IDs are assigned in order of first occurrence. Cocoa occurs in the source's first document.
            first_terms = dict.fromkeys(example[1]) if example is not None else {}
            key = next((index for index, term in enumerate(first_terms) if term == EXAMPLE_TERM), None)
        else:
            key = next((item["term_id"] for item in trace.get("term_id_examples", []) if item["term"] == EXAMPLE_TERM), None)

    if phase == "collect":
        _collect_example(ram, disk, method, key, first, example[1])
    elif phase == "merge":
        _merge_example(ram, disk, directory, fingerprints, method, key, blocks,
                       trace.get("merge_stages", []), compact=compact)
    else:
        path = _artifact(directory, fingerprints, first["file"]) if first else None
        if phase == "sort":
            _sort_example(ram, disk, method, key, first, path, trace, compact=compact, ram_split=ram_split)
        else:
            _spill_example(ram, disk, method, key, blocks, path, compact=compact)


def _operation(phase, method, stats):
    if phase == "sort":
        return {"basic": "讀完整批後排序", "bsbi": "排序配對", "spimi": "排序詞鍵"}[method]
    if method == "basic" and phase not in BASIC_STEPS:
        return {"threshold": "持續累積，略過切塊", "spill": "略過局部寫檔", "merge": "略過合併"}[phase]
    if phase == "merge":
        return "合併並寫檔" if stats["merge_passes"] else "直接使用局部檔"
    return BUILD_STEPS[phase]


def _render_comparison(phase, builds, config, example):
    methods = [method for method in COMPARE_METHODS if method in builds]
    with st.container(key="build-method-comparison"):
        st.markdown("**記憶體 RAM**")
        memory_columns = st.columns(len(methods), border=True)
        breakdown = st.container() if phase == "threshold" and "block_budget_bytes" in config else None
        st.markdown("**磁碟**")
        disk_columns = st.columns(len(methods), border=True)
        first_blocks = {}
        for method, ram, disk in zip(methods, memory_columns, disk_columns):
            title = PHASE_METHODS[method]
            ram.markdown(f"**{title}**")
            ram.caption(f"這一步 · {_operation(phase, method, builds[method].stats)}")
            disk.markdown(f"**{title}**")
            first = _render_step(phase, method, builds[method], ram, disk, config=config, example=example, compact=True)
            if breakdown is not None and first is not None:
                first_blocks[method] = first
        if first_blocks:
            _show_ram_breakdown(breakdown, builds, first_blocks, config)


def build_walkthrough(run, *, ram_run=None, trial=1):
    """Render only the selected stage of a fingerprint-verified build."""
    try:
        builds = _walkthrough_files(run, ram_run, trial)
        if not builds:
            st.info("這組實驗沒有可展示的建置紀錄。")
            return
        config = ram_run if ram_run is not None else run["config"]
        if "build-view" not in st.session_state and "build-active-phase" in st.session_state:
            _align_step()
        view_labels = VIEW_LABELS if len(builds) == 3 else {**VIEW_LABELS, "compare": "並排比較"}
        view = st.radio("檢視方式", tuple(view_labels), format_func=view_labels.get, horizontal=True,
                        key="build-view", on_change=_align_step)
        method = None
        if view == "single":
            methods = tuple(name for name in SINGLE_METHODS if name in builds)
            preferred = st.session_state.get("build-single-method", "bsbi")
            method = st.radio("建置方法", methods, index=methods.index(preferred) if preferred in methods else 0,
                              format_func=PHASE_METHODS.get, horizontal=True, key="trace_method", on_change=_align_step)
            st.session_state["build-single-method"] = method
        steps = _steps(method)
        index = step_picker(tuple(BUILD_STEPS[phase] for phase in steps), key="build-step")
        phase = steps[index]
        st.session_state["build-active-phase"] = phase
        _show_route(steps, phase)
        st.subheader(BUILD_STEPS[phase])
        needs_example = phase in ("read", "collect") or (
            ram_run is not None and method in (None, "bsbi") and phase in ("sort", "spill", "merge")
        )
        document = get_document(EXAMPLE_DOCUMENT) if needs_example else None
        example = (document, terms(document_text(document))) if document is not None else None
        if phase == "read":
            st.write("依文件編號讀入新聞，用標題和內文斷詞，統一大小寫並過濾停用詞。")
        if view == "compare":
            _render_comparison(phase, builds, config, example)
        else:
            ram, disk = _storage_columns()
            first = _render_step(phase, method, builds[method], ram, disk, config=config, example=example, compact=False)
            if first is not None and "block_budget_bytes" in config:
                _show_ram_breakdown(st, builds, {method: first}, config)
    except (OSError, ValueError, KeyError) as error:
        st.warning(f"無法讀取建置紀錄。{error}")
