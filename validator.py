import io
import json
import os
import re
from pathlib import Path

import pandas as pd
import streamlit as st

from validator import (
    ASSUMPTIONS_AND_LIMITATIONS,
    DECISION_POLICY_TABLE,
    POLICY_STAGES,
    stream_vendor_evaluation,
)

st.set_page_config(
    page_title="VendorGate | Vendor Onboarding",
    page_icon="🛡️",
    layout="wide",
)

st.markdown(
    """
    <style>
    .block-container { padding-top: 1.35rem; padding-bottom: 2.2rem; }
    .vg-header {
        background: #0f172a;
        color: #f8fafc;
        padding: 1.15rem 1.45rem;
        border-radius: 10px;
        border-left: 4px solid #38bdf8;
        margin-bottom: 1rem;
    }
    .vg-header h2 { margin: 0; font-size: 1.5rem; font-weight: 700; }
    .vg-header p { margin: 0.25rem 0 0 0; color: #cbd5e1; font-size: 0.9rem; }
    </style>
    """,
    unsafe_allow_html=True,
)

DEFAULT_BASE_DATA = {
    "vendor_id": "",
    "legal_name": "",
    "contact_email": "",
    "country": "IN",
    "pan": "",
    "gstin": "",
    "bank_account_holder": "",
    "bank_account_number": "",
    "ifsc_code": "",
    "documents": {
        "gst_certificate": False,
        "cancelled_cheque": False,
        "incorporation_cert": False,
    },
    "watchlist_flag": False,
}

APP_DIR = Path(__file__).resolve().parent
HISTORY_JSON_FILE = APP_DIR / "runs_history.json"
LEGACY_CSV_FILE = APP_DIR / "runs_log.csv"


def get_gemini_api_key() -> str:
    env_key = os.getenv("GEMINI_API_KEY", "").strip()
    if env_key:
        return env_key
    try:
        secret_val = st.secrets.get("GEMINI_API_KEY", "")
        return str(secret_val).strip()
    except Exception:
        return ""


def _format_history_rows(history: list[dict]) -> list[dict]:
    return [
        {
            "timestamp": r.get("timestamp", ""),
            "vendor_id": r.get("vendor_id", ""),
            "legal_name": r.get("legal_name", ""),
            "country": r.get("country", "IN"),
            "gstin": r.get("gstin", ""),
            "decision": r.get("decision", ""),
            "summary_reason": r.get("summary_reason", ""),
        }
        for r in history
    ]


def _load_history_from_disk() -> list[dict]:
    if HISTORY_JSON_FILE.exists():
        try:
            data = json.loads(HISTORY_JSON_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [item for item in data if isinstance(item, dict)]
        except Exception:
            pass
    return []


if "run_history" not in st.session_state:
    st.session_state.run_history = _load_history_from_disk()


def persist_history():
    if st.session_state.run_history:
        HISTORY_JSON_FILE.write_text(
            json.dumps(st.session_state.run_history, indent=2, default=str),
            encoding="utf-8",
        )
        pd.DataFrame(_format_history_rows(st.session_state.run_history)).to_csv(LEGACY_CSV_FILE, index=False)
    else:
        if HISTORY_JSON_FILE.exists():
            HISTORY_JSON_FILE.unlink()
        if LEGACY_CSV_FILE.exists():
            LEGACY_CSV_FILE.unlink()


def _to_bool(val) -> bool:
    if isinstance(val, bool):
        return val
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return False
    return str(val).strip().lower() in {"true", "1", "1.0", "yes", "y", "attached", "present"}


def _clean_str(val, default: str = "") -> str:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return default
    s = str(val).strip()
    return default if s.lower() == "nan" else s


def normalize_payload(raw: dict, fallback: dict) -> dict:
    norm_raw = {str(k).strip().lower().replace(" ", "_"): v for k, v in raw.items()}
    docs_raw = norm_raw.get("documents") if isinstance(norm_raw.get("documents"), dict) else {}

    merged_docs = {
        "gst_certificate": _to_bool(
            docs_raw.get("gst_certificate", norm_raw.get("gst_certificate", fallback["documents"]["gst_certificate"]))
        ),
        "cancelled_cheque": _to_bool(
            docs_raw.get("cancelled_cheque", norm_raw.get("cancelled_cheque", fallback["documents"]["cancelled_cheque"]))
        ),
        "incorporation_cert": _to_bool(
            docs_raw.get("incorporation_cert", norm_raw.get("incorporation_cert", fallback["documents"]["incorporation_cert"]))
        ),
    }
    return {
        "vendor_id": _clean_str(norm_raw.get("vendor_id"), fallback["vendor_id"]),
        "legal_name": _clean_str(norm_raw.get("legal_name"), fallback["legal_name"]),
        "contact_email": _clean_str(norm_raw.get("contact_email"), fallback["contact_email"]),
        "country": (_clean_str(norm_raw.get("country"), fallback["country"]) or "IN").upper(),
        "pan": _clean_str(norm_raw.get("pan"), fallback["pan"]).upper(),
        "gstin": _clean_str(norm_raw.get("gstin"), fallback["gstin"]).upper(),
        "bank_account_holder": _clean_str(norm_raw.get("bank_account_holder"), fallback["bank_account_holder"]),
        "bank_account_number": _clean_str(norm_raw.get("bank_account_number"), fallback["bank_account_number"]).removesuffix(".0"),
        "ifsc_code": _clean_str(norm_raw.get("ifsc_code"), fallback["ifsc_code"]).upper(),
        "documents": merged_docs,
        "watchlist_flag": _to_bool(norm_raw.get("watchlist_flag", fallback["watchlist_flag"])),
    }


def extract_text_from_pdf(file_bytes: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError("Missing 'pypdf'. Install with: pip install pypdf") from exc

    reader = PdfReader(io.BytesIO(file_bytes))
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def extract_text_from_image(file_bytes: bytes) -> str:
    try:
        from PIL import Image, ImageOps
        import pytesseract
    except ImportError as exc:
        raise RuntimeError("Missing 'pillow' or 'pytesseract'. Install with: pip install pillow pytesseract") from exc

    default_tesseract = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
    if default_tesseract.exists():
        pytesseract.pytesseract.tesseract_cmd = str(default_tesseract)

    img = Image.open(io.BytesIO(file_bytes))
    img = ImageOps.grayscale(img)
    return pytesseract.image_to_string(img)


def _clean_field_value(raw_val: str) -> str:
    stop_markers = [
        r"\bRegistered\s+Office\s+Address\b",
        r"\bContact\s+Email\b",
        r"\bCountry\b",
        r"\bPAN\b",
        r"\bGSTIN\b",
        r"\bBank\s+Name\b",
        r"\bBank\s+Account\s+Number\b",
        r"\bIFSC\s+Code\b",
        r"\bEnclosed\s+Compliance\b",
        r"\bDocuments\s*:",
        r"\bSanctions\s*/\s*Watchlist\b",
        r"\bWatchlist\s+Flag\b",
        r"\bAuthorized\s+Signatory\b",
        r"\bCategory\b",
    ]
    cleaned = raw_val
    for marker in stop_markers:
        cleaned = re.split(marker, cleaned, maxsplit=1, flags=re.IGNORECASE)[0]
    return " ".join(cleaned.split()).strip(" ,.-:;")


def _extract_single_vendor_from_block(block: str, fallback: dict) -> dict:
    extracted: dict = {}

    vid_m = re.search(r"\b(VND-\d+)\b", block, flags=re.IGNORECASE)
    if vid_m:
        extracted["vendor_id"] = vid_m.group(1).upper()

    legal_m = re.search(
        r"\b(?:Legal\s*(?:Entity\s*)?Name|Registered\s*(?:Company\s*)?Name|Company\s*Name|Vendor\s*Name)\b(?:\s*[:\-]\s*|\s+)(.+)",
        block,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if legal_m:
        extracted["legal_name"] = _clean_field_value(legal_m.group(1))

    holder_m = re.search(
        r"\b(?:Bank\s*Account\s*Holder|Account\s*Holder|Beneficiary\s*Name|Payee\s*Name)\b(?:\s*[:\-]\s*|\s+)(.+)",
        block,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if holder_m:
        extracted["bank_account_holder"] = _clean_field_value(holder_m.group(1))

    other_patterns = {
        "contact_email": r"\b(?:Contact\s*Email|E-?mail|Email)\b(?:\s*[:\-]\s*|\s+)([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})",
        "country": r"\b(?:Country|Jurisdiction)\b(?:\s*[:\-]\s*|\s+)([A-Za-z]{2})\b",
        "pan": r"\bPAN\b(?:\s*(?:No\.?|Number))?(?:\s*[:\-]\s*|\s+)([A-Za-z0-9]{10})\b",
        "gstin": r"\bGSTIN\b(?:\s*(?:No\.?|Number))?(?:\s*[:\-]\s*|\s+)([A-Za-z0-9]{15})\b",
        "bank_account_number": r"\b(?:Bank\s*Account\s*(?:Number|No\.?)|Account\s*(?:Number|No\.?)|IBAN)\b(?:\s*[:\-]\s*|\s+)([A-Za-z0-9]+)",
        "ifsc_code": r"\b(?:IFSC\s*Code|IFSC|SWIFT|BIC)\b(?:\s*[:\-]\s*|\s+)([A-Za-z0-9]+)",
    }
    for field, pat in other_patterns.items():
        m = re.search(pat, block, flags=re.IGNORECASE)
        if m:
            extracted[field] = m.group(1).strip()

    if not extracted.get("contact_email"):
        em = re.search(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b", block)
        if em:
            extracted["contact_email"] = em.group(1)

    if not extracted.get("pan"):
        pm = re.search(r"\b([A-Z]{5}[0-9]{4}[A-Z])\b", block.upper())
        if pm:
            extracted["pan"] = pm.group(1)

    if not extracted.get("gstin"):
        gm = re.search(r"\b([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z])\b", block.upper())
        if gm:
            extracted["gstin"] = gm.group(1)

    if not extracted.get("ifsc_code"):
        im = re.search(r"\b([A-Z]{4}0[A-Z0-9]{6})\b", block.upper())
        if im:
            extracted["ifsc_code"] = im.group(1)

    if not extracted.get("bank_account_number"):
        gstin_val = extracted.get("gstin", "")
        for num in re.findall(r"\b(\d{9,18})\b", block):
            if num not in gstin_val:
                extracted["bank_account_number"] = num
                break

    lower_b = block.lower()
    docs = {}
    gst_m = re.search(r"\bgst\s*[:=]\s*(yes|no|true|false)\b", lower_b)
    chq_m = re.search(r"\bcheque\s*[:=]\s*(yes|no|true|false)\b", lower_b)
    inc_m = re.search(r"\bincorporation\s*[:=]\s*(yes|no|true|false)\b", lower_b)
    if gst_m:
        docs["gst_certificate"] = gst_m.group(1) in {"yes", "true"}
    if chq_m:
        docs["cancelled_cheque"] = chq_m.group(1) in {"yes", "true"}
    if inc_m:
        docs["incorporation_cert"] = inc_m.group(1) in {"yes", "true"}
    if docs:
        extracted["documents"] = docs

    wl_m = re.search(r"\bwatchlist\s*flag\s*[:=\-]\s*(yes|no|true|false)\b", lower_b)
    if wl_m:
        extracted["watchlist_flag"] = wl_m.group(1) in {"yes", "true"}

    return normalize_payload(extracted, fallback)


def parse_text_records(text: str, fallback: dict) -> list[dict]:
    matches = list(re.finditer(r"\bVND-\d+\b", text, flags=re.IGNORECASE))
    if len(matches) <= 1:
        return [_extract_single_vendor_from_block(text, fallback)]

    records = []
    seen = set()
    for i, m in enumerate(matches):
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        rec = _extract_single_vendor_from_block(text[start:end], fallback)
        vid = rec.get("vendor_id", "")
        if vid and vid not in seen:
            seen.add(vid)
            records.append(rec)
    return records


def parse_uploaded_file(uploaded_file, fallback: dict) -> tuple[dict, str, str]:
    suffix = Path(uploaded_file.name).suffix.lower()
    raw_bytes = uploaded_file.getvalue()
    file_tag = re.sub(r"[^A-Za-z0-9_]+", "_", uploaded_file.name)

    if suffix in {".xlsx", ".xls"}:
        excel_file = pd.ExcelFile(io.BytesIO(raw_bytes))
        df = pd.read_excel(excel_file, sheet_name=excel_file.sheet_names[0], dtype=str)
    elif suffix == ".csv":
        df = pd.read_csv(io.BytesIO(raw_bytes), dtype=str)
    elif suffix == ".json":
        obj = json.loads(raw_bytes.decode("utf-8"))
        if not isinstance(obj, dict):
            raise ValueError("JSON root must be an object.")
        return normalize_payload(obj, fallback), f"Loaded JSON `{uploaded_file.name}`.", ""
    elif suffix == ".pdf":
        text = extract_text_from_pdf(raw_bytes)
        if not text.strip():
            raise ValueError("No text could be extracted from the PDF.")
        records = parse_text_records(text, fallback)
        idx = 0
        if len(records) > 1:
            idx = st.selectbox(
                "Select vendor record from PDF:",
                options=list(range(len(records))),
                format_func=lambda i: f"{records[i]['vendor_id']} - {records[i]['legal_name']}",
                key=f"pdf_rec_{file_tag}",
            )
        return records[idx], f"Extracted {len(records)} record(s) from PDF `{uploaded_file.name}`.", text
    elif suffix in {".png", ".jpg", ".jpeg", ".webp"}:
        ocr_text = extract_text_from_image(raw_bytes)
        if not ocr_text.strip():
            raise ValueError("OCR could not read text from the image.")
        records = parse_text_records(ocr_text, fallback)
        return records[0], f"Extracted fields via OCR from image `{uploaded_file.name}`.", ocr_text
    else:
        raise ValueError(f"Unsupported file format '{suffix}'.")

    if df.empty:
        raise ValueError("Uploaded file has no rows.")

    row_idx = 0
    if len(df) > 1:
        row_idx = st.selectbox(
            "Select vendor row:",
            options=list(range(len(df))),
            format_func=lambda i: f"Row {i + 1} - {df.iloc[i].get('vendor_id', f'Record {i + 1}')} ({df.iloc[i].get('legal_name', '')})",
            key=f"row_{file_tag}",
        )
    return normalize_payload(df.iloc[row_idx].dropna().to_dict(), fallback), f"Loaded Row {row_idx + 1} from `{uploaded_file.name}`.", ""


st.markdown(
    """
    <div class="vg-header">
        <h2>VendorGate — Automated Vendor Onboarding & Compliance</h2>
        <p>5-Stage Tax, Banking & Risk Verification Pipeline</p>
    </div>
    """,
    unsafe_allow_html=True,
)

total_runs = len(st.session_state.run_history)
approved_cnt = sum(1 for r in st.session_state.run_history if r.get("decision") == "APPROVED")
pending_cnt = sum(1 for r in st.session_state.run_history if r.get("decision") == "PENDING")
rejected_cnt = sum(1 for r in st.session_state.run_history if r.get("decision") == "REJECTED")

m1, m2, m3, m4 = st.columns(4)
m1.metric("Evaluated", total_runs)
m2.metric("Approved", approved_cnt)
m3.metric("Pending", pending_cnt)
m4.metric("Rejected", rejected_cnt)

left_col, right_col = st.columns([1.0, 1.15], gap="large")

with left_col:
    with st.container(border=True):
        st.subheader("1. Vendor Intake Packet")

        uploaded_file = st.file_uploader(
            "Upload CSV, XLSX, JSON, PDF, or Image",
            type=["csv", "xlsx", "xls", "json", "pdf", "png", "jpg", "jpeg", "webp"],
        )

        base_data = {
            **DEFAULT_BASE_DATA,
            "documents": dict(DEFAULT_BASE_DATA["documents"]),
        }
        extracted_text = ""

        if uploaded_file is not None:
            try:
                base_data, info_msg, extracted_text = parse_uploaded_file(uploaded_file, base_data)
                st.success(info_msg)
                if Path(uploaded_file.name).suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
                    st.image(uploaded_file, caption="Uploaded Image", use_container_width=True)
                if extracted_text:
                    with st.expander("View Extracted Text"):
                        st.text(extracted_text)
            except Exception as exc:
                st.error(f"File load error: {exc}")

        form_key = f"vendor_form_{base_data.get('vendor_id', 'empty')}_{uploaded_file.name if uploaded_file else 'none'}"
        with st.form(form_key):
            c1, c2 = st.columns(2)
            vendor_id = c1.text_input("Vendor ID", value=str(base_data.get("vendor_id", "")))
            country = c2.text_input("Country (ISO)", value=str(base_data.get("country", "IN")))

            legal_name = st.text_input("Legal Entity Name", value=str(base_data.get("legal_name", "")))
            contact_email = st.text_input("Contact Email", value=str(base_data.get("contact_email", "")))

            c3, c4 = st.columns(2)
            pan = c3.text_input("PAN", value=str(base_data.get("pan", "")))
            gstin = c4.text_input("GSTIN", value=str(base_data.get("gstin", "")))

            bank_holder = st.text_input("Bank Account Holder", value=str(base_data.get("bank_account_holder", "")))
            c5, c6 = st.columns(2)
            account_num = c5.text_input("Account / IBAN", value=str(base_data.get("bank_account_number", "")))
            ifsc_code = c6.text_input("IFSC / SWIFT", value=str(base_data.get("ifsc_code", "")))

            docs_data = base_data.get("documents") or {}
            d1, d2, d3 = st.columns(3)
            doc_gst = d1.checkbox("GST / Tax Cert", value=bool(docs_data.get("gst_certificate", False)))
            doc_cheque = d2.checkbox("Cheque / Bank Proof", value=bool(docs_data.get("cancelled_cheque", False)))
            doc_inc = d3.checkbox("Incorporation Cert", value=bool(docs_data.get("incorporation_cert", False)))

            watchlist_flag = st.checkbox("Watchlist / Sanctions Hit", value=bool(base_data.get("watchlist_flag", False)))

            submitted = st.form_submit_button("Run Verification", type="primary", use_container_width=True)

with right_col:
    with st.container(border=True):
        st.subheader("2. Live Execution & Decision")

        if submitted:
            payload = {
                "vendor_id": vendor_id,
                "legal_name": legal_name,
                "contact_email": contact_email,
                "country": country,
                "pan": pan,
                "gstin": gstin,
                "bank_account_holder": bank_holder,
                "bank_account_number": account_num,
                "ifsc_code": ifsc_code,
                "documents": {
                    "gst_certificate": doc_gst,
                    "cancelled_cheque": doc_cheque,
                    "incorporation_cert": doc_inc,
                },
                "watchlist_flag": watchlist_flag,
            }

            final_result: dict = {}
            with st.status("Executing 5-stage pipeline...", expanded=True) as status_box:
                for step in stream_vendor_evaluation(
                    payload,
                    prior_runs=st.session_state.run_history,
                    gemini_api_key=get_gemini_api_key(),
                ):
                    if not step.get("done"):
                        s_idx = step["stage_index"]
                        s_name = step["stage_name"]
                        s_checks = step["stage_checks"]
                        bad_items = [c for c in s_checks if str(c.get("status", "")).upper() != "PASS"]
                        if bad_items:
                            summary_bits = "; ".join(f"[{c['status']}] {c['category']}: {c['detail']}" for c in bad_items)
                            st.write(f"Stage {s_idx}/5 — {s_name}: {summary_bits}")
                        else:
                            st.write(f"Stage {s_idx}/5 — {s_name}: PASS")
                    else:
                        final_result = step["result"]

                status_box.update(
                    label=f"Finished — {final_result.get('decision', 'DONE')}",
                    state="complete",
                    expanded=False,
                )

            if final_result:
                st.session_state.run_history.insert(0, final_result)
                persist_history()
                st.rerun()

        if st.session_state.run_history:
            latest = st.session_state.run_history[0]
            decision = str(latest.get("decision", "")).upper()
            reason = latest.get("summary_reason", "")
            banner_msg = f"**{decision}** — {latest.get('vendor_id', 'N/A')} ({latest.get('legal_name', 'N/A')}): {reason}"

            if decision == "APPROVED":
                st.success(banner_msg)
            elif decision == "PENDING":
                st.warning(banner_msg)
            else:
                st.error(banner_msg)

            checks_list = latest.get("checks", [])
            if isinstance(checks_list, list) and checks_list:
                st.markdown("**Rule Audit Log**")
                st.dataframe(pd.DataFrame(checks_list), use_container_width=True, hide_index=True)

            if latest.get("email_draft"):
                st.text_area("Generated Vendor Email", value=latest["email_draft"], height=185)
        else:
            st.info("Upload a file or enter details on the left, then click **Run Verification**.")

st.divider()

with st.container(border=True):
    h_left, h_mid, h_right = st.columns([2.2, 1.0, 1.0])
    with h_left:
        st.subheader("3. Run History & Audit Trail")

    if st.session_state.run_history:
        with h_mid:
            export_df = pd.DataFrame(_format_history_rows(st.session_state.run_history))
            st.download_button(
                "Export CSV",
                data=export_df.to_csv(index=False).encode("utf-8"),
                file_name="vendorgate_run_history.csv",
                mime="text/csv",
                use_container_width=True,
            )
        with h_right:
            if st.button("Clear History", use_container_width=True):
                st.session_state.run_history = []
                persist_history()
                st.rerun()

    if st.session_state.run_history:
        st.dataframe(pd.DataFrame(_format_history_rows(st.session_state.run_history)), use_container_width=True, hide_index=True)
    else:
        st.caption("No runs recorded yet.")

with st.expander("4. Decision Policy, Rules & Assumptions", expanded=False):
    st.markdown("**Verification Stages**")
    st.dataframe(pd.DataFrame(POLICY_STAGES), use_container_width=True, hide_index=True)

    st.markdown("**Decision Matrix**")
    st.dataframe(pd.DataFrame(DECISION_POLICY_TABLE), use_container_width=True, hide_index=True)

    st.markdown("**Assumptions & Limitations**")
    for note in ASSUMPTIONS_AND_LIMITATIONS:
        st.markdown(f"- {note}")
