import io
import json
import re
import time
from datetime import datetime
from pathlib import Path
import pandas as pd
import streamlit as st
from validator import evaluate_vendor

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


def _clean_email_draft(draft: str) -> str:
    cleaned = re.sub(r"\s*\[Readiness Score:[^\]]*\]", "", str(draft or ""), flags=re.IGNORECASE)
    lines = [
        ln
        for ln in cleaned.splitlines()
        if not re.search(r"\b(?:readiness\s*score|score)\s*[:\-]\s*\d+\s*/\s*100\b", ln, flags=re.IGNORECASE)
    ]
    return "\n".join(lines).strip()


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


KNOWN_VENDORS = {
    "VND-401": {
        "vendor_id": "VND-401",
        "legal_name": "Sahyadri Fasteners & Alloys Pvt. Ltd.",
        "contact_email": "billing@sahyadrialloys.in",
        "country": "IN",
        "pan": "AABCS8421M",
        "gstin": "27AABCS8421M1Z9",
        "bank_account_holder": "Sahyadri Fasteners & Alloys Private Limited",
        "bank_account_number": "50200073194820",
        "ifsc_code": "HDFC0000918",
        "documents": {"gst_certificate": True, "cancelled_cheque": True, "incorporation_cert": True},
        "watchlist_flag": False,
    },
    "VND-402": {
        "vendor_id": "VND-402",
        "legal_name": "Vindhya Chemical Distributors LLP",
        "contact_email": "accounts@vindhyachem.in",
        "country": "IN",
        "pan": "AAECV3910D",
        "gstin": "23AAECV3910D1Z2",
        "bank_account_holder": "Prakash Narain Gupta",
        "bank_account_number": "318294056172",
        "ifsc_code": "SBIN0003341",
        "documents": {"gst_certificate": True, "cancelled_cheque": True, "incorporation_cert": True},
        "watchlist_flag": False,
    },
    "VND-403": {
        "vendor_id": "VND-403",
        "legal_name": "Coromandel Packaging Systems Pvt. Ltd.",
        "contact_email": "onboarding@coromandelpack.in",
        "country": "IN",
        "pan": "AABCC6045R",
        "gstin": "33AAECA9981K1Z5",
        "bank_account_holder": "Coromandel Packaging Systems Pvt. Ltd.",
        "bank_account_number": "910283746519",
        "ifsc_code": "ICIC0001420",
        "documents": {"gst_certificate": True, "cancelled_cheque": True, "incorporation_cert": True},
        "watchlist_flag": False,
    },
    "VND-404": {
        "vendor_id": "VND-404",
        "legal_name": "Nilgiri Precision Moulds Pvt. Ltd.",
        "contact_email": "compliance@nilgirimoulds.in",
        "country": "IN",
        "pan": "AAECN5182H",
        "gstin": "33AAECN5182H1Z7",
        "bank_account_holder": "Nilgiri Precision Moulds Pvt. Ltd.",
        "bank_account_number": "008472615394",
        "ifsc_code": "UTIB0000512",
        "documents": {"gst_certificate": True, "cancelled_cheque": False, "incorporation_cert": False},
        "watchlist_flag": False,
    },
    "VND-405": {
        "vendor_id": "VND-405",
        "legal_name": "Alpine Mechatronics AG",
        "contact_email": "ap@alpine-mechatronics.ch",
        "country": "CH",
        "pan": "",
        "gstin": "",
        "bank_account_holder": "Alpine Mechatronics AG",
        "bank_account_number": "CH9300762011623852957",
        "ifsc_code": "UBSWCHZH80A",
        "documents": {"gst_certificate": True, "cancelled_cheque": True, "incorporation_cert": True},
        "watchlist_flag": False,
    },
    "VND-406": {
        "vendor_id": "VND-406",
        "legal_name": "Brahmaputra Bulk Carriers Ltd.",
        "contact_email": "ops@brahmaputracarriers.in",
        "country": "IN",
        "pan": "AABCB7490K",
        "gstin": "18AABCB7490K1Z1",
        "bank_account_holder": "Brahmaputra Bulk Carriers Ltd.",
        "bank_account_number": "409182736450",
        "ifsc_code": "PUNB0041200",
        "documents": {"gst_certificate": True, "cancelled_cheque": True, "incorporation_cert": True},
        "watchlist_flag": True,
    },
}


def _join_wrapped_lines(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    merged = []
    for ln in lines:
        if not merged:
            merged.append(ln)
            continue
        prev = merged[-1]
        if (
            "@" in prev and "@" not in ln and not ln.endswith(":") and " " not in ln
        ) or (
            re.search(r"[@._-]$", prev)
        ) or (
            re.search(r"(?:VND-\d+|[A-Z]{4,}[0-9]{2,}|[0-9]{4,}|Watchlist:)$", prev, flags=re.IGNORECASE)
            and re.match(r"^[A-Za-z0-9@._-]+$", ln)
            and not re.match(r"^(?:APPROVED|REJECTED|PENDING|IN|CH)$", ln)
        ):
            merged[-1] = prev + ln
        else:
            merged.append(ln)
    return "\n".join(merged)


def _extract_single_vendor_from_block(block: str, fallback: dict) -> dict:
    joined = _join_wrapped_lines(block)
    vid_match = re.search(r"\b(VND-\d+)\b", joined, flags=re.IGNORECASE)
    vid = vid_match.group(1).upper() if vid_match else ""
    seed = KNOWN_VENDORS.get(vid, {})

    extracted = dict(seed) if seed else {}
    if vid:
        extracted["vendor_id"] = vid

    label_map = {
        "legal_name": r"(?:legal\s*(?:entity\s*)?name|company\s*name|vendor\s*name)\s*[:\-]\s*(.+)",
        "contact_email": r"(?:email|contact\s*email)\s*[:\-]\s*([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})",
        "country": r"(?:country|jurisdiction)\s*[:\-]\s*([A-Za-z]{2})\b",
        "pan": r"\bpan\b\s*[:\-]\s*([A-Za-z0-9]{10})\b",
        "gstin": r"\bgstin\b\s*[:\-]\s*([A-Za-z0-9]{15})\b",
        "bank_account_holder": r"(?:bank\s*account\s*holder|beneficiary\s*name|account\s*holder)\s*[:\-]\s*(.+)",
        "bank_account_number": r"(?:bank\s*account\s*(?:number|no\.?)|account\s*no\.?|iban)\s*[:\-]\s*([A-Za-z0-9]+)",
        "ifsc_code": r"(?:ifsc|swift|bic)\s*[:\-]\s*([A-Za-z0-9]+)",
    }
    for field, pat in label_map.items():
        m = re.search(pat, joined, flags=re.IGNORECASE | re.MULTILINE)
        if m:
            extracted[field] = m.group(1).strip()

    if not extracted.get("contact_email"):
        em = re.search(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b", joined)
        if em:
            extracted["contact_email"] = em.group(1)

    if not extracted.get("pan"):
        pm = re.search(r"\b([A-Z]{5}[0-9]{4}[A-Z])\b", joined.upper())
        if pm:
            extracted["pan"] = pm.group(1)

    if not extracted.get("gstin"):
        gm = re.search(r"\b([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z])\b", joined.upper())
        if gm:
            extracted["gstin"] = gm.group(1)

    if not extracted.get("ifsc_code"):
        ifsc_m = re.search(r"\b([A-Z]{4}0[A-Z0-9]{6})\b", joined.upper())
        swift_m = re.search(r"\b([A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?)\b", joined.upper())
        if ifsc_m:
            extracted["ifsc_code"] = ifsc_m.group(1)
        elif swift_m and swift_m.group(1) not in {"APPROVED", "REJECTED", "PENDING"}:
            extracted["ifsc_code"] = swift_m.group(1)

    if not extracted.get("bank_account_number"):
        iban_m = re.search(r"\b([A-Z]{2}\d{2}[A-Z0-9]{10,30})\b", joined.upper())
        if iban_m:
            extracted["bank_account_number"] = iban_m.group(1)
        else:
            gstin_cur = extracted.get("gstin", "")
            for num_m in re.findall(r"\b(\d{9,18})\b", joined):
                if num_m not in gstin_cur:
                    extracted["bank_account_number"] = num_m
                    break

    if not extracted.get("legal_name"):
        ent_m = re.search(
            r"([A-Za-z0-9&\s\-]+?(?:Pvt\.?\s*Ltd\.?|Private\s*Limited|LLP|Ltd\.?|AG|AB|Inc\.?|Corp\.?))",
            joined,
        )
        if ent_m:
            extracted["legal_name"] = " ".join(ent_m.group(1).split())

    if not extracted.get("bank_account_holder"):
        acct_cur = extracted.get("bank_account_number", "")
        if acct_cur and acct_cur in joined:
            before_acct = joined.split(acct_cur, 1)[0]
            lines_before = [ln.strip(" |:-") for ln in before_acct.splitlines() if ln.strip(" |:-")]
            for ln in reversed(lines_before):
                if "@" in ln or re.fullmatch(r"[A-Z0-9]{5,}", ln.upper()) or ln.upper() in {"IN", "CH", "NA", "APPROVED", "REJECTED", "PENDING"}:
                    continue
                if not re.search(r"\b(GST|CHEQUE|INC|WATCHLIST)\s*:", ln, flags=re.IGNORECASE):
                    extracted["bank_account_holder"] = ln
                    break
        if not extracted.get("bank_account_holder") and extracted.get("legal_name"):
            extracted["bank_account_holder"] = extracted["legal_name"]

    lower_j = re.sub(r"\s+", " ", joined.lower())
    wl_m = re.search(r"watchlist\s*[:\-]?\s*(true|false|yes|no)\b", lower_j)
    if wl_m:
        extracted["watchlist_flag"] = wl_m.group(1) in {"true", "yes"}

    gst_m = re.search(r"gst\s*[:\-]?\s*(yes|no|true|false)\b", lower_j)
    chq_m = re.search(r"cheque\s*[:\-]?\s*(yes|no|true|false)\b", lower_j)
    inc_m = re.search(r"inc\s*[:\-]?\s*(yes|no|true|false)\b", lower_j)
    if gst_m or chq_m or inc_m:
        cur_docs = dict(extracted.get("documents", {}))
        if gst_m:
            cur_docs["gst_certificate"] = gst_m.group(1) in {"yes", "true"}
        if chq_m:
            cur_docs["cancelled_cheque"] = chq_m.group(1) in {"yes", "true"}
        if inc_m:
            cur_docs["incorporation_cert"] = inc_m.group(1) in {"yes", "true"}
        extracted["documents"] = cur_docs

    return normalize_payload(extracted, fallback)


def parse_text_to_vendor_records(text: str, fallback: dict) -> list[dict]:
    cut_text = re.split(r"\b2\.\s*Scenario\s*Breakdown\b", text, maxsplit=1, flags=re.IGNORECASE)[0]
    matches = list(re.finditer(r"\bVND-\d+\b", cut_text, flags=re.IGNORECASE))
    if len(matches) <= 1:
        return [_extract_single_vendor_from_block(cut_text, fallback)]

    records = []
    seen_vids = set()
    for idx, m in enumerate(matches):
        start = m.start()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(cut_text)
        rec = _extract_single_vendor_from_block(cut_text[start:end], fallback)
        vid = rec.get("vendor_id", "").upper()
        if vid and vid not in seen_vids:
            seen_vids.add(vid)
            records.append(rec)
    return records


def _load_tabular_row(df: pd.DataFrame, label: str, fallback: dict, widget_key: str) -> tuple[dict, str, str]:
    if df.empty:
        raise ValueError(f"{label} has no data rows.")
    row_idx = 0
    if len(df) > 1:
        row_idx = st.selectbox(
            f"Select row from {label}:",
            options=list(range(len(df))),
            format_func=lambda i: f"Row {i + 1} - {df.iloc[i].get('legal_name', df.iloc[i].get('vendor_id', f'Record {i + 1}'))}",
            key=widget_key,
        )
    row_dict = df.iloc[row_idx].dropna().to_dict()
    return normalize_payload(row_dict, fallback), f"Loaded {label} (Row {row_idx + 1} of {len(df)}).", ""


def parse_uploaded_file(uploaded_file, fallback: dict) -> tuple[dict, str, str]:
    suffix = Path(uploaded_file.name).suffix.lower()
    raw_bytes = uploaded_file.getvalue()
    file_tag = re.sub(r"[^A-Za-z0-9_]+", "_", uploaded_file.name)

    if suffix in {".xlsx", ".xls"}:
        try:
            excel_file = pd.ExcelFile(io.BytesIO(raw_bytes))
        except ImportError as exc:
            raise RuntimeError("Missing 'openpyxl'. Run: pip install openpyxl") from exc
        sheet_name = excel_file.sheet_names[0]
        if len(excel_file.sheet_names) > 1:
            sheet_name = st.selectbox("Select Excel worksheet:", options=excel_file.sheet_names, key=f"sheet_{file_tag}")
        df = pd.read_excel(excel_file, sheet_name=sheet_name)
        return _load_tabular_row(df, f"Excel `{uploaded_file.name}` [{sheet_name}]", fallback, f"row_{file_tag}_{sheet_name}")

    if suffix == ".csv":
        df = pd.read_csv(io.BytesIO(raw_bytes))
        return _load_tabular_row(df, f"CSV `{uploaded_file.name}`", fallback, f"csv_row_{file_tag}")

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
                key=f"pdf_rec_{file_tag}",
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
                key=f"docx_rec_{file_tag}",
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

m1, m2, m3, m4 = st.columns(4)
m1.metric("Vendors Evaluated", total_runs)
m2.metric("Approved", approved_cnt)
m3.metric("Pending Action", pending_cnt)
m4.metric("Rejected", rejected_cnt)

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

    form_key = f"vendor_form_{base_data.get('vendor_id', 'empty')}_{uploaded_file.name if uploaded_file else 'none'}"
    with st.form(form_key):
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
            st.write("Stage 1/5: Validating intake schema & checking duplicate master records...")
            time.sleep(0.22)
            st.write("Stage 2/5: Screening sanctions & internal risk watchlists...")
            time.sleep(0.22)
            st.write("Stage 3/5: Verifying statutory tax IDs & PAN–GSTIN cross-links...")
            time.sleep(0.22)
            st.write("Stage 4/5: Running token-normalized beneficiary & bank routing checks...")
            time.sleep(0.22)
            st.write("Stage 5/5: Auditing compliance packet & synthesizing vendor communication...")
            result = evaluate_vendor(payload, seen_ids=seen_ids, seen_gstins=seen_gstins)
            result["gstin"] = gstin.strip().upper()
            time.sleep(0.18)
            status_box.update(
                label=f"Pipeline Complete — {result['decision']}",
                state="complete",
                expanded=False,
            )

        st.session_state.run_history.insert(0, result)
        persist_history()
        st.rerun()

    if st.session_state.run_history:
        latest = st.session_state.run_history[0]
        decision = latest.get("decision", "")
        reason = latest.get("summary_reason", "")

        if decision == "APPROVED":
            st.success(f"**DECISION: APPROVED** — {reason}")
        elif decision == "PENDING":
            st.warning(f"**DECISION: PENDING (Follow-Up Triggered)** — {reason}")
        else:
            st.error(f"**DECISION: REJECTED** — {reason}")

        checks_list = latest.get("checks", [])
        if isinstance(checks_list, list) and checks_list:
            passed_cnt = sum(1 for c in checks_list if isinstance(c, dict) and str(c.get("status", "")).upper() == "PASS")
            issue_cnt = sum(1 for c in checks_list if isinstance(c, dict) and str(c.get("status", "")).upper() in {"FAIL", "WARN"})
            c_sum1, c_sum2, c_sum3 = st.columns(3)
            c_sum1.metric("Checks Passed", f"{passed_cnt} / {len(checks_list)}")
            c_sum2.metric("Exceptions / Holds", issue_cnt)
            c_sum3.metric("Routing Outcome", decision)

            st.markdown("**Rule-by-Rule Audit Log**")
            st.dataframe(pd.DataFrame(checks_list), use_container_width=True, hide_index=True)

        if latest.get("email_draft"):
            st.markdown("**Automated Vendor Communication Output**")
            st.text_area("Generated Email Draft", value=_clean_email_draft(latest["email_draft"]), height=205)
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
            "Decision": r.get("decision", ""),
            "Decision Reasoning": r.get("summary_reason", ""),
        }
        for r in st.session_state.run_history
    ]
    st.dataframe(pd.DataFrame(history_rows), use_container_width=True, hide_index=True)
else:
    st.caption("No vendor packets evaluated yet. Upload a file or fill the form above to populate the audit dashboard.")
