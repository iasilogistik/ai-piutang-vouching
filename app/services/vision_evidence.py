from __future__ import annotations

import base64
import io
import json
import logging
import time
import os
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import httpx


AI_GATEWAY_URL = "https://ai-gateway.vercel.sh/v1/chat/completions"
DEFAULT_VISION_MODEL = "openai/gpt-5.4-mini-fast"
MAX_PAGES = 8
logger = logging.getLogger(__name__)


def _gateway_token() -> str | None:
    return (os.getenv("AI_GATEWAY_API_KEY") or os.getenv("VERCEL_OIDC_TOKEN") or "").strip() or None


def _internal_vision_url() -> str | None:
    return (os.getenv("VISION_INTERNAL_URL") or "").strip().rstrip("/") or None


def vision_available() -> bool:
    available = bool(_internal_vision_url() or _gateway_token())
    if not available:
        logger.warning(
            "AI vision unavailable: no VISION_INTERNAL_URL and no direct AI Gateway credential"
        )
    return available


def _image_data_urls(path: str, *, max_pages: int = MAX_PAGES) -> list[str]:
    suffix = Path(path).suffix.lower()
    images: list[bytes] = []

    if suffix == ".pdf":
        import fitz
        from PIL import Image

        pdf = fitz.open(path)
        try:
            for page in list(pdf)[:max_pages]:
                # Keep page coverage broad while controlling payload size and latency.
                pix = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
                image = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
                if image.width > 1280:
                    ratio = 1280 / image.width
                    image = image.resize((1280, max(1, int(image.height * ratio))))
                output = io.BytesIO()
                image.save(output, format="JPEG", quality=68, optimize=True)
                images.append(output.getvalue())
        finally:
            pdf.close()
    else:
        from PIL import Image

        image = Image.open(path).convert("RGB")
        if image.width > 1280:
            ratio = 1280 / image.width
            image = image.resize((1280, max(1, int(image.height * ratio))))
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=70, optimize=True)
        images.append(output.getvalue())

    return ["data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii") for raw in images]


def _extract_json(text: str) -> dict[str, Any]:
    value = (text or "").strip()
    fence = chr(96) * 3
    if value.startswith(fence):
        value = value[len(fence):].lstrip()
        if value.lower().startswith("json"):
            value = value[4:].lstrip()
        if value.endswith(fence):
            value = value[:-len(fence)].rstrip()
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", value, re.DOTALL)
        if not match:
            return {}
        try:
            parsed = json.loads(match.group(0))
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}


def _normalize_amount(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float, Decimal)):
        try:
            return Decimal(str(value)).quantize(Decimal("0.01"))
        except InvalidOperation:
            return None
    raw = re.sub(r"[^0-9,.-]", "", str(value))
    if not raw:
        return None
    if "," in raw and "." in raw:
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:
        parts = raw.split(",")
        raw = "".join(parts) if len(parts[-1]) == 3 else raw.replace(",", ".")
    elif "." in raw:
        parts = raw.split(".")
        if len(parts) > 1 and all(len(part) == 3 for part in parts[1:]):
            raw = "".join(parts)
    try:
        return Decimal(raw).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def _normalize_date(value: Any) -> date | None:
    if not value:
        return None
    raw = str(value).strip()
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _status(value: Any) -> str:
    normalized = str(value or "UNCLEAR").upper().strip()
    return normalized if normalized in {"PRESENT", "MISSING", "UNCLEAR", "NOT_APPLICABLE"} else "UNCLEAR"


def analyze_document_vision(
    path: str,
    *,
    file_name: str | None = None,
    expected_customer: str | None = None,
    expected_billing_document: str | None = None,
    expected_nominal: Decimal | None = None,
    expected_doc_date: date | None = None,
) -> dict[str, Any] | None:
    internal_url = _internal_vision_url()
    token = _gateway_token()
    if not internal_url and not token:
        return None

    image_urls = _image_data_urls(path)
    if not image_urls:
        return None

    prompt = f"""
Anda membaca dokumen evidence audit distribusi barang di Indonesia (Billing/Invoice, Delivery Order, SPJ).
Tujuan: ekstraksi fakta dari gambar, bukan menilai keaslian tanda tangan/stempel.

Nama file: {file_name or Path(path).name}
Customer SAP yang diharapkan: {expected_customer or "-"}
Billing Document SAP yang diharapkan: {expected_billing_document or "-"}
Nominal SAP/net outstanding yang diharapkan: {expected_nominal if expected_nominal is not None else "-"}
Tanggal SAP (hanya untuk disambiguasi kandidat tanggal yang benar-benar tercetak): {expected_doc_date.isoformat() if expected_doc_date is not None else "-"}

Baca SELURUH halaman yang diberikan. Return ONLY valid JSON tanpa markdown dengan struktur:
{{
  "billing_document": string|null,
  "invoice_date": "YYYY-MM-DD"|null,
  "grand_total": number|null,
  "outstanding_amount": number|null,
  "spj_number": string|null,
  "delivery_order_number": string|null,
  "receiver_name": string|null,
  "partial_payments": [
    {{"amount": number, "date": "YYYY-MM-DD"|null, "reference": string|null}}
  ],
  "signatures": {{
    "receiver": {{"status":"PRESENT|MISSING|UNCLEAR|NOT_APPLICABLE","confidence":0.0,"page_number":1|null}},
    "driver": {{"status":"PRESENT|MISSING|UNCLEAR|NOT_APPLICABLE","confidence":0.0,"page_number":1|null}},
    "security": {{"status":"PRESENT|MISSING|UNCLEAR|NOT_APPLICABLE","confidence":0.0,"page_number":1|null}},
    "bm": {{"status":"PRESENT|MISSING|UNCLEAR|NOT_APPLICABLE","confidence":0.0,"page_number":1|null}},
    "checker": {{"status":"PRESENT|MISSING|UNCLEAR|NOT_APPLICABLE","confidence":0.0,"page_number":1|null}}
  }},
  "stamp": {{
    "status":"PRESENT|MISSING|UNCLEAR|NOT_APPLICABLE",
    "text": string|null,
    "confidence":0.0,
    "page_number":1|null
  }},
  "notes":[string]
}}

Aturan:
- PRESENT tanda tangan berarti ada coretan/garis tinta/tanda tangan tulisan tangan pada area atau garis tanda tangan role tersebut. Jangan menilai siapa penandatangan atau keaslian tanda tangan.
- Periksa secara visual setiap area penerima, driver, satpam/security, checker, dan BM. Untuk BM, periksa area bertanda Branch Manager/BM, termasuk coretan yang berada di atas, di bawah, atau melintasi garis tanda tangan.
- Jangan menyimpulkan MISSING hanya karena tulisan tanda tangan tidak dapat dibaca oleh OCR. MISSING hanya jika area tanda tangan terlihat jelas kosong; gunakan UNCLEAR jika area terpotong, tertutup, atau kualitas gambar tidak cukup.
- Gunakan NOT_APPLICABLE hanya jika role tersebut memang tidak tercetak pada template SPJ; jangan gunakan NOT_APPLICABLE hanya karena tanda tangannya tidak terlihat.
- PRESENT stempel berarti ada cap/stempel visual. Jika cap terlihat tetapi tulisannya tidak terbaca, status tetap PRESENT dan text=null. Nama stempel tidak perlu dicocokkan dengan nama pelanggan.
- invoice_date WAJIB berarti tanggal penerbitan Faktur/Billing/Invoice yang tercetak pada dokumen fisik. JANGAN pernah memakai Due Date, Payment Due, Net Due, Jatuh Tempo, Tanggal Jatuh Tempo, atau Batas Pembayaran sebagai invoice_date. Jika hanya tanggal jatuh tempo yang terbaca dan tanggal faktur tidak dapat dipastikan, kembalikan invoice_date=null.
- outstanding_amount hanya diisi jika nilai Outstanding, Sisa Tagihan, Balance Due, atau Amount Due tercetak jelas pada dokumen. Jangan mengambil tanggal jatuh tempo sebagai nominal outstanding.
- partial_payments hanya untuk pembayaran sebagian/pelunasan sebagian/payment history yang eksplisit, termasuk istilah DP, payment received, telah dibayar, atau pembayaran terdahulu. Jangan masukkan grand_total sebagai partial payment.
- Jika tidak ada label pembayaran tetapi Grand Total dan Outstanding/Sisa Tagihan sama-sama tercetak jelas pada Billing yang sama, isi kedua field tersebut; sistem akan menghitung Grand Total dikurangi Outstanding sebagai pembayaran sebelumnya.
- Nilai SAP di atas hanya referensi rekonsiliasi. Jangan mengubah hasil pembacaan gambar agar cocok dengan SAP.
- Jika nilai tidak yakin, gunakan null/UNCLEAR dan confidence rendah. Jangan mengarang.
- Gunakan angka IDR tanpa separator ribuan, contoh 5644800.
""".strip()

    model = os.getenv("AI_VISION_MODEL", DEFAULT_VISION_MODEL)
    text: str | None = None
    parsed: dict[str, Any] = {}
    last_error: Exception | None = None

    for attempt in range(1, 3):
        try:
            with httpx.Client(timeout=120.0) as client:
                if internal_url:
                    response = client.post(
                        f"{internal_url}/analyze",
                        headers={"Content-Type": "application/json"},
                        json={
                            "model": model,
                            "prompt": prompt,
                            "images": image_urls,
                            "expected_customer": expected_customer,
                            "expected_billing_document": expected_billing_document,
                            "expected_nominal": (
                                str(expected_nominal) if expected_nominal is not None else None
                            ),
                            "expected_doc_date": (
                                expected_doc_date.isoformat() if expected_doc_date is not None else None
                            ),
                        },
                    )
                    response.raise_for_status()
                    data = response.json()
                    result = data.get("result")
                    if isinstance(result, dict):
                        parsed = result
                    else:
                        text = str(data.get("text") or "").strip() or None
                else:
                    content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
                    content.extend(
                        {"type": "image_url", "image_url": {"url": image_url, "detail": "high"}}
                        for image_url in image_urls
                    )
                    payload = {
                        "model": model,
                        "messages": [{"role": "user", "content": content}],
                        "stream": False,
                    }
                    response = client.post(
                        AI_GATEWAY_URL,
                        headers={
                            "Authorization": f"Bearer {token}",
                            "Content-Type": "application/json",
                        },
                        json=payload,
                    )
                    response.raise_for_status()
                    data = response.json()
                    text = str(data["choices"][0]["message"]["content"]).strip() or None

                if parsed or text:
                    break
        except Exception as exc:
            last_error = exc
            logger.warning(
                "AI vision attempt %s failed for %s: %s",
                attempt,
                file_name or Path(path).name,
                exc,
            )
            if attempt < 2:
                time.sleep(0.4)

    if not parsed and text:
        parsed = _extract_json(text)
    if not parsed:
        logger.error(
            "AI vision/local vision failed for %s after retries: %s",
            file_name or Path(path).name,
            last_error,
        )
        return None

    partials: list[dict[str, Any]] = []
    for item in parsed.get("partial_payments") or []:
        if not isinstance(item, dict):
            continue
        amount = _normalize_amount(item.get("amount"))
        if amount is None:
            continue
        partials.append(
            {
                "amount": amount,
                "date": _normalize_date(item.get("date")),
                "reference": str(item.get("reference") or "").strip() or None,
            }
        )

    signatures = parsed.get("signatures") if isinstance(parsed.get("signatures"), dict) else {}
    normalized_signatures: dict[str, dict[str, Any]] = {}
    for role in ("receiver", "driver", "security", "bm", "checker"):
        item = signatures.get(role) if isinstance(signatures.get(role), dict) else {}
        try:
            confidence = max(0.0, min(float(item.get("confidence") or 0.0), 1.0))
        except (TypeError, ValueError):
            confidence = 0.0
        normalized_signatures[role] = {
            "status": _status(item.get("status")),
            "confidence": confidence,
            "page_number": item.get("page_number") if isinstance(item.get("page_number"), int) else None,
        }

    stamp = parsed.get("stamp") if isinstance(parsed.get("stamp"), dict) else {}
    try:
        stamp_confidence = max(0.0, min(float(stamp.get("confidence") or 0.0), 1.0))
    except (TypeError, ValueError):
        stamp_confidence = 0.0

    return {
        "engine": str(parsed.get("engine") or "AI_VISION"),
        "model": model,
        "billing_document": str(parsed.get("billing_document") or "").strip() or None,
        "invoice_date": _normalize_date(parsed.get("invoice_date")),
        "grand_total": _normalize_amount(parsed.get("grand_total")),
        "outstanding_amount": _normalize_amount(parsed.get("outstanding_amount")),
        "spj_number": str(parsed.get("spj_number") or "").strip() or None,
        "delivery_order_number": str(parsed.get("delivery_order_number") or "").strip() or None,
        "receiver_name": None,
        "partial_payments": partials,
        "signatures": normalized_signatures,
        "stamp": {
            "status": _status(stamp.get("status")),
            "text": str(stamp.get("text") or "").strip() or None,
            "confidence": stamp_confidence,
            "page_number": stamp.get("page_number") if isinstance(stamp.get("page_number"), int) else None,
        },
        "notes": [str(item) for item in (parsed.get("notes") or []) if str(item).strip()],
        "ocr_text": str(parsed.get("ocr_text") or "").strip() or None,
    }


def partial_payment_summary(vision: dict[str, Any] | None) -> tuple[Decimal | None, str | None]:
    if not vision:
        return None, None
    rows = vision.get("partial_payments") or []
    unique_rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("amount") is None:
            continue
        key = (
            str(row.get("amount")),
            str(row.get("date") or ""),
            str(row.get("reference") or "").strip().casefold(),
        )
        if key in seen:
            continue
        seen.add(key)
        unique_rows.append(row)

    if unique_rows:
        total = sum(
            (Decimal(str(row["amount"])) for row in unique_rows),
            Decimal("0.00"),
        ).quantize(Decimal("0.01"))
        raw = "; ".join(
            f"{row.get('date') or '-'} | {row.get('amount')} | {row.get('reference') or '-'}"
            for row in unique_rows
        )
        return total, raw or None

    gross = vision.get("grand_total")
    outstanding = vision.get("outstanding_amount")
    if gross is None or outstanding is None:
        return None, None
    gross_value = Decimal(str(gross)).quantize(Decimal("0.01"))
    outstanding_value = Decimal(str(outstanding)).quantize(Decimal("0.01"))
    if gross_value <= 0 or outstanding_value < 0 or outstanding_value > gross_value:
        return None, None
    derived = (gross_value - outstanding_value).quantize(Decimal("0.01"))
    if derived <= 0:
        return None, None
    return derived, (
        f"DERIVED_FROM_GRAND_TOTAL_MINUS_OUTSTANDING | "
        f"Grand Total={gross_value} | Outstanding={outstanding_value}"
    )
