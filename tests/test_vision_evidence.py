from decimal import Decimal

from app.services.vision_evidence import partial_payment_summary


def test_visual_partial_payment_summary_derives_from_printed_outstanding():
    amount, raw = partial_payment_summary(
        {
            "grand_total": Decimal("5644800.00"),
            "outstanding_amount": Decimal("1144600.00"),
            "partial_payments": [],
        }
    )

    assert amount == Decimal("4500200.00")
    assert "DERIVED_FROM_GRAND_TOTAL_MINUS_OUTSTANDING" in raw


def test_visual_partial_payment_prefers_explicit_payment_history():
    amount, raw = partial_payment_summary(
        {
            "grand_total": Decimal("10000000.00"),
            "outstanding_amount": Decimal("9000000.00"),
            "partial_payments": [
                {"amount": Decimal("500000.00"), "date": "2026-08-01", "reference": "A"},
            ],
        }
    )

    assert amount == Decimal("500000.00")
    assert "A" in raw


def test_visual_partial_payment_deduplicates_same_history_row():
    amount, raw = partial_payment_summary(
        {
            "partial_payments": [
                {"amount": Decimal("500000.00"), "date": "2026-08-01", "reference": "A"},
                {"amount": Decimal("500000.00"), "date": "2026-08-01", "reference": "A"},
            ],
        }
    )

    assert amount == Decimal("500000.00")
