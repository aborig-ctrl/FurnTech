import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from PIL import Image

from furntech import cli, quote

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples/sample_doors_quote.json"
TODAY = date(2026, 12, 7)


def base(**overrides):
    data = {
        "issuer": {"name": "Ab-Original PVC", "short_name": "Aboriginal PV"},
        "client": {"name": "Test Client", "location": "Jahi"},
        "mode": "budgetary",
        "sections": [{"name": "Doors", "lines": [
            {"ref": "1", "description": "Flush door", "qty": 2, "unit": "door", "rate": 100000},
        ]}],
    }
    data.update(overrides)
    return data


def write(tmp_path, data):
    path = tmp_path / "q.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_sample_quote_generates_matching_files(tmp_path):
    r = quote.generate(SAMPLE, tmp_path, today=TODAY)
    q = r["quote"]
    assert r["docx"].stem == r["pdf"].stem == "Aboriginal PV Doors Quotation - Lugbe - 07 Dec 2026"
    assert r["pdf"].read_bytes().startswith(b"%PDF")
    assert r["docx"].stat().st_size > 5000
    # 13 x 147,250 (priced from the sample BOM, 5% volume discount) + 4 x 180,000;
    # the TBD smart lock is excluded.
    assert q.grand_total == Decimal("2634250.00")
    report = r["report"].read_text()
    assert "TBD lines excluded from total: B2" in report
    assert "- [ ]" not in report


def test_blank_amount_stops_by_default():
    data = base()
    data["sections"][0]["lines"].append({"ref": "2", "description": "Smart lock", "qty": 1})
    with pytest.raises(quote.QuoteError, match="has no amount"):
        quote.quote_from_dict(data, today=TODAY)


def test_acceptance_mode_rules():
    with pytest.raises(quote.QuoteError, match="vat.apply"):
        quote.quote_from_dict(base(mode="acceptance"), today=TODAY)
    q = quote.quote_from_dict(base(mode="acceptance", vat={"apply": True, "rate": 0.075}), today=TODAY)
    assert q.subtotal == Decimal("200000")
    assert q.vat == Decimal("15000.00")
    assert q.grand_total == Decimal("215000.00")
    data = base(mode="acceptance", vat={"apply": False}, blank_policy="tbd")
    data["sections"][0]["lines"].append({"ref": "2", "description": "Smart lock", "qty": 1})
    with pytest.raises(quote.QuoteError, match="cannot contain TBD"):
        quote.quote_from_dict(data, today=TODAY)


def test_bad_lines_are_rejected():
    data = base()
    data["sections"][0]["lines"].append({"ref": "1", "description": "Again", "amount": 5})
    with pytest.raises(quote.QuoteError, match="duplicate"):
        quote.quote_from_dict(data, today=TODAY)
    data = base()
    data["sections"][0]["lines"][0]["description"] = "Unknown item"
    with pytest.raises(quote.QuoteError, match="Unknown"):
        quote.quote_from_dict(data, today=TODAY)
    data = base()
    data["sections"][0]["lines"][0]["amount"] = -10
    with pytest.raises(quote.QuoteError, match="negative"):
        quote.quote_from_dict(data, today=TODAY)


def test_amount_mismatch_warns_and_uses_given_amount():
    data = base()
    data["sections"][0]["lines"][0]["amount"] = 190000
    q = quote.quote_from_dict(data, today=TODAY)
    assert q.grand_total == Decimal("190000.00")
    assert "differs" in q.warnings[0]


def test_palette_from_logo(tmp_path):
    logo = tmp_path / "logo.png"
    img = Image.new("RGB", (100, 100), (255, 255, 255))
    for x in range(60):
        for y in range(100):
            img.putpixel((x, y), (90, 50, 25))
    for x in range(60, 80):
        for y in range(100):
            img.putpixel((x, y), (200, 160, 40))
    img.save(logo)
    pal = quote.palette_from_logo(logo)
    assert pal["primary"] != pal["accent"]
    assert quote.palette_from_logo(None) == quote.DEFAULT_PALETTE

    data = base(logo="logo.png", date="2026-11-23")
    (tmp_path / "q.json").write_text(json.dumps(data))
    r = quote.generate(tmp_path / "q.json", tmp_path / "out")
    assert "23 Nov 2026" in r["pdf"].name


def test_cli_quote(tmp_path, capsys):
    path = write(tmp_path, base())
    assert cli.main(["quote", str(path), "-o", str(tmp_path / "o")]) == 0
    assert "₦200,000.00" in capsys.readouterr().out
    bad = base()
    bad["client"] = {}
    assert cli.main(["quote", str(write(tmp_path, bad)), "-o", str(tmp_path / "o")]) == 2
