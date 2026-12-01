import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Iterator

VALID_STATE_CODES = {f"{i:02d}" for i in range(1, 39)}

PAN_REGEX = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
IFSC_REGEX = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

POLICY_STAGES = [
    {
        "stage": "1. Intake & Deduplication",
        "rule": "Checks mandatory ID and legal name, email syntax, active duplicates (ignoring prior REJECTED runs), and PENDING resubmissions.",
    },
    {
        "stage": "2. Sanctions & Risk Flag",
        "rule": "Checks the intake Watchlist / Sanctions Hit flag.",
    },
    {
        "stage": "3. Statutory Tax Verification",
        "rule": "For IN vendors, checks PAN format, GSTIN format/state code, and PAN embedded inside GSTIN. Non-IN vendors go to manual review.",
    },
    {
        "stage": "4. Banking & Beneficiary Control",
        "rule": "Checks beneficiary match against legal entity plus IFSC/account (IN) or IBAN/SWIFT (international).",
    },
    {
        "stage": "5. Document Completeness",
        "rule": "Checks required onboarding attachments.",
    },
]

DECISION_POLICY_TABLE = [
    {
        "Outcome": "APPROVED",
        "Trigger Rule": "All required checks across Stages 1–5 pass.",
        "System Action": "Mark ready for vendor master onboarding and draft approval email.",
    },
    {
        "Outcome": "PENDING",
        "Trigger Rule": "Missing documents, active duplicate, possible beneficiary review, or cross-border KYC review.",
        "System Action": "Hold onboarding and draft a clear follow-up request.",
    },
    {
        "Outcome": "REJECTED",
        "Trigger Rule": "Missing mandatory fields, watchlist flag checked, invalid PAN/GSTIN/bank format, PAN–GSTIN mismatch, or beneficiary mismatch.",
        "System Action": "Block onboarding and draft a rejection notice.",
    },
]

ASSUMPTIONS_AND_LIMITATIONS = [
    "Runs on synthetic/uploaded records and saves audit history to runs_history.json with CSV export.",
    "Validates identifier formatting and cross-field consistency locally without live government or bank APIs.",
    "Human reviewers approve final master-vendor creation and payment release.",
]


def normalize_entity_name(name: str) -> str:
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


def _gemini_polish_email(
    status: str,
    actionable_items: list[dict],
    fallback_email: str,
    api_key: str | None = None,
) -> tuple[str, bool]:
    key = (api_key or os.getenv("GEMINI_API_KEY") or "").strip()
    if not key:
        return fallback_email, False

    payload = {
        "contents": [
            {
                "parts": [
                    {
                        "text": (
                            "Rewrite the draft vendor onboarding email below to be clear, polite, and concise. "
                            "Keep exact Vendor ID, legal entity name, email, and compliance facts.\n\n"
                            f"Status: {status}\nFindings: {json.dumps(actionable_items, default=str)}\n\nDraft:\n{fallback_email}"
                        )
                    }
                ]
            }
        ],
        "generationConfig": {"temperature": 0.2},
    }

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-2.5-flash:generateContent?key={key}"
    )
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            candidates = data.get("candidates") or []
            parts = ((candidates[0].get("content") or {}).get("parts")) or []
            text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
            if text:
                return text, True
            return fallback_email, False
    except Exception:
        return fallback_email, False


def generate_vendor_communication(
    status: str,
    vendor: dict,
    checks: list[dict],
    api_key: str | None = None,
) -> tuple[str, bool]:
    contact = vendor.get("contact_email", "vendor@example.com")
    name = vendor.get("legal_name", "Vendor")
    vid = vendor.get("vendor_id", "N/A")

    actionable_items = [c for c in checks if c["status"] != "PASS"]
    bullet_lines = "\n".join(f"- [{c['stage']} | {c['category']}] {c['detail']}" for c in actionable_items)

    if status == "APPROVED":
        base_msg = (
            f"To: {contact}\n"
            f"Subject: Vendor Onboarding Approved — {name} ({vid})\n\n"
            f"Dear {name} Team,\n\n"
            f"Your vendor onboarding packet ({vid}) passed all compliance, tax, and banking checks. "
            f"You are cleared for vendor master setup and PO/invoice processing.\n\n"
            f"Regards,\nVendor Operations & Procurement Controls"
        )
    elif status == "PENDING":
        base_msg = (
            f"To: {contact}\n"
            f"Subject: Action Required: Complete Vendor Packet — {name} ({vid})\n\n"
            f"Dear {name} Team,\n\n"
            f"Please resolve the following item(s) for submission ({vid}):\n\n"
            f"{bullet_lines}\n\n"
            f"Regards,\nVendor Operations & Procurement Controls"
        )
    else:
        base_msg = (
            f"To: {contact}\n"
            f"Subject: Vendor Onboarding Rejected — {name} ({vid})\n\n"
            f"Dear {name} Team,\n\n"
            f"We cannot approve submission ({vid}) due to:\n\n"
            f"{bullet_lines}\n\n"
            f"Regards,\nVendor Operations & Procurement Controls"
        )

    return _gemini_polish_email(status, actionable_items, base_msg, api_key=api_key)


BIC_REGEX = re.compile(r"^[A-Z]{4}[A-Z]{2}[A-Z0-9]{2}([A-Z0-9]{3})?$")

PAN_TYPES = {
    "C": "Company", "F": "Firm / LLP", "P": "Individual", "H": "HUF", "A": "AOP",
    "T": "Trust", "B": "BOI", "L": "Local authority", "J": "Artificial juridical person", "G": "Government",
}


def expected_pan_type(legal_name: str) -> str | None:
    tokens = set(normalize_entity_name(legal_name).split())
    if "llp" in tokens:
        return "F"
    if "pvt" in tokens or "ltd" in tokens:
        return "C"
    return None


_ENTITY_SUFFIXES = {"pvt", "ltd", "llp", "co", "inc", "corp", "the", "and"}
_CORPORATE_MARKERS = {"pvt", "ltd", "llp", "inc", "corp"}


def _core_tokens(name: str) -> set[str]:
    return set(normalize_entity_name(name).split()) - _ENTITY_SUFFIXES


def beneficiary_assessment(legal_name: str, bank_holder: str, pan_type: str | None = None) -> tuple[str, float, str]:
    ok, sim = names_match(legal_name, bank_holder)
    if ok:
        return "PASS", sim, "Beneficiary matches legal entity."

    tl, tb = _core_tokens(legal_name), _core_tokens(bank_holder)
    if not tl or not tb:
        return "FAIL", sim, "Bank holder or legal name is empty."

    smaller, larger = (tl, tb) if len(tl) <= len(tb) else (tb, tl)
    proper_subset = smaller < larger and len(smaller) >= 2

    if 0.6 <= sim < 0.8 or (proper_subset and sim >= 0.5):
        return "REVIEW", sim, "Names are similar; verify trading name or spelling."

    legal_tokens = set(normalize_entity_name(legal_name).split())
    if pan_type == "P" and not (legal_tokens & _CORPORATE_MARKERS):
        return "REVIEW", sim, "Individual PAN without corporate suffix; verify proprietorship."

    return "FAIL", sim, "Bank account holder does not match legal entity."


def _active_prior_records(prior_runs: list[dict] | None) -> list[dict]:
    if not prior_runs:
        return []
    approved: dict[str, dict] = {}
    pending: dict[str, dict] = {}
    for r in prior_runs:
        if not isinstance(r, dict):
            continue
        dec = str(r.get("decision", "")).strip().upper()
        key = str(r.get("vendor_id", "")).strip() or f"gstin:{str(r.get('gstin', '')).strip().upper()}"
        if dec == "APPROVED":
            approved.setdefault(key, r)
        elif dec == "PENDING":
            pending.setdefault(key, r)
    return list(approved.values()) + [p for k, p in pending.items() if k not in approved]


def stream_vendor_evaluation(
    payload: dict,
    seen_ids: set[str] | None = None,
    seen_gstins: set[str] | None = None,
    prior_runs: list[dict] | None = None,
    gemini_api_key: str | None = None,
) -> Iterator[dict]:
    checks: list[dict] = []
    hard_reject_reasons: list[str] = []
    pending_reasons: list[str] = []

    vendor_id = str(payload.get("vendor_id", "")).strip()
    legal_name = str(payload.get("legal_name", "")).strip()
    contact_email = str(payload.get("contact_email", "")).strip()
    country = str(payload.get("country", "IN")).strip().upper() or "IN"
    pan = str(payload.get("pan", "")).strip().upper()
    gstin = str(payload.get("gstin", "")).strip().upper()
    bank_holder = str(payload.get("bank_account_holder", "")).strip()
    account_num = str(payload.get("bank_account_number", "")).strip()
    ifsc = str(payload.get("ifsc_code", "")).strip().upper()
    docs = payload.get("documents") or {}
    wl_raw = payload.get("watchlist_flag", False)
    watchlist_flag = wl_raw.strip().lower() in {"true", "1", "yes", "y"} if isinstance(wl_raw, str) else bool(wl_raw)

    active_records = _active_prior_records(prior_runs)
    resubmission_of: str | None = None
    prior_hold_reason = ""

    # Stage 1: Intake & Deduplication
    s1_checks: list[dict] = []
    if not legal_name or not vendor_id:
        msg = "Missing mandatory Vendor ID or Legal Entity Name."
        s1_checks.append({"stage": "Intake & Deduplication", "category": "Mandatory Fields", "status": "FAIL", "detail": msg})
        hard_reject_reasons.append(msg)
    else:
        s1_checks.append({
            "stage": "Intake & Deduplication",
            "category": "Mandatory Fields",
            "status": "PASS",
            "detail": f"Vendor ID '{vendor_id}' and legal name '{legal_name}' verified.",
        })

    if contact_email and not EMAIL_REGEX.match(contact_email):
        msg = f"Contact email '{contact_email}' has invalid format."
        s1_checks.append({"stage": "Intake & Deduplication", "category": "Contact Email", "status": "WARN", "detail": msg})
        pending_reasons.append(msg)

    same_id = [r for r in active_records if vendor_id and str(r.get("vendor_id", "")).strip() == vendor_id]
    approved_match = next((r for r in same_id if str(r.get("decision", "")).upper() == "APPROVED"), None)
    pending_match = next((r for r in same_id if str(r.get("decision", "")).upper() == "PENDING"), None)

    if approved_match:
        msg = f"Vendor ID '{vendor_id}' is already APPROVED; held to prevent duplicate master entry."
        s1_checks.append({"stage": "Intake & Deduplication", "category": "Deduplication Guard", "status": "WARN", "detail": msg})
        pending_reasons.append(msg)
    elif pending_match:
        resubmission_of = str(pending_match.get("timestamp", ""))
        prior_hold_reason = str(pending_match.get("summary_reason", "")).strip()
        s1_checks.append({
            "stage": "Intake & Deduplication",
            "category": "Resubmission",
            "status": "PASS",
            "detail": f"Resubmission of PENDING case ({resubmission_of or 'earlier run'}); re-evaluated.",
        })
    else:
        s1_checks.append({
            "stage": "Intake & Deduplication",
            "category": "Deduplication Guard",
            "status": "PASS",
            "detail": "No active duplicate Vendor ID found.",
        })

    checks.extend(s1_checks)
    yield {"done": False, "stage_index": 1, "stage_name": "Intake & Deduplication", "stage_checks": s1_checks}

    # Stage 2: Sanctions & Risk Flag
    s2_checks: list[dict] = []
    if watchlist_flag:
        msg = "Entity flagged on watchlist / sanctions list."
        s2_checks.append({"stage": "Risk Screening", "category": "Watchlist Flag", "status": "FAIL", "detail": msg})
        hard_reject_reasons.append(msg)
    else:
        s2_checks.append({
            "stage": "Risk Screening",
            "category": "Watchlist Flag",
            "status": "PASS",
            "detail": "No watchlist or sanctions flag raised.",
        })

    checks.extend(s2_checks)
    yield {"done": False, "stage_index": 2, "stage_name": "Risk Screening", "stage_checks": s2_checks}

    # Stage 3: Statutory Tax Verification
    s3_checks: list[dict] = []
    pan_type: str | None = None
    if country != "IN":
        msg = f"Cross-border vendor ('{country}'): routed to manual international KYC/tax review."
        s3_checks.append({"stage": "Tax Verification", "category": "Jurisdiction Routing", "status": "WARN", "detail": msg})
        pending_reasons.append(msg)
    else:
        pan_valid = bool(PAN_REGEX.match(pan))
        if not pan_valid:
            msg = f"Invalid PAN '{pan}'."
            s3_checks.append({"stage": "Tax Verification", "category": "PAN Structure", "status": "FAIL", "detail": msg})
            hard_reject_reasons.append(msg)
        else:
            pan_type = pan[3]
            s3_checks.append({"stage": "Tax Verification", "category": "PAN Structure", "status": "PASS", "detail": f"PAN {pan} format verified."})

        gstin_valid = bool(GSTIN_REGEX.match(gstin))
        state_code = gstin[:2] if len(gstin) >= 2 else ""
        if not gstin_valid or state_code not in VALID_STATE_CODES:
            msg = f"Invalid GSTIN '{gstin}' for IN."
            s3_checks.append({"stage": "Tax Verification", "category": "GSTIN Structure", "status": "FAIL", "detail": msg})
            hard_reject_reasons.append(msg)
        else:
            s3_checks.append({
                "stage": "Tax Verification",
                "category": "GSTIN Structure",
                "status": "PASS",
                "detail": f"GSTIN {gstin} format and state code ({state_code}) verified.",
            })

        if pan_valid and gstin_valid:
            embedded_pan = gstin[2:12]
            if embedded_pan != pan:
                msg = f"PAN mismatch: GSTIN embeds '{embedded_pan}', submitted PAN is '{pan}'."
                s3_checks.append({"stage": "Tax Verification", "category": "PAN–GSTIN Cross-Link", "status": "FAIL", "detail": msg})
                hard_reject_reasons.append(msg)
            else:
                s3_checks.append({
                    "stage": "Tax Verification",
                    "category": "PAN–GSTIN Cross-Link",
                    "status": "PASS",
                    "detail": "Embedded GSTIN PAN matches submitted PAN.",
                })

    checks.extend(s3_checks)
    yield {"done": False, "stage_index": 3, "stage_name": "Tax Verification", "stage_checks": s3_checks}

    # Stage 4: Banking & Beneficiary Control
    s4_checks: list[dict] = []
    tier, similarity, tier_note = beneficiary_assessment(legal_name, bank_holder, pan_type)
    if tier == "PASS":
        s4_checks.append({
            "stage": "Bank Verification",
            "category": "Beneficiary Match",
            "status": "PASS",
            "detail": f"Beneficiary matches legal entity (similarity: {similarity}).",
        })
    elif tier == "REVIEW":
        msg = f"Beneficiary review needed: '{bank_holder}' vs '{legal_name}' ({tier_note})."
        s4_checks.append({"stage": "Bank Verification", "category": "Beneficiary Match", "status": "WARN", "detail": msg})
        pending_reasons.append(msg)
    else:
        msg = f"Beneficiary mismatch: '{bank_holder}' does not match '{legal_name}'."
        s4_checks.append({"stage": "Bank Verification", "category": "Beneficiary Match", "status": "FAIL", "detail": msg})
        hard_reject_reasons.append(msg)

    if country == "IN":
        if not IFSC_REGEX.match(ifsc) or not (9 <= len(account_num) <= 18 and account_num.isdigit()):
            msg = f"Invalid domestic bank details (IFSC: '{ifsc}', Account digits: {len(account_num)})."
            s4_checks.append({"stage": "Bank Verification", "category": "Account & IFSC", "status": "FAIL", "detail": msg})
            hard_reject_reasons.append(msg)
        else:
            s4_checks.append({
                "stage": "Bank Verification",
                "category": "Account & IFSC",
                "status": "PASS",
                "detail": f"IFSC {ifsc} and account number verified.",
            })
    else:
        if not account_num or not ifsc:
            msg = "Missing IBAN/account number or SWIFT/BIC code."
            s4_checks.append({"stage": "Bank Verification", "category": "SWIFT / IBAN", "status": "WARN", "detail": msg})
            pending_reasons.append(msg)
        elif not BIC_REGEX.match(ifsc):
            msg = f"Invalid SWIFT/BIC '{ifsc}'."
            s4_checks.append({"stage": "Bank Verification", "category": "SWIFT / BIC", "status": "FAIL", "detail": msg})
            hard_reject_reasons.append(msg)
        else:
            s4_checks.append({"stage": "Bank Verification", "category": "SWIFT / IBAN", "status": "PASS", "detail": f"International bank details ({ifsc}) verified."})

    checks.extend(s4_checks)
    yield {"done": False, "stage_index": 4, "stage_name": "Bank Verification", "stage_checks": s4_checks}

    # Stage 5: Document Completeness
    s5_checks: list[dict] = []
    required_docs = {
        "gst_certificate": "GST / Tax Certificate",
        "cancelled_cheque": "Cancelled Cheque / Bank Proof",
        "incorporation_cert": "Certificate of Incorporation",
    }
    missing_docs = [label for key, label in required_docs.items() if not bool(docs.get(key, False))]
    if missing_docs:
        msg = f"Missing attachment(s): {', '.join(missing_docs)}."
        s5_checks.append({"stage": "Document Completeness", "category": "Compliance Packet", "status": "WARN", "detail": msg})
        pending_reasons.append(msg)
    else:
        s5_checks.append({
            "stage": "Document Completeness",
            "category": "Compliance Packet",
            "status": "PASS",
            "detail": "All 3 required attachments verified.",
        })

    checks.extend(s5_checks)
    yield {"done": False, "stage_index": 5, "stage_name": "Document Completeness", "stage_checks": s5_checks}

    if hard_reject_reasons:
        final_status = "REJECTED"
        summary_reason = " | ".join(hard_reject_reasons)
    elif pending_reasons:
        final_status = "PENDING"
        summary_reason = " | ".join(pending_reasons)
    else:
        final_status = "APPROVED"
        summary_reason = "All 5 compliance, tax, and banking checks passed."

    email_draft, ai_polished = generate_vendor_communication(final_status, payload, checks, api_key=gemini_api_key)

    result = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "vendor_id": vendor_id or "N/A",
        "legal_name": legal_name or "N/A",
        "country": country,
        "gstin": gstin,
        "decision": final_status,
        "summary_reason": summary_reason,
        "checks": checks,
        "email_draft": email_draft,
        "ai_polished": ai_polished,
        "resubmission_of": resubmission_of,
    }

    yield {"done": True, "result": result}


def evaluate_vendor(
    payload: dict,
    seen_ids: set[str] | None = None,
    seen_gstins: set[str] | None = None,
    prior_runs: list[dict] | None = None,
    gemini_api_key: str | None = None,
) -> dict:
    final_result: dict = {}
    for step in stream_vendor_evaluation(
        payload,
        seen_ids=seen_ids,
        seen_gstins=seen_gstins,
        prior_runs=prior_runs,
        gemini_api_key=gemini_api_key,
    ):
        if step.get("done"):
            final_result = step["result"]
    return final_result
