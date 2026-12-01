"""Four-page, read-first interface for the HW5 indexing experiments."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from html import escape
import json
from pathlib import Path
import re

import altair as alt
import pandas as pd
import streamlit as st

from .assignment_answers import ram_split_assignment_answers
from .block_count_experiment import RUNS as BLOCK_COUNT_RUNS, block_count_path
from .build_walkthrough import build_walkthrough
from .catalog import available_runs, load_queries, run_path
from .controlled_phase_experiment import RUNS as CONTROLLED_PHASE_RUNS
from .data import corpus_manifest, corpus_summary, get_document
from .io import read_json
from .jobs import job_status, list_jobs, start_job
from .ram_budget_experiment import RUNS as RAM_BUDGET_RUNS, load_ram_budget_run, ram_budget_path
from .ram_split_experiment import RUNS as RAM_SPLIT_RUNS, ram_split_path
from .ram_split_total_indexing import BLOCK_AND_TERM_TABLE
from .stage_comparison import (
    controlled_phase_comparison, format_size, phase_comparison, ram_split_phase_comparison, stage_comparison,
)
from .text import TOKEN_RE, document_text, normalize, terms
from .view_runs import clear_run_verifications, index_reader, load_block_count_run, load_ram_split_run, load_run


PAGES = ("資料概況", "索引建置", "效能比較", "查詢驗證")
PERFORMANCE_VIEW = "performance-view"
RAM_COMPARISON = "RAM 切塊比較"
BLOCK_COMPARISON = "固定區塊數比較"
PHASE_COMPARISON = "逐步效能"
METHODS = {"basic": "基本倒排索引", "bsbi": "BSBI", "spimi": "SPIMI"}
CAPACITY_LABEL = "條目門檻設定值"
CAPACITY_UNITS = {"BSBI": "原始詞與文件配對", "SPIMI": "各詞去重後的文件 ID"}
CAPACITY_NOTE = f"BSBI 數{CAPACITY_UNITS['BSBI']}。SPIMI 數{CAPACITY_UNITS['SPIMI']}。"
CONDITION_FIELDS = {
    "document_limit": "文件數",
    "capacity": "容量",
    "block_docs": "每 block 文件上限",
    "merge_fan_in": "單次合併檔案上限",
}
DEFAULT_CONDITION = ("condition", 21578, 50000, 1000, 16)
PAGE_COPY = {
    "資料概況": ("從新聞開始，理解倒排索引", "閱讀 Reuters 原文，核對文字前處理與索引範圍。"),
    "索引建置": ("三種方法怎麼建立倒排索引", "從讀入一篇新聞開始，跟著一個詞走到搜尋結果。"),
    "效能比較": ("比較索引建置的時間與記憶體", "查看 BSBI 與 SPIMI 的六項作業比較，或切換到逐步效能。"),
    "查詢驗證": ("BSBI 和 SPIMI 找到同一批文件嗎？", "比對兩份索引的文件 ID 與命中總詞數，逐篇核對原文。"),
}
CSS = """
<style>
:root { --ink:#183b4b; --accent:#107e78; --paper:#fbfcfa; }
.stApp { background:var(--paper); }
[data-testid="stSidebar"] { background:#eef4f2; border-right:1px solid #dce7e3; }
.block-container { padding-top:2.4rem; max-width:1480px; padding-bottom:4rem; }
h1,h2,h3 { color:var(--ink); letter-spacing:-.025em; }
h1 { font-size:2.2rem !important; font-weight:750 !important; }
h2 { font-size:1.45rem !important; }
h3 { font-size:1.12rem !important; }
[data-testid="stMetric"] { background:white; padding:1rem 1.2rem; border:1px solid #dfe9e4; border-radius:14px; }
[data-testid="stMetricValue"] { color:var(--ink); font-size:1.8rem; }
.eyebrow { color:#107e78; font-weight:700; font-size:.73rem; letter-spacing:.16em; margin-bottom:.55rem; }
.hero-copy { color:#607781; margin-top:-.3rem; margin-bottom:1.6rem; }
.sidebar-brand { color:#183b4b; font-size:1.25rem; font-weight:800; line-height:1.25; padding:.5rem 0 1rem; }
.sidebar-brand span { color:#107e78; font-size:.75rem; letter-spacing:.12em; }
.stButton button[kind="primary"], .stFormSubmitButton button[kind="primary"] { background:#107e78; border-color:#107e78; }
[data-testid="stDataFrame"] { border-radius:9px; }
.build-flow { display:flex; flex-wrap:wrap; gap:.4rem; list-style:none; padding:0 !important; margin:.65rem 0 1rem; }
.build-flow li { padding:.28rem .6rem; border:1px solid #dce7e3; border-radius:6px; color:#385660; background:#eef4f2; font-size:.83rem; }
.build-flow li[aria-current="step"] { background:var(--accent); border-color:var(--accent); color:white; font-weight:650; }
.st-key-build-method-comparison { overflow-x:auto; }
.st-key-build-method-comparison [data-testid="stHorizontalBlock"] { flex-wrap:nowrap; min-width:22rem; gap:.65rem; }
.st-key-build-method-comparison [data-testid="stColumn"] { flex:1 1 0; width:auto; min-width:0; overflow-wrap:anywhere; }
.st-key-query-summary [data-testid="stHorizontalBlock"] { flex-wrap:nowrap; gap:.6rem; }
.st-key-query-summary [data-testid="stColumn"] { flex:1 1 0; width:auto; min-width:0; }
.st-key-query-summary [data-testid="stMetric"] { padding:.65rem .85rem; }
.query-results { display:grid; gap:.55rem; }
.query-result { border:1px solid #dce7e3; border-radius:10px; background:white; }
.query-result > summary {
    display:grid; grid-template-columns:.6rem minmax(0,1fr) auto; gap:.25rem .65rem;
    align-items:baseline; padding:.7rem .9rem; cursor:pointer; border-radius:inherit; list-style:none;
}
.query-result > summary::-webkit-details-marker { display:none; }
.query-result > summary::before {
    content:""; width:.42rem; height:.42rem; border:solid var(--accent); border-width:0 2px 2px 0;
    transform:rotate(-45deg); align-self:center;
}
.query-result[open] > summary::before { transform:rotate(45deg); }
.query-result > summary:hover { background:#f2f8f5; }
.query-result > summary:focus-visible { outline:2px solid var(--accent); outline-offset:-2px; }
.query-result-title { grid-column:2; font-weight:700; overflow-wrap:anywhere; }
.query-result-total { grid-column:3; color:#086a65; white-space:nowrap; font-variant-numeric:tabular-nums; }
.query-result-meta, .query-result-words {
    grid-column:2 / -1; display:flex; flex-wrap:wrap; gap:.15rem 1rem; font-size:.875rem;
}
.query-result-meta { color:#4e6875; }
.query-result-words { overflow-wrap:anywhere; }
.query-result-body {
    border-top:1px solid #dce7e3; padding:.9rem 1.15rem; line-height:1.65;
    white-space:pre-wrap; overflow-wrap:anywhere;
}
.query-result mark { background:#ffe38b; color:#2d2819; border-radius:.15em; }
@media (max-width:640px) {
    .st-key-build-method-comparison [data-testid="stColumn"] { padding:.5rem; }
    .st-key-build-method-comparison [data-testid="stColumn"] > [data-testid="stVerticalBlock"] { gap:.55rem; }
    .st-key-build-method-comparison [data-testid="stColumn"] p { font-size:.875rem; line-height:1.45; }
    .st-key-query-summary [data-testid="stMetric"] { padding:.5rem; }
    .st-key-query-summary [data-testid="stMetricValue"] { font-size:1.2rem; }
}
</style>
"""


def _mib(value) -> float:
    return float(value or 0) / (1024 * 1024)


def _downloads(directory: Path):
    files = (("REPORT.md", "下載分析報告", "text/markdown"),
             ("comparison.csv", "下載效能數據", "text/csv"),
             ("query_validation.csv", "下載查詢驗證", "text/csv"))
    present = [(name, label, mime) for name, label, mime in files if (directory / name).is_file()]
    if present:
        cols = st.columns(len(present))
        for col, (name, label, mime) in zip(cols, present):
            col.download_button(label, (directory / name).read_bytes(), file_name=f"{directory.name}-{name}",
                                mime=mime, key=f"download-{name}", width="stretch", on_click="ignore")


def _read_document(doc_id, prefix="article"):
    doc = get_document(str(doc_id))
    if not doc:
        st.info(f"找不到文件 ID {doc_id}。")
        return
    st.markdown(f"**{doc.get('title') or '（無標題）'}**")
    st.caption(f"NEWID {doc['id']} · 原始切分：{doc.get('split', '未標示')} · TITLE + BODY")
    original, processed = st.tabs(["新聞全文", "前處理結果"])
    with original:
        st.text(doc.get("body") or doc.get("title") or "（空文字）")
    with processed:
        tokens = terms(document_text(doc))
        st.caption(f"{len(tokens):,} 個 tokens · {len(set(tokens)):,} 個不同 terms；重複詞在索引內只保留一次文件 ID。")
        st.code(" · ".join(tokens[:400]) or "（沒有有效詞彙）", language=None, wrap_lines=True)
        if len(tokens) > 400:
            st.caption("畫面顯示前 400 個 tokens；索引使用完整文件。")


def _require_run(run):
    if run is None:
        st.info("目前沒有可用的完整索引。請到「索引建置」建立一組新實驗，完成後即可查看與查詢。")
        return False
    return True


def _condition_text(run):
    cfg = run.get("config", {})
    capacity = int(cfg.get("capacity", 0))
    return (f"{int(cfg.get('document_limit', 0)):,} 篇文件 · "
            f"每塊最多 {int(cfg.get('block_docs', 0)):,} 篇 · "
            f"條目門檻為 BSBI {capacity:,} 筆配對、SPIMI {capacity:,} 筆去重 postings · "
            f"每次最多合併 {int(cfg.get('merge_fan_in', 0)):,} 檔")


def _run_caption(run):
    st.caption(f"目前查看 {run['run_id']} · {_condition_text(run)}")


def data_page(manifest, run):
    summary = corpus_summary()
    cols = st.columns(4)
    for col, label, value in zip(cols, ("Reuters 文件", "不同詞彙", "前處理後 tokens", "空文字文件"),
                                 (summary.get("documents", manifest["documents"]), summary.get("vocabulary", 0),
                                  summary.get("tokens", 0), summary.get("empty_documents", 0))):
        col.metric(label, f"{int(value):,}")
    st.write("")
    left, right = st.columns([1.6, 1])
    with left:
        st.subheader("同一套前處理，貫穿建置與查詢")
        st.markdown("**TITLE + BODY → 斷詞 → Unicode／大小寫正規化 → 固定停用詞過濾**")
        st.write("保留數字、否定詞與詞內連字號，不使用 stemming。索引只讀新聞文字；日期、文件 ID 與 topics 不加入詞彙。")
        st.info("每個 term 對應一份已排序、無重複的文件 ID 清單。Dictionary 找到詞，Postings List 找到包含該詞的文件。")
    with right:
        st.subheader("資料範圍")
        counts = summary.get("split_counts", manifest.get("counts", {}))
        st.dataframe(pd.DataFrame([{"原始屬性": name, "文件數": count} for name, count in counts.items()]),
                     hide_index=True, width="stretch")
        st.caption("HW5 可索引完整語料；train／test／unused 在此僅作來源屬性保留。不同方法使用完全相同的文件範圍。")
    st.divider()
    st.subheader("閱讀新聞與前處理結果")
    with st.form("document-form"):
        a, b = st.columns([3, 1])
        doc_id = a.text_input("文件 ID", value="1", key="data_doc_id")
        requested = b.form_submit_button("讀取文件", width="stretch")
    if requested:
        st.session_state["data_current_doc"] = doc_id.strip()
    _read_document(st.session_state.get("data_current_doc", "1"), "data")
    if run:
        st.divider()
        details = st.expander("目前實驗的 Dictionary 與 Postings List", key="data-index-details", on_change="rerun")
        if details.open:
            with details:
                dictionary_panel(run, "data")


def dictionary_panel(run, prefix):
    method = st.selectbox("索引方法", ["bsbi", "spimi", "basic"], format_func=METHODS.get, key=f"{prefix}_method")
    query_term = st.text_input("查看一個詞的 postings", value="oil", key=f"{prefix}_posting_term")
    normalized = list(dict.fromkeys(terms(query_term)))
    if len(normalized) != 1:
        st.caption("請輸入前處理後恰好包含一個 term 的文字。")
        return
    term = normalized[0]
    reader = index_reader(run, method)
    postings = reader.postings(term)
    entry = reader.dictionary.get(term, {})
    st.caption(f"term：{term} · DF：{len(postings):,} · 索引位置：{entry.get('offset', '—')} bytes")
    st.code(json.dumps(postings[:80]) if postings else "[]", language="json", wrap_lines=True)
    if len(postings) > 80:
        st.caption("顯示前 80 個文件 ID。完整清單可下載。")
    st.download_button("下載這個詞的完整 postings", json.dumps({"term": term, "ids": postings}, ensure_ascii=False),
                       file_name=f"{method}-{term[:40]}-postings.json", mime="application/json",
                       key=f"{prefix}_posting_download", on_click="ignore")


def _job_panel():
    jobs = list_jobs()
    if not jobs:
        return
    st.subheader("建置工作")
    for item in jobs[:6]:
        run_id = item.get("run_id") or item.get("name") or ""
        status = job_status(run_id) if run_id else item
        state = status.get("status", "unknown")
        label = {"queued": "排隊中", "running": "執行中", "complete": "已完成", "failed": "失敗"}.get(state, state)
        with st.expander(f"{run_id} · {label}", expanded=state in {"running", "failed"}):
            if state == "complete":
                st.success("索引與驗證已完成，按下重新整理即可在側欄選取。")
            elif state == "failed":
                st.error(status.get("error") or "建置未完成，請查看記錄。")
            else:
                st.info("建置在本機背景執行，完成後將提供索引、效能數據與查詢驗證。")
            tail = status.get("log_tail")
            if tail:
                st.code("\n".join(tail) if isinstance(tail, list) else str(tail), language=None)
    if st.button("重新整理建置狀態", key="refresh-jobs"):
        st.rerun()


@st.fragment
def _build_example(candidates, ram_id):
    ram_run = None
    if ram_id is None:
        run = _latest_view_run(candidates)
        if not _require_run(run):
            return
    else:
        try:
            ram_run = load_ram_split_run(ram_id)
        except (OSError, ValueError, KeyError) as error:
            st.error(f"無法驗證 RAM 切塊的建置紀錄。{error}")
            return
        references = [item for item in candidates
                      if item.get("config", {}).get("document_limit") == ram_run["documents"]
                      and item.get("dataset_sha256") == ram_run["provenance"]["dataset_sha256"]
                      and item.get("methods", {}).get("basic")]
        verified, failures = _verified_group(references, first_only=True)
        for message in failures:
            st.warning(message)
        run = verified[0] if verified else None

    st.subheader("跟著一個詞看實際建置")
    if ram_run is None:
        st.caption(f"實驗 `{run['run_id']}` · 跟著 `cocoa` 看每一步在 RAM 和磁碟上的資料。")
    else:
        st.caption(f"`{ram_run['run_id']}` 第 1 次建置紀錄 · {ram_run['documents']:,} 篇 Reuters · 跟著 `cocoa` 看每一步。")
        budget_mib = _mib(ram_run["block_budget_bytes"])
        if ram_run.get("block_budget_scope") == BLOCK_AND_TERM_TABLE:
            st.markdown(f"**兩種方法共用 {budget_mib:g} MiB 的切塊門檻。** "
                        "BSBI 計入配對區塊和全域詞表，SPIMI 計入區塊詞表和倒排清單。")
        else:
            st.markdown(f"**這組實驗以每塊 {budget_mib:g} MiB 的區塊資料決定何時寫檔。** "
                        "BSBI 的全域詞表用量在第 3 步另外列出。")
        if run is not None:
            st.caption(f"Basic 取同批文件的 `{run['run_id']}` 作對照，在 RAM 一次建整份字典。")
    build_walkthrough(run, ram_run=ram_run)


def build_page(manifest, candidates, ram_id=None, *, allow_index_build=True):
    _build_example(candidates, ram_id)
    if candidates or ram_id is not None:
        st.divider()

    with st.expander("兩篇短文件的教學示範"):
        st.markdown("**教學範例**　文件 1 是 `oil rice oil`，文件 2 是 `oil gold`。用兩個示意區塊來看局部索引如何合併。")
        basic, bsbi, spimi = st.columns(3)
        with basic:
            st.markdown("**Basic · 整份直接建表**")
            st.write("讀到 oil，就用字典找到 oil 的集合，再加入文件 ID。兩篇都讀完才寫出整份索引。")
        with bsbi:
            st.markdown("**BSBI · 先排配對**")
            st.write("假設 oil 編號為 0。第一塊先存兩筆 (0, 1)，排序分組後寫出 0 → [1]。兩塊最後合併。")
        with spimi:
            st.markdown("**SPIMI · 每塊直接建表**")
            st.write("第一塊看到 oil 就加進文件 1。第二次看到 oil 時，清單已有 1。寫出各塊再合併。")
        st.markdown("**三種方法得到同樣的清單**　`gold → [2]`　`oil → [1, 2]`　`rice → [1]`")
        st.caption("例如查 oil，三份索引都會找出文件 1 和 2。這就是「建立相同索引」的意思。各檔的詞可以用不同順序存放。")

    if not allow_index_build:
        st.info("雲端版可瀏覽已完成的建置步驟。新的索引實驗請在本機版啟動。")
        return

    with st.expander("建立新實驗", expanded=not candidates and ram_id is None):
        st.caption("這裡依條目門檻建立新實驗。三種方法用同一批文件。按「開始建置索引」才會開始。")
        with st.form("build-form"):
            run_id = st.text_input("實驗名稱", placeholder="留空自動命名，例如 capacity-50000", key="new_run_name")
            a, b = st.columns(2)
            limit = a.number_input("索引文件數", min_value=1, max_value=int(manifest["documents"]), value=int(manifest["documents"]), step=100, key="build_limit")
            block_docs = b.number_input("每塊文件上限（篇）", min_value=1, max_value=100000, value=1000, step=100, key="build_block_docs")
            capacity = a.number_input("每塊條目門檻", min_value=100, max_value=10000000, value=50000, step=1000, key="build_capacity")
            fan_in = b.number_input("單次合併檔案上限", min_value=2, max_value=128, value=32, step=1, key="build_fan_in")
            st.caption(f"{CAPACITY_NOTE} 兩種方法都在任一門檻達到時寫檔，文件上限在讀完一篇後檢查。程序實際占用的 RAM 另行量測。")
            submitted = st.form_submit_button("開始建置索引", type="primary", width="stretch")
        if submitted:
            name = run_id.strip() or datetime.now().strftime("manual-%Y%m%d-%H%M%S")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
                st.error("實驗名稱請使用 1–64 個英文字母、數字、底線或連字號，並以字母或數字開頭。")
            else:
                try:
                    start_job(name, {"document_limit": int(limit), "block_docs": int(block_docs),
                                     "capacity": int(capacity), "merge_fan_in": int(fan_in)})
                    st.success(f"已啟動 {name}，下方可查看建置記錄。")
                except (ValueError, FileExistsError, RuntimeError, OSError) as exc:
                    st.error(str(exc))
    _job_panel()


def _experiment_key(run):
    if "phase_profile" in run:
        return ("phase", run["run_id"])
    return ("condition", *(run["config"][field] for field in CONDITION_FIELDS))


def _experiment_groups(runs):
    groups = {}
    for run in sorted(runs, key=lambda item: (item.get("created_at_utc", ""), item["run_id"]), reverse=True):
        groups.setdefault(_experiment_key(run), []).append(run)
    return dict(sorted(groups.items()))


def _experiment_label(key):
    if key[0] == "phase":
        return f"逐步量測 · {key[1]}"
    _, documents, capacity, block_docs, merge_fan_in = key
    label = f"{documents:,} 篇 · 條目門檻 {capacity:,}"
    if (block_docs, merge_fan_in) != DEFAULT_CONDITION[-2:]:
        label += f" · 每塊 {block_docs:,} 篇 · 合併 {merge_fan_in:,} 檔"
    return label


def _verified_group(candidates, *, first_only=False):
    verified = []
    failures = []
    for candidate in candidates:
        run_id = candidate["run_id"]
        try:
            run = load_run(run_id)
            if _experiment_key(run) != _experiment_key(candidate):
                raise ValueError("實驗條件已變更，請重新整理實驗清單。")
        except (OSError, ValueError, KeyError) as error:
            failures.append(f"{run_id} 不可使用：{error}")
        else:
            verified.append(run)
            if first_only:
                break
    return verified, failures


def _latest_view_run(candidates):
    verified, failures = _verified_group(candidates, first_only=True)
    for message in failures:
        if verified:
            st.warning(message)
        else:
            st.error(message)
    return verified[0] if verified else None


def _comparison_row(method, values):
    return {"方法": METHODS[method], "建置時間（秒）": float(values.get("build_seconds", 0)),
            "峰值 RSS（MiB）": _mib(values.get("peak_rss_bytes")),
            "RSS 增幅（MiB）": _mib(values.get("rss_delta_bytes")),
            "blocks": int(values.get("blocks", 0)),
            "中間檔案數": int(values.get("intermediate_files", 0)),
            "中間檔案（MiB）": _mib(values.get("intermediate_bytes")),
            "最終索引（MiB）": _mib(values.get("final_index_bytes"))}


def _comparison_rows(run):
    methods = run.get("methods", {})
    return [_comparison_row(method, methods[method]) for method in METHODS if methods.get(method)]


def _group_comparisons(rows):
    """Summarize only rows derived from verified completed run manifests."""
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    groups = [*CONDITION_FIELDS.values(), "方法"]
    return frame.groupby(groups, dropna=False, sort=True).agg(**{
        "重複次數": ("建置時間（秒）", "size"),
        "建置時間中位數（秒）": ("建置時間（秒）", "median"),
        "建置時間最小值（秒）": ("建置時間（秒）", "min"),
        "建置時間最大值（秒）": ("建置時間（秒）", "max"),
        "峰值 RSS 中位數（MiB）": ("峰值 RSS（MiB）", "median"),
        "區塊數中位數": ("blocks", "median"),
    }).reset_index()


def _benchmark_markdown(summary, rows):
    lines = ["# 一般建置實驗重複量測報告", "",
             "本報告直接彙整已通過資料、程式與成品指紋驗證的完整實驗；未通過驗證的實驗不列入。", "",
             "依文件數、條目門檻設定值、每塊文件上限、單次合併檔案上限及方法分組。", "",
             "## 分組量測", ""]
    columns = list(summary.columns)
    headers = [CAPACITY_LABEL if name == CONDITION_FIELDS["capacity"] else name for name in columns]
    lines += ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in columns) + " |"]
    for record in summary.to_dict("records"):
        values = []
        for name in columns:
            value = record[name]
            values.append(f"{value:.4f}" if isinstance(value, float) else str(value))
        lines.append("| " + " | ".join(values) + " |")
    lines += ["", "## 實驗範圍", "", f"共 {len({row['實驗'] for row in rows})} 個完整實驗；每個方法的重複次數見表。", ""]
    lines += [f"- {name}" for name in sorted({row["實驗"] for row in rows})]
    lines += ["", "## 量測限制", "",
              "- 每個方法在獨立程序量測；峰值 RSS 包含 Python、詞典與合併緩衝。",
              f"- {CAPACITY_NOTE} 相同設定值代表兩種方法各自的計數門檻。實際 RAM 使用量另以 MiB 呈現。",
              "- 中位數與最小／最大值呈現本次重複量測；磁碟快取、程序排程與執行環境仍會影響結果。",
              "- 若重複次數為 1，最小值、中位數與最大值相同，不能據此判斷量測穩定度。", ""]
    return "\n".join(lines)


def _condition_medians(trials):
    return trials.groupby("方法", sort=False).median(numeric_only=True).reset_index()


def _completed_benchmark_manifests(root):
    candidates = []
    for path in root.glob("*/manifest.json"):
        try:
            manifest = read_json(path)
        except (OSError, ValueError):
            continue
        if manifest.get("status") == "complete" and manifest.get("run_id") == path.parent.name:
            candidates.append(manifest)
    return candidates


def _available_ram_split_manifests():
    manifests = _completed_benchmark_manifests(RAM_SPLIT_RUNS)
    return sorted((item for item in manifests if type(item.get("block_budget_bytes")) is int), key=lambda item: (
        item.get("block_budget_scope") == BLOCK_AND_TERM_TABLE, -item["block_budget_bytes"],
        item.get("created_at_utc", ""), item["run_id"],
    ), reverse=True)


def _available_ram_split_runs():
    return [item["run_id"] for item in _available_ram_split_manifests()]


def _ram_split_label(run):
    scope = "含 BSBI 全域詞表" if run.get("block_budget_scope") == BLOCK_AND_TERM_TABLE else "只計當前區塊"
    return f"{run['documents']:,} 篇 · {_mib(run['block_budget_bytes']):g} MiB（{scope}）"


def _build_selection(groups):
    ram_options = {("ram", item["run_id"]): item for item in _available_ram_split_manifests()}
    keys = [*ram_options, *groups]
    if not keys:
        st.caption("尚無已完成實驗")
        return [], None

    def label(key):
        if key[0] == "ram":
            return _ram_split_label(ram_options[key])
        return _experiment_label(key)

    default = keys.index(DEFAULT_CONDITION) if not ram_options and DEFAULT_CONDITION in groups else 0
    selected = st.selectbox("展示實驗", keys, index=default, format_func=label, key="build-experiment")
    if selected[0] == "ram":
        reference_keys = sorted(groups, key=lambda key: key != DEFAULT_CONDITION)
        return [run for key in reference_keys for run in groups[key]], selected[1]
    st.caption("使用此條件最近一次通過驗證的索引。")
    return groups[selected], None


def _ram_split_comparison(candidates):
    if not candidates:
        st.info("目前沒有完成的 RAM 切塊量測。")
        return
    labels = {run["run_id"]: _ram_split_label(run) for run in _available_ram_split_manifests()}
    run_id = candidates[0] if len(candidates) == 1 else st.selectbox(
        "RAM 切塊門檻", candidates, format_func=lambda key: labels.get(key, key), key="ram-split-run",
    )
    try:
        run = load_ram_split_run(run_id)
    except (OSError, ValueError, KeyError) as error:
        st.warning(f"RAM 切塊實驗無法讀取。{error}")
        return
    budget_mib = _mib(run["block_budget_bytes"])
    includes_table = run.get("block_budget_scope") == BLOCK_AND_TERM_TABLE
    st.subheader("用相同的索引資料 RAM 預算比較" if includes_table else "用相同的區塊 RAM 預算比較")
    st.caption(f"{run['documents']:,} 篇 Reuters · {budget_mib:g} MiB 切塊門檻 · "
               f"每次最多合併 {run['merge_fan_in']} 檔 · 各跑 {run['repetitions']} 次，前五項取中位數")
    bsbi_scope = "配對區塊和持續保留的全域詞編號表" if includes_table else "目前區塊的配對陣列和文件 ID"
    st.markdown(f"**BSBI** 計入{bsbi_scope}。**SPIMI** 計入目前區塊的雜湊表、詞鍵和倒排清單。"
                "兩種方法都在加入資料後檢查門檻，達到就寫檔。同一篇文件可跨區塊。")
    trials = pd.DataFrame([
        {"輪次": sample["trial"], **_comparison_row(sample["method"], sample),
         "依 RAM 寫出的區塊數": sample["budget_flushes"], "合併輪數": sample["merge_passes"]}
        for sample in run["trials"]
    ]).drop(columns="RSS 增幅（MiB）")
    medians = _condition_medians(trials.drop(columns="輪次"))
    _assignment_comparison(medians)
    st.caption(
        "容器擴張時，寫檔前的估算用量可能超過門檻。"
        "尖峰 RAM 以整個建置程序的 RSS 實測，包含 Python、斷詞、排序和合併緩衝。"
        f"每輪的最終索引及 {run['validation']['checked_queries_per_trial']} 項查詢皆和語料核對通過。"
    )
    phase_summary = ram_split_phase_comparison(run)
    details = st.expander("查看單次結果與每塊的寫檔原因", key="ram-split-details", on_change="rerun")
    if details.open:
        directory = ram_split_path(run_id)
        with details:
            st.dataframe(trials.rename(columns={"blocks": "區塊數"}), hide_index=True, width="stretch")
            trial = st.selectbox("查看哪一輪的切塊紀錄", sorted(trials["輪次"].unique()), key="ram-split-trial")
            for column, method in zip(st.columns(2), ("BSBI", "SPIMI")):
                with column:
                    st.markdown(f"**{method}**")
                    blocks = read_json(directory / f"trial-{trial}" / method.lower() / "blocks.json")
                    st.dataframe([
                        {"區塊": block["block"], "寫檔原因": "達 RAM 門檻" if block["reason"] == "ram_budget" else "讀完剩餘資料",
                         "寫出前估算用量（MiB）": _mib(block.get("budget_used_bytes", block["block_bytes"])),
                         **({"全域詞表（MiB）": _mib(block.get("term_table_bytes", 0))} if includes_table else {}),
                         "涉及文件數": block["documents"],
                         "寫檔大小": format_size(block["file_bytes"])}
                        for block in blocks
                    ], hide_index=True, width="stretch", column_config={
                        "寫出前估算用量（MiB）": st.column_config.NumberColumn(format="%.3f"),
                    })
    st.download_button("下載 RAM 切塊量測 CSV", (ram_split_path(run_id) / "comparison.csv").read_bytes(),
                       file_name=f"{run_id}.csv", mime="text/csv", key="download-ram-split", on_click="ignore")
    ram_split_assignment_answers(run, medians, phase_summary)


def _block_count_comparison():
    candidates = _completed_benchmark_manifests(BLOCK_COUNT_RUNS)
    latest = {}
    for item in sorted(candidates, key=lambda item: (item.get("created_at_utc", ""), item["run_id"])):
        if type(item.get("block_limit")) is int:
            latest[item["block_limit"]] = item["run_id"]
    if not latest:
        st.info("目前沒有完成的固定區塊數量測。")
        return

    block_limit = st.selectbox("局部索引區塊上限", sorted(latest),
                               format_func=lambda limit: f"{limit:,} 塊", key="block-count-limit")
    run_id = latest[block_limit]
    try:
        run = load_block_count_run(run_id)
    except (OSError, ValueError, KeyError) as error:
        st.warning(f"固定區塊數實驗無法讀取。{error}")
        return

    st.markdown(
        f"兩種方法處理同樣的 **{run['documents']:,} 篇文件**，用相同的文件分界寫檔。"
        f"選擇最多 **{block_limit:,} 塊**時，每塊最多 **{run['block_docs']:,} 篇**。"
    )
    st.caption(f"各跑 {run['repetitions']} 次，數值取中位數。尖峰 RAM 為整個建置程序的 RSS，"
               "包含 Python、詞表、排序與合併緩衝。")
    trials = pd.DataFrame([
        {"輪次": row["trial"], **_comparison_row(row["method"], row), "合併輪數": row["merge_passes"]}
        for row in run["trials"]
    ]).drop(columns="RSS 增幅（MiB）")
    _assignment_comparison(_condition_medians(trials.drop(columns="輪次")))
    st.caption(f"每輪的最終索引與 {run['validation']['checked_queries_per_trial']} 項查詢皆通過語料核對。")
    details = st.expander("查看單次量測", key="block-count-trials", on_change="rerun")
    if details.open:
        with details:
            st.dataframe(trials.rename(columns={"blocks": "區塊數"}), hide_index=True, width="stretch")
    st.download_button("下載固定區塊數量測 CSV", (block_count_path(run_id) / "comparison.csv").read_bytes(),
                       file_name=f"{run_id}.csv", mime="text/csv", key="download-block-count", on_click="ignore")


def _ram_budget_comparison():
    candidates = sorted((path.parent.name for path in RAM_BUDGET_RUNS.glob("*/comparison.csv")), reverse=True)
    if not candidates:
        return
    expander = st.expander("相同 RAM 預算實驗", key="ram-budget-comparison", on_change="rerun")
    if not expander.open:
        return
    with expander:
        run_id = candidates[0]
        if len(candidates) > 1:
            run_id = st.selectbox("RAM 預算實驗", candidates, key="ram-budget-run")
        try:
            run = load_ram_budget_run(run_id)
        except (OSError, ValueError, KeyError) as error:
            st.warning(f"RAM 預算實驗無法讀取。{error}")
            return
        trials = pd.DataFrame([
            {"輪次": row["trial"], "方法": METHODS[row["method"]], "建置時間（秒）": row["build_seconds"],
             "尖峰 RAM（MiB）": _mib(row["peak_rss_bytes"]), "區塊數": row["blocks"],
             "合併輪數": row["merge_passes"], "每塊條目門檻": row["capacity"]}
            for row in run["trials"]
        ])
        st.caption(f"{run['documents']:,} 篇 Reuters · 程序 RAM 上限 {run['budget_mib']} MiB · "
                   f"最多同時合併 {run['merge_fan_in']} 檔 · 各跑 {trials['輪次'].nunique()} 次取中位數")
        number_format = {
            "建置時間（秒）": st.column_config.NumberColumn(format="%.3f"),
            "尖峰 RAM（MiB）": st.column_config.NumberColumn(format="%.2f"),
            **{name: st.column_config.NumberColumn(format="%d") for name in ("區塊數", "合併輪數", "每塊條目門檻")},
        }
        summary = _condition_medians(trials.drop(columns="輪次"))
        summary["門檻單位"] = summary["方法"].map(CAPACITY_UNITS)
        st.dataframe(summary, hide_index=True, width="stretch", column_config=number_format)
        st.caption(
            f"先用未設上限的預跑為各方法選出可留 {run['calibration_headroom_mib']} MiB 餘裕的最大候選門檻，"
            "再套用相同 Windows 常駐記憶體上限正式量測。兩種方法按各自選定的計數門檻切塊，讀完再寫出最後一塊。"
            f"每輪索引與 {run['validation']['checked_queries_per_trial']} 項查詢都已和原始語料核對。"
        )
        if st.checkbox("顯示每輪實測", key="ram-budget-trials"):
            trials["門檻單位"] = trials["方法"].map(CAPACITY_UNITS)
            st.dataframe(trials, hide_index=True, width="stretch", column_config=number_format)
        st.download_button("下載 RAM 預算實驗 CSV", (ram_budget_path(run_id) / "comparison.csv").read_bytes(),
                           file_name=f"{run_id}.csv", mime="text/csv", key="download-ram-budget", on_click="ignore")


def _single_run_report(run_id):
    directory = run_path(run_id)
    report = directory / "REPORT.md"
    if report.is_file():
        st.markdown(report.read_text(encoding="utf-8"))
    _downloads(directory)


def _trend_row(frame, x_field, x_title, *, logarithmic=False):
    if frame.empty:
        st.info("這組固定條件目前沒有已驗證的數據。")
        return

    methods = ["Basic", "BSBI", "SPIMI"]
    palette = alt.Scale(domain=methods, range=["#33658a", "#a5501c", "#107e78"])
    dashes = alt.Scale(domain=methods, range=[[1, 0], [7, 3], [2, 2]])
    x = alt.X(
        f"{x_field}:Q",
        title=x_title,
        axis=alt.Axis(values=sorted(frame[x_field].unique().tolist()), format=",d", labelOverlap=True),
        scale=alt.Scale(type="log", nice=False) if logarithmic else alt.Scale(zero=False),
    )
    tooltips = [
        alt.Tooltip("方法:N"),
        alt.Tooltip(f"{x_field}:Q", title=x_title, format=",d"),
    ]
    if x_field == CONDITION_FIELDS["capacity"]:
        tooltips.append(alt.Tooltip("門檻單位:N"))
    metrics = (
        ("建置時間", "建置時間中位數（秒）", "秒", ".2f"),
        ("尖峰 RAM", "峰值 RSS 中位數（MiB）", "MiB", ".2f"),
        ("區塊數", "區塊數中位數", "區塊", ",.1~f"),
    )
    for index, (column, (heading, field, unit, number_format)) in enumerate(zip(st.columns(3), metrics)):
        column.markdown(f"**{heading}**")
        chart = alt.Chart(frame).mark_line(point=True, strokeWidth=2).encode(
            x=x,
            y=alt.Y(f"{field}:Q", title=unit, scale=alt.Scale(zero=True), axis=alt.Axis(tickCount=5)),
            color=alt.Color("方法:N", scale=palette, legend=alt.Legend(title=None, orient="bottom", columns=3) if index == 0 else None),
            strokeDash=alt.StrokeDash("方法:N", scale=dashes, legend=None),
            order=alt.Order(f"{x_field}:Q"),
            tooltip=[
                *tooltips,
                alt.Tooltip(f"{field}:Q", format=number_format),
                alt.Tooltip("重複次數:Q", format="d"),
            ],
        ).properties(height=210)
        column.altair_chart(chart, width="stretch", alt=f"{x_title}變化時三種方法的{heading}中位數")


def _condition_trends(grouped):
    _, documents, capacity, block_docs, merge_fan_in = DEFAULT_CONDITION
    capacity_field = CONDITION_FIELDS["capacity"]
    matched = grouped.loc[
        grouped[CONDITION_FIELDS["block_docs"]].eq(block_docs)
        & grouped[CONDITION_FIELDS["merge_fan_in"]].eq(merge_fan_in)
    ].copy()
    matched["方法"] = matched["方法"].replace({METHODS["basic"]: "Basic"})
    matched["門檻單位"] = matched["方法"].map(CAPACITY_UNITS).fillna("不使用門檻")
    st.subheader("建置效能趨勢")
    st.caption(f"BSBI 和 SPIMI 都設定每塊最多 {block_docs:,} 篇、每輪最多合併 {merge_fan_in} 檔。{CAPACITY_NOTE}")
    st.markdown(f"**兩種門檻都設為 {capacity:,}，看文件數增加**")
    _trend_row(matched.loc[matched[capacity_field].eq(capacity)], "文件數", "文件數（篇）")
    st.markdown(f"**固定 {documents:,} 篇文件，看各自的條目門檻如何影響結果**")
    st.caption("橫軸是設定值，兩種方法各用自己的單位。對數刻度上的等距表示門檻增加相同倍數。")
    _trend_row(matched.loc[matched["文件數"].eq(documents)], capacity_field, CAPACITY_LABEL, logarithmic=True)
    st.caption("Basic 的線是各實驗測得的基準，建置時一次累積整份索引。區塊數 1 代表整份索引一次建好。")


def _all_condition_comparison(runs, verified_runs):
    expander = st.expander("比較全部條件的中位數", key="all-condition-comparison", on_change="rerun")
    if not expander.open:
        return
    with expander:
        loaded = {item["run_id"]: item for item in verified_runs}
        rows = []
        for candidate in runs:
            if "phase_profile" in candidate:
                continue
            run = loaded.get(candidate["run_id"])
            if run is None:
                checked, failures = _verified_group([candidate])
                for error in failures:
                    st.warning(error)
                if not checked:
                    continue
                run = checked[0]
            condition = {label: run["config"][field] for field, label in CONDITION_FIELDS.items()}
            rows.extend({"實驗": run["run_id"], **condition, **row} for row in _comparison_rows(run))
        grouped = _group_comparisons(rows)
        if grouped.empty:
            st.info("目前沒有可比較的一般建置實驗。")
            return
        _condition_trends(grouped)
        grouped.insert(grouped.columns.get_loc(CONDITION_FIELDS["capacity"]) + 1, "門檻單位",
                       grouped["方法"].map(CAPACITY_UNITS).fillna("不使用門檻"))
        st.markdown("**各條件中位數明細**")
        st.dataframe(grouped, hide_index=True, width="stretch",
                     column_config={
                         CONDITION_FIELDS["capacity"]: st.column_config.NumberColumn(CAPACITY_LABEL),
                         **{name: st.column_config.NumberColumn(format="%.4f") for name in grouped.columns
                            if "（秒）" in name or "（MiB）" in name},
                     })
        a, b = st.columns(2)
        a.download_button("下載一般建置實驗報告", _benchmark_markdown(grouped, rows),
                          file_name="all-experiments-report.md", mime="text/markdown", key="download-all-report",
                          width="stretch", on_click="ignore")
        b.download_button("下載重複量測彙總 CSV", grouped.to_csv(index=False).encode("utf-8-sig"),
                          file_name="all-experiments-grouped.csv", mime="text/csv", key="download-all-summary",
                          width="stretch", on_click="ignore")


@st.fragment
def _controlled_phase_section():
    st.subheader("各步驟的時間與尖峰 RAM")
    labels = {"ram": "固定 RAM", "blocks": "固定區塊數"}
    mode_column, value_column = st.columns(2, vertical_alignment="bottom")
    mode = mode_column.radio("切塊條件", tuple(labels), format_func=labels.get,
                             horizontal=True, key="controlled-phase-mode")
    field = "block_budget_bytes" if mode == "ram" else "block_limit"
    choices = {}
    manifests = sorted(_completed_benchmark_manifests(CONTROLLED_PHASE_RUNS),
                       key=lambda item: (item.get("created_at_utc", ""), item["run_id"]))
    for item in manifests:
        if item.get("mode") == mode and type(item.get(field)) is int:
            choices[item[field]] = item["run_id"]
    if not choices:
        st.info(f"目前沒有完成的{labels[mode]}逐步量測。")
        return

    def option_label(value):
        return f"{_mib(value):g} MiB" if mode == "ram" else f"{value:,} 塊"

    selected = value_column.selectbox("RAM 切塊門檻" if mode == "ram" else "局部索引區塊上限",
                                      sorted(choices), format_func=option_label, key=f"controlled-phase-{mode}")
    controlled_phase_comparison(choices[selected])


def _phase_comparison_section(run, runs):
    st.subheader("歷史條目門檻逐步量測")
    profile = run
    if "phase_profile" not in run:
        candidates = sorted(
            (item for item in runs if "phase_profile" in item),
            key=lambda item: item.get("config") != run["config"],
        )
        verified, failures = _verified_group(candidates, first_only=True)
        for error in failures:
            st.warning(error)
        if not verified:
            st.info("目前沒有可用的逐步量測。")
            return
        profile = verified[0]

    if profile["config"] != run["config"]:
        st.caption("所選條件目前只有整體量測。下方的逐步實測有自己的量測條件。")
    st.caption(f"單次逐步量測 `{profile['run_id']}` · {_condition_text(profile)}")
    phase_comparison(profile["run_id"])


def _assignment_comparison(frame):
    metrics = frame.set_index("方法")
    if not {"BSBI", "SPIMI"}.issubset(metrics.index):
        st.info("這組實驗尚未包含兩種方法的完整數據。")
        return
    table = {"比較項目": [
        "索引建置時間", "記憶體用量（尖峰 RAM）", "區塊數", "中間檔案", "最終索引大小", "實作複雜度（分析）",
    ]}
    for method, complexity in (
        ("BSBI", "維護跨區塊的詞編號表，收集配對後再排序、分組。合併時按詞編號對齊。"),
        ("SPIMI", "邊讀邊更新各塊詞典與文件清單，處理清單擴充。寫檔前排序詞鍵，合併時按詞對齊。"),
    ):
        row = metrics.loc[method]
        blocks = f"{row['blocks']:,.1f}".removesuffix(".0")
        files = f"{row['中間檔案數']:,.1f}".removesuffix(".0")
        intermediate_size = format_size(round(row["中間檔案（MiB）"] * 1024 ** 2))
        index_bytes = round(row["最終索引（MiB）"] * 1024 ** 2)
        index_size = f"{format_size(index_bytes)}（{index_bytes:,} B）"
        table[method] = [
            f"{row['建置時間（秒）']:.2f} 秒", f"{row['峰值 RSS（MiB）']:.2f} MiB", f"{blocks} 塊",
            f"{files} 檔 · 共 {intermediate_size}", index_size, complexity,
        ]
    st.table(pd.DataFrame(table), hide_index=True, border="horizontal")
    st.caption("區塊數是寫出的局部索引數。中間檔案包含局部索引與各輪合併的輸出。最終索引大小是文件清單檔與詞典檔的合計。")


def _overall_details(frame, run, profiled):
    cols = st.columns(3)
    methods = run["methods"]
    cols[0].metric("索引文件", f"{int(methods['bsbi'].get('documents', 0)):,}")
    cols[1].metric("不同詞彙", f"{int(methods['bsbi'].get('vocabulary', 0)):,}")
    cols[2].metric("查詢一致性", "全部通過" if run.get("validation", {}).get("all_equal") else "需檢查")
    st.write("")
    a, b = st.columns(2)
    suffix = "" if profiled else "中位數"
    with a:
        st.subheader(f"建置時間{suffix}")
        st.bar_chart(frame.set_index("方法")[["建置時間（秒）"]], color="#107e78", horizontal=True)
    with b:
        st.subheader(f"程序峰值記憶體{suffix}")
        st.bar_chart(frame.set_index("方法")[["峰值 RSS（MiB）"]], color="#376c87", horizontal=True)
    st.subheader("逐步量測實驗總計" if profiled else "此條件的各項中位數")
    st.dataframe(frame, hide_index=True, width="stretch")
    st.caption("每個方法在獨立程序量測。RSS 包含 Python、詞典與合併緩衝；RSS 增幅為峰值減去建置前程序用量。最終索引大小包含 postings 與 dictionary；中間檔案另外計算。")


def performance_page(runs, ram_runs, candidates):
    ram_tab, block_tab, stages_tab = st.tabs(
        [RAM_COMPARISON, BLOCK_COMPARISON, PHASE_COMPARISON], key=PERFORMANCE_VIEW, on_change="rerun",
    )
    if ram_tab.open:
        with ram_tab:
            _ram_split_comparison(ram_runs)
        return
    if block_tab.open:
        with block_tab:
            _block_count_comparison()
        return

    with stages_tab:
        _controlled_phase_section()
        history = st.expander("歷史條目門檻實驗", key="entry-comparison-history", on_change="rerun")
    if not history.open:
        return

    verified_runs, failures = _verified_group(candidates)
    run = verified_runs[0] if verified_runs else None
    with history:
        for message in failures:
            st.warning(message)
        if not _require_run(run):
            return
        profiled = "phase_profile" in run
        trials = pd.DataFrame([
            {"實驗": item["run_id"], **row}
            for item in verified_runs
            for row in _comparison_rows(item)
        ])
        if trials.empty:
            st.warning("這組實驗沒有完整的效能數據。")
            return
        frame = trials.drop(columns="實驗") if profiled else _condition_medians(trials)
        st.subheader("作業要求的六項比較")
        source = ("前五項為單次逐步量測，含計時與取樣開銷。"
                  if profiled else f"前五項取 {len(verified_runs)} 次已驗證量測的中位數。")
        st.caption(f"{_condition_text(run)} · {source}")
        _assignment_comparison(frame)

        overall = st.expander("查看完整整體數據（含 Basic）", key="overall-performance", on_change="rerun")
        if overall.open:
            with overall:
                _overall_details(frame, run, profiled)
        report_label = "本次實驗分析與作業問答" if profiled else "查看單次實驗結果"
        report = st.expander(report_label, key="performance-run-report", on_change="rerun")
        if report.open:
            with report:
                selected = run["run_id"]
                if not profiled:
                    st.dataframe(trials, hide_index=True, width="stretch")
                    selected = st.selectbox(
                        "查看報告及下載原始結果", [item["run_id"] for item in verified_runs],
                        key=f"single-run-report-{_experiment_key(run)}",
                    )
                _single_run_report(selected)
        _ram_budget_comparison()
        _all_condition_comparison(runs, verified_runs)
        _phase_comparison_section(run, runs)
        details = st.expander("所選歷史實驗的區塊筆數與合併紀錄", key="phase-workload", on_change="rerun")
        if details.open:
            with details:
                stage_comparison(run)


def _query_token_matches(text, query_terms):
    for token in TOKEN_RE.finditer(text):
        term = normalize(token.group())
        if term in query_terms:
            yield token, term


def _query_word_totals(run, query_terms, bsbi_ids, spimi_ids):
    query_terms = frozenset(query_terms)
    scope = (run["dataset_sha256"], run["preprocessing_sha256"], query_terms, bsbi_ids, spimi_ids)
    cached = st.session_state.get("query_word_totals")
    if cached and cached[0] == scope:
        return cached[1]

    counts = {}
    for doc_id in bsbi_ids | spimi_ids:
        document = get_document(str(doc_id))
        if document is not None:
            counts[doc_id] = sum(1 for _ in _query_token_matches(document_text(document), query_terms))

    totals = tuple(sum(counts[doc_id] for doc_id in ids) if ids <= counts.keys() else None
                   for ids in (bsbi_ids, spimi_ids))
    if None not in totals:
        st.session_state["query_word_totals"] = scope, totals
    return totals


def _highlight_query_words(text, occurrences):
    fragments = []
    end = 0
    for token, term in _query_token_matches(text, occurrences):
        original = token.group()
        occurrences[term][original] += 1
        fragments.append(escape(text[end:token.start()]))
        fragments.append(f"<mark>{escape(original)}</mark>")
        end = token.end()
    fragments.append(escape(text[end:]))
    return "".join(fragments)


def _query_article(doc_id, query_terms, *, in_bsbi, in_spimi):
    document = get_document(str(doc_id))
    fields = document or {}
    occurrences = {term: Counter() for term in query_terms}
    title = _highlight_query_words(fields.get("title", "").strip(), occurrences)
    body = _highlight_query_words(fields.get("body", "").strip(), occurrences)

    counts = []
    total = 0
    for term, forms in occurrences.items():
        if not forms:
            continue
        frequency = sum(forms.values())
        total += frequency
        label = "、".join(f"{escape(word)} {count:,} 次" for word, count in forms.items())
        if len(forms) > 1:
            label = f"{escape(term)} {frequency:,} 次（{label}）"
        counts.append(f"<span>{label}</span>")

    total_label = f"共 {total:,} 次"
    if document is None:
        title, body, total_label = "（找不到原文）", "找不到 Reuters 原文。", "無法計次"
    elif not counts:
        counts.append("<span>原文未出現查詢詞</span>")
    return (
        '<details class="query-result"><summary>'
        f'<span class="query-result-title">{title or "（無標題）"}</span>'
        f'<strong class="query-result-total">{total_label}</strong>'
        '<span class="query-result-meta">'
        f'<span>文件 ID {escape(str(doc_id))}</span>'
        f'<span>BSBI {"✓ 命中" if in_bsbi else "未命中"}</span>'
        f'<span>SPIMI {"✓ 命中" if in_spimi else "未命中"}</span></span>'
        f'<span class="query-result-words">{"".join(counts)}</span>'
        '</summary>'
        f'<div class="query-result-body">{body or "（無內文）"}</div></details>'
    )


def _query_match_list(bsbi_ids, spimi_ids, differing_ids, query_terms, widget_scope):
    st.subheader("逐篇核對命中")
    view = "全部命中"
    if differing_ids:
        view = st.radio("顯示文件", ("只看差異", "全部命中"), horizontal=True,
                        key=f"query-matches-{widget_scope}")
    ids = sorted(differing_ids if view == "只看差異" else bsbi_ids | spimi_ids)
    page_size = 10
    page_count = (len(ids) + page_size - 1) // page_size
    page = 1
    if page_count > 1:
        page = st.number_input("比對頁碼", min_value=1, max_value=page_count, step=1, width=160,
                               key=f"query-page-{widget_scope}-{view}")
    start = (page - 1) * page_size
    page_ids = ids[start:start + page_size]
    st.caption(f"顯示第 {start + 1:,} 到 {start + len(page_ids):,} 筆，共 {len(ids):,} 筆。")
    st.caption("次數合計標題與內文中的查詢詞。點選文章展開全文，黃底標示命中位置。")
    articles = "".join(_query_article(doc_id, query_terms, in_bsbi=doc_id in bsbi_ids, in_spimi=doc_id in spimi_ids)
                       for doc_id in page_ids)
    st.html(f'<div class="query-results">{articles}</div>')


def _show_query_comparison(run, saved, results, *, preview):
    bsbi, spimi = results["bsbi"], results["spimi"]
    bsbi_ids, spimi_ids = frozenset(bsbi["ids"]), frozenset(spimi["ids"])
    common_count = len(bsbi_ids & spimi_ids)
    differing_ids = bsbi_ids ^ spimi_ids
    label = "預設範例" if preview else "已執行查詢"
    st.caption(f"{label}　「{saved['text'] or '空查詢'}」 · {saved['mode']}")
    if differing_ids:
        st.error("結果不一致。至少有一個文件 ID 只出現在其中一邊，這組索引需要重新驗證。")
    elif bsbi_ids:
        st.success("結果一致。BSBI 和 SPIMI 命中的每個文件 ID 都相同。")
    else:
        st.success("結果一致。BSBI 和 SPIMI 都回傳 0 筆。")

    with st.container(key="query-summary"):
        left, shared, right = st.columns(3)
        left.metric("BSBI 命中", f"{len(bsbi_ids):,} 篇")
        shared.metric("共同命中", f"{common_count:,} 篇")
        right.metric("SPIMI 命中", f"{len(spimi_ids):,} 篇")
        left.caption(f"僅 BSBI 命中 **{len(bsbi_ids) - common_count:,} 篇**")
        right.caption(f"僅 SPIMI 命中 **{len(spimi_ids) - common_count:,} 篇**")

        bsbi_total, spimi_total = _query_word_totals(run, bsbi["terms"], bsbi_ids, spimi_ids)
        left, comparison, right = st.columns(3)
        for column, method, total in ((left, "BSBI", bsbi_total), (right, "SPIMI", spimi_total)):
            column.metric(f"{method} 命中總詞數", "無法計次" if total is None else f"{total:,} 次")
        if bsbi_total is None or spimi_total is None:
            comparison.metric("總詞數比對", "無法比對")
            st.caption("有命中文件缺少原文，無法取得完整總詞數。")
        else:
            comparison.metric("總詞數比對", "相同" if bsbi_total == spimi_total else "不同")
        st.caption("命中總詞數合計各方法所有命中文件的標題與內文中，查詢詞的出現次數。")

    normalized = "、".join(bsbi["terms"])
    st.caption(f"前處理後的查詢詞　{normalized or '（空）'}")
    if bsbi["oov"] and bsbi["oov"] == spimi["oov"]:
        st.info(f"兩份詞典都找不到 {'、'.join(bsbi['oov'])}。")
    else:
        for name, result in results.items():
            if result["oov"]:
                st.info(f"{METHODS[name]} 詞典缺少 {'、'.join(result['oov'])}。")

    if bsbi_ids or spimi_ids:
        widget_scope = f"{saved['run_id']}-{saved['mode']}-{saved['text']}"
        _query_match_list(bsbi_ids, spimi_ids, differing_ids, bsbi["terms"], widget_scope)
    with st.expander("下載完整命中文件 ID"):
        for column, (name, result) in zip(st.columns(2), results.items()):
            column.download_button(f"下載 {METHODS[name]} 的 ID 清單", "doc_id\n" + "\n".join(map(str, result["ids"])),
                                   file_name=f"{name}-{saved['mode'].lower()}-results.csv", mime="text/csv",
                                   key=f"query_download_{name}", width="stretch", on_click="ignore")


def _fixed_query_records(run):
    cases = run.get("validation", {}).get("query_cases", [])
    if not cases:
        return
    rows = []
    for case in cases:
        counts = case.get("counts", {})
        consistent = case.get("consistent")
        status = "一致" if consistent is True else "有差異" if consistent is False else "無紀錄"
        rows.append({"查詢": case.get("query", ""), "模式": case.get("mode", ""), "三方比對": status,
                     "Basic": counts.get("basic"), "BSBI": counts.get("bsbi"), "SPIMI": counts.get("spimi")})
    matched = sum(row["三方比對"] == "一致" for row in rows)
    details = st.expander(f"固定查詢驗證紀錄 · {matched} / {len(rows)} 組一致",
                          key="fixed-query-results", on_change="rerun")
    if details.open:
        with details:
            st.caption("逐一核對 Basic、BSBI 和 SPIMI 的完整文件 ID。表中的數字是各方法命中的篇數。")
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")


def _interactive_query(run):
    run_id = run["run_id"]
    queries = load_queries()
    default_text = "crude oil"
    options = ["自行輸入"] + [f"{q.get('id', '')} · {q['text']}" for q in queries]
    selected = st.selectbox("固定查詢範例", options, key="query_example")
    if st.session_state.get("last_query_example") != selected:
        if selected != "自行輸入":
            example = queries[options.index(selected) - 1]
            st.session_state["query_text"] = example["text"]
        st.session_state["last_query_example"] = selected
    with st.form("query-form"):
        a, b = st.columns([3, 1])
        query = a.text_input("查詢文字", value=default_text, key="query_text")
        mode = b.selectbox("查詢模式", ["AND", "OR", "SINGLE"], key="query_mode",
                           help="AND 要求每個詞都出現。OR 找到任一詞即可。SINGLE 查一個前處理後的詞。")
        submitted = st.form_submit_button("執行查詢", type="primary", width="stretch")
    if submitted:
        st.session_state["submitted_query"] = {"text": query, "mode": mode, "run_id": run_id}
    saved = st.session_state.get("submitted_query")
    preview = not saved or saved["run_id"] != run_id
    if preview:
        saved = {"text": default_text, "mode": "AND", "run_id": run_id}
    try:
        results = {name: index_reader(run, name).query(saved["text"], saved["mode"])
                   for name in ("bsbi", "spimi")}
    except ValueError as exc:
        st.warning(str(exc))
    except (OSError, KeyError) as error:
        st.error(f"無法讀取這組查詢索引。{error}")
    else:
        _show_query_comparison(run, saved, results, preview=preview)


@st.fragment
def query_page(candidates):
    run = _latest_view_run(candidates)
    if not _require_run(run):
        return
    _run_caption(run)
    try:
        _interactive_query(run)
        st.divider()
        _fixed_query_records(run)
        details = st.expander("查看單詞索引與下載實驗報告", key="query-index-details", on_change="rerun")
        if details.open:
            with details:
                dictionary_panel(run, "query")
                _downloads(run_path(run["run_id"]))
    except (OSError, ValueError, KeyError) as error:
        st.error(f"無法讀取查詢頁需要的資料。{error}")


def main(*, allow_index_build=True):
    st.set_page_config(page_title="Reuters Index Lab · IR HW5", page_icon="🗂️", layout="wide")
    st.markdown(CSS, unsafe_allow_html=True)
    with st.sidebar:
        st.markdown('<div class="sidebar-brand">Reuters<br>Index Lab<br><span>INFORMATION RETRIEVAL · HW5</span></div>', unsafe_allow_html=True)
        page = st.radio("工作頁", PAGES, key="page", label_visibility="collapsed")
        st.divider()
    try:
        manifest = corpus_manifest()
    except (OSError, ValueError, KeyError) as exc:
        st.error(f"資料尚未準備完成或來源驗證失敗：{exc}")
        st.stop()
    try:
        runs = available_runs()
        groups = _experiment_groups(runs)
    except (OSError, ValueError, KeyError) as exc:
        st.error(f"無法讀取實驗清單：{exc}")
        runs = []
        groups = {}
    candidates = []
    verified_runs = []
    build_ram_id = None
    ram_runs = _available_ram_split_runs() if page == "效能比較" else []
    performance_tab = st.session_state.get(PERFORMANCE_VIEW, RAM_COMPARISON) if page == "效能比較" else None
    show_reference_selector = page != "效能比較" or (
        performance_tab == PHASE_COMPARISON and st.session_state.get("entry-comparison-history", False)
    )
    with st.sidebar:
        if page == "索引建置":
            candidates, build_ram_id = _build_selection(groups)
        elif groups and show_reference_selector:
            keys = list(groups)
            preferred = st.session_state.get("last_selected_experiment", DEFAULT_CONDITION)
            selected = st.selectbox(
                "目前實驗", keys,
                index=keys.index(preferred) if preferred in groups else 0,
                format_func=_experiment_label,
                key="selected_experiment",
            )
            st.session_state["last_selected_experiment"] = selected
            candidates = groups[selected]
            if page == "查詢驗證":
                st.caption("使用此條件最近一次通過驗證的索引。")
            elif page == "效能比較":
                st.caption("這個選單用於歷史條目門檻實驗。")
            else:
                verified_runs, failures = _verified_group(candidates, first_only=True)
                if selected[0] == "phase":
                    st.caption("一次建置的逐步時間與尖峰 RAM。")
                else:
                    st.caption("建置紀錄與查詢使用此條件最近一次通過驗證的索引。")
                for message in failures:
                    if verified_runs:
                        st.warning(message)
                    else:
                        st.error(message)
        elif show_reference_selector:
            st.caption("尚無已完成實驗")
        if st.button("重新整理實驗", key="refresh-runs", width="stretch"):
            clear_run_verifications()
            st.rerun()
        st.divider()
        if allow_index_build:
            st.caption("本機離線語料\n\n只在明確開始建置時執行新實驗。")
        else:
            st.caption("Reuters-21578, Distribution 1.0｜僅供研究用途。"
                       "[UCI 語料來源](https://archive.ics.uci.edu/dataset/137/reuters+21578+text+categorization+collection)")
    run = verified_runs[0] if verified_runs else None
    st.markdown('<div class="eyebrow">REUTERS-21578 / INVERTED INDEX</div>', unsafe_allow_html=True)
    title, subtitle = PAGE_COPY[page]
    st.title(title)
    st.markdown(f'<div class="hero-copy">{subtitle}</div>', unsafe_allow_html=True)
    try:
        if page == "資料概況":
            data_page(manifest, run)
        elif page == "索引建置":
            build_page(manifest, candidates, build_ram_id, allow_index_build=allow_index_build)
        elif page == "效能比較":
            performance_page(runs, ram_runs, candidates)
        else:
            query_page(candidates)
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        st.error(f"無法讀取此頁需要的資料：{exc}")

