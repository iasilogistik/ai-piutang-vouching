from datetime import date
from decimal import Decimal

from app.services.vouching import (
    _billing_document_from_filename,
    _normalize_spj_number,
    _normalize_ocr_amount_scale,
    _normalize_partial_payment_scale,
    _spj_numbers_match,
    parse_document_fields,
    _extract_partial_payments,
    _norm_key,
    _parse_amount,
    _parse_date,
    _resolve_partial_payment_sources,
)


def test_normalization_is_conservative():
    assert _norm_key("  bill-001 / A ") == "BILL001A"
    assert _parse_amount("Rp 1.500.000") == Decimal("1500000.00")
    assert _parse_date("01/09/2026") == date(2026, 9, 1)


def test_document_field_parser_keeps_raw_and_normalized_values():
    result = parse_document_fields("Billing Document: 900001\nNo SPJ: SPJ-77\nTanggal Faktur: 01/09/2026\nNominal: Rp 1.500.000")
    assert result["billing_document_raw"] == "900001"
    assert result["billing_document"] == "900001"
    assert result["no_spj_raw"] == "SPJ-77"
    assert result["no_spj"] is None
    assert result["doc_date"] == date(2026, 9, 1)
    assert result["nominal"] == Decimal("1500000.00")


def test_billing_document_filename_fallback_is_conservative():
    assert _billing_document_from_filename("Wonokoyo 8501681154.pdf") == "8501681154"
    assert _billing_document_from_filename("TB Joyo Arjuno prigen 8540088421.pdf") == "8540088421"
    assert _billing_document_from_filename("gemilang 86.pdf") is None
    assert _billing_document_from_filename("scan 8501681154 8501681202.pdf") is None
    assert _billing_document_from_filename("reference 123456789.pdf") is None



def test_partial_payment_parser_supports_common_scan_labels():
    amount, raw = _extract_partial_payments(
        "Payment Received: Rp 1.000.000\nDP: Rp 500.000"
    )

    assert amount == Decimal("1500000.00")
    assert "Payment Received" in raw
    assert "DP" in raw



def test_official_spj_reference_preserves_raw_and_matches_final_number():
    fields = parse_document_fields(
        "PT SEMEN INDONESIA DISTRIBUTOR\n"
        "SURAT PERINTAH JALAN\n"
        "SPJ/S41C/202608/2501787882\n"
        "Tanggal Pengiriman: 24-09-2026"
    )

    assert fields["no_spj_raw"] == "SPJ/S41C/202608/2501787882"
    assert fields["no_spj"] == "2501787882"
    assert _normalize_spj_number("SPJ/S41C/202608/2501787882") == "2501787882"


def test_partial_payment_parser_supports_paid_and_previous_payment_labels():
    amount, raw = _extract_partial_payments(
        "Amount Paid: Rp 1.000.000\nPembayaran Sebelumnya: Rp 500.000"
    )

    assert amount == Decimal("1500000.00")
    assert "Amount Paid" in raw
    assert "Pembayaran Sebelumnya" in raw



def test_spj_comparison_uses_final_transaction_number():
    assert _spj_numbers_match("2501787882", "SPJ/S41C/202608/2501787882") is True
    assert _spj_numbers_match("SPJ/S41C/202608/2501787882", "2501787882") is True
    assert _spj_numbers_match("2501787882", "2501787883") is False



def test_ocr_amount_scale_repairs_decimal_magnitude_loss():
    assert _normalize_ocr_amount_scale(
        Decimal("2.35"),
        Decimal("2350000.00"),
    ) == Decimal("2350000.00")
    assert _normalize_ocr_amount_scale(
        Decimal("5644800.00"),
        Decimal("1144600.00"),
        Decimal("4500200.00"),
    ) == Decimal("5644800.00")



def test_billing_date_parser_prioritizes_invoice_date_over_other_dates():
    fields = parse_document_fields(
        "Tanggal Pengiriman: 24-09-2026\n"
        "Billing Document: 8501735930\n"
        "Invoice Date: 25/09/2026\n"
        "Grand Total: 2.350.000"
    )

    assert fields["doc_date"] == date(2026, 9, 25)



def test_billing_date_parser_never_uses_due_date_or_jatuh_tempo():
    fields = parse_document_fields(
        "Billing Document: 8501735930\n"
        "Tanggal Faktur: 24/08/2026\n"
        "Jatuh Tempo: 23/09/2026\n"
        "Grand Total: 2.350.000"
    )
    assert fields["doc_date"] == date(2026, 8, 24)

    due_only = parse_document_fields(
        "Billing Document: 8501735930\n"
        "Due Date: 23/09/2026\n"
        "Grand Total: 2.350.000"
    )
    assert due_only["doc_date"] is None



def test_billing_date_parser_ignores_generic_document_date_without_invoice_label():
    fields = parse_document_fields(
        "Billing Document: 8501735930\n"
        "Document Date: 17/08/2026\n"
        "Due Date: 10/09/2026\n"
        "Grand Total: 2.350.000"
    )

    assert fields["doc_date"] is None



def test_invalid_spj_fragment_is_not_used_for_matching():
    assert _normalize_spj_number("SPJ-ABC-1234") is None
    assert _normalize_spj_number("SPJ/S41C/202608/2501787882") == "2501787882"
    assert _normalize_spj_number("2501787882") == "2501787882"



def test_partial_payment_parser_supports_total_payment_and_nilai_bayar():
    amount, raw = _extract_partial_payments(
        "Total Payment: Rp 2.500.000\nNilai Bayar: Rp 1.505.000"
    )

    assert amount == Decimal("4005000.00")
    assert "Total Payment" in raw
    assert "Nilai Bayar" in raw



def test_partial_payment_parser_recovers_common_ocr_confusions():
    amount, raw = _extract_partial_payments(
        "PAYMENT RECEIVEO : RP 999.95O"
    )

    assert amount == Decimal("999950.00")
    assert "OCR_PAYMENT_LINE" in (raw or "")


def test_partial_payment_scale_correction_requires_gross_and_sap_consistency():
    corrected, changed = _normalize_partial_payment_scale(
        Decimal("45002000.00"),
        Decimal("5644800.00"),
        Decimal("1144600.00"),
    )
    assert corrected == Decimal("4500200.00")
    assert changed is True

    impossible, changed = _normalize_partial_payment_scale(
        Decimal("45002000.00"),
        Decimal("5644800.00"),
        Decimal("3000000.00"),
    )
    assert impossible is None
    assert changed is False


def test_partial_payment_examples_net_to_expected_sap_outstanding():
    gemilang, changed = _normalize_partial_payment_scale(
        Decimal("999950.00"),
        Decimal("2637230.00"),
        Decimal("1637280.00"),
    )
    assert changed is False
    assert Decimal("2637230.00") - gemilang == Decimal("1637280.00")

    joyo, changed = _normalize_partial_payment_scale(
        Decimal("45002000.00"),
        Decimal("5644800.00"),
        Decimal("1144600.00"),
    )
    assert changed is True
    assert Decimal("5644800.00") - joyo == Decimal("1144600.00")



def test_partial_payment_is_not_derived_from_total_and_outstanding_without_payment_label():
    amount, raw = _extract_partial_payments(
        "Grand Total: 2.637.230\nOutstanding: 1.637.280\nDue Date: 10/10/2026"
    )

    assert amount is None
    assert raw is None


def test_spj_normalization_recovers_spaces_inside_official_branch_code():
    fields = parse_document_fields(
        "SURAT PERINTAH JALAN\n"
        "No SPJ: SPJ/S4 1C/202608/2501787882\n"
        "Tanggal Pengiriman: 24-08-2026"
    )

    assert fields["no_spj_raw"] == "SPJ/S4 1C/202608/2501787882"
    assert fields["no_spj"] == "2501787882"
    assert _normalize_spj_number("SPJ/S4 1C/202608/2501787882") == "2501787882"
    wrapped = parse_document_fields("No SPJ: SPJ/S4\n1C/202608/2501787882")
    assert wrapped["no_spj"] == "2501787882"


def test_invoice_date_parser_recovers_ocr_missing_spaces_in_indonesian_month():
    assert _parse_date("15Juli 2026") == date(2026, 7, 15)
    assert _parse_date("15Juli2026") == date(2026, 7, 15)

    fields = parse_document_fields(
        "Billing Document: 8501692627\n"
        "Tanggal Faktur: 15Juli 2026\n"
        "Jatuh Tempo: 10/09/2026\n"
        "Grand Total: 2.637.230"
    )
    assert fields["doc_date"] == date(2026, 7, 15)


def test_partial_payment_is_derived_only_from_physical_grand_total_and_outstanding():
    fields = parse_document_fields(
        "Billing Document: 8500400001\n"
        "Tanggal Faktur: 24/08/2026\n"
        "Grand Total: Rp5.644.800\n"
        "Outstanding: Rp1.144.600"
    )

    assert fields["nominal"] == Decimal("5644800.00")
    assert fields["outstanding_amount"] == Decimal("1144600.00")
    assert fields["partial_payment"] == Decimal("4500200.00")
    assert "DERIVED_FROM_GRAND_TOTAL_MINUS_OUTSTANDING" in fields["partial_payment_raw"]


def test_explicit_partial_payment_takes_precedence_over_derived_difference():
    fields = parse_document_fields(
        "Grand Total: 10.000.000\n"
        "Outstanding: 9.000.000\n"
        "Payment Received: 500.000"
    )

    assert fields["partial_payment"] == Decimal("500000.00")


def test_due_date_is_not_parsed_as_outstanding_amount():
    fields = parse_document_fields(
        "Grand Total: 2.637.230\n"
        "Due Date: 23/09/2026"
    )

    assert fields["outstanding_amount"] is None
    assert fields["partial_payment"] is None


def test_same_partial_payment_in_billing_and_spj_is_deducted_once():
    billing, spj, conflict, note = _resolve_partial_payment_sources(
        Decimal("4500200.00"),
        Decimal("4500200.00"),
    )

    assert billing == Decimal("4500200.00")
    assert spj == Decimal("0.00")
    assert conflict is False
    assert "dikurangkan satu kali" in note


def test_different_partial_payments_in_billing_and_spj_are_not_added_automatically():
    billing, spj, conflict, note = _resolve_partial_payment_sources(
        Decimal("4500200.00"),
        Decimal("1000000.00"),
    )

    assert billing == Decimal("4500200.00")
    assert spj == Decimal("0.00")
    assert conflict is True
    assert "berbeda" in note
