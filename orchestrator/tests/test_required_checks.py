# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The workflows that decide about a merge or move an image tag.

``ci-ok`` and ``e2e-ok`` are the required results; a job that is missing from their
``needs``, or a required check that is skipped, would count as passed.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def _load(name: str) -> dict:
    path = WORKFLOWS / name
    if not path.is_file():
        pytest.skip(f"{name} is not in this tree")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _step(job: dict, name: str) -> dict:
    return next(s for s in job["steps"] if s.get("name") == name)


def _run(step: dict, **env: str) -> int:
    return subprocess.run(
        ["bash", "-e", "-c", step["run"]], env={**os.environ, **env}, capture_output=True
    ).returncode


@pytest.mark.parametrize("workflow,result", [("ci.yml", "ci-ok"), ("web-e2e.yml", "e2e-ok")])
def test_the_required_result_waits_for_every_job_and_always_runs(workflow, result):
    jobs = _load(workflow)["jobs"]
    assert sorted(jobs[result]["needs"]) == sorted(set(jobs) - {result})
    assert jobs[result]["if"] == "always()"


@pytest.mark.parametrize(
    "results,private,passes",
    [
        ({"lint-and-test": "success", "public-tree": "success"}, "false", True),
        ({"lint-and-test": "success", "public-tree": "skipped"}, "true", True),
        ({"lint-and-test": "success", "public-tree": "skipped"}, "false", False),
        ({"lint-and-test": "skipped", "public-tree": "success"}, "true", False),
        ({"lint-and-test": "failure", "public-tree": "success"}, "false", False),
        ({"lint-and-test": "cancelled", "public-tree": "success"}, "false", False),
        ({"lint-and-test": "success", "public-tree": "failure"}, "true", False),
    ],
)
def test_ci_ok_passes_only_when_every_job_did(results, private, passes):
    step = _step(_load("ci.yml")["jobs"]["ci-ok"], "Every job passed")
    needs = json.dumps({job: {"result": result} for job, result in results.items()})
    assert (_run(step, NEEDS=needs, PRIVATE=private) == 0) is passes


@pytest.mark.parametrize("result", ["success", "failure", "cancelled", "skipped"])
def test_e2e_ok_passes_only_on_success(result):
    step = _step(_load("web-e2e.yml")["jobs"]["e2e-ok"], "Every shard passed")
    assert (_run(step, RESULT=result) == 0) is (result == "success")


def test_no_job_that_can_run_in_a_public_repository_names_our_own_runner():
    named = [
        f"{path.name}:{name}"
        for path in sorted(WORKFLOWS.glob("*.yml"))
        for name, job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].items()
        if "self-hosted" in str(job.get("runs-on", ""))
        and job.get("if") != "github.repository != 'lumogis/lumogis'"
    ]
    assert not named


def test_no_workflow_runs_a_pull_request_with_the_base_repository_token():
    for path in sorted(WORKFLOWS.glob("*.yml")):
        # PyYAML reads the key `on` as the boolean True.
        triggers = yaml.safe_load(path.read_text(encoding="utf-8"))[True]
        assert "pull_request_target" not in triggers, path.name


def test_a_caller_of_ci_grants_what_its_jobs_ask_for():
    caller = _load("before-merge.yml")["jobs"]["ci"]["permissions"]
    for name, job in _load("ci.yml")["jobs"].items():
        for scope, level in job.get("permissions", {}).items():
            assert caller.get(scope) in (level, "write"), f"{name}: {scope}: {level}"


def test_changelog_fails_when_the_path_gate_did_not_succeed():
    job = _load("changelog.yml")["jobs"]["changelog"]
    assert job["if"] == "always() && github.event_name == 'pull_request'"
    assert job["steps"][0]["if"] == "needs.changes.result != 'success'"
    assert _run(job["steps"][0]) != 0


def test_the_attestation_guard_is_one_job_that_is_never_skipped_on_a_pull_request():
    jobs = _load("attestation-guard.yml")["jobs"]
    assert list(jobs) == ["guard"]
    assert "needs" not in jobs["guard"]
    assert jobs["guard"]["if"] == "github.repository == 'lumogis/lumogis'"

    steps = jobs["guard"]["steps"]
    paths = next(i for i, step in enumerate(steps) if step.get("id") == "paths")
    assert steps[paths]["if"] == "github.event_name == 'pull_request'"
    when = "github.event_name != 'pull_request' || steps.paths.outputs.changed == 'true'"
    assert [step.get("if") for step in steps[paths + 1 :]] == [when] * 3


@pytest.mark.parametrize(
    "change,changed",
    [("workflow", "true"), ("other", "false"), ("moved workflow", "true"), ("bad sha", None)],
)
def test_the_attestation_guard_sees_a_workflow_change(tmp_path, change, changed):
    def git(*args: str) -> str:
        cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args]
        done = subprocess.run(cmd, cwd=tmp_path, check=True, capture_output=True, text=True)
        return done.stdout.strip()

    git("init", "-q")
    workflow = tmp_path / ".github" / "workflows" / "a.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("name: a\n" * 20)
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    base = git("rev-parse", "HEAD")
    if change == "workflow":
        workflow.write_text("name: b\n")
    elif change == "moved workflow":
        git("mv", str(workflow), "a.yml")
    else:
        (tmp_path / "README.md").write_text("x\n")
    git("add", "-A")
    git("commit", "-q", "-m", "head")

    step = _step(
        _load("attestation-guard.yml")["jobs"]["guard"], "Detect .github/workflows path changes"
    )
    script = step["run"].replace("${{ github.event.pull_request.base.sha }}", base)
    script = script.replace("${{ github.event.pull_request.head.sha }}", "HEAD")
    if changed is None:
        script = script.replace(base, "0" * 40)
    output = tmp_path.parent / f"{tmp_path.name}.out"
    done = subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_OUTPUT": str(output)},
        capture_output=True,
    )
    if changed is None:
        assert done.returncode != 0
    else:
        assert done.returncode == 0, done.stderr
        assert output.read_text() == f"changed={changed}\n"


@pytest.mark.parametrize(
    "labels,curl_status,report_only",
    [
        (["bug", "api-change-ok"], 0, True),
        (["bug"], 0, False),
        (["api-change-ok-not", "no-api-change-ok"], 0, False),
        (["api-change-ok"], 22, False),
    ],
)
def test_the_breaking_check_reads_the_label(tmp_path, labels, curl_status, report_only):
    """The start of the step, up to the fixtures, with a fake ``curl``."""
    curl = tmp_path / "curl"
    curl.write_text('#!/usr/bin/env bash\nprintf %s "$ANSWER"\nexit "$STATUS"\n')
    curl.chmod(0o755)
    (tmp_path / "json.py").write_text("raise SystemExit(0)\n")  # python3 -I ignores it
    step = _step(_load("ci.yml")["jobs"]["openapi-check"], "OpenAPI breaking-check fixtures + gate")
    script = step["run"].split('FIXDIR="')[0] + 'echo "mode=${OPENAPI_BREAKING_REPORT_ONLY:-}"\n'
    done = subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=tmp_path,
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "ANSWER": json.dumps([{"name": name} for name in labels]),
            "STATUS": str(curl_status),
            "PR_NUMBER": "1",
            "GH_TOKEN": "t",
            "GITHUB_API_URL": "https://api.invalid",
            "GITHUB_REPOSITORY": "o/r",
            "OPENAPI_BREAKING_REPORT_ONLY": "",
        },
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == f"mode={'1' if report_only else ''}\n"


def test_latest_moves_only_with_a_release():
    jobs = _load("publish-image.yml")["jobs"]
    steps = [
        step
        for job in jobs.values()
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("docker/metadata-action@")
    ]
    assert len(steps) == 7
    for step in steps:
        assert "latest=false" in step["with"]["flavor"]
        assert "latest" not in step["with"]["tags"]

    publish = _load("release-assets.yml")["jobs"]["publish"]
    assert '-t "${repo}:latest"' in _step(publish, "Move the release and X.Y tags")["run"]
    check = _step(publish, "Check the moved tags anonymously")["run"]
    assert 'for tag in release "$MINOR" latest; do' in check


@pytest.mark.parametrize(
    "dev_answer,branch",
    [("", "dev"), ("gh: Not Found (HTTP 404)", "main"), ("gh: Server Error (HTTP 502)", None)],
)
def test_the_nightly_run_takes_dev_or_else_the_default_branch(tmp_path, dev_answer, branch):
    """A fake ``gh`` that fails the way the real one does: a message on stderr, exit 1."""
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\n"
        'case "$*" in\n'
        '  *branches/dev*) [[ -z "$DEV_ANSWER" ]] || { echo "$DEV_ANSWER" >&2; exit 1; } ;;\n'
        "  *commits/*) echo 0123456789abcdef ;;\n"
        '  "run list"*) echo 0 ;;\n'
        '  "workflow run"*) echo "$*" >"$DISPATCH" ;;\n'
        "  api*) echo main ;;\n"
        "esac\n"
    )
    gh.chmod(0o755)
    dispatch = tmp_path / "dispatch"
    step = _load("web-e2e-nightly.yml")["jobs"]["dispatch"]["steps"][0]
    rc = _run(
        step,
        PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        REPO="o/r",
        DEV_ANSWER=dev_answer,
        DISPATCH=str(dispatch),
        GITHUB_STEP_SUMMARY=str(tmp_path / "summary"),
    )
    if branch is None:
        assert rc != 0 and not dispatch.exists()
    else:
        assert rc == 0
        assert f"--ref {branch} " in dispatch.read_text()


def test_the_breaking_check_is_report_only_on_a_push_and_into_dev():
    """A push compares with the commit before it, which on the public repository is the
    last release: the decision is made on the pull request into ``main``."""
    step = _step(_load("ci.yml")["jobs"]["openapi-check"], "OpenAPI breaking-check fixtures + gate")
    expression = step["env"]["OPENAPI_BREAKING_REPORT_ONLY"]
    assert expression == (
        "${{ (github.event_name == 'push' || github.base_ref == 'dev') && '1' || '' }}"
    )
