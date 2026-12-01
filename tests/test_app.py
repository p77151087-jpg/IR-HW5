"""Exercise the real four-page application without launching a build job."""
from collections import Counter
from html import unescape
import json
from pathlib import Path
import re
from statistics import median

import pytest
from streamlit.testing.v1 import AppTest


ROOT = Path(__file__).resolve().parents[1]


def _application():
    if not (ROOT / "data" / "reuters-21578" / "summary.json").exists():
        pytest.skip("Reuters source is not prepared")
    return AppTest.from_file(str(ROOT / "app.py"), default_timeout=90).run()


def _query_articles(app):
    return re.findall(r"<details\b.*?</details>", app.html[0].value, flags=re.DOTALL)


def test_four_pages_render_without_starting_a_build():
    app = _application()
    assert not app.exception
    assert not app.error
    for page in ("資料概況", "索引建置", "效能比較", "查詢驗證"):
        app.radio(key="page").set_value(page).run()
        assert not app.exception, page
        assert not app.error, page
    assert not any("已啟動" in item.value for item in app.success)


def test_default_performance_page_shows_assignment_table_and_step_charts():
    from ir_hw5 import ui

    runs = ui.available_runs()
    if ui.DEFAULT_CONDITION not in ui._experiment_groups(runs) or not any("phase_profile" in run for run in runs):
        pytest.skip("Default benchmark and a profiling run are required")

    app = _application()
    assert app.selectbox(key="selected_experiment").value == ui.DEFAULT_CONDITION
    app.radio(key="page").set_value("效能比較").run()
    assert not app.exception and not app.error
    assert not any(widget.key == "selected_experiment" for widget in app.selectbox)
    assert [tab.label for tab in app.tabs] == ["RAM 切塊比較", "固定區塊數比較", "逐步效能"]
    assert not app.tabs[-1].subheader

    app.session_state[ui.PERFORMANCE_VIEW] = ui.PHASE_COMPARISON
    app.run()
    assert not app.exception and not app.error
    assert not app.tabs[-2].table
    assert not any(widget.key == "selected_experiment" for widget in app.selectbox)
    assert "各步驟的時間與尖峰 RAM" in [item.value for item in app.subheader]
    if any(widget.key == "performance-step" for widget in app.selectbox):
        first_step = [json.loads(chart.proto.spec) for chart in app.get("vega_lite_chart")[:2]]
        assert [spec["layer"][0]["encoding"]["x"]["title"] for spec in first_step] == ["秒", "MiB"]
        assert all(150 <= spec["height"] <= 180 and spec["layer"][0]["encoding"]["y"]["field"] == "方法"
                   for spec in first_step)
        assert app.selectbox(key="performance-step").value == 0
        assert app.button(key="performance-step-previous").disabled

        app.button(key="performance-step-next").click().run()
        assert not app.exception and not app.error
        assert app.selectbox(key="performance-step").value == 1
        second_step = [json.loads(chart.proto.spec) for chart in app.get("vega_lite_chart")[:2]]
        assert [s["data"] for s in first_step] != [s["data"] for s in second_step]
        assert [s["layer"][0]["encoding"]["x"]["scale"] for s in first_step] == [
            s["layer"][0]["encoding"]["x"]["scale"] for s in second_step
        ]

    app.session_state["entry-comparison-history"] = True
    app.run()
    assert not app.exception and not app.error
    assert app.selectbox(key="selected_experiment").value == ui.DEFAULT_CONDITION
    assert app.selectbox(key="historical-performance-step").value == 0
    history, = [item for item in app.tabs[-1].expander if item.label == "歷史條目門檻實驗"]
    assert "作業要求的六項比較" in [item.value for item in history.subheader]
    comparison = history.table[0].value
    assert comparison.columns.tolist() == ["比較項目", "BSBI", "SPIMI"]
    assert comparison["比較項目"].tolist() == [
        "索引建置時間", "記憶體用量（尖峰 RAM）", "區塊數", "中間檔案", "最終索引大小", "實作複雜度（分析）",
    ]
    verified, _ = ui._verified_group(ui._experiment_groups(runs)[ui.DEFAULT_CONDITION])
    for method in ("BSBI", "SPIMI"):
        samples = [run["methods"][method.lower()] for run in verified]
        seconds = median(sample["build_seconds"] for sample in samples)
        files = median(sample["intermediate_files"] for sample in samples)
        assert comparison.at[0, method] == f"{seconds:.2f} 秒"
        assert comparison.at[3, method].startswith(f"{files:g} 檔")


def test_stage_controls_select_real_ram_and_block_profiles():
    from ir_hw5 import ui
    from ir_hw5.stage_comparison import load_controlled_phase_run

    manifests = ui._completed_benchmark_manifests(ui.CONTROLLED_PHASE_RUNS)
    if not {"ram", "blocks"}.issubset({item["mode"] for item in manifests}):
        pytest.skip("Verified profiles for both controls are required")
    app = _application()
    app.radio(key="page").set_value("效能比較").run()
    app.session_state[ui.PERFORMANCE_VIEW] = ui.PHASE_COMPARISON
    app.run()
    app.selectbox(key="performance-step").set_value(4).run()
    app.session_state["controlled-profile-all-steps"] = True
    app.run()

    for mode, field in (("ram", "block_budget_bytes"), ("blocks", "block_limit")):
        app.radio(key="controlled-phase-mode").set_value(mode).run()
        options = {item[field]: item["run_id"] for item in manifests if item["mode"] == mode}
        for value, run_id in sorted(options.items()):
            app.selectbox(key=f"controlled-phase-{mode}").set_value(value).run()
            assert not app.exception and not app.error and not app.warning
            run = load_controlled_phase_run(run_id)
            details, = [item for item in app.tabs[-1].expander if item.label == "查看所有步驟的數值與下載"]
            numbers = details.table[0].value.set_index("步驟")
            for method in ("BSBI", "SPIMI"):
                samples = [row["phases"]["merge"] for row in run["trials"] if row["method"] == method.lower()]
                seconds = median(row["elapsed_ns"] for row in samples) / 10 ** 9
                rss = median(row["peak_rss_bytes"] for row in samples) / 1024 ** 2
                assert numbers.at["合併局部索引", method] == f"{seconds:.3f} 秒 · {rss:.2f} MiB"
            assert app.selectbox(key="performance-step").value == 4


def test_ram_split_comparison_shows_medians_of_completed_runs():
    from ir_hw5 import ui
    from ir_hw5.io import read_json
    from ir_hw5.ram_split_phase_experiment import RUNS as RAM_PHASE_RUNS, ram_split_phase_path
    from ir_hw5.ram_split_phase_measurement import RAM_PHASES

    candidates = ui._available_ram_split_runs()
    if not candidates:
        pytest.skip("A completed RAM split experiment is required")
    run = ui.load_ram_split_run(candidates[0])
    app = _application()
    app.radio(key="page").set_value("效能比較").run()
    assert not app.exception and not app.error
    tab = app.tabs[0]
    assert tab.label == "RAM 切塊比較"
    assert any(f"{run['block_budget_bytes'] / 1024 ** 2:g} MiB 切塊門檻" in item.value for item in tab.caption)
    table = tab.table[0].value
    assert any(heading.value == "作業問答" for heading in tab.subheader)
    questions = [item for item in tab.expander if item.label[:3] in {f"{i}. " for i in range(1, 7)}]
    assert [item.label[:3] for item in questions] == [f"{i}. " for i in range(1, 7)]
    assert all(item.markdown and item.markdown[0].value.startswith("**") for item in questions)
    assert f"{run['documents']:,} 篇" in questions[5].markdown[0].value
    assert not questions[5].table
    for method in ("BSBI", "SPIMI"):
        samples = [sample for sample in run["trials"] if sample["method"] == method.lower()]
        assert table.at[0, method] == f"{median(row['build_seconds'] for row in samples):.2f} 秒"
        assert table.at[2, method] == f"{median(row['blocks'] for row in samples):g} 塊"
        assert f"{median(row['final_index_bytes'] for row in samples):,} B" in table.at[4, method]
        assert table.at[0, method] in questions[4].markdown[0].value
    if run.get("block_budget_scope") == ui.BLOCK_AND_TERM_TABLE:
        assert any("未去重配對和全域詞表共用預算" in item.value for item in questions[4].markdown)

    for budget in (12, 16):
        target = next((item for item in ui._available_ram_split_manifests()
                       if item.get("block_budget_scope") == ui.BLOCK_AND_TERM_TABLE
                       and item["block_budget_bytes"] == budget * 1024 ** 2), None)
        if target is None:
            continue
        app.selectbox(key="ram-split-run").set_value(target["run_id"]).run()
        assert not app.exception and not app.error
        tab = app.tabs[0]
        assert any(f"{budget} MiB 切塊門檻" in item.value for item in tab.caption)
        for method in ("BSBI", "SPIMI"):
            count = median(sample["blocks"] for sample in target["trials"] if sample["method"] == method.lower())
            assert tab.table[0].value.at[2, method] == f"{count:g} 塊"

    profiles = [item for path in RAM_PHASE_RUNS.glob("*/manifest.json") if
                (item := read_json(path))["reference_run"] in candidates and item["status"] == "complete"]
    if profiles:
        profile = max(profiles, key=lambda item: (item["created_at_utc"], item["run_id"]))
        if len(candidates) > 1:
            app.selectbox(key="ram-split-run").set_value(profile["reference_run"]).run()
            assert not app.exception and not app.error
            tab = app.tabs[0]
            questions = [item for item in tab.expander if item.label[:3] in {f"{i}. " for i in range(1, 7)}]
        phase_table = tab.table[1].value.set_index("步驟")
        assert phase_table.index.tolist() == list(RAM_PHASES.values())
        answer = "\n".join(item.value for item in questions[4].markdown)
        directory = ram_split_phase_path(profile["run_id"]) / "trial-1"
        both_merge = {row["method"] for row in profile["trials"] if row["workload"]["merge_passes"]} == {"bsbi", "spimi"}
        for method in ("BSBI", "SPIMI"):
            samples = [item for item in profile["trials"] if item["method"] == method.lower()]
            if both_merge:
                blocks = read_json(directory / method.lower() / "blocks.json")
                assert f"{sum(block['vocabulary'] for block in blocks):,} 筆" in answer
            for step, label in RAM_PHASES.items():
                elapsed = median(item["phases"][step]["elapsed_ns"] for item in samples)
                peaks = [item["phases"][step]["peak_rss_bytes"] for item in samples
                         if item["phases"][step]["peak_rss_bytes"] is not None]
                if elapsed:
                    assert phase_table.at[label, method] == f"{elapsed / 1e9:.3f} 秒 · {median(peaks) / 1024 ** 2:.2f} MiB"
                else:
                    assert phase_table.at[label, method] == "未執行"


def test_fixed_block_selector_reads_each_saved_peak_ram_comparison():
    from ir_hw5 import ui

    available = {item["block_limit"]: item["run_id"] for item in ui._completed_benchmark_manifests(ui.BLOCK_COUNT_RUNS)}
    limits = [limit for limit in (5, 10, 15) if limit in available]
    if not limits:
        pytest.skip("A fixed block comparison is required")
    app = _application()
    app.radio(key="page").set_value("效能比較").run()
    app.session_state[ui.PERFORMANCE_VIEW] = ui.BLOCK_COMPARISON
    app.run()
    for limit in limits:
        app.selectbox(key="block-count-limit").set_value(limit).run()
        assert not app.exception and not app.error
        tab = app.tabs[1]
        assert tab.label == ui.BLOCK_COMPARISON
        assert not any(widget.key == "selected_experiment" for widget in app.selectbox)
        run = ui.load_block_count_run(available[limit])
        assert any(f"每塊最多 **{run['block_docs']:,} 篇**" in element.value for element in tab.markdown)
        table = tab.table[0].value
        for method in ("BSBI", "SPIMI"):
            samples = [item for item in run["trials"] if item["method"] == method.lower()]
            peak = median(item["peak_rss_bytes"] for item in samples) / (1024 ** 2)
            assert table.at[1, method] == f"{peak:.2f} MiB"
            assert table.at[2, method] == f"{limit} 塊"


def test_build_walkthrough_advances_through_a_saved_build():
    from ir_hw5 import ui

    if ui.DEFAULT_CONDITION not in ui._experiment_groups(ui.available_runs()):
        pytest.skip("Default benchmark is required")
    app = _application()
    app.radio(key="page").set_value("索引建置").run()
    app.selectbox(key="build-experiment").set_value(ui.DEFAULT_CONDITION).run()
    app.radio(key="build-view").set_value("single").run()
    assert app.selectbox(key="build-step").value == 0

    for step, heading in enumerate((
        "讀取與斷詞", "在 RAM 累積", "檢查切塊門檻", "排序與去重",
        "寫出局部索引", "多路合併", "寫出最終索引", "從索引找文件",
    )):
        if step:
            app.button(key="build-step-next").click().run()
        assert not app.exception and not app.error
        assert app.selectbox(key="build-step").value == step
        assert heading in [item.value for item in app.subheader]
        assert {"**記憶體 RAM**", "**磁碟**"}.issubset(item.value for item in app.markdown)
        if heading == "檢查切塊門檻":
            assert any("50,000 / 50,000 筆原始配對" in item.value for item in app.markdown)
    assert app.button(key="build-step-next").disabled
    assert any("結果包含起點的文件 1" in item.value for item in app.caption)

    app.radio(key="trace_method").set_value("spimi").run()
    assert app.selectbox(key="build-step").value == 7
    app.selectbox(key="build-step").set_value(4).run()
    assert any("清空當塊雜湊表和清單" in item.value for item in app.markdown)

    app.radio(key="trace_method").set_value("basic").run()
    assert not app.exception and not app.error
    assert len(app.selectbox(key="build-step").options) == 5
    assert app.selectbox(key="build-step").value == 3
    assert "寫出最終索引" in [item.value for item in app.subheader]
    app.selectbox(key="build-step").set_value(1).run()
    assert any("文件 ID 集合（set）" in item.value for item in app.markdown)


def test_build_walkthrough_compares_three_methods_with_one_step_control():
    from ir_hw5 import ui

    if ui.DEFAULT_CONDITION not in ui._experiment_groups(ui.available_runs()):
        pytest.skip("Default benchmark is required")
    app = _application()
    app.radio(key="page").set_value("索引建置").run()
    ram_runs = ui._available_ram_split_runs()
    ram_run = None
    if ram_runs:
        assert app.selectbox(key="build-experiment").value == ("ram", ram_runs[0])
        ram_run = ui.load_ram_split_run(ram_runs[0])
    assert app.radio(key="build-view").value == "compare"
    assert app.selectbox(key="build-step").value == 0

    app.button(key="build-step-next").click().run()
    assert app.selectbox(key="build-step").value == 1
    assert {item.value for item in app.markdown}.issuperset(
        {"**Basic**", "**BSBI**", "**SPIMI**", "**記憶體 RAM**", "**磁碟**"}
    )
    previews = {item.value for item in app.code}
    assert {"cocoa → {1}", "cocoa → [1]"}.issubset(previews)
    assert any(preview.startswith("cocoa → 詞編號") for preview in previews)

    app.button(key="build-step-next").click().run()
    assert app.selectbox(key="build-step").value == 2
    if ram_run is not None:
        budget = ram_run["block_budget_bytes"]
        includes_table = ram_run.get("block_budget_scope") == ui.BLOCK_AND_TERM_TABLE
        budget_label = "索引資料門檻" if includes_table else "每塊預算"
        captions = [item.value for item in app.markdown]
        assert sum(f"{budget_label} {budget / 1024 ** 2:g} MiB" in text for text in captions) == 2
        assert not any("50,000 / 50,000" in text for text in captions)
        table, = [item.value for item in app.table if "RAM 用量項目" in item.value.columns]
        table = table.set_index("RAM 用量項目")
        assert list(table.columns) == ["BSBI", "SPIMI"]
        assert table.at["配對元組（詞編號、文件 ID）", "BSBI"].endswith(" B")
        assert table.at["各詞的倒排清單（含預留空位）", "SPIMI"].endswith(" B")
        block_total = "區塊小計（計入切塊預算）"
        blocks = {}
        for method in ("bsbi", "spimi"):
            directory = ui.ram_split_path(ram_run["run_id"]) / "trial-1" / method
            first_block = ui.read_json(directory / "blocks.json")[0]
            blocks[method] = first_block
            used = first_block.get("budget_used_bytes", first_block["block_bytes"])
            assert any(f"寫檔前估算 **{used:,} B**" in text for text in captions)
            assert any(f"**{first_block['documents']:,} 篇文件**" in text for text in captions)
            assert table.at[block_total, method.upper()] == f"{first_block['block_bytes']:,} B"
            item_sizes = table.loc[:block_total, method.upper()].iloc[:-1]
            component_bytes = (int(size.removesuffix(" B").replace(",", "")) for size in item_sizes if size != "—")
            assert sum(component_bytes) == first_block["block_bytes"]
        table_scope = "計入切塊預算" if includes_table else "切塊預算外"
        table_bytes = f"全域詞編號表（{table_scope}）"
        estimated_total = "估算合計（用於切塊判斷）" if includes_table else "估算合計（區塊＋全域詞編號表）"
        assert table.at[table_bytes, "SPIMI"] == "0 B"
        assert table.at[estimated_total, "SPIMI"] == table.at[block_total, "SPIMI"]
        bsbi_sizes = [int(size.removesuffix(" B").replace(",", ""))
                      for size in table.loc[block_total:estimated_total, "BSBI"]]
        assert bsbi_sizes[1] > 0
        assert bsbi_sizes[-1] == sum(bsbi_sizes[:-1])
        if includes_table:
            assert bsbi_sizes[-1] == blocks["bsbi"]["budget_used_bytes"]
            assert bsbi_sizes[1] == blocks["bsbi"]["term_table_bytes"]
            assert bsbi_sizes[0] < budget <= bsbi_sizes[-1]
        else:
            difference = abs(bsbi_sizes[-1] - blocks["spimi"]["block_bytes"]) / 1024 ** 2
            assert any(f"相差 **{difference:.2f} MiB**" in text for text in captions)

    app.selectbox(key="build-step").set_value(3).run()
    actions = {item.value for item in app.caption}
    assert {"這一步 · 讀完整批後排序", "這一步 · 排序配對", "這一步 · 排序詞鍵"}.issubset(actions)

    app.button(key="build-step-next").click().run()
    assert app.selectbox(key="build-step").value == 4
    captions = [item.value for item in app.caption]
    assert "這一步 · 略過局部寫檔" in captions and captions.count("這一步 · 寫出局部索引") == 2
    assert sum("partial/block-00001.jsonl" in item.value for item in app.markdown) == 2
    if ram_run is not None:
        for trial in ram_run["trials"]:
            if trial["trial"] == 1:
                assert f"建置過程共寫出 {trial['blocks']:,} 個局部索引。" in captions

    app.button(key="build-step-next").click().run()
    assert app.selectbox(key="build-step").value == 5
    captions = [item.value for item in app.caption]
    assert "這一步 · 略過合併" in captions and captions.count("這一步 · 合併並寫檔") == 2

    app.selectbox(key="build-step").set_value(7).run()
    results = [item.value for item in app.markdown if item.value.startswith("**搜尋 `cocoa` 找到")]
    assert len(results) == 3 and len(set(results)) == 1
    assert len(app.code) == 3 and len({item.value for item in app.code}) == 1
    assert not app.exception and not app.error


def test_queries_handle_unknown_empty_and_single_term_validation():
    from ir_hw5.ui import DEFAULT_CONDITION

    app = _application()
    app.radio(key="page").set_value("查詢驗證").run()
    if not any(widget.key == "query_text" for widget in app.text_input):
        pytest.skip("A complete verified run is required for query tests")
    default_experiment = app.selectbox(key="selected_experiment").value == DEFAULT_CONDITION
    cases = (
        ("zzzzhw5unknown", "AND", "0 次"),
        ("", "AND", "0 次"),
        ("crude oil", "SINGLE", None),
        ("oil", "SINGLE", "4,244 次"),
        ("crude oil", "OR", "5,116 次"),
    )
    for text, mode, expected_total in cases:
        app.text_input(key="query_text").set_value(text)
        app.selectbox(key="query_mode").set_value(mode)
        app.button(key="FormSubmitter:query-form-執行查詢").click().run()
        assert not app.exception, (text, mode)
        assert not app.error, (text, mode)
        if expected_total is None:
            assert app.warning
        else:
            assert any("結果一致" in item.value for item in app.success)
            metrics = {item.label: item.value for item in app.metric}
            assert metrics["BSBI 命中總詞數"] == metrics["SPIMI 命中總詞數"]
            if default_experiment or expected_total == "0 次":
                assert metrics["BSBI 命中總詞數"] == expected_total
            assert metrics["總詞數比對"] == "相同"


def test_query_page_shows_default_comparison_with_shared_pagination():
    from ir_hw5 import ui

    if ui.DEFAULT_CONDITION not in ui._experiment_groups(ui.available_runs()):
        pytest.skip("Default benchmark is required")
    app = _application()
    app.radio(key="page").set_value("查詢驗證").run()
    assert not app.exception and not app.error
    assert any("結果一致" in item.value for item in app.success)
    expected_summary = {
        "BSBI 命中": "379 篇", "共同命中": "379 篇", "SPIMI 命中": "379 篇",
        "BSBI 命中總詞數": "2,406 次", "總詞數比對": "相同", "SPIMI 命中總詞數": "2,406 次",
    }
    assert {item.label: item.value for item in app.metric} == expected_summary
    assert any("15 / 15 組一致" in item.label for item in app.expander)
    first_page = _query_articles(app)
    assert all("BSBI ✓ 命中" in article and "SPIMI ✓ 命中" in article for article in first_page)
    summary, body = first_page[0].split("</summary>")
    assert "文件 ID 127" in summary
    assert "DIAMOND SHAMROCK (DIA) CUTS <mark>CRUDE</mark> PRICES" in summary
    assert "共 8 次" in summary
    assert "crude 3 次（CRUDE 1 次、crude 2 次）" in summary
    assert "oil 5 次" in summary
    assert Counter(re.findall(r"<mark>(.*?)</mark>", body)) == {"crude": 2, "oil": 5}
    assert "TEXACO CANADA &lt;TXC&gt;" in first_page[1]

    pager, = [widget for widget in app.number_input if widget.label == "比對頁碼"]
    pager.set_value(2).run()
    assert {item.label: item.value for item in app.metric} == expected_summary
    second_page = _query_articles(app)
    assert len(first_page) == len(second_page) == 10
    assert int(re.search(r"文件 ID (\d+)", first_page[-1])[1]) < int(re.search(r"文件 ID (\d+)", second_page[0])[1])


def test_article_counts_and_highlights_only_whole_normalized_query_tokens(monkeypatch):
    from ir_hw5 import ui

    document = {"title": "OIL & GAS <NEWS>", "body": "Oil, oil; oilfield oil-based. Can’t can't; 1.20 and 1.2."}
    monkeypatch.setattr(ui, "get_document", lambda _doc_id: document)
    query_terms = list(dict.fromkeys(ui.terms("OIL oil can't 1.2 unseen the")))
    article = ui._query_article(42, query_terms, in_bsbi=True, in_spimi=True)

    assert "共 6 次" in article
    assert "oil 3 次（OIL 1 次、Oil 1 次、oil 1 次）" in article
    assert "can't 2 次（Can’t 1 次、can't 1 次）" in unescape(article)
    assert "&amp; GAS &lt;NEWS&gt;" in article
    assert "unseen" not in article
    assert [unescape(word) for word in re.findall(r"<mark>(.*?)</mark>", article)] == [
        "OIL", "Oil", "oil", "Can’t", "can't", "1.2",
    ]


@pytest.mark.parametrize(
    ("shared_id", "bsbi_only_id", "spimi_only_id", "spimi_total", "word_comparison"),
    [(127, 191, 194, "13 次", "相同"), (194, 127, 191, "10 次", "不同"),
     (127, 191, 30000, "無法計次", "無法比對")],
)
def test_query_page_exposes_different_document_ids_even_when_counts_match(
    monkeypatch, shared_id, bsbi_only_id, spimi_only_id, spimi_total, word_comparison,
):
    from ir_hw5.search import IndexReader

    def query(reader, text, mode):
        only_id = bsbi_only_id if reader.directory.name == "bsbi" else spimi_only_id
        ids = sorted([shared_id, only_id])
        return {"terms": ["crude", "oil"], "ids": ids, "oov": []}

    monkeypatch.setattr(IndexReader, "query", query)
    app = _application()
    app.radio(key="page").set_value("查詢驗證").run()
    if not any(widget.key == "query_text" for widget in app.text_input):
        pytest.skip("A complete verified run is required for query tests")
    assert not app.exception
    assert any("結果不一致" in item.value for item in app.error)
    assert {item.label: item.value for item in app.metric} == {
        "BSBI 命中": "2 篇", "共同命中": "1 篇", "SPIMI 命中": "2 篇",
        "BSBI 命中總詞數": "13 次", "總詞數比對": word_comparison, "SPIMI 命中總詞數": spimi_total,
    }
    bsbi_only, spimi_only = _query_articles(app)
    assert all(text in bsbi_only for text in (f"文件 ID {bsbi_only_id}", "BSBI ✓ 命中", "SPIMI 未命中"))
    assert all(text in spimi_only for text in (f"文件 ID {spimi_only_id}", "BSBI 未命中", "SPIMI ✓ 命中"))
    view, = [widget for widget in app.radio if widget.label == "顯示文件"]
    assert view.value == "只看差異"
    view.set_value("全部命中").run()
    shared = next(article for article in _query_articles(app) if f"文件 ID {shared_id}</span>" in article)
    assert "BSBI ✓ 命中" in shared and "SPIMI ✓ 命中" in shared


def test_only_explicit_valid_build_submission_starts_a_job(monkeypatch):
    from ir_hw5 import ui

    calls = []
    monkeypatch.setattr(ui, "start_job", lambda run_id, config: calls.append((run_id, config)))
    app = _application()
    app.radio(key="page").set_value("索引建置").run()
    assert calls == []
    app.text_input(key="new_run_name").set_value("../escape")
    app.button(key="FormSubmitter:build-form-開始建置索引").click().run()
    assert calls == []
    assert app.error
    app.text_input(key="new_run_name").set_value("app-test-explicit")
    app.button(key="FormSubmitter:build-form-開始建置索引").click().run()
    assert not app.exception
    assert len(calls) == 1
    assert calls[0][0] == "app-test-explicit"
    assert set(calls[0][1]) == {"document_limit", "block_docs", "capacity", "merge_fan_in"}


def test_rejected_run_is_not_offered_for_query(monkeypatch):
    from ir_hw5 import ui

    if not ui.available_runs():
        pytest.skip("A complete run is required to exercise integrity rejection")

    def reject(run_id):
        raise ValueError("測試指紋不符")

    monkeypatch.setattr(ui, "load_run", reject)
    app = _application()
    app.radio(key="page").set_value("查詢驗證").run()
    assert not app.exception
    assert any("不可使用" in item.value for item in app.error)
    assert not any(widget.key == "query_text" for widget in app.text_input)


def test_repeat_summary_keeps_distinct_merge_settings_and_uses_median():
    from ir_hw5.ui import _benchmark_markdown, _group_comparisons

    rows = [{"實驗": f"r{i}", "文件數": 100, "容量": 500, "每 block 文件上限": 10,
             "單次合併檔案上限": fan_in, "方法": "BSBI", "建置時間（秒）": seconds,
             "峰值 RSS（MiB）": memory, "blocks": blocks}
            for i, (fan_in, seconds, memory, blocks) in enumerate(
                ((2, 9.0, 40, 9), (2, 1.0, 20, 1), (2, 3.0, 30, 3), (4, 7.0, 50, 7))
            )]
    summary = _group_comparisons(rows)
    assert len(summary) == 2
    group = summary.loc[summary["單次合併檔案上限"] == 2].iloc[0]
    assert group["重複次數"] == 3
    assert group["建置時間中位數（秒）"] == 3
    assert group["建置時間最小值（秒）"] == 1
    assert group["建置時間最大值（秒）"] == 9
    assert group["峰值 RSS 中位數（MiB）"] == 30
    assert group["區塊數中位數"] == 3
    report = _benchmark_markdown(summary, rows)
    assert "共 4 個完整實驗" in report
    assert "3.0000" in report


def test_experiment_menu_groups_repetitions_and_keeps_profiles_separate():
    from ir_hw5.ui import _experiment_groups, _experiment_label

    config = {"document_limit": 1000, "capacity": 50000, "block_docs": 1000, "merge_fan_in": 16}
    first = {"run_id": "reference-r1", "config": config}
    second = {"run_id": "reference-r2", "config": config}
    changed = {"run_id": "wide-merge", "config": {**config, "merge_fan_in": 32}}
    profile = {"run_id": "phase-r1", "config": config, "phase_profile": {}}

    groups = _experiment_groups([second, profile, changed, first])
    keys = list(groups)
    assert [[run["run_id"] for run in group] for group in groups.values()] == [
        ["reference-r2", "reference-r1"], ["wide-merge"], ["phase-r1"],
    ]
    assert len({_experiment_label(key) for key in keys}) == 3


def test_condition_comparison_uses_medians_of_verified_trials(monkeypatch):
    import pandas as pd
    from ir_hw5 import ui

    config = {"document_limit": 1000, "capacity": 50000, "block_docs": 1000, "merge_fan_in": 16}
    runs = [{"run_id": f"r{i}", "config": config, "methods": {
        "bsbi": {"build_seconds": seconds, "peak_rss_bytes": rss * 1048576},
    }} for i, (seconds, rss) in enumerate([(9.0, 40), (80.0, 300), (3.0, 30), (1.0, 20)])]
    by_id = {run["run_id"]: run for run in runs}

    def load_verified(run_id):
        if run_id == "r1":
            raise ValueError("測試指紋不符")
        return by_id[run_id]

    monkeypatch.setattr(ui, "load_run", load_verified)
    verified, failures = ui._verified_group(runs)
    trials = pd.DataFrame([
        {"實驗": run["run_id"], **row}
        for run in verified
        for row in ui._comparison_rows(run)
    ])
    result = ui._condition_medians(trials)
    assert len(failures) == 1 and "r1" in failures[0]
    assert result["建置時間（秒）"].tolist() == [3.0]
    assert result["峰值 RSS（MiB）"].tolist() == [30.0]


def test_condition_trends_plot_three_metrics_for_each_controlled_series(monkeypatch):
    from unittest.mock import MagicMock
    from ir_hw5 import ui

    conditions = [
        (1000, 50000, 1000, 16), (10000, 50000, 1000, 16), (21578, 50000, 1000, 16),
        (21578, 5000, 1000, 16), (21578, 500000, 1000, 16),
        (10000, 50000, 999, 16), (21578, 50000, 1000, 32),
    ]
    rows = [
        {"文件數": documents, "容量": capacity, "每 block 文件上限": block_docs,
         "單次合併檔案上限": fan_in, "方法": name, "建置時間（秒）": 2,
         "峰值 RSS（MiB）": 10, "blocks": 3}
        for documents, capacity, block_docs, fan_in in conditions
        for name in ui.METHODS.values()
    ]
    charts = []
    sink = MagicMock()

    def columns(count):
        result = [MagicMock() for _ in range(count)]
        for column in result:
            column.altair_chart.side_effect = lambda chart, **kwargs: charts.append(chart)
        return result

    sink.columns.side_effect = columns
    monkeypatch.setattr(ui, "st", sink)
    ui._condition_trends(ui._group_comparisons(rows))

    assert len(charts) == 6
    fields = ["建置時間中位數（秒）", "峰值 RSS 中位數（MiB）", "區塊數中位數"]
    for index, chart in enumerate(charts):
        data = chart.data
        assert len(data) == 9 and set(data["方法"]) == {"Basic", "BSBI", "SPIMI"}
        assert set(data["每 block 文件上限"]) == {1000}
        assert set(data["單次合併檔案上限"]) == {16}
        spec = chart.to_dict()["encoding"]
        assert spec["y"]["field"] == fields[index % 3]
        if index < 3:
            assert spec["x"]["field"] == "文件數"
            assert set(data["容量"]) == {50000}
            assert spec["x"]["axis"]["values"] == [1000, 10000, 21578]
        else:
            assert spec["x"]["field"] == "容量"
            assert spec["x"]["title"] == "條目門檻設定值"
            assert spec["x"]["scale"]["type"] == "log"
            assert set(data["文件數"]) == {21578}
            assert spec["x"]["axis"]["values"] == [5000, 50000, 500000]
            assert any(tooltip["field"] == "門檻單位" for tooltip in spec["tooltip"])
            assert dict(zip(data["方法"], data["門檻單位"])) == {
                "Basic": "不使用門檻",
                "BSBI": "原始詞與文件配對",
                "SPIMI": "各詞去重後的文件 ID",
            }
