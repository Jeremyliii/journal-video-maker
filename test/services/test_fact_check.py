from __future__ import annotations

import json

import pytest

from app.models.storyboard import StoryboardInput
from app.services import fact_check


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2023年荷兰约有92.8万辆自行车被偷", [(928000.0, False)]),
        ("6.98亿人", [(698000000.0, False)]),
        ("约40%的人报警", [(40.0, True)]),
        ("In 2023, 928,000 bicycles were stolen", [(928000.0, False)]),
        ("In 2023 werden 928.000 fietsen gestolen", [(928000.0, False)]),
        ("ongeveer 928 000 fietsen", [(928000.0, False)]),
        ("1,5 miljoen fietsen", [(1500000.0, False)]),
        ("698 million people", [(698000000.0, False)]),
        ("40 procent", [(40.0, True)]),
        ("40 per cent of", [(40.0, True)]),
        ("40,5%", [(40.5, True)]),
        ("晚上6点关门", [(6.0, False)]),
        ("2024年", []),  # a bare year is not a figure
    ],
)
def test_figures_convert_units_and_separators(text, expected):
    assert fact_check.figures(text) == pytest.approx(expected)


def test_unsourced_allows_rounding_but_not_exaggeration():
    facts = ["F1：2023年荷兰约有92.8万辆自行车被偷", "F2：约40%的失主会报警"]
    script = "荷兰一年丢92万辆自行车，说是近100万辆，只有40%报警，3个原因，24小时营业"
    assert fact_check.unsourced(script, facts) == ["100万", "24"]


def test_passages_need_every_figure_and_year_nearby():
    page = {"title": "Fietsdiefstal", "url": "u", "text": "Volgens het CBS werden in 2023 ongeveer 928.000 fietsen gestolen."}
    assert fact_check.passages("2023年荷兰约有92.8万辆自行车被偷", [page])
    assert not fact_check.passages("2022年荷兰约有92.8万辆自行车被偷", [page])


def test_as_in_requires_the_exact_source_figure():
    passage = "In den Jahren 2022, 2023 und 2024 fiel die Pünktlichkeit mit je 65 %, 64 % und 62,5 %"
    assert fact_check._as_in("2022年长途列车准点率为65%", passage)
    assert not fact_check._as_in("2022年长途列车准点率为65.2%", passage)


def test_check_brief_sources_corrects_and_removes(monkeypatch: pytest.MonkeyPatch):
    data = StoryboardInput(
        topic="德国火车晚点",
        rough_copy="准点率只有65.2%，铁路网3.3万公里",
        core_conclusion="德国火车常晚点",
        known_facts=["F1：2022年德国长途列车准点率约65.2%", "F2：2022年德国铁路网约3.3万公里", "F3：施工多导致晚点"],
        target_duration=60,
    )
    page = {"title": "Deutsche Bahn", "url": "https://de.wikipedia.org/wiki/Deutsche_Bahn",
            "text": "Im Jahr 2022 lag die Pünktlichkeit im Fernverkehr bei 65 %."}
    monkeypatch.setattr(fact_check.Wikipedia, "__init__", lambda self, ua=None: setattr(self, "errors", 0))
    monkeypatch.setattr(fact_check.Wikipedia, "search", lambda self, lang, q: [page])
    answers = iter([
        [{"index": 0, "queries": [{"lang": "de", "q": "Pünktlichkeit DB"}]},
         {"index": 1, "queries": [{"lang": "de", "q": "Schienennetz"}]}],
        [{"index": 0, "supported": True, "passage": 0, "corrected": "2022年德国长途列车准点率为65%", "reason": "原文"}],
        {"facts": ["德国铁路网规模庞大"], "rough_copy": "准点率只有65%，铁路网很大", "core_conclusion": "德国火车常晚点"},
    ])
    monkeypatch.setattr(fact_check.workflow, "_request_json", lambda prompt, **kw: next(answers))

    new, report = fact_check.check_brief(data, task_id="t")

    assert new.known_facts == [
        "F1：2022年德国长途列车准点率为65%（来源：维基百科《Deutsche Bahn》）",
        "F2：德国铁路网规模庞大",
        "F3：施工多导致晚点",
    ]
    assert new.rough_copy == "准点率只有65%，铁路网很大"
    statuses = [item["status"] for item in report["facts"]]
    assert statuses == ["sourced", "figures_removed", "no_figures"]
    assert report["facts"][0]["original"] == "2022年德国长途列车准点率约65.2%"


def test_check_brief_keeps_trusted_facts_without_asking(monkeypatch: pytest.MonkeyPatch):
    data = StoryboardInput(topic="t", rough_copy="r", core_conclusion="c", known_facts=["F1：用户给的数字 12.5%"],
                           target_duration=60)
    monkeypatch.setattr(fact_check.workflow, "_request_json", lambda *a, **k: pytest.fail("no LLM call expected"))
    new, report = fact_check.check_brief(data, task_id="t", trusted={"用户给的数字 12.5%"})
    assert new.known_facts == ["F1：用户给的数字 12.5%"]
    assert report["facts"][0]["status"] == "trusted"


def test_summary_and_sources_text(tmp_path):
    report = {"topic": "t", "wikipedia_errors": 1, "facts": [
        {"fact": "A 65%", "original": "A 65.2%", "status": "sourced", "url": "https://x", "passage": "p", "reason": ""},
        {"fact": "B 3.3万", "status": "figures_removed", "rewritten": ""},
    ]}
    (tmp_path / "fact_check.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    line = fact_check.summary(tmp_path, "口播说了 65% 和 99%", ["F1：A 65%"])
    assert "1 条数字在维基百科找到出处，1 条没找到" in line
    assert "1 次请求失败" in line and "99%" in line
    text = fact_check.sources_text(tmp_path)
    assert "✓ A 65%" in text and "AI 原来写的是：A 65.2%" in text and "改成：（删掉）" in text
