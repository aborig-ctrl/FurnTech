"""Pricing calculator.

Turns a bill of materials (a CSV of per-unit cost lines, laid out like the
"DoorsEngr" costing sheets) into a selling price:

    base cost per unit
      + escalation per price group (boards, hardware, labour & fuel, ...)
      + contingency
      + markup
      -> rounded up unit price
      - volume discount for the order quantity
      -> total excl. VAT, VAT, total incl. VAT

Blank or invalid numbers are rejected rather than treated as zero.
"""

from __future__ import annotations

import csv
import json
from collections import OrderedDict
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from .money import kobo, round_up_to, to_decimal

BOM_COLUMNS = ["cost_centre", "item", "unit_cost", "rate", "dept", "price_group", "notes"]
REQUIRED_COLUMNS = ["cost_centre", "item", "unit_cost", "rate"]


class PricingError(ValueError):
    """Raised for missing or invalid pricing input."""


@dataclass
class CostLine:
    cost_centre: str
    item: str
    unit_cost: Decimal
    rate: Decimal
    dept: str = ""
    price_group: str = "other"
    notes: str = ""

    @property
    def per_unit(self) -> Decimal:
        return self.unit_cost * self.rate


@dataclass
class BOM:
    name: str
    lines: list[CostLine]
    source: str = ""

    @property
    def base_cost(self) -> Decimal:
        return sum((line.per_unit for line in self.lines), Decimal(0))


@dataclass
class VolumeDiscount:
    min_units: int
    discount: Decimal


@dataclass
class PricingConfig:
    name: str = "Default"
    escalation: dict[str, Decimal] = field(default_factory=dict)
    contingency: Decimal = Decimal(0)
    markup: Decimal = Decimal(0)
    round_to: Decimal = Decimal(0)
    vat_rate: Decimal = Decimal(0)
    volume_discounts: list[VolumeDiscount] = field(default_factory=list)
    notes: str = ""

    def discount_for(self, qty: int) -> Decimal:
        best = Decimal(0)
        best_min = -1
        for tier in self.volume_discounts:
            if qty >= tier.min_units and tier.min_units > best_min:
                best, best_min = tier.discount, tier.min_units
        return best


def _cell(row: dict, key: str) -> str:
    value = row.get(key)
    return "" if value is None else str(value).strip()


def load_bom(path: str | Path, name: str | None = None) -> BOM:
    """Load a BOM CSV. Rates may be decimals or fractions such as 1/13."""
    path = Path(path)
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        headers = [h.strip().lower() for h in (reader.fieldnames or [])]
        missing = [c for c in REQUIRED_COLUMNS if c not in headers]
        if missing:
            raise PricingError(f"{path.name}: missing column(s) {', '.join(missing)}")
        lines = []
        for number, raw in enumerate(reader, start=2):
            row = {(k or "").strip().lower(): v for k, v in raw.items()}
            if not any(_cell(row, c) for c in REQUIRED_COLUMNS):
                continue  # fully blank row
            item = _cell(row, "item") or "(unnamed)"
            values = {}
            for key in ("unit_cost", "rate"):
                text = _cell(row, key)
                if not text:
                    raise PricingError(f"{path.name} row {number} ({item}): {key} is blank")
                try:
                    values[key] = to_decimal(text)
                except Exception as exc:  # noqa: BLE001
                    raise PricingError(
                        f"{path.name} row {number} ({item}): {key} {text!r} is not a number"
                    ) from exc
                if values[key] < 0:
                    raise PricingError(f"{path.name} row {number} ({item}): {key} is negative")
            lines.append(
                CostLine(
                    cost_centre=_cell(row, "cost_centre"),
                    item=item,
                    unit_cost=values["unit_cost"],
                    rate=values["rate"],
                    dept=_cell(row, "dept"),
                    price_group=_cell(row, "price_group").lower() or "other",
                    notes=_cell(row, "notes"),
                )
            )
    if not lines:
        raise PricingError(f"{path.name}: no cost lines found")
    return BOM(name=name or path.stem, lines=lines, source=str(path))


def load_config(path: str | Path) -> PricingConfig:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return config_from_dict(data)


def config_from_dict(data: dict) -> PricingConfig:
    def dec(key, default="0"):
        return to_decimal(data.get(key, default))

    discounts = [
        VolumeDiscount(int(t["min_units"]), to_decimal(t["discount"]))
        for t in data.get("volume_discounts", [])
    ]
    return PricingConfig(
        name=data.get("name", "Default"),
        escalation={k.lower(): to_decimal(v) for k, v in data.get("escalation", {}).items()},
        contingency=dec("contingency"),
        markup=dec("markup"),
        round_to=dec("round_to"),
        vat_rate=dec("vat_rate"),
        volume_discounts=discounts,
        notes=data.get("notes", ""),
    )


@dataclass
class LinePrice:
    line: CostLine
    base: Decimal
    escalation_rate: Decimal
    escalated: Decimal


@dataclass
class PriceBreakdown:
    bom: BOM
    config: PricingConfig
    qty: int
    lines: list[LinePrice]
    base_cost: Decimal
    escalated_cost: Decimal
    contingency_amount: Decimal
    cost_with_contingency: Decimal
    markup_amount: Decimal
    unit_price_unrounded: Decimal
    unit_price: Decimal
    discount_rate: Decimal
    unit_price_after_discount: Decimal
    total_ex_vat: Decimal
    vat: Decimal
    total_inc_vat: Decimal
    warnings: list[str]

    @property
    def unit_margin(self) -> Decimal:
        return self.unit_price_after_discount - self.cost_with_contingency

    @property
    def margin_on_cost(self) -> Decimal:
        if not self.cost_with_contingency:
            return Decimal(0)
        return self.unit_margin / self.cost_with_contingency

    def by_cost_centre(self) -> "OrderedDict[str, tuple[Decimal, Decimal]]":
        totals: OrderedDict[str, list[Decimal]] = OrderedDict()
        for lp in self.lines:
            key = lp.line.cost_centre or "(none)"
            totals.setdefault(key, [Decimal(0), Decimal(0)])
            totals[key][0] += lp.base
            totals[key][1] += lp.escalated
        return OrderedDict((k, (v[0], v[1])) for k, v in totals.items())

    def by_dept(self) -> "OrderedDict[str, Decimal]":
        totals: OrderedDict[str, Decimal] = OrderedDict()
        for lp in self.lines:
            key = lp.line.dept or "(none)"
            totals[key] = totals.get(key, Decimal(0)) + lp.escalated
        return totals


def price_bom(bom: BOM, config: PricingConfig, qty: int = 1) -> PriceBreakdown:
    if qty < 1:
        raise PricingError("quantity must be at least 1")
    warnings: list[str] = []
    unknown_groups = set()
    priced = []
    for line in bom.lines:
        rate = config.escalation.get(line.price_group)
        if rate is None:
            rate = Decimal(0)
            if config.escalation and line.price_group != "other":
                unknown_groups.add(line.price_group)
        base = line.per_unit
        priced.append(LinePrice(line, base, rate, base * (1 + rate)))
    for group in sorted(unknown_groups):
        warnings.append(f"price group '{group}' has no escalation rate in '{config.name}'; used 0%")

    base_cost = sum((p.base for p in priced), Decimal(0))
    escalated = sum((p.escalated for p in priced), Decimal(0))
    contingency_amount = escalated * config.contingency
    cost = escalated + contingency_amount
    markup_amount = cost * config.markup
    unrounded = cost + markup_amount
    unit_price = round_up_to(unrounded, config.round_to)
    discount = config.discount_for(qty)
    after_discount = kobo(unit_price * (1 - discount))
    total = kobo(after_discount * qty)
    vat = kobo(total * config.vat_rate)
    if after_discount < cost:
        warnings.append("discounted unit price is below cost")

    return PriceBreakdown(
        bom=bom,
        config=config,
        qty=qty,
        lines=priced,
        base_cost=kobo(base_cost),
        escalated_cost=kobo(escalated),
        contingency_amount=kobo(contingency_amount),
        cost_with_contingency=kobo(cost),
        markup_amount=kobo(markup_amount),
        unit_price_unrounded=kobo(unrounded),
        unit_price=unit_price,
        discount_rate=discount,
        unit_price_after_discount=after_discount,
        total_ex_vat=total,
        vat=vat,
        total_inc_vat=total + vat,
        warnings=warnings,
    )
