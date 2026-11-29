import re
from datetime import datetime

# Valid Indian GST State/UT codes (01 to 38)
VALID_STATE_CODES = {f"{i:02d}" for i in range(1, 39)}

# Structural verification patterns
PAN_REGEX = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
IFSC_REGEX = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Weighted compliance scoring model (Total = 100 points)
STAGE_WEIGHTS = {
    "Intake & Deduplication": 15,
    "Risk Screening": 20,
    "Tax Verification": 25,
    "Bank Verification": 25,
    "Document Completeness": 15,
}


def normalize_entity_name(name: str) -> str:
    """Standardizes corporate suffixes and punctuation for deterministic entity matching."""
    if not name:
        return ""
    cleaned = name.lower()
    cleaned = re.sub(r"[^a-z0-9\s]", " ", cleaned)
    replacements = {
        "private limited": "pvt ltd",
        "pvt ltd": "pvt ltd",
        "limited": "ltd",
        "llp": "llp",
        "industries": "ind",
        "solutions": "sol",
        "technologies": "tech",
        "enterprises": "ent",
    }
    for full, short in replacements.items():
        cleaned = re.sub(rf"\b{full}\b", short, cleaned)
    return " ".join(cleaned.split())


def names_match(legal_name: str, bank_holder_name: str) -> tuple[bool, float]:
    """Computes token-overlap similarity after stripping standard legal entity suffixes."""
    norm_legal = normalize_entity_name(legal_name)
    norm_bank = normalize_entity_name(bank_holder_name)

    if not norm_legal or not norm_bank:
        return False, 0.0
    if norm_legal == norm_bank:
        return True, 1.0

    suffixes = {"pvt", "ltd", "llp", "co", "inc", "corp", "the", "and"}
    tokens_legal = set(norm_legal.split()) - suffixes
    tokens_bank = set(norm_bank.split()) - suffixes

    if not tokens_legal or not tokens_bank:
        return False, 0.0

    overlap = len(tokens_legal & tokens_bank) / max(len(tokens_legal), len(tokens_bank))
    return overlap >= 0.8, round(overlap, 2)


def generate_vendor_communication(status: str, vendor: dict, checks: list[dict], readiness_score: int) -> str:
    """Drafts an actionable, audit-backed response to the vendor."""
    contact = vendor.get("contact_email", "vendor@example.com")
    name = vendor.get("legal_name", "Vendor")
    vid = vendor.get("vendor_id", "N/A")

    actionable_items = [c for c in checks if c["status"] != "PASS"]
    bullet_lines = "\n".join(f"- [{c['stage']} | {c['category']}] {c['detail']}" for c in actionable_items)

    if status == "APPROVED":
        return (
            f"To: {contact}\n"
            f"Subject: Vendor Onboarding Approved — {name} ({vid})\n\n"
            f"Dear {name} Team,\n\n"
            f"Your vendor onboarding packet ({vid}) has cleared all compliance, tax, and banking controls "
            f"(Readiness Score: {readiness_score}/100). Your profile is now active in our procurement master "
            f"for Purchase Order issuance and invoice settlement.\n\n"
            f"Regards,\nVendor Operations & Procurement Controls"
        )

    if status == "PENDING":
        return (
            f"To: {contact}\n"
            f"Subject: Action Required: Complete Vendor Onboarding Packet — {name} ({vid})\n\n"
            f"Dear {name} Team,\n\n"
            f"We completed an initial compliance review of your submission ({vid}) [Readiness Score: {readiness_score}/100]. "
            f"Before we can activate your vendor code, please resolve the following item(s):\n\n"
            f"{bullet_lines}\n\n"
            f"Please reply with the requested documents or clarifications so we can finalize activation.\n\n"
            f"Regards,\nVendor Operations & Procurement Controls"
        )

    return (
        f"To: {contact}\n"
        f"Subject: Vendor Onboarding Rejected — Compliance Control Exception ({vid})\n\n"
        f"Dear {name} Team,\n\n"
        f"We are unable to onboard your vendor profile ({vid}) [Readiness Score: {readiness_score}/100] "
        f"due to the following critical verification failure(s):\n\n"
        f"{bullet_lines}\n\n"
        f"For payment fraud prevention and statutory tax compliance, beneficiary banking details and tax IDs "
        f"must match your registered legal entity. Please submit a corrected packet if this was entered in error.\n\n"
        f"Regards,\nVendor Operations & Procurement Controls"
    )


def evaluate_vendor(payload: dict, seen_ids: set[str] | None = None, seen_gstins: set[str] | None = None) -> dict:
    """
    Executes multi-stage vendor onboarding verification with weighted readiness scoring.
    Outputs decision ('APPROVED' | 'PENDING' | 'REJECTED'), score breakdown, audit trail, and vendor email.
    """
    seen_ids = seen_ids or set()
    seen_gstins = seen_gstins or set()

    checks = []
    hard_reject_reasons = []
    pending_reasons = []

    vendor_id = str(payload.get("vendor_id", "")).strip()
    legal_name = str(payload.get("legal_name", "")).strip()
    contact_email = str(payload.get("contact_email", "")).strip()
    country = str(payload.get("country", "IN")).strip().upper()
    pan = str(payload.get("pan", "")).strip().upper()
    gstin = str(payload.get("gstin", "")).strip().upper()
    bank_holder = str(payload.get("bank_account_holder", "")).strip()
    account_num = str(payload.get("bank_account_number", "")).strip()
    ifsc = str(payload.get("ifsc_code", "")).strip().upper()
    docs = payload.get("documents") or {}
    watchlist_flag = bool(payload.get("watchlist_flag", False))

    # Stage 1: Intake & Deduplication (15 pts)
    stage_1_score = 15
    if not legal_name or not vendor_id:
        msg = "Missing mandatory vendor identifier (vendor_id) or legal entity name."
        checks.append({"stage": "Intake & Deduplication", "category": "Mandatory Fields", "status": "FAIL", "detail": msg})
        hard_reject_reasons.append(msg)
        stage_1_score = 0
    else:
        checks.append({"stage": "Intake & Deduplication", "category": "Mandatory Fields", "status": "PASS", "detail": f"Vendor ID '{vendor_id}' and legal name '{legal_name}' verified."})

    if contact_email and not EMAIL_REGEX.match(contact_email):
        msg = f"Contact email '{contact_email}' has invalid syntax; requires valid AP contact."
        checks.append({"stage": "Intake & Deduplication", "category": "Contact Email", "status": "WARN", "detail": msg})
        pending_reasons.append(msg)
        stage_1_score = max(0, stage_1_score - 5)

    is_dup_id = bool(vendor_id and vendor_id in seen_ids)
    is_dup_gst = bool(gstin and gstin != "NA" and gstin in seen_gstins)
    if is_dup_id or is_dup_gst:
        dup_bits = []
        if is_dup_id:
            dup_bits.append(f"Vendor ID '{vendor_id}'")
        if is_dup_gst:
            dup_bits.append(f"GSTIN '{gstin}'")
        msg = f"Duplicate record detected for {' and '.join(dup_bits)}; held to prevent duplicate master entry."
        checks.append({"stage": "Intake & Deduplication", "category": "Deduplication Guard", "status": "WARN", "detail": msg})
        pending_reasons.append(msg)
        stage_1_score = max(0, stage_1_score - 10)
    else:
        checks.append({"stage": "Intake & Deduplication", "category": "Deduplication Guard", "status": "PASS", "detail": "No prior duplicate Vendor ID or GSTIN found."})

    # Stage 2: Risk & Watchlist Screening (20 pts)
    stage_2_score = 20
    if watchlist_flag:
        msg = "Entity triggered a positive match on sanctions / internal risk watchlist."
        checks.append({"stage": "Risk Screening", "category": "Sanctions & Risk", "status": "FAIL", "detail": msg})
        hard_reject_reasons.append(msg)
        stage_2_score = 0
    else:
        checks.append({"stage": "Risk Screening", "category": "Sanctions & Risk", "status": "PASS", "detail": "Cleared sanctions and internal risk screening."})

    # Stage 3: Statutory Tax Verification (25 pts)
    stage_3_score = 25
    if country != "IN":
        msg = f"Cross-border vendor ('{country}'): routed to manual international tax & W-8/KYC queue."
        checks.append({"stage": "Tax Verification", "category": "Jurisdiction Routing", "status": "WARN", "detail": msg})
        pending_reasons.append(msg)
        stage_3_score = 12
    else:
        pan_valid = bool(PAN_REGEX.match(pan))
        if not pan_valid:
            msg = f"Malformed PAN '{pan}' (expected 5 letters + 4 digits + 1 letter, e.g., AABCA4175E)."
            checks.append({"stage": "Tax Verification", "category": "PAN Structure", "status": "FAIL", "detail": msg})
            hard_reject_reasons.append(msg)
            stage_3_score -= 10
        else:
            checks.append({"stage": "Tax Verification", "category": "PAN Structure", "status": "PASS", "detail": f"PAN {pan} structure verified."})

        gstin_valid = bool(GSTIN_REGEX.match(gstin))
        state_code = gstin[:2] if len(gstin) >= 2 else ""
        if not gstin_valid or state_code not in VALID_STATE_CODES:
            msg = f"Invalid GSTIN '{gstin}' for jurisdiction IN (requires 15-char format with state code 01–38)."
            checks.append({"stage": "Tax Verification", "category": "GSTIN Structure", "status": "FAIL", "detail": msg})
            hard_reject_reasons.append(msg)
            stage_3_score -= 10
        else:
            checks.append({"stage": "Tax Verification", "category": "GSTIN Structure", "status": "PASS", "detail": f"GSTIN {gstin} structure & state code ({state_code}) verified."})

        if pan_valid and gstin_valid:
            embedded_pan = gstin[2:12]
            if embedded_pan != pan:
                msg = f"Cross-field tax mismatch: PAN embedded in GSTIN ({embedded_pan}) != submitted PAN ({pan})."
                checks.append({"stage": "Tax Verification", "category": "PAN–GSTIN Cross-Link", "status": "FAIL", "detail": msg})
                hard_reject_reasons.append(msg)
                stage_3_score = max(0, stage_3_score - 15)
            else:
                checks.append({"stage": "Tax Verification", "category": "PAN–GSTIN Cross-Link", "status": "PASS", "detail": "Embedded GSTIN PAN matches submitted PAN."})

    # Stage 4: Banking & Beneficiary Control (25 pts)
    stage_4_score = 25
    name_ok, similarity = names_match(legal_name, bank_holder)
    if not name_ok:
        msg = f"Beneficiary mismatch: Bank holder ('{bank_holder}') != legal entity ('{legal_name}') [similarity: {similarity}]."
        checks.append({"stage": "Bank Verification", "category": "Beneficiary Match", "status": "FAIL", "detail": msg})
        hard_reject_reasons.append(msg)
        stage_4_score -= 15
    else:
        checks.append({"stage": "Bank Verification", "category": "Beneficiary Match", "status": "PASS", "detail": f"Beneficiary matches legal entity (similarity: {similarity})."})

    if country == "IN":
        if not IFSC_REGEX.match(ifsc) or not (9 <= len(account_num) <= 18 and account_num.isdigit()):
            msg = f"Invalid domestic bank coordinates (IFSC: '{ifsc}', Account digits: {len(account_num)})."
            checks.append({"stage": "Bank Verification", "category": "Account & IFSC", "status": "FAIL", "detail": msg})
            hard_reject_reasons.append(msg)
            stage_4_score = max(0, stage_4_score - 10)
        else:
            checks.append({"stage": "Bank Verification", "category": "Account & IFSC", "status": "PASS", "detail": f"IFSC {ifsc} and account number length verified."})
    else:
        if not account_num.strip() or not ifsc.strip():
            msg = "Missing IBAN/account number or SWIFT/BIC routing code."
            checks.append({"stage": "Bank Verification", "category": "SWIFT / IBAN", "status": "WARN", "detail": msg})
            pending_reasons.append(msg)
            stage_4_score = max(0, stage_4_score - 10)
        else:
            checks.append({"stage": "Bank Verification", "category": "SWIFT / IBAN", "status": "PASS", "detail": "International IBAN and SWIFT/BIC provided for treasury verification."})

    # Stage 5: Document Completeness (15 pts)
    required_docs = {
        "gst_certificate": "GST Registration Certificate",
        "cancelled_cheque": "Cancelled Cheque / Bank Mandate Letter",
        "incorporation_cert": "Certificate of Incorporation / Business Proof",
    }
    missing_docs = [label for key, label in required_docs.items() if not bool(docs.get(key, False))]
    stage_5_score = 15 - (5 * len(missing_docs))
    if missing_docs:
        msg = f"Missing mandatory attachment(s): {', '.join(missing_docs)}."
        checks.append({"stage": "Document Completeness", "category": "Compliance Packet", "status": "WARN", "detail": msg})
        pending_reasons.append(msg)
    else:
        checks.append({"stage": "Document Completeness", "category": "Compliance Packet", "status": "PASS", "detail": "All 3 statutory attachments verified."})

    stage_scores = {
        "Intake & Deduplication": max(0, stage_1_score),
        "Risk Screening": max(0, stage_2_score),
        "Tax Verification": max(0, stage_3_score),
        "Bank Verification": max(0, stage_4_score),
        "Document Completeness": max(0, stage_5_score),
    }
    readiness_score = sum(stage_scores.values())

    # Final Decision Logic
    if hard_reject_reasons:
        final_status = "REJECTED"
        summary_reason = " | ".join(hard_reject_reasons)
    elif pending_reasons:
        final_status = "PENDING"
        summary_reason = " | ".join(pending_reasons)
    else:
        final_status = "APPROVED"
        summary_reason = "All identity, tax, banking, and compliance controls passed."

    email_draft = generate_vendor_communication(final_status, payload, checks, readiness_score)

    return {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "vendor_id": vendor_id or "N/A",
        "legal_name": legal_name or "N/A",
        "country": country,
        "decision": final_status,
        "readiness_score": readiness_score,
        "stage_scores": stage_scores,
        "summary_reason": summary_reason,
        "checks": checks,
        "email_draft": email_draft,
    }


SAMPLE_SCENARIOS = {
    "Happy Path — Verified Industrial Supplier (APPROVED)": {
        "vendor_id": "VND-201",
        "legal_name": "Apex Precision Components Private Limited",
        "contact_email": "finance@apexprecision.in",
        "country": "IN",
        "pan": "AABCA4175E",
        "gstin": "06AABCA4175E1Z5",
        "bank_account_holder": "Apex Precision Components Pvt. Ltd.",
        "bank_account_number": "50200048192011",
        "ifsc_code": "HDFC0001234",
        "documents": {
            "gst_certificate": True,
            "cancelled_cheque": True,
            "incorporation_cert": True,
        },
        "watchlist_flag": False,
    },
    "Edge Case 1 — Beneficiary Bank Name Mismatch (REJECTED)": {
        "vendor_id": "VND-202",
        "legal_name": "Kaveri Industrial Logistics Pvt. Ltd.",
        "contact_email": "accounts@kaverilogistics.in",
        "country": "IN",
        "pan": "AAECK8821M",
        "gstin": "29AAECK8821M1Z2",
        "bank_account_holder": "Ramesh Kumar Enterprises",
        "bank_account_number": "309182736455",
        "ifsc_code": "SBIN0004512",
        "documents": {
            "gst_certificate": True,
            "cancelled_cheque": True,
            "incorporation_cert": True,
        },
        "watchlist_flag": False,
    },
    "Edge Case 2 — PAN & GSTIN Cross-Mismatch + Bad Structure (REJECTED)": {
        "vendor_id": "VND-203",
        "legal_name": "NorthStar Packaging Solutions LLP",
        "contact_email": "onboarding@northstarpack.in",
        "country": "IN",
        "pan": "AABCN9012D",
        "gstin": "07ZZZZZ9999Z1Z9",
        "bank_account_holder": "NorthStar Packaging Solutions LLP",
        "bank_account_number": "918273645012",
        "ifsc_code": "ICIC0000891",
        "documents": {
            "gst_certificate": True,
            "cancelled_cheque": True,
            "incorporation_cert": True,
        },
        "watchlist_flag": False,
    },
    "Edge Case 3 — Incomplete Compliance Packet (PENDING)": {
        "vendor_id": "VND-204",
        "legal_name": "Shivalik Polymer Works Pvt. Ltd.",
        "contact_email": "compliance@shivalikpolymers.in",
        "country": "IN",
        "pan": "AAECS5540K",
        "gstin": "03AAECS5540K1Z8",
        "bank_account_holder": "Shivalik Polymer Works Pvt. Ltd.",
        "bank_account_number": "004192837465",
        "ifsc_code": "UTIB0000314",
        "documents": {
            "gst_certificate": True,
            "cancelled_cheque": False,
            "incorporation_cert": False,
        },
        "watchlist_flag": False,
    },
    "Edge Case 4 — Cross-Border / Non-IN Vendor Routing (PENDING)": {
        "vendor_id": "VND-205",
        "legal_name": "Bavaria Automation GmbH",
        "contact_email": "ap@bavaria-automation.de",
        "country": "DE",
        "pan": "NA",
        "gstin": "NA",
        "bank_account_holder": "Bavaria Automation GmbH",
        "bank_account_number": "DE89370400440532013000",
        "ifsc_code": "COBADEFFXXX",
        "documents": {
            "gst_certificate": True,
            "cancelled_cheque": True,
            "incorporation_cert": True,
        },
        "watchlist_flag": False,
    },
}