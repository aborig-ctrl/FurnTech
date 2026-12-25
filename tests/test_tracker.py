from decimal import Decimal

import pytest
from openpyxl import Workbook, load_workbook

from furntech import cli
from furntech.tracker import STAGES, Tracker, TrackerError


@pytest.fixture
def t(tmp_path):
    tracker = Tracker(tmp_path / "jobs.db")
    tracker.add_job("BED1", "Bed rebuild", client="Client", quoted_amount=1_000_000)
    yield tracker
    tracker.close()


def test_budget_expenses_and_summary(t):
    t.set_budget("BED1", "materials", 200000)
    t.add_expense("BED1", "Materials", "Board", amount=26000, paid=26000, date="2026-10-23", link="drive")
    t.add_expense("BED1", "Materials", "Edge tape", qty=2, unit_cost=4000, date="23-Oct-2026")
    t.add_expense("BED1", "Logistics", "Transport", amount=10000, paid=4000, date="2026-10-24", link="d")
    t.add_receipt("BED1", 600000, milestone="Mobilisation")
    s = t.summary("BED1")
    mats = s.categories[0]
    assert mats.budget == Decimal("200000.00")
    assert mats.spent == Decimal("34000.00")
    assert mats.owed == Decimal("8000.00")
    assert mats.variance == Decimal("166000.00")
    assert s.total_spent == Decimal("44000.00")
    assert s.total_owed == Decimal("14000.00")
    assert s.profit_on_quote == Decimal("956000.00")
    assert s.client_balance == Decimal("400000.00")
    assert s.warnings == []


def test_warnings_for_missing_link_overpay_undated_and_over_budget(t):
    t.set_budget("BED1", "Labour", 1000)
    eid = t.add_expense("BED1", "Labour", "Fitter", amount=5000, paid=6000)
    w = " | ".join(t.summary("BED1").warnings)
    assert "no document link" in w and "overpaid" in w and "no date" in w and "over budget" in w
    t.pay_expense(eid, 0, link="drive://receipt")
    assert "no document link" not in " | ".join(t.summary("BED1").warnings)


def test_validation(t):
    with pytest.raises(TrackerError, match="already exists"):
        t.add_job("BED1", "Again")
    with pytest.raises(TrackerError, match="unknown category"):
        t.add_expense("BED1", "Food", "Lunch", amount=5)
    with pytest.raises(TrackerError, match="give an amount"):
        t.add_expense("BED1", "Materials", "Board")
    with pytest.raises(TrackerError, match="negative"):
        t.add_expense("BED1", "Materials", "Board", amount=-1)
    with pytest.raises(TrackerError, match="cannot read date"):
        t.add_expense("BED1", "Materials", "Board", amount=1, date="next week")
    with pytest.raises(TrackerError, match="no job"):
        t.summary("NOPE")


def test_stages_and_snags(t):
    assert [s["stage"] for s in t.stages("BED1")] == STAGES
    t.set_stage("BED1", "survey", "done")
    t.set_stage("BED1", "Design lock", "in progress")
    sid = t.add_snag("BED1", "Seam uneven", stage="fabricate")
    s = t.summary("BED1")
    assert s.stages_done == 1 and s.current_stage == "Design lock" and s.open_snags == 1
    t.fix_snag(sid)
    assert t.summary("BED1").open_snags == 0
    with pytest.raises(TrackerError):
        t.set_stage("BED1", "Painting", "done")


def test_import_and_export(t, tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.title = "Expense Log"
    ws.append(["Sample Project - Expense Log"])
    ws.append(["Date", "Ref / Invoice No.", "Category", "Sub-category", "Description", "Vendor / Payee",
               "Qty", "Unit", "Unit Cost (₦)", "Amount (₦)", "Amount Paid (₦)", "Notes", "Tasks To Do",
               "Documents / Links"])
    ws.append(["23-Oct-2026", None, "Materials", None, "Board", "Carpenter", None, None, 26000, 26000, 26000,
               None, None, "receipt"])
    ws.append([None, "Verbal", "Materials", None, "Edge Tape2", "Carpenter", None, None, None, None, None,
               None, "Ask price", None])
    ws.append(["30-Oct-2026", None, "Logistics", None, "Base to Factory", "Driver", 10, "days", 15000, 150000,
               None, None, None, None])
    src = tmp_path / "tracker.xlsx"
    wb.save(src)
    assert t.import_expense_log("BED1", src) == 2  # the unpriced verbal line is skipped
    assert t.summary("BED1").total_spent == Decimal("176000.00")

    out = tmp_path / "export.xlsx"
    t.export_xlsx("BED1", out)
    book = load_workbook(out)
    assert book.sheetnames == ["Dashboard", "Expense Log", "Client Payments", "Stages", "Snags"]
    assert book["Expense Log"].max_row == 3


def test_cli_job_flow(tmp_path, capsys):
    db = str(tmp_path / "cli.db")
    run = lambda *a: cli.main(["job", "--db", db, *a])  # noqa: E731
    assert run("new", "D13", "Lugbe doors", "--quoted", "2730000") == 0
    assert run("expense", "D13", "Materials", "Boards", "--qty", "29", "--unit-cost", "27000",
               "--paid", "783000", "--date", "2026-12-01", "--link", "x") == 0
    assert run("stage", "D13", "Survey", "done") == 0
    assert run("show", "D13") == 0
    out = capsys.readouterr().out
    assert "₦783,000.00" in out and "Profit on quote:       ₦1,947,000.00" in out
    assert run("expense", "D13", "Food", "Lunch", "--amount", "1") == 2
