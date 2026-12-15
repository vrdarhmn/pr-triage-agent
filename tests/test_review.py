from pr_triage.diff import parse_unified_diff
from pr_triage.review import (
    AgentReview,
    Finding,
    TestRun,
    TriageResult,
    github_review_payload,
    merge_risk,
)
from pr_triage.risk import RiskLevel, assess
from tests.conftest import case_diff
from tests.fakes import GOOD_REVIEW


def review(**kw) -> AgentReview:
    return AgentReview.model_validate({**GOOD_REVIEW, **kw})


def test_agent_cannot_lower_rule_risk():
    rules = assess(parse_unified_diff(case_diff("sql-injection")))
    level, reasons = merge_risk(rules, review(risk="low", risk_reasons=["looks fine"]))
    assert level == RiskLevel.HIGH
    assert "adds SQL built from string formatting" in reasons


def test_agent_can_raise_risk():
    rules = assess(parse_unified_diff(case_diff("order-ownership")))
    assert rules.level == RiskLevel.LOW
    level, _ = merge_risk(rules, review(risk="high"))
    assert level == RiskLevel.HIGH


def test_failing_tests_make_it_at_least_medium():
    rules = assess(parse_unified_diff(case_diff("docs-typo")))
    failed = TestRun(status="failed", summary="1 failed", failures=["tests/test_cart.py::t"])
    level, reasons = merge_risk(
        rules, review(risk="low", risk_reasons=[], tests=failed.model_dump())
    )
    assert level == RiskLevel.MEDIUM
    assert "tests fail" in reasons


def _result(findings):
    return TriageResult(
        repo="o/r",
        number=1,
        head_sha="abc",
        risk="high",
        risk_reasons=["x"],
        rule_risk="high",
        summary="s",
        tests=TestRun(status="passed", summary="ok"),
        findings=findings,
    )


def test_payload_puts_off_diff_findings_in_body():
    patch = parse_unified_diff(case_diff("sql-injection"))
    on = Finding(
        path="shopcart/db.py",
        line=24,
        severity="blocker",
        category="security",
        title="SQL injection",
        body="b",
    )
    off = Finding(
        path="shopcart/api.py", line=3, severity="minor", category="bug", title="Old bug", body="b"
    )
    payload = github_review_payload(_result([off, on]), patch, "REQUEST_CHANGES")
    assert [c["path"] for c in payload["comments"]] == ["shopcart/db.py"]
    assert payload["comments"][0]["side"] == "RIGHT"
    assert "Outside the diff" in payload["body"] and "shopcart/api.py:3" in payload["body"]
    assert payload["event"] == "REQUEST_CHANGES"
    assert payload["commit_id"] == "abc"


def test_request_changes_only_with_a_blocker():
    patch = parse_unified_diff(case_diff("sql-injection"))
    minor = Finding(
        path="shopcart/db.py", line=24, severity="minor", category="bug", title="t", body="b"
    )
    assert github_review_payload(_result([minor]), patch, "REQUEST_CHANGES")["event"] == "COMMENT"
