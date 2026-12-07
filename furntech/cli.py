"""Command line entry point: python -m furntech <command> ..."""

from __future__ import annotations

import argparse
import csv
import os
import sys
from decimal import Decimal
from pathlib import Path

from . import pricing
from .money import naira, to_decimal


def _pct(value: Decimal) -> str:
    return f"{(value * 100).normalize():f}%"


def format_breakdown(
    b: pricing.PriceBreakdown, show_lines: bool = False, target: Decimal | None = None
) -> str:
    out = []
    out.append(f"{b.bom.name}  (pricing: {b.config.name})")
    out.append("")
    if show_lines:
        out.append(f"{'Cost centre':<16}{'Item':<26}{'Base/unit':>14}{'Esc.':>7}{'Now/unit':>14}")
        for lp in b.lines:
            out.append(
                f"{lp.line.cost_centre[:15]:<16}{lp.line.item[:25]:<26}"
                f"{naira(lp.base):>14}{_pct(lp.escalation_rate):>7}{naira(lp.escalated):>14}"
            )
        out.append("")
    out.append(f"{'Cost centre':<20}{'Base/unit':>16}{'Now/unit':>16}")
    for centre, (base, now) in b.by_cost_centre().items():
        out.append(f"{centre:<20}{naira(base):>16}{naira(now):>16}")
    out.append("")
    rows = [
        ("Base cost per unit", b.base_cost),
        ("After escalation", b.escalated_cost),
        (f"Contingency {_pct(b.config.contingency)}", b.contingency_amount),
        ("Cost per unit", b.cost_with_contingency),
        (f"Markup {_pct(b.config.markup)}", b.markup_amount),
        ("Unit price (before rounding)", b.unit_price_unrounded),
        ("Unit price", b.unit_price),
    ]
    if b.discount_rate:
        rows.append((f"Volume discount {_pct(b.discount_rate)}", b.unit_price - b.unit_price_after_discount))
        rows.append(("Unit price after discount", b.unit_price_after_discount))
    rows += [
        (f"Total for {b.qty} unit(s), excl. VAT", b.total_ex_vat),
        (f"VAT {_pct(b.config.vat_rate)}", b.vat),
        ("Total incl. VAT", b.total_inc_vat),
    ]
    for label, value in rows:
        out.append(f"{label:<36}{naira(value):>18}")
    out.append(f"{'Margin per unit (on cost)':<36}{naira(b.unit_margin):>18}  {b.margin_on_cost * 100:.1f}%")
    if target is not None:
        gap = target - b.cost_with_contingency
        rate = (gap / b.cost_with_contingency * 100) if b.cost_with_contingency else Decimal(0)
        out.append(f"{'Target price':<36}{naira(target):>18}")
        out.append(f"{'Margin at target price':<36}{naira(gap):>18}  {rate:.1f}%")
        if gap < 0:
            out.append("WARNING: target price is below cost per unit")
    for w in b.warnings:
        out.append(f"WARNING: {w}")
    return "\n".join(out)


def cmd_price(args) -> int:
    bom = pricing.load_bom(args.bom, name=args.name)
    config = pricing.load_config(args.config)
    breakdown = pricing.price_bom(bom, config, qty=args.qty)
    target = to_decimal(args.target) if args.target else None
    print(format_breakdown(breakdown, show_lines=args.lines, target=target))
    return 0


def cmd_catalogue(args) -> int:
    config = pricing.load_config(args.config)
    rows = []
    for path in args.boms:
        b = pricing.price_bom(pricing.load_bom(path), config, qty=1)
        rows.append(
            {
                "item": b.bom.name,
                "cost_per_unit": f"{b.cost_with_contingency:.2f}",
                "unit_price": f"{b.unit_price:.2f}",
                "margin_on_cost": f"{b.margin_on_cost * 100:.1f}%",
            }
        )
        for w in b.warnings:
            print(f"WARNING ({b.bom.name}): {w}", file=sys.stderr)
    fields = ["item", "cost_per_unit", "unit_price", "margin_on_cost"]
    if args.out:
        with open(args.out, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
        print(f"Wrote {len(rows)} item(s) to {args.out}")
    else:
        print(f"{'Item':<40}{'Cost/unit':>18}{'Price/unit':>18}{'Margin':>9}")
        for r in rows:
            print(
                f"{r['item'][:39]:<40}{naira(r['cost_per_unit']):>18}"
                f"{naira(r['unit_price']):>18}{r['margin_on_cost']:>9}"
            )
    return 0


def cmd_quote(args) -> int:
    from . import quote

    result = quote.generate(args.quote, args.out)
    q = result["quote"]
    print(f"Grand total: {naira(q.grand_total)}  ({q.line_count} line(s))")
    for key in ("docx", "pdf", "report"):
        print(f"Wrote {result[key]}")
    for w in q.warnings:
        print(f"WARNING: {w}")
    return 0


def _tracker(args):
    from .tracker import Tracker

    return Tracker(args.db)


def _opt(value):
    return naira(value) if value is not None else "—"


def cmd_job(args) -> int:
    from . import tracker as tr

    t = _tracker(args)
    try:
        a = args.action
        if a == "new":
            t.add_job(args.code, args.name, client=args.client, location=args.location,
                      quoted_amount=args.quoted, start_date=args.start)
            print(f"Created job {args.code}")
        elif a == "list":
            print(f"{'Code':<14}{'Name':<32}{'Client':<22}{'Status':<11}{'Spent':>16}  Stage")
            for j in t.jobs():
                s = t.summary(j["code"])
                print(f"{j['code']:<14}{j['name'][:31]:<32}{(j['client'] or '')[:21]:<22}"
                      f"{j['status']:<11}{naira(s.total_spent):>16}  {s.current_stage}")
        elif a == "status":
            t.set_job_status(args.code, args.status)
            print(f"{args.code} is now {args.status}")
        elif a == "budget":
            t.set_budget(args.code, args.category, args.amount)
            print(f"Budget for {args.category}: {naira(args.amount)}")
        elif a == "expense":
            eid = t.add_expense(args.code, args.category, args.description, amount=args.amount,
                                qty=args.qty, unit_cost=args.unit_cost, paid=args.paid or 0,
                                date=args.date, payee=args.payee, unit=args.unit, ref=args.ref,
                                sub_category=args.sub, method=args.method, notes=args.notes,
                                link=args.link)
            print(f"Added expense #{eid}")
        elif a == "pay":
            t.pay_expense(args.expense_id, args.amount, link=args.link)
            print(f"Recorded payment of {naira(args.amount)} on expense #{args.expense_id}")
        elif a == "receive":
            rid = t.add_receipt(args.code, args.amount, date=args.date, milestone=args.milestone,
                                notes=args.notes)
            print(f"Recorded client payment #{rid}: {naira(args.amount)}")
        elif a == "stage":
            t.set_stage(args.code, args.stage, args.status, date=args.date, notes=args.notes)
            print(f"{args.stage}: {args.status}")
        elif a == "snag":
            sid = t.add_snag(args.code, args.description, stage=args.stage, link=args.link)
            print(f"Logged snag #{sid}")
        elif a == "fix":
            t.fix_snag(args.snag_id)
            print(f"Snag #{args.snag_id} fixed")
        elif a == "show":
            print(format_job(t, args.code))
        elif a == "import":
            n = t.import_expense_log(args.code, args.xlsx, sheet=args.sheet)
            print(f"Imported {n} expense line(s) into {args.code}")
        elif a == "export":
            t.export_xlsx(args.code, args.out)
            print(f"Wrote {args.out}")
        return 0
    finally:
        t.close()


def format_job(t, code) -> str:
    from .tracker import STAGES

    s = t.summary(code)
    j = s.job
    out = [f"{j['code']} — {j['name']}", f"Client: {j['client'] or '—'}   Location: {j['location'] or '—'}"
           f"   Status: {j['status']}", ""]
    out.append(f"{'Category':<28}{'Budget':>16}{'Spent':>16}{'Paid':>16}{'Owed':>16}")
    for c in s.categories:
        if c.budget is None and not c.spent:
            continue
        out.append(f"{c.category:<28}{_opt(c.budget):>16}{naira(c.spent):>16}{naira(c.paid):>16}"
                   f"{naira(c.owed):>16}")
    out.append(f"{'TOTAL':<28}{naira(s.total_budget):>16}{naira(s.total_spent):>16}"
               f"{naira(s.total_paid):>16}{naira(s.total_owed):>16}")
    out.append("")
    out.append(f"Quoted to client:      {_opt(s.quoted)}")
    out.append(f"Received from client:  {naira(s.received)}")
    out.append(f"Client still owes:     {_opt(s.client_balance)}")
    out.append(f"Profit on quote:       {_opt(s.profit_on_quote)}")
    out.append("")
    out.append(f"Stage: {s.current_stage} ({s.stages_done}/{len(STAGES)} done)   Open snags: {s.open_snags}")
    for snag in t.snags(code, open_only=True):
        out.append(f"  snag #{snag['id']} [{snag['stage'] or '—'}] {snag['description']}")
    if s.warnings:
        out.append("")
        out.append("Needs attention:")
        out += [f"  - {w}" for w in s.warnings]
    return "\n".join(out)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="furntech", description="FurnTech production tools")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("price", help="price one bill of materials")
    p.add_argument("bom", help="BOM CSV file")
    p.add_argument("--config", "-c", required=True, help="pricing config JSON")
    p.add_argument("--qty", "-q", type=int, default=1, help="number of units ordered")
    p.add_argument("--name", help="display name (defaults to the file name)")
    p.add_argument("--lines", action="store_true", help="show every cost line")
    p.add_argument("--target", help="compare with a target selling price per unit")
    p.set_defaults(func=cmd_price)

    p = sub.add_parser("catalogue", help="price several BOMs for the supply catalogue")
    p.add_argument("boms", nargs="+", help="BOM CSV files")
    p.add_argument("--config", "-c", required=True, help="pricing config JSON")
    p.add_argument("--out", "-o", help="write a CSV instead of printing")
    p.set_defaults(func=cmd_catalogue)

    p = sub.add_parser("quote", help="make a Word + PDF quotation from a quote JSON file")
    p.add_argument("quote", help="quote JSON file")
    p.add_argument("--out", "-o", default="out", help="output folder (default: out)")
    p.set_defaults(func=cmd_quote)

    job = sub.add_parser("job", help="track a job: budget, expenses, payments, stages, snags")
    job.add_argument("--db", default=os.environ.get("FURNTECH_DB", "furntech.db"),
                     help="tracker database file (default: furntech.db or $FURNTECH_DB)")
    jsub = job.add_subparsers(dest="action", required=True)
    j = jsub.add_parser("new", help="create a job")
    j.add_argument("code")
    j.add_argument("name")
    j.add_argument("--client", default="")
    j.add_argument("--location", default="")
    j.add_argument("--quoted", help="amount quoted to the client")
    j.add_argument("--start", help="start date YYYY-MM-DD")
    jsub.add_parser("list", help="list jobs")
    j = jsub.add_parser("status", help="set job status")
    j.add_argument("code")
    j.add_argument("status", help="quoted, active, delivered, closed or cancelled")
    j = jsub.add_parser("budget", help="set the budget for a category")
    j.add_argument("code")
    j.add_argument("category")
    j.add_argument("amount")
    j = jsub.add_parser("expense", help="log a cost")
    j.add_argument("code")
    j.add_argument("category")
    j.add_argument("description")
    j.add_argument("--amount")
    j.add_argument("--qty")
    j.add_argument("--unit-cost")
    j.add_argument("--unit", default="")
    j.add_argument("--paid", help="amount paid so far")
    j.add_argument("--date", help="YYYY-MM-DD")
    j.add_argument("--payee", default="")
    j.add_argument("--ref", default="")
    j.add_argument("--sub", default="", help="sub-category")
    j.add_argument("--method", default="", help="payment method")
    j.add_argument("--notes", default="")
    j.add_argument("--link", default="", help="Drive link to receipt or invoice")
    j = jsub.add_parser("pay", help="record a payment against an expense")
    j.add_argument("expense_id", type=int)
    j.add_argument("amount")
    j.add_argument("--link")
    j = jsub.add_parser("receive", help="record a payment from the client")
    j.add_argument("code")
    j.add_argument("amount")
    j.add_argument("--date")
    j.add_argument("--milestone", default="", help="e.g. Mobilisation, Delivery, Completion")
    j.add_argument("--notes", default="")
    j = jsub.add_parser("stage", help="update a build stage")
    j.add_argument("code")
    j.add_argument("stage", help="Survey, Design lock, Source, Fabricate, Snag Fix I, Dry-fit & wrap, "
                                 "Snag Fix II, Install or Close-out")
    j.add_argument("status", help="pending, in progress or done")
    j.add_argument("--date")
    j.add_argument("--notes")
    j = jsub.add_parser("snag", help="log a snag")
    j.add_argument("code")
    j.add_argument("description")
    j.add_argument("--stage", default="")
    j.add_argument("--link", default="", help="Drive link to a photo")
    j = jsub.add_parser("fix", help="mark a snag fixed")
    j.add_argument("snag_id", type=int)
    j = jsub.add_parser("show", help="show a job dashboard")
    j.add_argument("code")
    j = jsub.add_parser("import", help="import the Expense Log sheet of an existing tracker workbook")
    j.add_argument("code")
    j.add_argument("xlsx")
    j.add_argument("--sheet", default="Expense Log")
    j = jsub.add_parser("export", help="export a job to Excel")
    j.add_argument("code")
    j.add_argument("out")
    job.set_defaults(func=cmd_job)

    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (pricing.PricingError, FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
