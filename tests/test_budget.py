"""The budget keeps the start date it was created with, so a deployment works in any month.

Text-based, like test_workflows.py: no Azure calls. Azure refuses to change an existing budget's start date
("400 Start date of budgets cannot be updated"), so the date is a fixed value in the parameter file, never one
worked out from the day of the deployment.
"""

import re
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(*parts: str) -> str:
    return ROOT.joinpath(*parts).read_text(encoding="utf-8")


def _param(text: str, name: str) -> str:
    match = re.search(rf"^param {name} = (.*?)\s*$", text, flags=re.M)
    return match.group(1) if match else ""


def test_no_template_works_the_start_date_out_from_the_clock():
    for path in [ROOT / "main.bicep", *sorted((ROOT / "modules").glob("*.bicep"))]:
        assert "utcNow(" not in path.read_text(encoding="utf-8"), f"{path.name} uses utcNow"


def test_the_module_requires_a_whole_date():
    module = _read("modules", "budget.bicep")
    # No default, and exactly the length of YYYY-MM-01: an empty value is refused when the deployment is validated.
    assert re.search(r"@minLength\(10\)\r?\n@maxLength\(10\)\r?\nparam startDate string\r?\n", module)
    assert re.search(r"timePeriod: \{\s*startDate: startDate\s*\}", module)


def test_main_hands_its_parameter_to_the_module():
    main = _read("main.bicep")
    assert re.search(r"^param budgetStartDate string = ''\r?$", main, flags=re.M)
    block = re.search(r"^module budget .*?^\}", main, flags=re.M | re.S)
    assert block, "main.bicep has no budget module"
    assert "startDate: budgetStartDate" in block.group(0)
    # The date must not switch the budget off: an enabled budget without one is refused, not silently skipped.
    assert "= if (budgetAmount > 0 && !empty(budgetContacts)) {" in block.group(0)


def test_dev_keeps_the_date_its_budget_was_created_with():
    assert _param(_read("parameters", "dev.bicepparam"), "budgetStartDate") == "'2026-11-01'"


def test_every_enabled_budget_has_a_first_of_a_month():
    for env in ("dev", "prod"):
        params = _read("parameters", f"{env}.bicepparam")
        if int(_param(params, "budgetAmount") or 0) > 0:
            value = _param(params, "budgetStartDate").strip("'")
            assert re.fullmatch(r"\d{4}-\d{2}-01", value), f"{env}.bicepparam: budgetStartDate must be YYYY-MM-01"
            date.fromisoformat(value)
