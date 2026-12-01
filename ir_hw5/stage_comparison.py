"""Compare work recorded at each stage of a verified index build."""

from statistics import median

import altair as alt
import pandas as pd
import streamlit as st

from .catalog import run_path
from .controlled_phase_experiment import controlled_phase_path
from .io import read_json, sha256
from .phase_experiment import load_phase_measurements
from .phase_measurement import PHASES
from .ram_split_experiment import METHODS as RAM_METHODS, MIB, ram_split_path
from .ram_split_phase_experiment import RUNS as RAM_PHASE_RUNS, ram_split_phase_path
from .ram_split_phase_measurement import RAM_PHASES
from .ui_steps import step_picker
from .view_runs import load_controlled_phase_run, load_ram_split_phase_run, load_run


PHASE_METHODS = {"basic": "Basic", "bsbi": "BSBI", "spimi": "SPIMI"}
BASIC_PHASE_REFERENCE = "phase-n21578-c50000-r1"
PHASE_DESCRIPTIONS = {
    "input": "三種方法讀取同一批新聞，將標題與內文拆成可搜尋的詞。",
    "collect": "BSBI 在 RAM 裡一筆筆存詞和文件的配對。Basic 和 SPIMI 讀到詞時就更新它的文件清單。",
    "block_sort": "BSBI 將整塊的配對排序。SPIMI 把這一塊的詞按字序排好。Basic 到最後寫出整份索引時才排序。",
    "spill": "把這一塊整理好的詞與文件清單寫到磁碟。這裡也計入各詞清單的排序、去重和檔案編碼。",
    "merge": "讀取已寫出的局部索引，把不同檔案中同一個詞的文件編號合成一份清單。",
    "final": "寫出搜尋會用到的兩個檔案。索引存文件清單，詞典記下每份清單的位置。",
    "overhead": "程式開始時準備建置，完成後保存統計與流程紀錄。",
}


def _recorded_json(directory, fingerprints, relative_path):
    if relative_path in fingerprints:
        return read_json(directory / relative_path)
    return None


def format_size(byte_count):
    if byte_count >= 1024 * 1024:
        return f"{byte_count / (1024 * 1024):,.2f} MiB"
    return f"{byte_count:,} B"


def _stage_values(method, stats, blocks, stages):
    input_summary = f"{stats['documents']:,} 篇文件 · {stats['tokens']:,} 個斷詞結果"

    if method == "basic":
        memory_work = f"整份表累積 {stats['postings']:,} 筆詞與文件的關聯"
        partial_writes = "0 個局部索引"
    elif blocks is None:
        memory_work = partial_writes = "這組實驗未保留區塊明細"
    else:
        key = "pairs" if method == "bsbi" else "postings"
        entries = [block[key] for block in blocks]
        action = "排序配對" if method == "bsbi" else "直接累積文件 ID"
        memory_work = f"{action} {sum(entries):,} 筆 · 最大一塊 {max(entries, default=0):,} 筆"
        partial_size = sum(block["bytes"] for block in blocks)
        partial_writes = f"{len(blocks):,} 個局部索引 · {format_size(partial_size)}"

    if method == "basic":
        merge_work = "0 輪 · 0 個合併檔"
    elif stages is None:
        merge_work = "這組實驗未保留合併明細"
    elif stages:
        passes = max(stage["pass"] for stage in stages)
        merge_size = sum(stage["bytes"] for stage in stages)
        merge_work = f"{passes:,} 輪 · 寫出 {len(stages):,} 個合併檔 · {format_size(merge_size)}"
    else:
        merge_work = "0 輪 · 0 個合併檔"

    output_summary = (f"{stats['postings']:,} 筆文件 ID · 清單 {format_size(stats['index_bytes'])} · "
                      f"詞典 {format_size(stats['dictionary_bytes'])}")
    return [input_summary, memory_work, partial_writes, merge_work, output_summary]


def summarize_merge_passes(stages):
    passes = {}
    for stage in stages or ():
        summary = passes.setdefault(stage["pass"], {"inputs": 0, "outputs": 0, "bytes": 0})
        summary["inputs"] += len(stage["input_files"])
        summary["outputs"] += 1
        summary["bytes"] += stage["bytes"]
    return passes


def _merge_summary(passes, pass_number, stages_available):
    if not stages_available:
        return "未保留合併明細"
    if pass_number not in passes:
        return "未執行這一輪"
    result = passes[pass_number]
    return (f"{result['inputs']:,} 個輸入檔 → {result['outputs']:,} 個輸出檔 · "
            f"寫出 {format_size(result['bytes'])}")


def _phase_cell(row):
    if not row["elapsed_ns"]:
        return "未執行"
    rss = row["peak_rss_bytes"]
    memory = format_size(rss) if rss is not None else "未取到 RAM 樣本"
    return f"{row['elapsed_ns'] / 1_000_000_000:.3f} 秒 · {memory}"


def _phase_medians(samples, phases):
    results = {}
    for phase in phases:
        records = [row["phases"][phase] for row in samples]
        peaks = [record["peak_rss_bytes"] for record in records if record["peak_rss_bytes"] is not None]
        results[phase] = {
            "elapsed_ns": median(record["elapsed_ns"] for record in records),
            "peak_rss_bytes": median(peaks) if peaks else None,
        }
    return results


def _ram_phase_medians(trials):
    comparison = {}
    for method in RAM_METHODS:
        samples = sorted((row for row in trials if row["method"] == method), key=lambda row: row["trial"])
        comparison[method] = {"phases": _phase_medians(samples, RAM_PHASES), "workload": dict(samples[0]["workload"]),
                              "build_seconds": median(row["build_seconds"] for row in samples)}
    return comparison


def ram_split_phase_comparison(reference):
    """Show the timed repeat of the active RAM experiment when available."""
    candidates = []
    reference_id = reference["run_id"]
    for path in RAM_PHASE_RUNS.glob("*/manifest.json"):
        try:
            item = read_json(path)
        except (OSError, ValueError):
            continue
        if (item.get("status") == "complete" and item.get("run_id") == path.parent.name
                and item.get("reference_run") == reference_id):
            candidates.append((item.get("created_at_utc", ""), item["run_id"]))
    if not candidates:
        return None
    _, run_id = max(candidates)
    try:
        profile = load_ram_split_phase_run(run_id)
        if profile["reference_manifest_sha256"] != sha256(ram_split_path(reference_id) / "manifest.json"):
            raise ValueError("參考實驗的指紋不符。")
        summary = _ram_phase_medians(profile["trials"])
        directory = ram_split_phase_path(run_id)
        for method in RAM_METHODS:
            blocks = _recorded_json(directory, profile["artifacts_sha256"], f"trial-1/{method}/blocks.json")
            if blocks is None:
                raise ValueError("缺少第 1 次建置的區塊紀錄。")
            summary[method]["workload"].update(
                partial_rows=sum(block["vocabulary"] for block in blocks),
                partial_postings=sum(block["postings"] for block in blocks),
            )
    except (OSError, ValueError, KeyError) as error:
        st.warning(f"RAM 切塊逐步量測無法讀取。{error}")
        return None

    st.subheader(f"{profile['block_budget_bytes'] / MIB:g} MiB RAM 切塊逐步量測")
    st.caption(f"{profile['documents']:,} 篇 Reuters · 最多同時合併 {profile['merge_fan_in']} 檔 · "
               f"各跑 {profile['repetitions']} 次。每格是累計時間與各次尖峰 RAM 的中位數。")
    st.table(pd.DataFrame([
        {"步驟": title, **{PHASE_METHODS[method]: _phase_cell(summary[method]["phases"][phase])
                         for method in RAM_METHODS}}
        for phase, title in RAM_PHASES.items()
    ]), hide_index=True, border="horizontal")
    st.caption(
        f"尖峰 RAM 是整個程序的最高 RSS 取樣值。程式每 {profile['sample_interval_ms']} ms 嘗試取樣，"
        "階段切換時也取樣，短暫尖峰可能略過。這次另外計時取樣，上方整體比較使用原有量測。"
    )
    details = st.expander("查看各步量測範圍與合併讀寫", key="ram-phase-merge-details", on_change="rerun")
    if details.open:
        with details:
            st.markdown(
                "- **排序**只計 BSBI 的整塊配對排序與 SPIMI 的詞鍵排序。\n"
                "- **局部寫檔**也計入整理文件清單、去重和編碼。\n"
                "- **合併**計入讀取局部索引、合併同詞清單和寫出合併檔。\n"
                "- **最終寫出**計入產生搜尋用的索引與位置詞典。"
            )
            st.caption("以下是第 1 次量測的合併紀錄。讀取量和寫出量以檔案大小計算。")
            st.table(pd.DataFrame([
                {"方法": PHASE_METHODS[method], "合併輪次": row["pass"], "讀取檔數": row["input_files"],
                 "讀取量": format_size(row["input_bytes"]), "寫出檔數": row["output_files"],
                 "寫出量": format_size(row["output_bytes"])}
                for method in RAM_METHODS for row in summary[method]["workload"]["merge_passes"]
            ]), hide_index=True, border="horizontal")
    st.download_button("下載 RAM 切塊逐步量測 CSV",
                       (directory / "phase_comparison.csv").read_bytes(),
                       file_name=f"{run_id}.csv", mime="text/csv", key="download-ram-phase", on_click="ignore")
    return summary


def _phase_charts(measurements, phase):
    methods = [label for method, label in PHASE_METHODS.items() if method in measurements]
    metrics = (
        ("elapsed_ns", "累計時間", "秒", 10 ** 9, 3),
        ("peak_rss_bytes", "尖峰 RAM", "MiB", 1024 ** 2, 2),
    )
    for column, (field, heading, unit, divisor, decimals) in zip(st.columns(2), metrics):
        maximum = max((record[field] or 0 for phases in measurements.values() for record in phases.values()), default=0)
        rows = []
        for method, label in PHASE_METHODS.items():
            if method not in measurements:
                continue
            record = measurements[method][phase]
            value = record[field]
            if not record["elapsed_ns"]:
                display = "未執行"
            elif value is None:
                display = "未取樣"
            else:
                display = f"{value / divisor:.{decimals}f} {unit}"
            rows.append({"方法": label, "數值": (value or 0) / divisor, "實測": display})

        column.markdown(f"**{heading}**")
        base = alt.Chart(pd.DataFrame(rows)).encode(
            x=alt.X("數值:Q", title=unit, scale=alt.Scale(domain=[0, (maximum or divisor) / divisor * 1.35], nice=False),
                    axis=alt.Axis(tickCount=5)),
            y=alt.Y("方法:N", title=None, sort=methods),
        )
        bars = base.mark_bar(size=16, cornerRadiusEnd=3).encode(
            color=alt.Color("方法:N", scale=alt.Scale(domain=list(PHASE_METHODS.values()),
                                                     range=["#33658a", "#a5501c", "#107e78"]),
                            legend=None),
            tooltip=[alt.Tooltip("方法:N"), alt.Tooltip("實測:N")],
        )
        labels = base.mark_text(align="left", dx=5, baseline="middle").encode(text="實測:N")
        chart = (bars + labels).properties(height=160)
        column.altair_chart(chart, width="stretch", alt=f"{PHASES[phase]}的{heading}")


def _phase_details(measurements, run, directory, *, key, download_label):
    details = st.expander("查看所有步驟的數值與下載", key=f"{key}-all-steps", on_change="rerun")
    if not details.open:
        return
    with details:
        differences = {
            phase: (measurements["bsbi"][phase]["elapsed_ns"] - measurements["spimi"][phase]["elapsed_ns"]) / 1e9
            for phase in PHASES
        }
        rows = [{
            "步驟": name,
            **{label: _phase_cell(measurements[method][phase])
               for method, label in PHASE_METHODS.items() if method in measurements},
            "BSBI − SPIMI（秒）": f"{differences[phase]:+.3f}",
        } for phase, name in PHASES.items()]
        st.table(pd.DataFrame(rows), hide_index=True, border="horizontal")
        if "phase_comparison.csv" in run["artifacts_sha256"]:
            st.download_button(
                download_label,
                (directory / "phase_comparison.csv").read_bytes(),
                file_name=f"{run['run_id']}-phase-comparison.csv",
                mime="text/csv",
                key=f"{key}-download",
                on_click="ignore",
            )


@st.fragment
def phase_comparison(run_id):
    """Display the original entry-based stage measurement."""
    try:
        run = load_run(run_id)
        measurements = load_phase_measurements(run)
    except (OSError, ValueError, KeyError) as error:
        st.warning(f"無法驗證逐步量測：{error}")
        return
    if measurements is None:
        st.info("沒有可用的逐步量測。")
        return

    phase = tuple(PHASES)[step_picker(tuple(PHASES.values()), key="historical-performance-step")]
    st.write(PHASE_DESCRIPTIONS[phase])
    _phase_charts(measurements, phase)
    st.caption(
        f"同一步重複執行的時間會加總。RAM 約每 {run['phase_profile']['sample_interval_ms']} ms 取樣，"
        "顯示當時整個程序的最高取樣值。切換步驟時，兩張圖各自維持相同刻度。"
    )
    _phase_details(measurements, run, run_path(run_id), key="historical-profile", download_label="下載逐步量測 CSV")


def _controlled_phase_explanation(phase, run):
    bsbi, spimi = (run["workload"][method] for method in RAM_METHODS)
    if phase == "input":
        return ("三種方法用同一套讀取與斷詞。讀一篇、再累積一篇，兩步交替進行。"
                "讀到後面的文件時，RAM 也算進前面已累積的索引。")
    if phase == "collect":
        policy = ("每次更新後也會估算索引用量，BSBI 計入全域詞表。" if run["mode"] == "ram" else
                  "兩種方法在相同的文件分界寫檔。")
        return ("BSBI 累積每次出現的詞與文件配對。SPIMI 用雜湊表找到該詞的清單，"
                "在讀入時去掉同篇重複的詞。Basic 把整份索引留到最後。" + policy)
    if phase == "block_sort":
        return (f"BSBI 各塊共排序 **{bsbi['sort_items']:,} 筆配對**，"
                f"SPIMI 共排序 **{spimi['sort_items']:,} 個詞鍵**。"
                "排序時，待寫的區塊已經在 RAM。Basic 的排序計在最終寫出。")
    if phase == "spill":
        return (f"BSBI 分組並去重後寫出 **{bsbi['blocks']:,} 檔**，"
                f"SPIMI 整理各詞的文件清單並寫出 **{spimi['blocks']:,} 檔**。"
                "這一步也計入資料編碼。每寫完一塊就清空該塊，BSBI 仍保留全域詞表。")
    if phase == "merge":
        routes = [" → ".join(f"{count:,}" for count in
                             [work["blocks"], *(row["outputs"] for row in work["merge_passes"])])
                  for work in (bsbi, spimi)]
        traffic = [sum(row["read_bytes"] + row["write_bytes"] for row in work["merge_passes"])
                   for work in (bsbi, spimi)]
        return (f"BSBI 的檔數是 **{routes[0]}**，SPIMI 是 **{routes[1]}**。"
                f"局部索引分別有 **{bsbi['partial_rows']:,}** 和 **{spimi['partial_rows']:,}** 行，"
                f"合併讀寫總量分別是 **{format_size(traffic[0])}** 和 **{format_size(traffic[1])}**。"
                "兩者逐行讀，再把同詞的清單合併並去重。RAM 會留著各檔的讀取緩衝與正在合併的清單。")
    if phase == "final":
        return ("程式寫出完整索引，同時建立整份查詢詞典，最後序列化寫檔。"
                "這會有詞典與暫存資料同時待在 RAM。Basic 還保留整份索引，BSBI 保留全域詞編號表來還原詞。")
    return "這一步合計程式開始和收尾時的短操作。RAM 數字包含當時仍留在程序中的物件，對取樣時點很敏感。"


def controlled_phase_comparison(run_id):
    try:
        run = load_controlled_phase_run(run_id)
        measurements = {
            method: _phase_medians([row for row in run["trials"] if row["method"] == method], PHASES)
            for method in RAM_METHODS
        }
    except (OSError, ValueError, KeyError) as error:
        st.warning(f"無法驗證逐步量測。{error}")
        return
    try:
        basic = load_run(BASIC_PHASE_REFERENCE)
        if (basic["config"]["document_limit"] == run["documents"]
                and basic["dataset_sha256"] == run["provenance"]["dataset_sha256"]):
            measurements["basic"] = load_phase_measurements(basic)["basic"]
    except (OSError, ValueError, KeyError):
        st.caption("Basic 的整批對照暫時無法驗證。")

    condition = (f"{run['block_budget_bytes'] / MIB:g} MiB（含 BSBI 全域詞表）" if run["mode"] == "ram" else
                 f"最多 {run['block_limit']:,} 塊（每塊最多 {run['block_docs']:,} 篇）")
    st.caption(f"{run['documents']:,} 篇 Reuters · {condition} · 每組最多合併 {run['merge_fan_in']} 檔")
    st.caption(
        f"BSBI 和 SPIMI 各跑 {run['repetitions']} 次，逐步取中位數。"
        + ("Basic 沿用同批文件的單次整批建置作對照。" if "basic" in measurements else "")
    )
    phase = tuple(PHASES)[step_picker(tuple(PHASES.values()), key="performance-step")]
    st.markdown(_controlled_phase_explanation(phase, run))
    _phase_charts(measurements, phase)
    st.caption(
        f"每輪把同一步的時間加總。尖峰 RAM 是該步整個建置程序的最高取樣值，"
        f"約每 {run['sample_interval_ms']} ms 取樣，短暫高峰可能落在兩次取樣之間。"
    )
    _phase_details(measurements, run, controlled_phase_path(run_id), key="controlled-profile",
                   download_label="下載 BSBI 與 SPIMI 逐次量測 CSV")


def stage_comparison(run):
    """Show recorded work and files for the selected run."""
    st.subheader("各步處理量與檔案大小")
    st.caption(f"取自所選實驗的 `{run['run_id']}`。")
    directory = run_path(run["run_id"])
    fingerprints = run.get("artifacts_sha256", {})
    table = {"建置步驟": ["1. 讀取與斷詞", "2. 在記憶體整理", "3. 寫出局部索引",
                        "4. 合併局部索引", "5. 寫出最終索引"]}
    table["Basic"] = _stage_values("basic", run["methods"]["basic"], None, None)
    stage_logs = {}
    for method in ("bsbi", "spimi"):
        blocks = _recorded_json(directory, fingerprints, f"{method}/blocks.json")
        if isinstance(blocks, dict):
            blocks = blocks.get("blocks")
        trace = _recorded_json(directory, fingerprints, f"{method}/trace.json")
        stages = trace.get("merge_stages") if trace is not None else None
        stage_logs[method] = stages
        table[method.upper()] = _stage_values(method, run["methods"][method], blocks, stages)
    st.table(pd.DataFrame(table), hide_index=True, border="horizontal")
    st.caption("第二步的筆數是各塊合計。BSBI 數排序前的配對，SPIMI 數塊內去重的文件 ID。")

    bsbi = summarize_merge_passes(stage_logs["bsbi"])
    spimi = summarize_merge_passes(stage_logs["spimi"])
    if bsbi or spimi:
        st.markdown("**每一輪合併**")
        st.table(pd.DataFrame([
            {"合併輪次": number,
             "BSBI": _merge_summary(bsbi, number, stage_logs["bsbi"] is not None),
             "SPIMI": _merge_summary(spimi, number, stage_logs["spimi"] is not None)}
            for number in sorted(bsbi.keys() | spimi.keys())
        ]), hide_index=True, border="horizontal")
