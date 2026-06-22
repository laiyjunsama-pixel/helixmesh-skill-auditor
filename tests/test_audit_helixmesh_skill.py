import json
import subprocess
import sys
from pathlib import Path


def test_local_skill_audit_passes_for_minimal_package(tmp_path: Path) -> None:
    skill = tmp_path / "demo-skill"
    scripts = skill / "scripts"
    scripts.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\n"
        "name: demo-skill\n"
        "description: Demo skill for auditor tests.\n"
        "---\n"
        "\n"
        "# Demo\n"
        "\n"
        "Run `python3 scripts/demo.py`.\n",
        encoding="utf-8",
    )
    (scripts / "demo.py").write_text("print('ok')\n", encoding="utf-8")

    auditor = Path(__file__).parents[1] / "scripts" / "audit_helixmesh_skill.py"
    proc = subprocess.run(
        [sys.executable, str(auditor), "--skill-dir", str(skill)],
        text=True,
        capture_output=True,
        check=True,
    )
    report = json.loads(proc.stdout)

    assert report["ok"] is True
    assert report["local"]["supporting_files"] == ["scripts/demo.py"]


def test_local_skill_audit_fails_on_missing_referenced_file(tmp_path: Path) -> None:
    skill = tmp_path / "broken-skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text(
        "---\n"
        "name: broken-skill\n"
        "description: Broken skill for auditor tests.\n"
        "---\n"
        "\n"
        "Run `python3 scripts/missing.py`.\n",
        encoding="utf-8",
    )

    auditor = Path(__file__).parents[1] / "scripts" / "audit_helixmesh_skill.py"
    proc = subprocess.run(
        [sys.executable, str(auditor), "--skill-dir", str(skill)],
        text=True,
        capture_output=True,
    )
    report = json.loads(proc.stdout)

    assert proc.returncode == 1
    assert report["ok"] is False
    assert any(error["code"] == "referenced_file_missing" for error in report["errors"])
