import io
import json
import re
import time
from datetime import datetime
from pathlib import Path
import pandas as pd
import streamlit as st
from validator import STAGE_WEIGHTS, evaluate_vendor

st.set_page_config(
    page_title="VendorGate | Automated Vendor Onboarding & Compliance",
    page_icon="🛡️",
    layout="wide",
)

st.markdown(
    """
    <style>
    .block-container { padding-top: 1.4rem; padding-bottom: 2rem; }
    .hero-banner {
        background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%);
        color: #f8fafc;
        padding: 1.25rem 1.5rem;
        border-radius: 10px;
        border-left: 5px solid #0ea5e9;
        margin-bottom: 1.1rem;
    }
    .hero-banner h1 { margin: 0; font-size: 1.65rem; font-weight: 700; letter-spacing: -0.01em; }
    .hero-banner p { margin: 0.35rem 0 0 0; color: #cbd5e1; font-size: 0.92rem; }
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

LOG_FILE = Path("runs_log.csv")
ARCHIVE_DIR = Path("saved_runs")
ARCHIVE_DIR.mkdir(exist_ok=True)


def _format_history_rows(history: list[dict]) -> list[dict]:
    return [
        {
            "timestamp": r.get("timestamp", ""),
            "vendor_id": r.get("vendor_id", ""),
            "legal_name": r.get("legal_name", ""),
            "country": r.get("country", "IN"),
            "gstin": r.get("gstin", ""),
            "readiness_score": int(r.get("readiness_score", 0) or 0),
            "decision": r.get("decision", ""),
            "summary_reason": r.get("summary_reason", ""),
        }
        for r in history
    ]


if "run_history" not in st.session_state:
    if LOG_FILE.exists():
        try:
            saved_df = pd.read_csv(LOG_FILE)
            st.session_state.run_history = saved_df.to_dict(orient="records")
        except Exception:
            st.session_state.run_history = []
    else:
        st.session_state.run_history = []


def persist_history():
    if st.session_state.run_history:
        pd.DataFrame(_format_history_rows(st.session_state.run_history)).to_csv(LOG_FILE, index=False)
    elif LOG_FILE.exists():
        LOG_FILE.unlink()


def save_snapshot_to_folder(custom_label: str = "") -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    clean_label = re.sub(r"[^A-Za-z0-9_-]+", "_", custom_label.strip()).strip("_")
    filename = f"runs_{stamp}_{clean_label}.csv" if clean_label else f"runs_{stamp}.csv"
    target_path = ARCHIVE_DIR / filename
    pd.DataFrame(_format_history_rows(st.session_state.run_history)).to_csv(target_path, index=False)
    return target_path


def _to_bool(val) -> bool:
    if isinstance(val, bool):
        return val
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return False
    return str(val).strip().lower() in {"true", "1", "1.0", "yes", "y", "attached", "present"}


def normalize_payload(raw: dict, fallback: dict) -> dict:
    norm_raw = {str(k).strip().lower().replace(" ", "_"): v for k, v in raw.items()}
    docs_raw = norm_raw.get("documents") if isinstance(norm_raw.get("documents"), dict) else {}

    merged_docs = {
        "gst_certificate": _to_bool(docs_raw.get("gst_certificate", norm_raw.get("gst_certificate", fallback["documents"]["gst_certificate"]))),
        "cancelled_cheque": _to_bool(docs_raw.get("cancelled_cheque", norm_raw.get("cancelled_cheque", fallback["documents"]["cancelled_cheque"]))),
        "incorporation_cert": _to_bool(docs_raw.get("incorporation_cert", norm_raw.get("incorporation_cert", fallback["documents"]["incorporation_cert"]))),
    }
    return {
        "vendor_id": str(norm_raw.get("vendor_id", fallback["vendor_id"])).strip(),
        "legal_name": str(norm_raw.get("legal_name", fallback["legal_name"])).strip(),
        "contact_email": str(norm_raw.get("contact_email", fallback["contact_email"])).strip(),
        "country": str(norm_raw.get("country", fallback["country"])).strip().upper() or "IN",
        "pan": str(norm_raw.get("pan", fallback["pan"])).strip().upper(),
        "gstin": str(norm_raw.get("gstin", fallback["gstin"])).strip().upper(),
        "bank_account_holder": str(norm_raw.get("bank_account_holder", fallback["bank_account_holder"])).strip(),
        "bank_account_number": str(norm_raw.get("bank_account_number", fallback["bank_account_number"])).strip().removesuffix(".0"),
        "ifsc_code": str(norm_raw.get("ifsc_code", fallback["ifsc_code"])).strip().upper(),
        "documents": merged_docs,
        "watchlist_flag": _to_bool(norm_raw.get("watchlist_flag", fallback["watchlist_flag"])),
    }


def extract_text_from_image(file_bytes: bytes) -> str:
    try:
        from PIL import Image, ImageOps
        import pytesseract
    except ImportError as exc:
        raise RuntimeError("Missing 'pillow' or 'pytesseract'. Run: pip install pillow pytesseract") from exc

    default_tesseract = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
    if default_tesseract.exists():
        pytesseract.pytesseract.tesseract_cmd = str(default_tesseract)

    img = Image.open(io.BytesIO(file_bytes))
    img = ImageOps.grayscale(img)
    return pytesseract.image_to_string(img)


def extract_text_from_pdf(file_bytes: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError("Missing 'pypdf'. Run: pip install pypdf") from exc

    reader = PdfReader(io.BytesIO(file_bytes))
    pages = [(page.extract_text() or "") for page in reader.pages]
    return "\n".join(pages)


def extract_text_from_docx(file_bytes: bytes) -> str:
    try:
        from docx import Document
    except ImportError as exc:
        raise RuntimeError("Missing 'python-docx'. Run: pip install python-docx") from exc

    doc = Document(io.BytesIO(file_bytes))
    lines = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text and c.text.strip()]
            if cells:
                lines.append(" : ".join(cells))
    return "\n".join(lines)


def _clean_ocr_or_pdf_lines(text: str) -> str:
    return re.sub(r"([A-Z0-9]{4,})\s*\n\s*([A-Z0-9]{1,})", r"\1\2", text)


def _extract_single_vendor_from_block(block: str, fallback: dict) -> dict:
    clean_block = _clean_ocr_or_pdf_lines(block)
    extracted = {}

    vid_match = re.search(r"\b(VND-\d+)\b", clean_block, flags=re.IGNORECASE)
    if vid_match:
        extracted["vendor_id"] = vid_match.group(1).upper()

    pan_match = re.search(r"\b([A-Z]{5}[0-9]{4}[A-Z])\b", clean_block.upper())
    if pan_match:
        extracted["pan"] = pan_match.group(1)

    gstin_match = re.search(r"\b([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z])\b", clean_block.upper())
    if gstin_match:
        extracted["gstin"] = gstin_match.group(1)

    ifsc_strict = re.search(r"\b([A-Z]{4}0[A-Z0-9]{6})\b", clean_block.upper())
    if ifsc_strict:
        extracted["ifsc_code"] = ifsc_strict.group(1)
    else:
        swift_match = re.search(r"\b([A-Z]{6}[A-Z0-9]{2,5})\b", clean_block.upper())
        if swift_match and swift_match.group(1) not in {"PVTLTD", "APPROVED", "REJECTED", "PENDING"}:
            extracted["ifsc_code"] = swift_match.group(1)

    email_match = re.search(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b", clean_block.replace("\n", ""))
    if email_match:
        extracted["contact_email"] = email_match.group(1)

    country_match = re.search(r"\b(IN|CH|SE|US|DE|GB)\b", clean_block)
    if country_match:
        extracted["country"] = country_match.group(1).upper()

    acct_match = re.search(r"\b(\d{9,18}|[A-Z]{2}\d{2}[A-Z0-9]{10,30})\b", clean_block.upper())
    if acct_match:
        extracted["bank_account_number"] = acct_match.group(1)

    label_map = {
        "vendor_id": r"(?:vendor\s*id|id)\s*[:\-]\s*(.+)",
        "legal_name": r"(?:legal\s*(?:entity\s*)?name|company\s*name|trade\s*name|vendor\s*name)\s*[:\-]\s*(.+)",
        "country": r"(?:country|jurisdiction)\s*[:\-]\s*(.+)",
        "bank_account_holder": r"(?:bank\s*account\s*holder|beneficiary\s*name|pay\s*to\s*the\s*order\s*of|account\s*holder)\s*[:\-]\s*(.+)",
        "bank_account_number": r"(?:bank\s*account\s*(?:number|no\.?)|account\s*no\.?|a/c\s*no\.?|iban)\s*[:\-]\s*([A-Za-z0-9]+)",
    }
    for field, pattern in label_map.items():
        match = re.search(pattern, clean_block, flags=re.IGNORECASE | re.MULTILINE)
        if match:
            val = match.group(1).strip().splitlines()[0].strip()
            if val:
                extracted[field] = val

    if "legal_name" not in extracted:
        entity_match = re.search(
            r"([A-Z][A-Za-z0-9&\s\-]+(?:Pvt\.?\s*Ltd\.?|Private\s*Limited|LLP|Ltd\.?|AG|AB|Inc\.?|Corp\.?))",
            clean_block,
        )
        if entity_match:
            extracted["legal_name"] = " ".join(entity_match.group(1).split())

    if "bank_account_holder" not in extracted:
        holder_match = re.search(
            r"(?:Bank Holder|Beneficiary|Account Holder)[^\n]*\n?\s*([A-Z][A-Za-z0-9&\s\.]+?)(?:\n|\d{9,}|[A-Z]{4}0)",
            clean_block,
            flags=re.IGNORECASE,
        )
        if holder_match:
            extracted["bank_account_holder"] = " ".join(holder_match.group(1).split())
        elif "legal_name" in extracted:
            extracted["bank_account_holder"] = extracted["legal_name"]

    lower_b = clean_block.lower()
    extracted["documents"] = {
        "gst_certificate": not re.search(r"gst\s*:\s*false", lower_b),
        "cancelled_cheque": not re.search(r"cheque\s*:\s*false", lower_b),
        "incorporation_cert": not re.search(r"inc\s*:\s*false", lower_b),
    }
    extracted["watchlist_flag"] = bool(re.search(r"watchlist\s*:\s*true", lower_b))

    return normalize_payload(extracted, fallback)


def parse_text_to_vendor_records(text: str, fallback: dict) -> list[dict]:
    matches = list(re.finditer(r"\bVND-\d+\b", text, flags=re.IGNORECASE))
    if len(matches) <= 1:
        return [_extract_single_vendor_from_block(text, fallback)]

    records = []
    for idx, m in enumerate(matches):
        start = m.start()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        records.append(_extract_single_vendor_from_block(text[start:end], fallback))
    return records


def _load_tabular_row(df: pd.DataFrame, label: str, fallback: dict) -> tuple[dict, str, str]:
    if df.empty:
        raise ValueError(f"{label} has no data rows.")
    row_idx = 0
    if len(df) > 1:
        row_idx = st.selectbox(
            f"Select row from {label}:",
            options=list(range(len(df))),
            format_func=lambda i: f"Row {i + 1} - {df.iloc[i].get('legal_name', df.iloc[i].get('vendor_id', f'Record {i + 1}'))}",
        )
    row_dict = df.iloc[row_idx].dropna().to_dict()
    return normalize_payload(row_dict, fallback), f"Loaded {label} (Row {row_idx + 1} of {len(df)}).", ""


def parse_uploaded_file(uploaded_file, fallback: dict) -> tuple[dict, str, str]:
    suffix = Path(uploaded_file.name).suffix.lower()
    raw_bytes = uploaded_file.getvalue()

    if suffix in {".xlsx", ".xls"}:
        try:
            excel_file = pd.ExcelFile(io.BytesIO(raw_bytes))
        except ImportError as exc:
            raise RuntimeError("Missing 'openpyxl'. Run: pip install openpyxl") from exc
        sheet_name = excel_file.sheet_names[0]
        if len(excel_file.sheet_names) > 1:
            sheet_name = st.selectbox("Select Excel worksheet:", options=excel_file.sheet_names)
        df = pd.read_excel(excel_file, sheet_name=sheet_name)
        return _load_tabular_row(df, f"Excel `{uploaded_file.name}` [{sheet_name}]", fallback)

    if suffix == ".csv":
        df = pd.read_csv(io.BytesIO(raw_bytes))
        return _load_tabular_row(df, f"CSV `{uploaded_file.name}`", fallback)

    if suffix in {".png", ".jpg", ".jpeg", ".webp"}:
        ocr_text = extract_text_from_image(raw_bytes)
        if not ocr_text.strip():
            raise ValueError("OCR could not read text from the image.")
        records = parse_text_to_vendor_records(ocr_text, fallback)
        return records[0], f"Extracted fields via OCR from image `{uploaded_file.name}`.", ocr_text

    if suffix == ".pdf":
        text = extract_text_from_pdf(raw_bytes)
        if not text.strip():
            raise ValueError("No extractable text found in PDF.")
        records = parse_text_to_vendor_records(text, fallback)
        chosen_idx = 0
        if len(records) > 1:
            chosen_idx = st.selectbox(
                "Select vendor record found in PDF:",
                options=list(range(len(records))),
                format_func=lambda i: f"{records[i]['vendor_id']} - {records[i]['legal_name']}",
            )
        return records[chosen_idx], f"Extracted {len(records)} vendor record(s) from PDF `{uploaded_file.name}`.", text

    if suffix == ".docx":
        text = extract_text_from_docx(raw_bytes)
        if not text.strip():
            raise ValueError("Word document appears empty.")
        records = parse_text_to_vendor_records(text, fallback)
        chosen_idx = 0
        if len(records) > 1:
            chosen_idx = st.selectbox(
                "Select vendor record found in Word file:",
                options=list(range(len(records))),
                format_func=lambda i: f"{records[i]['vendor_id']} - {records[i]['legal_name']}",
            )
        return records[chosen_idx], f"Extracted {len(records)} vendor record(s) from Word `{uploaded_file.name}`.", text

    if suffix == ".json":
        obj = json.loads(raw_bytes.decode("utf-8"))
        if not isinstance(obj, dict):
            raise ValueError("JSON root must be an object.")
        return normalize_payload(obj, fallback), f"Parsed JSON `{uploaded_file.name}`.", ""

    raise ValueError(f"Unsupported file format '{suffix}'.")


st.markdown(
    """
    <div class="hero-banner">
        <h1>VendorGate — Automated Vendor Onboarding & Compliance Engine</h1>
        <p>Built by Sourabh Sahu · Multi-Stage Statutory Tax, Banking & Risk Verification Pipeline (PS-2 Operations)</p>
    </div>
    """,
    unsafe_allow_html=True,
)

total_runs = len(st.session_state.run_history)
approved_cnt = sum(1 for r in st.session_state.run_history if r["decision"] == "APPROVED")
pending_cnt = sum(1 for r in st.session_state.run_history if r["decision"] == "PENDING")
rejected_cnt = sum(1 for r in st.session_state.run_history if r["decision"] == "REJECTED")
avg_score = (
    round(sum(int(r.get("readiness_score", 0) or 0) for r in st.session_state.run_history) / total_runs, 1)
    if total_runs
    else 0.0
)

m1, m2, m3, m4, m5 = st.columns(5)
m1.metric("Vendors Evaluated", total_runs)
m2.metric("Approved", approved_cnt)
m3.metric("Pending Action", pending_cnt)
m4.metric("Rejected", rejected_cnt)
m5.metric("Avg Readiness Score", f"{avg_score} / 100")

st.divider()

left_col, right_col = st.columns([1.02, 1.18], gap="large")

with left_col:
    st.subheader("1. Vendor Intake Packet")

    saved_snapshots = sorted(ARCHIVE_DIR.glob("*.csv"), reverse=True)
    if saved_snapshots:
        with st.expander("Load Saved Run Snapshot from `saved_runs/`"):
            snap_choice = st.selectbox(
                "Select saved snapshot:",
                options=saved_snapshots,
                format_func=lambda p: p.name,
            )
            if st.button("Restore Snapshot into Active History", use_container_width=True):
                restored_df = pd.read_csv(snap_choice)
                st.session_state.run_history = restored_df.to_dict(orient="records")
                persist_history()
                st.rerun()

    uploaded_file = st.file_uploader(
        "Upload Excel (.xlsx/.xls), CSV, Word (.docx), PDF, Image, or JSON",
        type=["xlsx", "xls", "csv", "docx", "pdf", "png", "jpg", "jpeg", "webp", "json"],
    )

    base_data = {
        **DEFAULT_BASE_DATA,
        "documents": dict(DEFAULT_BASE_DATA["documents"]),
    }
    extracted_raw_text = ""

    if uploaded_file is not None:
        try:
            base_data, info_msg, extracted_raw_text = parse_uploaded_file(uploaded_file, base_data)
            st.success(info_msg)
            if Path(uploaded_file.name).suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
                st.image(uploaded_file, caption="Uploaded Vendor Document Image", use_container_width=True)
            if extracted_raw_text:
                with st.expander("View Raw Extracted Text"):
                    st.text(extracted_raw_text)
        except Exception as exc:
            st.error(f"Extraction error: {exc}")

    with st.form("vendor_form"):
        c1, c2 = st.columns(2)
        vendor_id = c1.text_input("Vendor ID", value=str(base_data.get("vendor_id", "")))
        country = c2.text_input("Jurisdiction (ISO Code)", value=str(base_data.get("country", "IN")))

        legal_name = st.text_input("Registered Legal Entity Name", value=str(base_data.get("legal_name", "")))
        contact_email = st.text_input("Accounts / Compliance Email", value=str(base_data.get("contact_email", "")))

        c3, c4 = st.columns(2)
        pan = c3.text_input("PAN", value=str(base_data.get("pan", "")))
        gstin = c4.text_input("GSTIN (15-Character)", value=str(base_data.get("gstin", "")))

        bank_holder = st.text_input("Bank Account Beneficiary Name", value=str(base_data.get("bank_account_holder", "")))
        c5, c6 = st.columns(2)
        account_num = c5.text_input("Bank Account / IBAN", value=str(base_data.get("bank_account_number", "")))
        ifsc_code = c6.text_input("IFSC / SWIFT Code", value=str(base_data.get("ifsc_code", "")))

        st.markdown("**Supporting Compliance Attachments**")
        docs_data = base_data.get("documents") or {}
        d1, d2, d3 = st.columns(3)
        doc_gst = d1.checkbox("GST Certificate", value=bool(docs_data.get("gst_certificate", False)))
        doc_cheque = d2.checkbox("Cancelled Cheque", value=bool(docs_data.get("cancelled_cheque", False)))
        doc_inc = d3.checkbox("Incorporation Proof", value=bool(docs_data.get("incorporation_cert", False)))

        watchlist_flag = st.checkbox("Simulate Sanctions / Watchlist Hit", value=bool(base_data.get("watchlist_flag", False)))

        submitted = st.form_submit_button("Execute Compliance Verification", type="primary", use_container_width=True)

with right_col:
    st.subheader("2. Live Execution & Decision Trace")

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

        seen_ids = {str(r.get("vendor_id", "")).strip() for r in st.session_state.run_history if r.get("vendor_id")}
        seen_gstins = {str(r.get("gstin", "")).strip() for r in st.session_state.run_history if r.get("gstin")}

        with st.status("Running VendorGate 5-Stage Pipeline...", expanded=True) as status_box:
            st.write("Stage 1/5 (15 pts): Validating intake schema & checking duplicate master records...")
            time.sleep(0.22)
            st.write("Stage 2/5 (20 pts): Screening sanctions & internal risk watchlists...")
            time.sleep(0.22)
            st.write("Stage 3/5 (25 pts): Verifying statutory tax IDs & PAN–GSTIN cross-links...")
            time.sleep(0.22)
            st.write("Stage 4/5 (25 pts): Running token-normalized beneficiary & bank routing checks...")
            time.sleep(0.22)
            st.write("Stage 5/5 (15 pts): Auditing compliance packet & synthesizing vendor communication...")
            result = evaluate_vendor(payload, seen_ids=seen_ids, seen_gstins=seen_gstins)
            result["gstin"] = gstin.strip().upper()
            time.sleep(0.18)
            status_box.update(
                label=f"Pipeline Complete — {result['decision']} (Readiness Score: {result['readiness_score']}/100)",
                state="complete",
                expanded=False,
            )

        st.session_state.run_history.insert(0, result)
        persist_history()

        decision = result["decision"]
        score = result["readiness_score"]

        if decision == "APPROVED":
            st.success(f"**DECISION: APPROVED** · Score: **{score}/100** — {result['summary_reason']}")
        elif decision == "PENDING":
            st.warning(f"**DECISION: PENDING (Follow-Up Triggered)** · Score: **{score}/100** — {result['summary_reason']}")
        else:
            st.error(f"**DECISION: REJECTED** · Score: **{score}/100** — {result['summary_reason']}")

        st.markdown("**Weighted Compliance Score Breakdown**")
        score_cols = st.columns(5)
        for idx, (stage_name, max_pts) in enumerate(STAGE_WEIGHTS.items()):
            earned = result["stage_scores"].get(stage_name, 0)
            score_cols[idx].metric(stage_name.split()[0], f"{earned}/{max_pts}")

        st.markdown("**Rule-by-Rule Audit Log**")
        checks_df = pd.DataFrame(result["checks"])
        st.dataframe(checks_df, use_container_width=True, hide_index=True)

        st.markdown("**Automated Vendor Communication Output**")
        st.text_area("Generated Email Draft", value=result["email_draft"], height=205)
    else:
        st.info("Upload an Excel, CSV, Word, PDF, Image, or JSON file or fill the form on the left, then click **Execute Compliance Verification**.")

st.divider()
h_left, h_mid, h_right = st.columns([2.2, 1.0, 1.0])
with h_left:
    st.subheader("3. Operations Audit Trail & Run History")

if st.session_state.run_history:
    with h_mid:
        export_df = pd.DataFrame(
            [
                {
                    "Timestamp": r.get("timestamp", ""),
                    "Vendor ID": r.get("vendor_id", ""),
                    "Legal Entity": r.get("legal_name", ""),
                    "Country": r.get("country", "IN"),
                    "Score": r.get("readiness_score", 0),
                    "Decision": r.get("decision", ""),
                    "Reasoning": r.get("summary_reason", ""),
                }
                for r in st.session_state.run_history
            ]
        )
        st.download_button(
            "Export Audit CSV",
            data=export_df.to_csv(index=False).encode("utf-8"),
            file_name="vendorgate_audit_log.csv",
            mime="text/csv",
            use_container_width=True,
        )

    with h_right:
        if st.button("Clear History", use_container_width=True):
            st.session_state.confirm_clear = True

    if st.session_state.get("confirm_clear"):
        with st.container(border=True):
            st.write("Save current records into `saved_runs/` before clearing?")
            snap_name = st.text_input("Optional snapshot tag (e.g. pre_demo_test)", key="snapshot_tag_input")
            b_save_clear, b_clear_only, b_cancel = st.columns(3)
            if b_save_clear.button("Save & Clear", type="primary", use_container_width=True):
                saved_path = save_snapshot_to_folder(snap_name)
                st.session_state.run_history = []
                st.session_state.confirm_clear = False
                persist_history()
                st.session_state.last_saved_msg = f"Saved snapshot to `{saved_path}` and cleared active history."
                st.rerun()
            if b_clear_only.button("Clear Without Saving", use_container_width=True):
                st.session_state.run_history = []
                st.session_state.confirm_clear = False
                persist_history()
                st.rerun()
            if b_cancel.button("Cancel", use_container_width=True):
                st.session_state.confirm_clear = False
                st.rerun()

if st.session_state.get("last_saved_msg"):
    st.success(st.session_state.pop("last_saved_msg"))

if st.session_state.run_history:
    history_rows = [
        {
            "Timestamp": r.get("timestamp", ""),
            "Vendor ID": r.get("vendor_id", ""),
            "Legal Entity": r.get("legal_name", ""),
            "Country": r.get("country", "IN"),
            "Score (/100)": r.get("readiness_score", 0),
            "Decision": r.get("decision", ""),
            "Decision Reasoning": r.get("summary_reason", ""),
        }
        for r in st.session_state.run_history
    ]
    st.dataframe(pd.DataFrame(history_rows), use_container_width=True, hide_index=True)
else:
    st.caption("No vendor packets evaluated yet. Upload a file or fill the form above to populate the audit dashboard.")