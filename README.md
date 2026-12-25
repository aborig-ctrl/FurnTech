# FurnTech

Tools to help Ab-Original PVC price, quote and run its furniture and door jobs.

| Tool | What it does |
|---|---|
| **Pricing calculator** | Turns a bill of materials (cost lines per door or per item) into a selling price: escalation, contingency, markup, rounding, volume discount and VAT. |
| **Quotation generator** | Makes a client quotation as matching Word and PDF files, with a Schedule A and a verification report, following the Master Doors Quotation Workflow. |
| **Job tracker** | Keeps each job's budget, costs, supplier payments, client payments, build stages and snags in one place, with Excel import and export. |

## Setup

Needs Python 3.10 or newer.

```bash
pip install -e .            # installs the `furntech` command
pip install -e ".[dev]"     # also installs pytest
```

You can also run everything as `python -m furntech ...`.

## Keep real costs out of this repo

This repository is public. The BOM and pricing files in `data/` are **made-up samples**. Keep your real costing files in a `private/` folder next to them (`private/` is git-ignored), or in Drive, and point the commands at them.

## 1. Pricing calculator

A bill of materials is a CSV laid out like the "DoorsEngr" costing sheets. Open and edit it in Excel.

| Column | Meaning |
|---|---|
| `cost_centre` | Material, Labour, Supervision, Overheads, Transportation, Contingencies |
| `item` | for example Boards, Locks or Installation |
| `unit_cost` | cost of one unit of the input (one board, one roll, one trip) |
| `rate` | how much of that unit one door uses; fractions like `1/13` work |
| `dept` | Factory, Site or Fact-Site |
| `price_group` | which escalation applies: `boards`, `edge_adhesive_foam`, `labour_fuel`, `hardware` or `other` |
| `notes` | free text |

Blank or non-numeric costs stop the calculation instead of counting as zero.

A pricing config (JSON in `data/pricing/`) holds the escalation per price group, contingency, markup, rounding step, VAT rate and volume discounts:

```json
{
  "escalation": {"boards": 0.25, "edge_adhesive_foam": 0.10, "labour_fuel": 0.10, "hardware": 0.05},
  "contingency": 0.05,
  "markup": 0.19,
  "round_to": 5000,
  "vat_rate": 0.075,
  "volume_discounts": [{"min_units": 11, "discount": 0.05}, {"min_units": 31, "discount": 0.10}]
}
```

```bash
furntech price data/boms/sample_flush_doorset.csv -c data/pricing/sample.json --qty 13
furntech price data/boms/sample_flush_doorset.csv -c data/pricing/sample_no_escalation.json --target 120000 --lines
furntech catalogue private/boms/*.csv -c private/pricing/current.json -o catalogue_prices.csv
```

`--target` compares the cost with a price you have in mind. `catalogue` prices several items at once, for example to fill the Developer Supply Catalogue.

## 2. Quotation generator

Write the quote as a JSON file. See [`examples/sample_doors_quote.json`](examples/sample_doors_quote.json).

```bash
furntech quote examples/sample_doors_quote.json -o out
```

This writes three files with the same base name, for example `Aboriginal PV Doors Quotation - Lugbe - 07 Dec 2026`:

* a `.docx` you can still edit;
* a matching `.pdf`, ready to print;
* a `- verification.md` report (sources, totals and checks). This report is for you and is not sent to the client.

Each line needs one of the following:

* an `amount`;
* a `qty` and a `rate`;
* a `qty` with a `bom` and a `pricing` file, which prices the line with the calculator.

Other settings:

* `mode`: `budgetary` adds a "BUDGETARY QUOTATION" heading. `acceptance` adds the client acceptance block and requires every price plus a VAT decision.
* `blank_policy`: `stop` (the default) refuses a line with no price. `tbd` shows it as "TBD — excluded from total".
* `zero_policy`: `zero` shows ₦0.00. `included` shows "Included at no additional charge".
* `logo`: the path to the logo. The colours come from the logo. Without one, the Walnut & Gold palette is used.
* `show_unit_rate`, `vat`, `terms`, `assumptions`, `exclusions`, `scope` and `intro` set the rest of the content.

The generator refuses to continue when a line is a duplicate, a description says "Unknown", or an amount is negative. Look over the PDF before you send it.

## 3. Job tracker

Every job is kept in one database file, `furntech.db`. Use `--db` or `FURNTECH_DB` to choose another file.

```bash
furntech job new JOB001 "Bed rebuild" --client "Client name" --quoted 1200000
furntech job budget JOB001 Materials 300000
furntech job expense JOB001 Materials "Board" --amount 26000 --paid 26000 --date 2026-10-23 --payee Carpenter --link <drive link>
furntech job expense JOB001 Logistics "Base to factory" --qty 10 --unit days --unit-cost 15000
furntech job pay 2 50000 --link <drive link>       # pay against expense #2
furntech job receive JOB001 600000 --milestone Mobilisation
furntech job stage JOB001 "Snag Fix I" done
furntech job snag JOB001 "Headboard seam uneven" --stage Fabricate
furntech job fix 1
furntech job show JOB001                          # dashboard
furntech job list
furntech job export JOB001 JOB001.xlsx           # Dashboard, Expense Log, Client Payments, Stages, Snags
furntech job import JOB001 "Old Expense Tracker.xlsx"   # copy rows from an existing tracker
```

The categories are the same as in the Expense Tracker workbooks: Materials, Labour, Administrative, Logistics, Factory Electrical Repairs, Equipment & Tools, Utilities & Power, and Contingency / Other.

The stages follow the build protocol: Survey, Design lock, Source, Fabricate, Snag Fix I, Dry-fit & wrap, Snag Fix II, Install and Close-out.

`show` flags lines that need attention:

* a paid line with no receipt link;
* an overpaid line (collect a refund);
* a line with no date;
* a category over its budget.

## Tests

```bash
pytest
```
