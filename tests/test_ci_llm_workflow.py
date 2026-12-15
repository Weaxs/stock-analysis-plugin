"""Run the CI commands with fake endpoints and capture each job's exit status."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Ubuntu CI uses bash")


@pytest.mark.parametrize(
    "job,command,suite",
    [
        ("e2e-llm", "pytest", "tests/e2e/test_hermes_llm.py"),
        ("analysis-quality", "pytest", "tests/e2e/test_analysis_quality.py"),
        ("e2e-llm", "npx", "tests/e2e/test_host_llm.ts"),
        ("e2e-host", "pytest", "tests/e2e/test_analysis_quality.py::test_installed_host_report"),
        ("e2e-host", "node", "tests/e2e/host_smoke.mjs"),
    ],
)
def test_llm_job_isolation_and_exit_status(tmp_path, job, command, suite):
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    blocking = suite == "tests/e2e/host_smoke.mjs"
    if job == "e2e-host":
        assert jobs[job]["continue-on-error"] == "${{ matrix.mode == 'quality' }}"
        assert set(jobs[job]["strategy"]["matrix"]["mode"]) == {"smoke", "quality"}
    else:
        assert jobs[job]["continue-on-error"] is True
    steps = jobs[job]["steps"]
    if job == "e2e-llm":
        assert all("test_analysis_quality.py" not in step.get("run", "") for step in steps)
    step = next(step for step in steps if suite in step.get("run", ""))
    if job == "e2e-host":
        assert step["if"] == ("matrix.mode == 'smoke'" if blocking else "matrix.mode == 'quality'")
    executable = tmp_path / command
    executable.write_text("""#!/usr/bin/env bash
[[ "$OPENAI_BASE_URL" == https://example.invalid && "$OPENAI_API_KEY" == test-key && "$OPENAI_MODEL" == test-model ]] || exit 99
[[ " $* " == *" $SUITE "* ]] || exit 98
exit 17
""")
    executable.chmod(0o755)
    env = dict(
        os.environ,
        PATH=str(tmp_path) + os.pathsep + os.environ["PATH"],
        SUITE=suite,
        OPENAI_BASE_URL="https://example.invalid\r\n",
        OPENAI_MODEL=" test-model ",
        OPENAI_API_KEY="test-key\r",
    )
    run = step["run"].replace("${{ matrix.host }}", "dsh")
    for key, expected in [("test-key\r", 17), ("  ", 1 if blocking else 0)]:
        result = subprocess.run(
            ["bash", "-eo", "pipefail", "-c", run],
            cwd=ROOT,
            env={**env, "OPENAI_API_KEY": key},
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == expected, result.stderr
        assert "test-key" not in result.stdout + result.stderr
