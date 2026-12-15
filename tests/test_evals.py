from pr_triage.agent import ReviewAgent
from pr_triage.evals.cases import load_cases
from pr_triage.evals.run import (
    bug_found,
    check_thresholds,
    markdown_report,
    metrics,
    run_agent_case,
    run_rules,
)
from pr_triage.review import Finding
from tests.fakes import GOOD_REVIEW, result_message, scripted_query


def test_cases_load_and_anchors_resolve():
    cases = load_cases()
    assert len(cases) >= 16
    sql = next(c for c in cases if c.id == "sql-injection")
    assert sql.bugs[0].path == "shopcart/db.py" and sql.bugs[0].line == 24
    assert sum(c.clean for c in cases) >= 4


def test_bug_matching_tolerance():
    bug = load_cases(only=["sql-injection"])[0].bugs[0]
    near = Finding(
        path=bug.path, line=bug.line + 3, severity="major", category="security", title="t", body="b"
    )
    far = near.model_copy(update={"line": bug.line + 4})
    assert bug_found(bug, [near]) and not bug_found(bug, [far])


def test_rules_eval_meets_its_threshold():
    results = run_rules(load_cases())
    values = metrics(results, agent=False)
    assert check_thresholds("rules", values) == []
    assert "Gate: passed" in markdown_report("Rules", results, values, [], agent=False)


def test_thresholds_catch_regressions():
    failures = check_thresholds("agent", {"bug_recall": 0.1, "avg_cost_usd": 9.0, "errors": 0})
    assert any("bug_recall" in f for f in failures)
    assert any("avg_cost_usd" in f and "<=" in f for f in failures)


async def test_agent_case_scoring_with_a_scripted_agent(settings):
    case = load_cases(only=["sql-injection"])[0]
    agent = ReviewAgent(settings, scripted_query(result_message(GOOD_REVIEW)))
    r = await run_agent_case(case, settings, agent)
    assert r.error is None and r.risk_ok and r.bugs_found == 1 and r.tests == "passed"
    values = metrics([r], agent=True)
    assert values["bug_recall"] == 1.0 and values["avg_cost_usd"] > 0
