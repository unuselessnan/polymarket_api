import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / ".agents" / "skills" / "compare-polymarket-sxbet"
SCRIPT = SKILL / "scripts" / "scan_opportunities.py"


def test_project_skill_has_required_metadata_and_references():
    skill_text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    metadata = (SKILL / "agents" / "openai.yaml").read_text(encoding="utf-8")

    assert "name: compare-polymarket-sxbet" in skill_text
    assert "$compare-polymarket-sxbet" in metadata
    assert (SKILL / "references" / "api-and-calculation.md").is_file()


def test_project_skill_script_exposes_one_shot_watch_and_json_options():
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert "--capital-usdc" in result.stdout
    assert "--window-hours" in result.stdout
    assert "--interval" in result.stdout
    assert "--watch" in result.stdout
    assert "--json" in result.stdout
