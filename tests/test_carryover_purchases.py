from types import SimpleNamespace

import pytest

from ksef2jpk import main

KSEF_ID = "1234567890-20261020-ABCDEF123456-AB"


def setup_candidate(monkeypatch, tmp_path, *, invoice_type="zakup", invoice_date="2026-10-20"):
    invoices = tmp_path / "invoices"
    invoices.mkdir()
    path = invoices / f"{KSEF_ID}.xml"
    path.write_text("<Faktura/>", encoding="utf-8")
    monkeypatch.setattr(main, "load_batch_manifest", lambda _: {"period": {"label": "2026-10"}})
    monkeypatch.setattr(main, "get_invoices_dir", lambda _: invoices)
    monkeypatch.setattr(main, "is_candidate_input_xml", lambda _: True)
    invoice = SimpleNamespace(
        nr_ksef=KSEF_ID,
        meta={"typ": invoice_type, "data_wplywu": invoice_date, "numer": "FV/10/2026"},
    )
    parser = SimpleNamespace(parse=lambda _: invoice)
    args = SimpleNamespace(carryover_batch_dir=str(tmp_path), carryover_id=[KSEF_ID])
    return args, parser, path


@pytest.mark.parametrize("answer,expected", [("TAK", True), ("", False), ("tak", False)])
def test_carryover_requires_explicit_confirmation(monkeypatch, tmp_path, answer, expected):
    args, parser, path = setup_candidate(monkeypatch, tmp_path)
    monkeypatch.setattr("builtins.input", lambda _: answer)
    result = main.prepare_carryover_paths(args, parser, 2026, 11, [])
    assert result == ([str(path)] if expected else None)


@pytest.mark.parametrize(
    "invoice_type,invoice_date",
    [("sprzedaz", "2026-10-20"), ("zakup", "2026-09-30")],
)
def test_carryover_rejects_other_documents(monkeypatch, tmp_path, invoice_type, invoice_date):
    args, parser, _ = setup_candidate(monkeypatch, tmp_path, invoice_type=invoice_type, invoice_date=invoice_date)
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("Nie wolno pytać o zgodę dla błędnej faktury"))
    with pytest.raises(ValueError):
        main.prepare_carryover_paths(args, parser, 2026, 11, [])


def test_normal_build_never_prompts_for_carryover(monkeypatch):
    args = SimpleNamespace(carryover_batch_dir=None, carryover_id=[])
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("Zwykły przebieg nie powinien pytać"))
    assert main.prepare_carryover_paths(args, None, 2026, 11, []) == []
