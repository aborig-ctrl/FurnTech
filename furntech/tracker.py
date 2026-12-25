"""Job tracker: one SQLite file holding every project's budget, expenses,
client payments, build stages and snags.

Replaces the per-job "Expense Tracker" workbooks while keeping their
categories and rules (e.g. a paid line with no document link is flagged),
and can import from / export to Excel.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date as Date, datetime
from decimal import Decimal
from pathlib import Path

from .money import kobo, to_decimal

CATEGORIES = [
    "Materials",
    "Labour",
    "Administrative",
    "Logistics",
    "Factory Electrical Repairs",
    "Equipment & Tools",
    "Utilities & Power",
    "Contingency / Other",
]

# Build protocol from the Operation Full Armour proposals.
STAGES = [
    "Survey",
    "Design lock",
    "Source",
    "Fabricate",
    "Snag Fix I",
    "Dry-fit & wrap",
    "Snag Fix II",
    "Install",
    "Close-out",
]
STAGE_STATUSES = ["pending", "in progress", "done"]
JOB_STATUSES = ["quoted", "active", "delivered", "closed", "cancelled"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    code TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    client TEXT DEFAULT '',
    location TEXT DEFAULT '',
    status TEXT DEFAULT 'active',
    start_date TEXT,
    quoted_amount TEXT,
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS budgets (
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    category TEXT NOT NULL,
    amount TEXT NOT NULL,
    PRIMARY KEY (job_id, category)
);
CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    date TEXT,
    ref TEXT DEFAULT '',
    category TEXT NOT NULL,
    sub_category TEXT DEFAULT '',
    description TEXT NOT NULL,
    payee TEXT DEFAULT '',
    qty TEXT,
    unit TEXT DEFAULT '',
    unit_cost TEXT,
    amount TEXT NOT NULL,
    paid TEXT NOT NULL DEFAULT '0',
    method TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    link TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS receipts (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    date TEXT,
    amount TEXT NOT NULL,
    milestone TEXT DEFAULT '',
    notes TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS stages (
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    stage TEXT NOT NULL,
    position INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    date TEXT,
    notes TEXT DEFAULT '',
    PRIMARY KEY (job_id, stage)
);
CREATE TABLE IF NOT EXISTS snags (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    stage TEXT DEFAULT '',
    description TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    raised TEXT,
    fixed TEXT,
    link TEXT DEFAULT ''
);
"""


class TrackerError(ValueError):
    pass


def _d(value) -> Decimal:
    return Decimal(value) if value not in (None, "") else Decimal(0)


def _date(value) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, Date):
        return value.isoformat()
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d %b %Y", "%d/%m/%Y", "%d-%b-%y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    raise TrackerError(f"cannot read date {text!r}; use YYYY-MM-DD")


def _match(value: str, options: list[str], what: str) -> str:
    for opt in options:
        if value.strip().lower() == opt.lower():
            return opt
    raise TrackerError(f"unknown {what} {value!r}; choose from: {', '.join(options)}")


class Tracker:
    def __init__(self, path: str | Path = "furntech.db"):
        self.path = Path(path)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    # ------------------------------------------------------------------ jobs
    def add_job(self, code, name, client="", location="", quoted_amount=None, start_date=None,
                status="active", notes="") -> int:
        if self.db.execute("SELECT 1 FROM jobs WHERE code = ?", (code,)).fetchone():
            raise TrackerError(f"job {code} already exists")
        status = _match(status, JOB_STATUSES, "job status")
        quoted = str(kobo(quoted_amount)) if quoted_amount not in (None, "") else None
        with self.db:
            cur = self.db.execute(
                "INSERT INTO jobs (code, name, client, location, status, start_date, quoted_amount,"
                " notes, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (code, name, client, location, status, _date(start_date), quoted, notes,
                 datetime.now().isoformat(timespec="seconds")),
            )
            job_id = cur.lastrowid
            self.db.executemany(
                "INSERT INTO stages (job_id, stage, position) VALUES (?,?,?)",
                [(job_id, s, i) for i, s in enumerate(STAGES)],
            )
        return job_id

    def job(self, code) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM jobs WHERE code = ?", (code,)).fetchone()
        if not row:
            raise TrackerError(f"no job with code {code}")
        return row

    def jobs(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM jobs ORDER BY created_at, id").fetchall()

    def set_job_status(self, code, status):
        status = _match(status, JOB_STATUSES, "job status")
        with self.db:
            self.db.execute("UPDATE jobs SET status = ? WHERE id = ?", (status, self.job(code)["id"]))

    def set_budget(self, code, category, amount):
        category = _match(category, CATEGORIES, "category")
        with self.db:
            self.db.execute(
                "INSERT INTO budgets (job_id, category, amount) VALUES (?,?,?) "
                "ON CONFLICT(job_id, category) DO UPDATE SET amount = excluded.amount",
                (self.job(code)["id"], category, str(kobo(amount))),
            )

    # ------------------------------------------------------------------ money
    def add_expense(self, code, category, description, amount=None, qty=None, unit_cost=None,
                    paid=0, date=None, payee="", unit="", ref="", sub_category="", method="",
                    notes="", link="") -> int:
        category = _match(category, CATEGORIES, "category")
        if not description.strip():
            raise TrackerError("description is required")
        if amount in (None, ""):
            if unit_cost in (None, ""):
                raise TrackerError("give an amount, or a unit cost (with an optional qty)")
            amount = to_decimal(unit_cost) * (to_decimal(qty) if qty not in (None, "") else 1)
        amount, paid = kobo(amount), kobo(paid or 0)
        if amount < 0 or paid < 0:
            raise TrackerError("amounts cannot be negative; record refunds in notes or as a receipt")
        with self.db:
            cur = self.db.execute(
                "INSERT INTO expenses (job_id, date, ref, category, sub_category, description, payee,"
                " qty, unit, unit_cost, amount, paid, method, notes, link)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (self.job(code)["id"], _date(date), ref, category, sub_category, description, payee,
                 str(to_decimal(qty)) if qty not in (None, "") else None, unit,
                 str(kobo(unit_cost)) if unit_cost not in (None, "") else None,
                 str(amount), str(paid), method, notes, link),
            )
        return cur.lastrowid

    def pay_expense(self, expense_id, amount, link=None):
        row = self.db.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
        if not row:
            raise TrackerError(f"no expense with id {expense_id}")
        paid = _d(row["paid"]) + kobo(amount)
        with self.db:
            self.db.execute("UPDATE expenses SET paid = ?, link = COALESCE(?, link) WHERE id = ?",
                            (str(paid), link, expense_id))

    def add_receipt(self, code, amount, date=None, milestone="", notes="") -> int:
        amount = kobo(amount)
        if amount <= 0:
            raise TrackerError("receipt amount must be positive")
        with self.db:
            cur = self.db.execute(
                "INSERT INTO receipts (job_id, date, amount, milestone, notes) VALUES (?,?,?,?,?)",
                (self.job(code)["id"], _date(date), str(amount), milestone, notes),
            )
        return cur.lastrowid

    # ------------------------------------------------------------------ build
    def set_stage(self, code, stage, status, date=None, notes=None):
        stage = _match(stage, STAGES, "stage")
        status = _match(status, STAGE_STATUSES, "stage status")
        when = _date(date) or (Date.today().isoformat() if status != "pending" else None)
        with self.db:
            self.db.execute(
                "UPDATE stages SET status = ?, date = ?, notes = COALESCE(?, notes)"
                " WHERE job_id = ? AND stage = ?",
                (status, when, notes, self.job(code)["id"], stage),
            )

    def add_snag(self, code, description, stage="", date=None, link="") -> int:
        if stage:
            stage = _match(stage, STAGES, "stage")
        with self.db:
            cur = self.db.execute(
                "INSERT INTO snags (job_id, stage, description, raised, link) VALUES (?,?,?,?,?)",
                (self.job(code)["id"], stage, description,
                 _date(date) or Date.today().isoformat(), link),
            )
        return cur.lastrowid

    def fix_snag(self, snag_id, date=None):
        with self.db:
            cur = self.db.execute("UPDATE snags SET status = 'fixed', fixed = ? WHERE id = ?",
                                  (_date(date) or Date.today().isoformat(), snag_id))
        if not cur.rowcount:
            raise TrackerError(f"no snag with id {snag_id}")

    # ------------------------------------------------------------------ reads
    def expenses(self, code):
        return self.db.execute("SELECT * FROM expenses WHERE job_id = ? ORDER BY date IS NULL, date, id",
                               (self.job(code)["id"],)).fetchall()

    def receipts(self, code):
        return self.db.execute("SELECT * FROM receipts WHERE job_id = ? ORDER BY date, id",
                               (self.job(code)["id"],)).fetchall()

    def stages(self, code):
        return self.db.execute("SELECT * FROM stages WHERE job_id = ? ORDER BY position",
                               (self.job(code)["id"],)).fetchall()

    def snags(self, code, open_only=False):
        sql = "SELECT * FROM snags WHERE job_id = ?" + (" AND status = 'open'" if open_only else "")
        return self.db.execute(sql + " ORDER BY id", (self.job(code)["id"],)).fetchall()

    def summary(self, code) -> "JobSummary":
        job = self.job(code)
        budgets = {r["category"]: _d(r["amount"]) for r in
                   self.db.execute("SELECT * FROM budgets WHERE job_id = ?", (job["id"],))}
        rows = []
        exps = self.expenses(code)
        for cat in CATEGORIES:
            items = [e for e in exps if e["category"] == cat]
            spent = sum((_d(e["amount"]) for e in items), Decimal(0))
            paid = sum((_d(e["paid"]) for e in items), Decimal(0))
            owed = sum((max(_d(e["amount"]) - _d(e["paid"]), Decimal(0)) for e in items), Decimal(0))
            rows.append(CategoryLine(cat, budgets.get(cat), spent, paid, owed))
        received = sum((_d(r["amount"]) for r in self.receipts(code)), Decimal(0))
        warnings = []
        for e in exps:
            if _d(e["paid"]) > 0 and not e["link"]:
                warnings.append(f"expense #{e['id']} ({e['description']}) is paid but has no document link")
            if _d(e["paid"]) > _d(e["amount"]):
                warnings.append(f"expense #{e['id']} ({e['description']}) is overpaid by "
                                f"{kobo(_d(e['paid']) - _d(e['amount'])):,}; collect a refund")
            if not e["date"]:
                warnings.append(f"expense #{e['id']} ({e['description']}) has no date")
        for r in rows:
            if r.budget and r.spent > r.budget:
                warnings.append(f"{r.category} is over budget")
        stage_rows = self.stages(code)
        done = sum(1 for s in stage_rows if s["status"] == "done")
        current = next((s["stage"] for s in stage_rows if s["status"] != "done"), "Complete")
        return JobSummary(
            job=job,
            categories=rows,
            received=received,
            quoted=_d(job["quoted_amount"]) if job["quoted_amount"] else None,
            stages_done=done,
            current_stage=current,
            open_snags=len(self.snags(code, open_only=True)),
            warnings=warnings,
        )

    # ------------------------------------------------------------------ excel
    def import_expense_log(self, code, xlsx_path, sheet="Expense Log") -> int:
        """Import rows from an existing FurnTech "Expense Tracker" workbook."""
        import warnings as _w

        from openpyxl import load_workbook

        with _w.catch_warnings():
            _w.simplefilter("ignore", UserWarning)  # data-validation extensions
            wb = load_workbook(xlsx_path, data_only=True, read_only=True)
        if sheet not in wb.sheetnames:
            raise TrackerError(f"sheet '{sheet}' not found; sheets: {', '.join(wb.sheetnames)}")
        ws = wb[sheet]
        header_idx, cols = None, {}
        rows = list(ws.iter_rows(values_only=True))
        for i, row in enumerate(rows):
            names = [str(c).strip().lower() if c is not None else "" for c in row]
            if "category" in names and "description" in names:
                header_idx = i
                cols = {n: j for j, n in enumerate(names) if n}
                break
        if header_idx is None:
            raise TrackerError("could not find the header row (needs Category and Description)")

        def get(row, *names):
            for n in names:
                j = cols.get(n)
                if j is not None and j < len(row) and row[j] not in (None, ""):
                    return row[j]
            return None

        count = 0
        for row in rows[header_idx + 1:]:
            desc = get(row, "description")
            cat = get(row, "category")
            amount = get(row, "amount (₦)", "amount")
            unit_cost = get(row, "unit cost (₦)", "unit cost")
            if not desc or not cat:
                continue
            if amount in (None, "") and unit_cost in (None, ""):
                continue  # verbal / unpriced line: leave for manual entry
            try:
                self.add_expense(
                    code, str(cat), str(desc),
                    amount=_num(amount) if amount not in (None, "") else None,
                    qty=_num(get(row, "qty")), unit_cost=_num(unit_cost),
                    paid=_num(get(row, "amount paid (₦)", "amount paid")) or 0,
                    date=get(row, "date"), payee=str(get(row, "vendor / payee", "payee") or ""),
                    unit=str(get(row, "unit") or ""), ref=str(get(row, "ref / invoice no.", "ref") or ""),
                    sub_category=str(get(row, "sub-category") or ""),
                    method=str(get(row, "payment method") or ""),
                    notes=" ".join(str(x) for x in (get(row, "notes"), get(row, "tasks to do")) if x),
                    link=str(get(row, "documents / links", "link") or ""),
                )
                count += 1
            except TrackerError as exc:
                raise TrackerError(f"row '{desc}': {exc}") from exc
        return count

    def export_xlsx(self, code, path):
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill

        s = self.summary(code)
        wb = Workbook()
        head_fill = PatternFill("solid", fgColor="5C3A21")
        head_font = Font(bold=True, color="FFFFFF")
        money = '"₦"#,##0.00'

        def header(ws, cells):
            ws.append(cells)
            for c in ws[ws.max_row]:
                c.fill, c.font = head_fill, head_font

        ws = wb.active
        ws.title = "Dashboard"
        job = s.job
        ws.append([f"{job['code']} — {job['name']}"])
        ws["A1"].font = Font(bold=True, size=14)
        ws.append([f"Client: {job['client']}   Location: {job['location']}   Status: {job['status']}"])
        ws.append([f"Report date: {Date.today().strftime('%d %b %Y')}   Stage: {s.current_stage}"
                   f" ({s.stages_done}/{len(STAGES)} done)   Open snags: {s.open_snags}"])
        ws.append([])
        header(ws, ["Category", "Budget", "Spent", "Variance", "Paid", "Still owed"])
        for r in s.categories:
            ws.append([r.category, float(r.budget) if r.budget is not None else None, float(r.spent),
                       float(r.variance) if r.variance is not None else None, float(r.paid), float(r.owed)])
        ws.append(["TOTAL", float(s.total_budget), float(s.total_spent), None, float(s.total_paid),
                   float(s.total_owed)])
        ws[ws.max_row][0].font = Font(bold=True)
        ws.append([])
        for label, value in (("Quoted to client", s.quoted), ("Received from client", s.received),
                             ("Profit on quote", s.profit_on_quote)):
            ws.append([label, float(value) if value is not None else None])
        for row in ws.iter_rows(min_row=5, min_col=2, max_col=6):
            for c in row:
                c.number_format = money
        if s.warnings:
            ws.append([])
            ws.append(["Needs attention"])
            ws[ws.max_row][0].font = Font(bold=True, color="B00020")
            for w in s.warnings:
                ws.append([w])
        ws.column_dimensions["A"].width = 30
        for col in "BCDEF":
            ws.column_dimensions[col].width = 18

        log = wb.create_sheet("Expense Log")
        header(log, ["#", "Date", "Ref", "Category", "Sub-category", "Description", "Payee", "Qty", "Unit",
                     "Unit cost", "Amount", "Paid", "Owed", "Status", "Method", "Notes", "Link"])
        for e in self.expenses(code):
            amount, paid = _d(e["amount"]), _d(e["paid"])
            log.append([e["id"], e["date"], e["ref"], e["category"], e["sub_category"], e["description"],
                        e["payee"], float(_d(e["qty"])) if e["qty"] else None, e["unit"],
                        float(_d(e["unit_cost"])) if e["unit_cost"] else None, float(amount), float(paid),
                        float(amount - paid), status_of(amount, paid), e["method"], e["notes"], e["link"]])
        for row in log.iter_rows(min_row=2, min_col=10, max_col=13):
            for c in row:
                c.number_format = money
        log.column_dimensions["F"].width = 36

        rc = wb.create_sheet("Client Payments")
        header(rc, ["#", "Date", "Milestone", "Amount", "Notes"])
        for r in self.receipts(code):
            rc.append([r["id"], r["date"], r["milestone"], float(_d(r["amount"])), r["notes"]])

        st = wb.create_sheet("Stages")
        header(st, ["Stage", "Status", "Date", "Notes"])
        for r in self.stages(code):
            st.append([r["stage"], r["status"], r["date"], r["notes"]])

        sn = wb.create_sheet("Snags")
        header(sn, ["#", "Stage", "Description", "Status", "Raised", "Fixed", "Link"])
        for r in self.snags(code):
            sn.append([r["id"], r["stage"], r["description"], r["status"], r["raised"], r["fixed"], r["link"]])
        for sheet in (st, sn):
            sheet.column_dimensions["C"].width = 36
        wb.save(path)


def _num(value):
    if value in (None, ""):
        return None
    if isinstance(value, (int, float, Decimal)):
        return value
    return to_decimal(value)


def status_of(amount: Decimal, paid: Decimal) -> str:
    if paid <= 0:
        return "Unpaid" if amount > 0 else "Paid"
    return "Paid" if paid >= amount else "Part-paid"


@dataclass
class CategoryLine:
    category: str
    budget: Decimal | None
    spent: Decimal
    paid: Decimal
    owed: Decimal  # sum of unpaid balances, line by line

    @property
    def variance(self) -> Decimal | None:
        return None if self.budget is None else self.budget - self.spent


@dataclass
class JobSummary:
    job: sqlite3.Row
    categories: list[CategoryLine]
    received: Decimal
    quoted: Decimal | None
    stages_done: int
    current_stage: str
    open_snags: int
    warnings: list[str]

    @property
    def total_budget(self) -> Decimal:
        return sum((c.budget or Decimal(0) for c in self.categories), Decimal(0))

    @property
    def total_spent(self) -> Decimal:
        return sum((c.spent for c in self.categories), Decimal(0))

    @property
    def total_paid(self) -> Decimal:
        return sum((c.paid for c in self.categories), Decimal(0))

    @property
    def total_owed(self) -> Decimal:
        return sum((c.owed for c in self.categories), Decimal(0))

    @property
    def profit_on_quote(self) -> Decimal | None:
        return None if self.quoted is None else self.quoted - self.total_spent

    @property
    def client_balance(self) -> Decimal | None:
        return None if self.quoted is None else self.quoted - self.received
