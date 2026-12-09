import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import write_repo

from bench_kit import cli, lint

ACTION = Path(__file__).resolve().parent.parent / "action.yml"


def steps() -> dict[str, dict]:
    """Tiny reader for the composite steps in action.yml: name -> {env, run}."""
    out, cur, block = {}, None, None
    for line in ACTION.read_text().splitlines():
        if line.startswith("    - "):
            m = re.fullmatch(r"    - name: (.+)", line)
            cur, block = None, None
            if m:
                cur = out[m.group(1)] = {"env": {}, "run": ""}
        elif cur is None:
            continue
        elif line == "      env:":
            block = "env"
        elif line == "      run: |":
            block = "run"
        elif line.startswith("      run: "):
            cur["run"], block = line.removeprefix("      run: "), None
        elif block == "env" and (m := re.fullmatch(r"        (\w+): (.+)", line)):
            cur["env"][m.group(1)] = m.group(2)
        elif block == "run" and line.startswith("        "):
            cur["run"] += line[8:] + "\n"
        elif not line.startswith("        "):
            block = None
    return out


def test_action_run_scripts_take_no_expressions():
    s = steps()
    assert {"Install bench-kit", "bench-kit lint"} <= set(s)
    for name, step in s.items():
        assert step["run"], name
        assert "${{" not in step["run"], f"{name}: pass inputs through env, not ${{{{ }}}} in run"


def test_action_installs_pip_isolated_outside_checkout():
    run = steps()["Install bench-kit"]["run"]
    assert 'cd "$RUNNER_TEMP"' in run
    assert "python -I -m pip install" in run


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_action_lint_step_keeps_inputs_as_data(tmp_path):
    # A stub bench-kit records its argv; shell text in the inputs must arrive as plain words.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "bench-kit"
    stub.write_text("#!/usr/bin/env bash\npython3 -c 'import json, sys; print(json.dumps(sys.argv[1:]))' \"$@\"\n")
    stub.chmod(0o755)
    marker = tmp_path / "marker"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "BENCH_KIT_PATH": f'.$(touch "{marker}")',
        "BENCH_KIT_ARGS": f'--warn-only ; touch "{marker}" $(touch "{marker}") *',
    }
    script = steps()["bench-kit lint"]["run"]
    r = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert not marker.exists()
    argv = json.loads(r.stdout)
    assert argv[:4] == ["lint", f'.$(touch "{marker}")', "--format", "github"]
    assert argv[4:] == ["--warn-only", ";", "touch", f'"{marker}"', "$(touch", f'"{marker}")', "*"]


def test_action_lint_step_empty_args(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "bench-kit"
    stub.write_text('#!/usr/bin/env bash\necho "$#"\n')
    stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "BENCH_KIT_PATH": ".", "BENCH_KIT_ARGS": ""}
    script = steps()["bench-kit lint"]["run"]
    r = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "4"  # lint . --format github, nothing extra


def test_annotation_escapes_message_and_properties():
    f = lint.Finding("BL004", "runs/a,b:c%.json", "subject A\n::add-mask::X\r100%", 3)
    out = f.annotation()
    assert "\n" not in out and "\r" not in out
    assert out == "::error file=runs/a%2Cb%3Ac%25.json,line=3,title=BL004::subject A%0A::add-mask::X%0D100%25"


def test_lint_output_cannot_start_a_workflow_command(tmp_path, capsys):
    run = write_repo(tmp_path)
    p = run / "manifest.json"
    data = json.loads(p.read_text())
    data["subjects"][0]["name"] = "A\n::add-mask::INJECTED\nX"
    p.write_text(json.dumps(data, indent=2) + "\n")
    for fmt in ("github", "plain"):
        assert cli.main(["lint", str(tmp_path), "--format", fmt]) == 1
        out = capsys.readouterr().out
        assert "INJECTED" in out
        assert not re.search(r"(?m)^\s*::add-mask::", out), fmt
