import importlib.util
import json
import subprocess
import sys
from datetime import timedelta
from decimal import Decimal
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


def test_project_skill_describes_button_only_two_direction_analysis():
    skill_text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    reference = (SKILL / "references" / "api-and-calculation.md").read_text(
        encoding="utf-8"
    )

    assert "both cross-platform directions" in skill_text
    assert "observed timestamps are audit data" in reference
    assert "no more than 90 seconds old" not in reference
    assert "may still be classified as profitable" in reference


def test_project_skill_one_shot_scan_uses_requested_capital_and_atomic_report(capsys):
    from polymarket_dashboard.cross_market.monitor import (
        CrossMarketMonitor,
        DiscoverySnapshot,
        FetchSnapshot,
    )

    spec = importlib.util.spec_from_file_location("scan_opportunities_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class EmptySource:
        def __init__(self):
            self.discover_calls = 0

        def discover(self, *, now, end_time):
            self.discover_calls += 1
            assert end_time - now == timedelta(hours=24)
            return DiscoverySnapshot(items=())

        def fetch(self, discovery, *, now):
            return FetchSnapshot(items=())

    source = EmptySource()
    monitor = CrossMarketMonitor(source)

    exit_code = module._scan(monitor, Decimal("125"), as_json=True)
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert source.discover_calls == 1
    assert monitor.report().capital_usdc == Decimal("125.00")
    assert payload["status"] == "succeeded"
    assert payload["capital_usdc"] == "125.00"
    assert payload["profitable"] == []
    assert payload["non_profitable"] == []
    assert payload["excluded_summary"] == []


def test_project_skill_json_output_is_safe_for_windows_legacy_console_encodings():
    spec = importlib.util.spec_from_file_location("scan_opportunities_encoding_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    text = module._json_text({"match_title": "Tromsø vs. 北京国安"})

    assert text.isascii()
    assert json.loads(text) == {"match_title": "Tromsø vs. 北京国安"}
