from ksef2jpk.validation import validate_batch_period


def manifest(created_at, date_from="2026-10-01T00:00:00+00:00", date_to="2026-11-01T00:00:00+00:00"):
    return {
        "period": {"date_from": date_from, "date_to": date_to},
        "batch": {"created_at": created_at},
    }


def test_rejects_batch_downloaded_before_month_end():
    errors = validate_batch_period(manifest("2026-10-20T04:11:24+00:00"), 2026, 10)
    assert any("przed końcem okresu" in error for error in errors)


def test_accepts_batch_downloaded_after_month_end():
    assert validate_batch_period(manifest("2026-11-02T12:00:00+00:00"), 2026, 10) == []


def test_rejects_wrong_period_and_missing_download_date():
    errors = validate_batch_period(manifest(None), 2026, 11)
    assert any("inny zakres" in error for error in errors)
    assert any("batch.created_at" in error for error in errors)


def test_rejects_november_batch_downloaded_in_november():
    errors = validate_batch_period(
        manifest("2026-11-28T16:41:25+00:00", "2026-11-01T00:00:00+00:00", "2026-12-01T00:00:00+00:00"),
        2026,
        11,
    )
    assert any("przed końcem okresu" in error for error in errors)


def test_preview_warns_but_keeps_wrong_period_blocked():
    warnings = []
    early = manifest(
        "2026-11-28T16:41:25+00:00",
        "2026-11-01T00:00:00+00:00",
        "2026-12-01T00:00:00+00:00",
    )
    assert validate_batch_period(early, 2026, 11, allow_incomplete=True, warnings=warnings) == []
    assert any("PODGLĄD" in warning for warning in warnings)
    assert any("inny zakres" in error for error in validate_batch_period(early, 2026, 10, True, []))
