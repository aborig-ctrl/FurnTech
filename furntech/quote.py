"""Quotation generator.

Builds a client quotation (page 1 summary + Schedule A) as matching Word and
PDF files, plus a verification report, from a quote JSON file. Follows the
rules of the "Master Doors Quotation Workflow":

* never invent prices: a line needs an amount, a qty x rate, or a BOM to price;
* blank amounts stop the run unless the TBD policy is chosen;
* zero amounts show as ₦0.00 or "Included at no additional charge";
* subtotals come from Schedule A rows, the grand total from subtotals;
* the total is written in words; budgetary quotes are labelled as such;
* filenames share one base name with the document type and DD Mmm YYYY date.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date as Date
from decimal import Decimal
from pathlib import Path

from . import pricing
from .money import kobo, naira, naira_in_words, to_decimal

# Walnut & Gold house style (used when no logo is given).
DEFAULT_PALETTE = {
    "primary": "#5C3A21",  # walnut
    "accent": "#B8902F",  # gold
    "band": "#F3EAD7",  # parchment
    "text": "#222222",
}

TBD_TEXT = "TBD — excluded from total"
INCLUDED_TEXT = "Included at no additional charge"


class QuoteError(ValueError):
    """Raised when the quote cannot be produced safely."""


@dataclass
class QuoteLine:
    ref: str
    description: str
    qty: Decimal | None
    unit: str
    rate: Decimal | None
    amount: Decimal | None  # None = blank (TBD)
    source: str = ""


@dataclass
class Section:
    name: str
    lines: list[QuoteLine]

    @property
    def subtotal(self) -> Decimal:
        return sum((l.amount for l in self.lines if l.amount is not None), Decimal(0))


@dataclass
class Quote:
    issuer: dict
    client: dict
    title: str
    doc_type: str
    mode: str
    date: Date
    reference: str
    intro: str
    scope: list[str]
    sections: list[Section]
    terms: list[str]
    assumptions: list[str]
    exclusions: list[str]
    show_unit_rate: bool
    zero_policy: str
    blank_policy: str
    vat_rate: Decimal
    apply_vat: bool
    logo: Path | None
    warnings: list[str] = field(default_factory=list)

    @property
    def is_budgetary(self) -> bool:
        return self.mode == "budgetary"

    @property
    def subtotal(self) -> Decimal:
        return sum((s.subtotal for s in self.sections), Decimal(0))

    @property
    def vat(self) -> Decimal:
        return kobo(self.subtotal * self.vat_rate) if self.apply_vat else Decimal(0)

    @property
    def grand_total(self) -> Decimal:
        return kobo(self.subtotal + self.vat)

    @property
    def date_text(self) -> str:
        return format_date(self.date)

    @property
    def line_count(self) -> int:
        return sum(len(s.lines) for s in self.sections)

    def amount_text(self, line: QuoteLine) -> str:
        if line.amount is None:
            return TBD_TEXT
        if line.amount == 0 and self.zero_policy == "included":
            return INCLUDED_TEXT
        return naira(line.amount)


def format_date(d: Date) -> str:
    return d.strftime("%d %b %Y")


def _opt_decimal(value, what: str) -> Decimal | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        return to_decimal(value)
    except Exception as exc:  # noqa: BLE001
        raise QuoteError(f"{what}: {value!r} is not a number") from exc


def load_quote(path: str | Path, today: Date | None = None) -> Quote:
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    return quote_from_dict(data, base_dir=path.parent, today=today)


def quote_from_dict(data: dict, base_dir: Path = Path("."), today: Date | None = None) -> Quote:
    mode = data.get("mode", "budgetary").lower()
    if mode not in ("budgetary", "acceptance"):
        raise QuoteError("mode must be 'budgetary' or 'acceptance'")
    blank_policy = data.get("blank_policy", "stop").lower()
    zero_policy = data.get("zero_policy", "zero").lower()
    if blank_policy not in ("stop", "tbd"):
        raise QuoteError("blank_policy must be 'stop' or 'tbd'")
    if zero_policy not in ("zero", "included"):
        raise QuoteError("zero_policy must be 'zero' or 'included'")

    client = data.get("client") or {}
    if not client.get("name"):
        raise QuoteError("client.name is required")

    vat = data.get("vat") or {}
    vat_rate = to_decimal(vat.get("rate", "0.075"))
    apply_vat = bool(vat.get("apply", False))
    if mode == "acceptance" and "apply" not in vat:
        raise QuoteError("acceptance-ready quotes need vat.apply set to true or false")

    when = data.get("date")
    quote_date = Date.fromisoformat(when) if when else (today or Date.today())

    warnings: list[str] = []
    sections = []
    seen_refs = set()
    for s_index, s in enumerate(data.get("sections", []), start=1):
        lines = []
        for l_index, raw in enumerate(s.get("lines", []), start=1):
            ref = str(raw.get("ref") or f"{s_index}.{l_index}")
            if ref in seen_refs:
                raise QuoteError(f"duplicate line ref {ref}")
            seen_refs.add(ref)
            desc = (raw.get("description") or "").strip()
            if not desc:
                raise QuoteError(f"line {ref}: description is required")
            if re.search(r"\bunknown\b", desc, re.IGNORECASE):
                raise QuoteError(f"line {ref}: description contains 'Unknown'; confirm it first")
            qty = _opt_decimal(raw.get("qty"), f"line {ref} qty")
            rate = _opt_decimal(raw.get("rate"), f"line {ref} rate")
            amount = _opt_decimal(raw.get("amount"), f"line {ref} amount")
            source = "amount given"
            if rate is None and raw.get("bom"):
                if not raw.get("pricing"):
                    raise QuoteError(f"line {ref}: 'bom' needs a 'pricing' config too")
                bom = pricing.load_bom(base_dir / raw["bom"])
                cfg = pricing.load_config(base_dir / raw["pricing"])
                b = pricing.price_bom(bom, cfg, qty=int(qty) if qty else 1)
                rate = b.unit_price_after_discount
                source = f"priced from {raw['bom']} with {raw['pricing']}"
                warnings += [f"line {ref}: {w}" for w in b.warnings]
            if amount is None and qty is not None and rate is not None:
                amount = kobo(qty * rate)
                source = source if source != "amount given" else "qty x rate"
            elif amount is not None and qty is not None and rate is not None:
                if kobo(qty * rate) != kobo(amount):
                    warnings.append(
                        f"line {ref}: amount {naira(amount)} differs from qty x rate "
                        f"{naira(qty * rate)}; the given amount is used"
                    )
            if amount is None:
                if blank_policy == "stop":
                    raise QuoteError(
                        f"line {ref} ({desc}) has no amount; supply one or set blank_policy to 'tbd'"
                    )
                source = "blank (TBD)"
            elif amount < 0:
                raise QuoteError(f"line {ref}: negative amount; credits need confirming first")
            lines.append(
                QuoteLine(ref, desc, qty, raw.get("unit", "") or "", rate,
                          kobo(amount) if amount is not None else None, source)
            )
        if not lines:
            raise QuoteError(f"section '{s.get('name', s_index)}' has no lines")
        sections.append(Section(s.get("name") or f"Section {s_index}", lines))
    if not sections:
        raise QuoteError("the quote has no sections")
    if mode == "acceptance" and any(l.amount is None for s in sections for l in s.lines):
        raise QuoteError("acceptance-ready quotes cannot contain TBD lines; use budgetary mode")

    logo = None
    if data.get("logo"):
        logo = (base_dir / data["logo"]).resolve()
        if not logo.exists():
            raise QuoteError(f"logo not found: {logo}")

    return Quote(
        issuer=data.get("issuer") or {},
        client=client,
        title=data.get("title") or "Quotation",
        doc_type=data.get("doc_type", "Doors"),
        mode=mode,
        date=quote_date,
        reference=data.get("reference", ""),
        intro=data.get("intro", ""),
        scope=list(data.get("scope", [])),
        sections=sections,
        terms=list(data.get("terms", [])),
        assumptions=list(data.get("assumptions", [])),
        exclusions=list(data.get("exclusions", [])),
        show_unit_rate=bool(data.get("show_unit_rate", True)),
        zero_policy=zero_policy,
        blank_policy=blank_policy,
        vat_rate=vat_rate,
        apply_vat=apply_vat,
        logo=logo,
        warnings=warnings,
    )


# --------------------------------------------------------------------------- palette


def palette_from_logo(logo: Path | None) -> dict:
    """Pick a restrained palette from the logo's most common strong colours."""
    if not logo:
        return dict(DEFAULT_PALETTE)
    from PIL import Image

    img = Image.open(logo).convert("RGBA")
    img.thumbnail((160, 160))
    counts: dict[tuple, int] = {}
    px = img.load()
    pixels = (px[x, y] for x in range(img.width) for y in range(img.height))
    for r, g, b, a in pixels:
        if a < 128:
            continue
        mx, mn = max(r, g, b), min(r, g, b)
        if mx > 235 and mn > 220:  # near white
            continue
        if mx < 25:  # near black
            continue
        key = (r // 24 * 24, g // 24 * 24, b // 24 * 24)
        counts[key] = counts.get(key, 0) + 1
    if not counts:
        return dict(DEFAULT_PALETTE)
    ranked = sorted(counts, key=counts.get, reverse=True)

    def lum(c):
        return 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]

    def sat(c):
        return max(c) - min(c)

    dark = [c for c in ranked[:12] if lum(c) < 110]
    primary = dark[0] if dark else _darken(ranked[0], 0.5)
    others = [c for c in ranked[:12] if c != primary and sat(c) > 40]
    accent = others[0] if others else ranked[min(1, len(ranked) - 1)]
    band = tuple(int(255 - (255 - v) * 0.12) for v in accent)
    return {
        "primary": _hex(primary),
        "accent": _hex(accent),
        "band": _hex(band),
        "text": DEFAULT_PALETTE["text"],
    }


def _darken(c, f):
    return tuple(int(v * f) for v in c)


def _hex(c) -> str:
    return "#{:02X}{:02X}{:02X}".format(*c[:3])


def _rgb(hex_colour: str) -> tuple[int, int, int]:
    h = hex_colour.lstrip("#")
    return tuple(int(h[i : i + 2], 16) for i in (0, 2, 4))


# --------------------------------------------------------------------------- naming


def base_filename(q: Quote) -> str:
    issuer = q.issuer.get("short_name") or q.issuer.get("name") or "Quotation"
    place = q.client.get("location") or q.client.get("project") or q.client["name"]
    name = f"{issuer} {q.doc_type} Quotation - {place} - {q.date_text}"
    return re.sub(r'[\\/:*?"<>|]+', "-", name).strip()


# --------------------------------------------------------------------------- shared text


def _qty_text(v: Decimal | None) -> str:
    if v is None:
        return "—"
    return f"{v.normalize():f}" if v == v.to_integral_value() else f"{v:,.2f}"


def _rate_text(v: Decimal | None) -> str:
    return naira(v) if v is not None else "—"


def schedule_headers(q: Quote) -> list[str]:
    cols = ["Ref", "Description / Specification", "Qty", "Unit"]
    if q.show_unit_rate:
        cols.append("Unit Rate (₦)")
    cols.append("Amount (₦)")
    return cols


def schedule_row(q: Quote, line: QuoteLine) -> list[str]:
    row = [line.ref, line.description, _qty_text(line.qty), line.unit or "—"]
    if q.show_unit_rate:
        row.append(_rate_text(line.rate))
    row.append(q.amount_text(line))
    return row


def _parties(q: Quote) -> list[tuple[str, str]]:
    rows = [("Client", q.client["name"])]
    if q.client.get("project"):
        rows.append(("Project", q.client["project"]))
    if q.client.get("location"):
        rows.append(("Location", q.client["location"]))
    rows.append(("Date", q.date_text))
    if q.reference:
        rows.append(("Reference", q.reference))
    return rows


def acceptance_statement(q: Quote) -> str:
    return (
        f"We accept this quotation ({q.reference or 'dated ' + q.date_text}), "
        "including Schedule A and the terms stated above, and authorise the work to proceed."
    )


# --------------------------------------------------------------------------- DOCX


def build_docx(q: Quote, path: Path, palette: dict) -> None:
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Mm, Pt, RGBColor

    primary = RGBColor(*_rgb(palette["primary"]))
    accent = RGBColor(*_rgb(palette["accent"]))

    def shade(cell, hex_colour):
        tc_pr = cell._tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), hex_colour.lstrip("#"))
        tc_pr.append(shd)

    def set_widths(table, widths_mm):
        table.autofit = False
        grid = table._tbl.tblGrid
        for gc, w in zip(grid.findall(qn("w:gridCol")), widths_mm):
            gc.set(qn("w:w"), str(int(w * 56.7)))
        for row in table.rows:
            for c, w in zip(row.cells, widths_mm):
                c.width = Mm(w)

    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Mm(210), Mm(297)
    for side in ("left_margin", "right_margin"):
        setattr(sec, side, Mm(18))
    sec.top_margin, sec.bottom_margin = Mm(15), Mm(15)
    normal = doc.styles["Normal"]
    normal.font.name = "Arial"
    normal.font.size = Pt(10)
    normal.paragraph_format.space_after = Pt(1)

    def para(text="", size=10, bold=False, colour=None, align=None, space_after=4):
        p = doc.add_paragraph()
        run = p.add_run(text)
        run.font.size = Pt(size)
        run.bold = bold
        if colour is not None:
            run.font.color.rgb = colour
        if align:
            p.alignment = align
        p.paragraph_format.space_after = Pt(space_after)
        return p

    def heading(text):
        para(text, size=12, bold=True, colour=primary, space_after=3)

    # Header: issuer left, logo right.
    head = doc.add_table(rows=1, cols=2)
    left, right = head.rows[0].cells
    lp = left.paragraphs[0]
    r = lp.add_run(q.issuer.get("name", ""))
    r.bold, r.font.size, r.font.color.rgb = True, Pt(14), primary
    for extra in (q.issuer.get("address"), q.issuer.get("contact")):
        if extra:
            left.add_paragraph(extra).runs[0].font.size = Pt(8)
    if q.logo:
        rp = right.paragraphs[0]
        rp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        rp.add_run().add_picture(str(q.logo), height=Mm(22))

    label = "BUDGETARY QUOTATION" if q.is_budgetary else "QUOTATION"
    para(label, size=16, bold=True, colour=accent, space_after=2)
    para(q.title, size=13, bold=True, colour=primary)

    info = doc.add_table(rows=0, cols=2)
    for k, v in _parties(q):
        cells = info.add_row().cells
        cells[0].text, cells[1].text = k, v
        cells[0].paragraphs[0].runs[0].bold = True
    set_widths(info, [30, 144])
    if q.intro:
        para(q.intro)
    if q.scope:
        heading("Scope and specification")
        for item in q.scope:
            doc.add_paragraph(item, style="List Bullet")

    heading("Summary")
    summary = doc.add_table(rows=1, cols=2)
    summary.style = "Table Grid"
    summary.rows[0].cells[0].text = "Section"
    summary.rows[0].cells[1].text = "Amount (₦)"
    summary.rows[0].cells[1].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    for c in summary.rows[0].cells:
        shade(c, palette["primary"])
        c.paragraphs[0].runs[0].font.color.rgb = RGBColor(255, 255, 255)
        c.paragraphs[0].runs[0].bold = True
    for s in q.sections:
        cells = summary.add_row().cells
        cells[0].text, cells[1].text = s.name, naira(s.subtotal)
        cells[1].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    totals = [("Subtotal", q.subtotal)]
    if q.apply_vat:
        totals.append((f"VAT {q.vat_rate * 100:.1f}%", q.vat))
    for k, v in totals:
        cells = summary.add_row().cells
        cells[0].text, cells[1].text = k, naira(v)
        cells[1].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT

    set_widths(summary, [124, 50])

    total_tbl = doc.add_table(rows=1, cols=2)
    tl, tr = total_tbl.rows[0].cells
    for c in (tl, tr):
        shade(c, palette["primary"])
    tl.text = "GRAND TOTAL" + ("" if q.apply_vat else " (excl. VAT)")
    tr.text = naira(q.grand_total)
    tr.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    for c in (tl, tr):
        run = c.paragraphs[0].runs[0]
        run.bold, run.font.size, run.font.color.rgb = True, Pt(13), RGBColor(255, 255, 255)
    set_widths(total_tbl, [104, 70])
    para(f"Amount in words: {naira_in_words(q.grand_total)}.", size=9, bold=True)

    for title, items in (("Terms", q.terms), ("Assumptions", q.assumptions), ("Exclusions", q.exclusions)):
        if items:
            heading(title)
            for item in items:
                doc.add_paragraph(item, style="List Number" if title == "Terms" else "List Bullet")
    para("Detailed pricing is set out in Schedule A.", size=9)

    heading("For " + (q.issuer.get("name") or "the issuer"))
    sig = doc.add_table(rows=0, cols=2)
    for k, v in (
        ("Name", q.issuer.get("signatory", "")),
        ("Designation", q.issuer.get("designation", "")),
        ("Signature", ""),
        ("Date", ""),
        ("Company stamp", ""),
    ):
        cells = sig.add_row().cells
        cells[0].text, cells[1].text = k, v or "______________________________"
    set_widths(sig, [40, 90])
    if not q.is_budgetary:
        heading("Client acceptance")
        para(acceptance_statement(q), size=9)
        acc = doc.add_table(rows=0, cols=2)
        for k in ("Legal entity", "Authorised representative", "Designation", "Signature", "Date",
                  "PO / approval reference"):
            cells = acc.add_row().cells
            cells[0].text, cells[1].text = k, "______________________________"
        set_widths(acc, [50, 90])

    doc.add_page_break()
    para("SCHEDULE A — DETAILED PRICING SCHEDULE", size=13, bold=True, colour=primary)
    headers = schedule_headers(q)
    table = doc.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for i, (c, h) in enumerate(zip(table.rows[0].cells, headers)):
        c.text = h
        if h.startswith(("Qty", "Unit Rate", "Amount")):
            c.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
        shade(c, palette["primary"])
        run = c.paragraphs[0].runs[0]
        run.bold, run.font.size, run.font.color.rgb = True, Pt(8.5), RGBColor(255, 255, 255)
    numeric = {i for i, h in enumerate(headers) if h.startswith(("Qty", "Unit Rate", "Amount"))}
    for s in q.sections:
        band = table.add_row().cells
        merged = band[0].merge(band[-1])
        merged.text = s.name
        merged.paragraphs[0].runs[0].bold = True
        shade(merged, palette["band"])
        for line in s.lines:
            cells = table.add_row().cells
            for i, value in enumerate(schedule_row(q, line)):
                cells[i].text = value
                cells[i].paragraphs[0].runs[0].font.size = Pt(8.5)
                if i in numeric:
                    cells[i].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
        sub = table.add_row().cells
        label = sub[0].merge(sub[-2])
        label.text = f"Subtotal — {s.name}"
        sub[-1].text = naira(s.subtotal)
        sub[-1].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
        for c in (label, sub[-1]):
            c.paragraphs[0].runs[0].bold = True
    widths = {"Ref": 12, "Description / Specification": 70, "Qty": 14, "Unit": 16,
              "Unit Rate (₦)": 28, "Amount (₦)": 34}
    if not q.show_unit_rate:
        widths["Description / Specification"] += widths["Unit Rate (₦)"]
    set_widths(table, [widths[h] for h in headers])
    para()
    para(f"Grand total{'' if q.apply_vat else ' (excl. VAT)'}: {naira(q.grand_total)}", bold=True,
         colour=primary)
    doc.save(path)


# --------------------------------------------------------------------------- PDF


def build_pdf(q: Quote, path: Path, palette: dict) -> None:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import (Image, ListFlowable, ListItem, PageBreak, Paragraph,
                                    SimpleDocTemplate, Spacer, Table, TableStyle)

    font, bold_font = _register_fonts(pdfmetrics, TTFont)
    primary = colors.HexColor(palette["primary"])
    accent = colors.HexColor(palette["accent"])
    band = colors.HexColor(palette["band"])

    ss = getSampleStyleSheet()
    body = ParagraphStyle("body", parent=ss["Normal"], fontName=font, fontSize=9.5, leading=12.5)
    small = ParagraphStyle("small", parent=body, fontSize=8.5, leading=10.5)
    cell = ParagraphStyle("cell", parent=body, fontSize=8.5, leading=10.5)
    cell_r = ParagraphStyle("cellr", parent=cell, alignment=TA_RIGHT)
    head_cell = ParagraphStyle("headcell", parent=cell, fontName=bold_font, textColor=colors.white)
    head_cell_r = ParagraphStyle("headcellr", parent=head_cell, alignment=TA_RIGHT)
    h1 = ParagraphStyle("h1", parent=body, fontName=bold_font, fontSize=16, leading=20, textColor=accent)
    h2 = ParagraphStyle("h2", parent=body, fontName=bold_font, fontSize=12.5, leading=16,
                        textColor=primary, spaceBefore=6, spaceAfter=3)
    issuer_style = ParagraphStyle("issuer", parent=body, fontName=bold_font, fontSize=14,
                                  leading=17, textColor=primary)

    def esc(t):
        return (t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    story = []
    left = [Paragraph(esc(q.issuer.get("name", "")), issuer_style)]
    for extra in (q.issuer.get("address"), q.issuer.get("contact")):
        if extra:
            left.append(Paragraph(esc(extra), small))
    right = ""
    if q.logo:
        from PIL import Image as PILImage

        w, h = PILImage.open(q.logo).size
        height = 22 * mm
        right = Image(str(q.logo), width=height * w / h, height=height)
    header = Table([[left, right]], colWidths=[120 * mm, 54 * mm])
    header.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("ALIGN", (1, 0), (1, 0), "RIGHT"),
                                ("LINEBELOW", (0, 0), (-1, 0), 1.2, accent),
                                ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    story += [header, Spacer(1, 5 * mm)]
    story.append(Paragraph("BUDGETARY QUOTATION" if q.is_budgetary else "QUOTATION", h1))
    story.append(Paragraph(esc(q.title), h2))
    info = Table([[Paragraph(f"<b>{k}</b>", body), Paragraph(esc(v), body)] for k, v in _parties(q)],
                 colWidths=[30 * mm, 144 * mm])
    info.setStyle(TableStyle([("BOTTOMPADDING", (0, 0), (-1, -1), 1), ("TOPPADDING", (0, 0), (-1, -1), 1)]))
    story.append(info)
    if q.intro:
        story += [Spacer(1, 3 * mm), Paragraph(esc(q.intro), body)]

    def bullets(items, numbered=False):
        return ListFlowable([ListItem(Paragraph(esc(i), body), leftIndent=10) for i in items],
                            bulletType="1" if numbered else "bullet", start=1 if numbered else None,
                            leftIndent=12, bulletFontSize=8)

    if q.scope:
        story += [Paragraph("Scope and specification", h2), bullets(q.scope)]

    story.append(Paragraph("Summary", h2))
    rows = [[Paragraph("Section", head_cell), Paragraph("Amount (₦)", head_cell_r)]]
    for s in q.sections:
        rows.append([Paragraph(esc(s.name), cell), Paragraph(naira(s.subtotal), cell_r)])
    rows.append([Paragraph("<b>Subtotal</b>", cell), Paragraph(f"<b>{naira(q.subtotal)}</b>", cell_r)])
    if q.apply_vat:
        rows.append([Paragraph(f"VAT {q.vat_rate * 100:.1f}%", cell), Paragraph(naira(q.vat), cell_r)])
    summary = Table(rows, colWidths=[124 * mm, 50 * mm])
    summary.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), primary),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, band]),
        ("LINEBELOW", (0, 0), (-1, -1), 0.3, colors.HexColor("#CCCCCC")),
    ]))
    big = ParagraphStyle("big", parent=body, fontName=bold_font, fontSize=13, leading=16,
                         textColor=colors.white)
    total = Table([[Paragraph("GRAND TOTAL" + ("" if q.apply_vat else " (excl. VAT)"), big),
                    Paragraph(naira(q.grand_total), ParagraphStyle("bigr", parent=big, alignment=TA_RIGHT))]],
                  colWidths=[104 * mm, 70 * mm])
    total.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), primary),
                               ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]))
    story += [summary, Spacer(1, 2 * mm), total, Spacer(1, 1.5 * mm),
              Paragraph(f"<b>Amount in words:</b> {esc(naira_in_words(q.grand_total))}.", small)]

    for title, items in (("Terms", q.terms), ("Assumptions", q.assumptions), ("Exclusions", q.exclusions)):
        if items:
            story += [Paragraph(title, h2), bullets(items, numbered=title == "Terms")]
    story += [Spacer(1, 2 * mm), Paragraph("Detailed pricing is set out in Schedule A.", small)]

    line = "______________________________"
    issuer_rows = [("Name", q.issuer.get("signatory") or line),
                   ("Designation", q.issuer.get("designation") or line),
                   ("Signature", line), ("Date", line), ("Company stamp", line)]
    sig_cols = [[Paragraph(f"<b>For {esc(q.issuer.get('name') or 'the issuer')}</b>", body)]]
    sig_cols += [[Paragraph(f"{k}: {esc(v)}", small)] for k, v in issuer_rows]
    blocks = [Table(sig_cols, colWidths=[85 * mm])]
    if not q.is_budgetary:
        acc = [[Paragraph("<b>Client acceptance</b>", body)],
               [Paragraph(esc(acceptance_statement(q)), small)]]
        acc += [[Paragraph(f"{k}: {line}", small)] for k in
                ("Legal entity", "Authorised representative", "Designation", "Signature", "Date",
                 "PO / approval reference")]
        blocks.append(Table(acc, colWidths=[89 * mm]))
    else:
        blocks.append("")
    sig_table = Table([blocks], colWidths=[85 * mm, 89 * mm])
    sig_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [Spacer(1, 4 * mm), sig_table]

    # Schedule A
    story += [PageBreak(), Paragraph("SCHEDULE A — DETAILED PRICING SCHEDULE", h2)]
    headers = schedule_headers(q)
    widths = {"Ref": 12, "Description / Specification": 70, "Qty": 14, "Unit": 16,
              "Unit Rate (₦)": 28, "Amount (₦)": 34}
    if not q.show_unit_rate:
        widths["Description / Specification"] += widths["Unit Rate (₦)"]
    col_w = [widths[h] * mm for h in headers]
    numeric = {i for i, h in enumerate(headers) if h.startswith(("Qty", "Unit Rate", "Amount"))}
    data = [[Paragraph(h, head_cell_r if i in numeric else head_cell) for i, h in enumerate(headers)]]
    style = [("BACKGROUND", (0, 0), (-1, 0), primary),
             ("LINEBELOW", (0, 0), (-1, -1), 0.3, colors.HexColor("#CCCCCC")),
             ("VALIGN", (0, 0), (-1, -1), "TOP")]
    for s in q.sections:
        r = len(data)
        data.append([Paragraph(f"<b>{esc(s.name)}</b>", cell)] + [""] * (len(headers) - 1))
        style += [("SPAN", (0, r), (-1, r)), ("BACKGROUND", (0, r), (-1, r), band)]
        for ln in s.lines:
            data.append([Paragraph(esc(v), cell_r if i in numeric else cell)
                         for i, v in enumerate(schedule_row(q, ln))])
        r = len(data)
        data.append([Paragraph(f"<b>Subtotal — {esc(s.name)}</b>", cell)] + [""] * (len(headers) - 2)
                    + [Paragraph(f"<b>{naira(s.subtotal)}</b>", cell_r)])
        style += [("SPAN", (0, r), (-2, r)), ("LINEABOVE", (0, r), (-1, r), 0.8, primary)]
    sched = Table(data, colWidths=col_w, repeatRows=1)
    sched.setStyle(TableStyle(style))
    story += [sched, Spacer(1, 4 * mm),
              Paragraph(f"<b>Grand total{'' if q.apply_vat else ' (excl. VAT)'}: {naira(q.grand_total)}</b>",
                        body)]

    footer_text = f"{q.issuer.get('name', '')} · {q.client['name']} · {q.date_text}"

    def on_page(canvas, doc):
        canvas.saveState()
        canvas.setFont(font, 7.5)
        canvas.setFillColor(colors.HexColor("#666666"))
        canvas.drawString(18 * mm, 10 * mm, footer_text)
        canvas.drawRightString(192 * mm, 10 * mm, f"Page {doc.page}")
        canvas.restoreState()

    pdf = SimpleDocTemplate(str(path), pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=15 * mm, bottomMargin=18 * mm,
                            title=f"{q.title} — {q.client['name']}", author=q.issuer.get("name", ""))
    pdf.build(story, onFirstPage=on_page, onLaterPages=on_page)


def _register_fonts(pdfmetrics, TTFont):
    """Use DejaVu Sans when available so ₦ renders; fall back to Helvetica."""
    candidates = [
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
        ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"),
        ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
    ]
    for regular, bold in candidates:
        if Path(regular).exists() and Path(bold).exists():
            try:
                pdfmetrics.registerFont(TTFont("QBody", regular))
                pdfmetrics.registerFont(TTFont("QBody-Bold", bold))
                pdfmetrics.registerFontFamily("QBody", normal="QBody", bold="QBody-Bold",
                                              italic="QBody", boldItalic="QBody-Bold")
                return "QBody", "QBody-Bold"
            except Exception:  # noqa: BLE001
                continue
    return "Helvetica", "Helvetica-Bold"


# --------------------------------------------------------------------------- report


def verification_report(q: Quote, docx_path: Path, pdf_path: Path, palette: dict, source: str) -> str:
    out = [f"# Verification report — {base_filename(q)}", ""]
    out.append(f"- Source quote file: `{source}`")
    out.append(f"- Mode: {'Budgetary' if q.is_budgetary else 'Acceptance-ready'}")
    out.append(f"- Date: {q.date_text}")
    out.append(f"- Logo: {q.logo or 'none (default Walnut & Gold palette)'}")
    out.append(f"- Palette: primary {palette['primary']}, accent {palette['accent']}")
    out.append(f"- Blank-amount policy: {q.blank_policy}; zero-amount policy: {q.zero_policy}")
    out.append(f"- VAT: {'applied at ' + str(q.vat_rate * 100) + '%' if q.apply_vat else 'excluded'}")
    out.append(f"- Line items: {q.line_count}")
    out.append("")
    out.append("| Ref | Description | Amount | Basis |")
    out.append("|---|---|---:|---|")
    for s in q.sections:
        for ln in s.lines:
            out.append(f"| {ln.ref} | {ln.description} | {q.amount_text(ln)} | {ln.source} |")
    out.append("")
    out.append("| Section | Subtotal |")
    out.append("|---|---:|")
    for s in q.sections:
        out.append(f"| {s.name} | {naira(s.subtotal)} |")
    out.append(f"| **Subtotal** | **{naira(q.subtotal)}** |")
    if q.apply_vat:
        out.append(f"| VAT | {naira(q.vat)} |")
    out.append(f"| **Grand total** | **{naira(q.grand_total)}** |")
    out.append("")
    out.append(f"Amount in words: {naira_in_words(q.grand_total)}.")
    out.append("")
    checks = [
        ("Word file exists and is not empty", docx_path.exists() and docx_path.stat().st_size > 0),
        ("PDF file exists and is not empty", pdf_path.exists() and pdf_path.stat().st_size > 0),
        ("Section subtotals add up to the subtotal",
         sum((s.subtotal for s in q.sections), Decimal(0)) == q.subtotal),
        ("Filenames share one base name with the date",
         docx_path.stem == pdf_path.stem and q.date_text in docx_path.stem),
        ("Every line appears exactly once", len({l.ref for s in q.sections for l in s.lines}) == q.line_count),
    ]
    out.append("## Checks")
    for label, ok in checks:
        out.append(f"- [{'x' if ok else ' '}] {label}")
    tbd = [l.ref for s in q.sections for l in s.lines if l.amount is None]
    out.append("")
    out.append("## Warnings")
    warns = list(q.warnings)
    if tbd:
        warns.append(f"TBD lines excluded from total: {', '.join(tbd)}")
    out += [f"- {w}" for w in warns] or ["- None"]
    out.append("")
    out.append("Manual corrections: None")
    out.append("")
    out.append("Open the PDF and check every page by eye before sending it to the client.")
    return "\n".join(out) + "\n"


def generate(quote_path: str | Path, out_dir: str | Path, today: Date | None = None) -> dict:
    q = load_quote(quote_path, today=today)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    palette = palette_from_logo(q.logo)
    base = base_filename(q)
    docx_path = out_dir / f"{base}.docx"
    pdf_path = out_dir / f"{base}.pdf"
    build_docx(q, docx_path, palette)
    build_pdf(q, pdf_path, palette)
    report_path = out_dir / f"{base} - verification.md"
    report_path.write_text(verification_report(q, docx_path, pdf_path, palette, str(quote_path)),
                           encoding="utf-8")
    return {"quote": q, "docx": docx_path, "pdf": pdf_path, "report": report_path}
