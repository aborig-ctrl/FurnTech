from decimal import Decimal
from pathlib import Path

import pytest

from furntech import cli, pricing
from furntech.money import naira, naira_in_words, round_up_to, to_decimal

ROOT = Path(__file__).resolve().parents[1]
C2 = ROOT / "data/boms/sample_flush_doorset.csv"
AUG = ROOT / "data/pricing/sample_no_escalation.json"
NOV = ROOT / "data/pricing/sample.json"


def write(tmp_path, text, name="bom.csv"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_money_helpers():
    assert to_decimal("1/13") == Decimal(1) / Decimal(13)
    assert to_decimal("₦1,250.50") == Decimal("1250.50")
    assert naira(1234567.891) == "₦1,234,567.89"
    assert naira(-5) == "-₦5.00"
    assert round_up_to("271728.26", 5000) == Decimal("275000.00")
    assert round_up_to("270000", 5000) == Decimal("270000.00")
    assert naira_in_words("1250.50") == "One thousand two hundred and fifty naira and fifty kobo only"
    assert naira_in_words(4290000) == "Four million two hundred and ninety thousand naira only"
    assert naira_in_words(101) == "One hundred and one naira only"


def test_sample_bom_base_cost():
    bom = pricing.load_bom(C2)
    assert len(bom.lines) == 13
    assert round(bom.base_cost, 2) == Decimal("105600.00")


def test_escalation_contingency_markup_and_rounding():
    b = pricing.price_bom(pricing.load_bom(C2), pricing.load_config(NOV), qty=13)
    assert b.escalated_cost == Decimal("122630.00")
    assert b.contingency_amount == Decimal("6131.50")
    assert b.unit_price == Decimal("155000.00")
    assert b.discount_rate == Decimal("0.05")
    assert b.unit_price_after_discount == Decimal("147250.00")
    assert b.total_ex_vat == Decimal("1914250.00")
    assert b.vat == Decimal("143568.75")
    assert b.warnings == []


def test_volume_discount_picks_highest_qualifying_tier(tmp_path):
    bom = write(tmp_path, "cost_centre,item,unit_cost,rate\nMaterial,Board,100000,1\n")
    config = pricing.config_from_dict(
        {
            "markup": 0,
            "volume_discounts": [
                {"min_units": 11, "discount": 0.05},
                {"min_units": 31, "discount": 0.10},
            ],
        }
    )
    b = pricing.load_bom(bom)
    assert pricing.price_bom(b, config, qty=10).discount_rate == 0
    assert pricing.price_bom(b, config, qty=11).unit_price_after_discount == Decimal("95000.00")
    low = pricing.price_bom(b, config, qty=40)
    assert low.unit_price_after_discount == Decimal("90000.00")
    assert "below cost" in low.warnings[0]


def test_blank_and_bad_values_are_rejected(tmp_path):
    with pytest.raises(pricing.PricingError, match="unit_cost is blank"):
        pricing.load_bom(write(tmp_path, "cost_centre,item,unit_cost,rate\nMaterial,Board,,1\n"))
    with pytest.raises(pricing.PricingError, match="not a number"):
        pricing.load_bom(write(tmp_path, "cost_centre,item,unit_cost,rate\nMaterial,Board,abc,1\n"))
    with pytest.raises(pricing.PricingError, match="negative"):
        pricing.load_bom(write(tmp_path, "cost_centre,item,unit_cost,rate\nMaterial,Board,-5,1\n"))
    with pytest.raises(pricing.PricingError, match="missing column"):
        pricing.load_bom(write(tmp_path, "item,unit_cost\nBoard,5\n"))


def test_unknown_price_group_warns(tmp_path):
    bom = pricing.load_bom(
        write(tmp_path, "cost_centre,item,unit_cost,rate,price_group\nMaterial,Glass,1000,1,glass\n")
    )
    b = pricing.price_bom(bom, pricing.load_config(NOV))
    assert any("glass" in w for w in b.warnings)


def test_cli_price_and_catalogue(tmp_path, capsys):
    assert cli.main(["price", str(C2), "-c", str(AUG), "--target", "100000"]) == 0
    out = capsys.readouterr().out
    assert "₦105,600.00" in out and "target price is below cost" in out

    out_csv = tmp_path / "cat.csv"
    assert cli.main(["catalogue", str(C2), "-c", str(NOV), "-o", str(out_csv)]) == 0
    assert "155000.00" in out_csv.read_text()

    assert cli.main(["price", str(tmp_path / "missing.csv"), "-c", str(NOV)]) == 2
