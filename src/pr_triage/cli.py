"""The `prt` command line."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Annotated

import typer

from .config import get_settings
from .diff import parse_unified_diff
from .github import GitHubClient, parse_pr_ref
from .policy import check_command
from .review import render_body
from .risk import assess
from .tracing import RunLog, configure_tracing

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Triage GitHub pull requests with a Claude agent.",
)
eval_app = typer.Typer(no_args_is_help=True, help="Run the evals.")
app.add_typer(eval_app, name="eval")


def _client() -> GitHubClient:
    s = get_settings()
    token = s.github_token.get_secret_value() if s.github_token else None
    return GitHubClient(token, base_url=s.github_api_url)


@app.command()
def risk(ref: Annotated[str, typer.Argument(help="owner/repo#123 or a pull request URL")]) -> None:
    """Score a pull request with the rules only. No API key needed."""
    repo, number = parse_pr_ref(ref)

    async def go() -> None:
        async with _client() as gh:
            pr = await gh.get_pull(repo, number)
            patch = parse_unified_diff(await gh.get_diff(repo, number))
        result = assess(patch, f"{pr.title}\n{pr.body}")
        typer.echo(f"{repo}#{number}: {pr.title}")
        typer.echo(f"{len(patch.files)} files, +{patch.additions} -{patch.deletions}")
        typer.echo(f"risk: {result.level.label}")
        for s in result.signals:
            where = f" ({s.path}:{s.line})" if s.line else (f" ({s.path})" if s.path else "")
            typer.echo(f"  [{s.level.label}] {s.detail}{where}")

    asyncio.run(go())


@app.command()
def review(
    ref: Annotated[str, typer.Argument(help="owner/repo#123 or a pull request URL")],
    post: Annotated[bool, typer.Option(help="Post the review and label to GitHub")] = False,
    tests: Annotated[bool, typer.Option(help="Let the agent run the test suite")] = True,
    as_json: Annotated[bool, typer.Option("--json", help="Print the result as JSON")] = False,
) -> None:
    """Review a pull request with the agent and print (or post) the result."""
    from .pipeline import Triage

    settings = get_settings().model_copy(update={"run_tests": tests})
    configure_tracing(settings.otel_exporter)
    repo, number = parse_pr_ref(ref)

    async def go() -> None:
        async with _client() as gh:
            result = await Triage(settings, gh).run(repo, number, post=post)
        if as_json:
            typer.echo(result.model_dump_json(indent=2))
            return
        typer.echo(render_body(result))
        for f in result.findings:
            typer.echo(f"\n{f.severity.upper()} {f.path}:{f.line}  {f.title}\n  {f.body}")

    asyncio.run(go())


@app.command("check-command")
def check_command_cmd(command: str, workspace: Annotated[Path, typer.Option()] = Path(".")) -> None:
    """Show whether the review policy would let the agent run COMMAND."""
    d = check_command(command, workspace)
    typer.echo("allowed" if d.allowed else f"denied: {d.reason}")
    raise typer.Exit(0 if d.allowed else 1)


@app.command()
def serve(host: str = "0.0.0.0", port: int = 8080) -> None:  # noqa: S104
    """Serve the GitHub webhook endpoint."""
    import uvicorn

    from .webhook import create_app

    logging.basicConfig(level=logging.INFO)
    uvicorn.run(create_app(), host=host, port=port)


@app.command()
def worker(
    once: Annotated[bool, typer.Option(help="Exit when the queue is empty")] = False,
) -> None:
    """Process queued pull requests."""
    from .worker import run_worker

    logging.basicConfig(level=logging.INFO)
    settings = get_settings()
    configure_tracing(settings.otel_exporter)
    asyncio.run(run_worker(settings, once=once))


@app.command()
def runs(last: int = 20) -> None:
    """Show recent runs with their cost."""
    rows = RunLog(get_settings().runs_path).read()
    if not rows:
        typer.echo("no runs yet")
        return
    for r in rows[-last:]:
        typer.echo(
            f"{r['at']}  {r['repo']}#{r['pr']}  {r.get('status')}  risk={r.get('risk', '-')}"
            f"  findings={r.get('findings', '-')}  ${r.get('cost_usd', 0):.3f}"
            f"  turns={r.get('turns', 0)}  denied={r.get('denied_tool_calls', 0)}"
        )
    total = sum(float(r.get("cost_usd", 0) or 0) for r in rows)
    typer.echo(f"\n{len(rows)} runs, ${total:.2f} total, ${total / len(rows):.3f} per run")


@eval_app.command("rules")
def eval_rules(
    out: Annotated[Path | None, typer.Option(help="Write a markdown report")] = None,
) -> None:
    """Score the rule-based risk levels on every case. Free and offline."""
    from .evals.cases import load_cases
    from .evals.run import check_thresholds, markdown_report, metrics, run_rules

    results = run_rules(load_cases())
    values = metrics(results, agent=False)
    failures = check_thresholds("rules", values)
    report = markdown_report(f"Rules eval ({len(results)} cases)", results, values, failures, False)
    typer.echo(report)
    if out:
        out.write_text(report)
    raise typer.Exit(1 if failures else 0)


@eval_app.command("agent")
def eval_agent(
    case: Annotated[list[str] | None, typer.Option(help="Run only these case ids")] = None,
    out: Annotated[Path | None, typer.Option(help="Write a markdown report")] = None,
    results_json: Annotated[
        Path | None, typer.Option(help="Write per-case results as JSON")
    ] = None,
) -> None:
    """Run the agent on every case. Needs ANTHROPIC_API_KEY and costs money."""
    from .agent import ReviewAgent
    from .evals.cases import load_cases
    from .evals.run import check_thresholds, markdown_report, metrics, run_agent_case

    settings = get_settings()
    configure_tracing(settings.otel_exporter)
    cases = load_cases(only=case)
    agent = ReviewAgent(settings)

    async def go() -> list:  # type: ignore[type-arg]
        results = []
        for c in cases:
            r = await run_agent_case(c, settings, agent)
            typer.echo(
                f"{c.id}: risk={r.risk} tests={r.tests} bugs={r.bugs_found}/{len(c.bugs)}"
                f" ${r.cost_usd:.3f}{' ERROR ' + r.error if r.error else ''}",
                err=True,
            )
            results.append(r)
        return results

    results = asyncio.run(go())
    values = metrics(results, agent=True)
    failures = check_thresholds("agent", values) if not case else []
    title = f"Agent eval ({len(results)} cases; model: {settings.model}, effort: {settings.effort})"
    report = markdown_report(title, results, values, failures, True)
    typer.echo(report)
    if out:
        out.write_text(report)
    if results_json:
        results_json.write_text(
            json.dumps(
                [
                    {
                        "case": r.case.id,
                        "risk": r.risk,
                        "tests": r.tests,
                        "bugs_found": r.bugs_found,
                        "bugs": len(r.case.bugs),
                        "cost_usd": r.cost_usd,
                        "turns": r.turns,
                        "error": r.error,
                        "findings": [f.model_dump() for f in r.findings],
                    }
                    for r in results
                ],
                indent=2,
            )
        )
    raise typer.Exit(1 if failures else 0)
