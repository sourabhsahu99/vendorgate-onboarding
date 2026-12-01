# VendorGate — Automated Vendor Onboarding & Compliance Agent

VendorGate is an automated vendor onboarding and compliance verification application built with Python and Streamlit. It evaluates vendor intake packets across a 5-stage deterministic rule pipeline—covering deduplication, sanctions screening, Indian statutory tax verification (PAN & GSTIN), banking beneficiary matching, and compliance document completeness—before generating an audit log and vendor communication draft.

---

## Key Features

* **Multi-Format Intake Parsing:** Extracts vendor records from **CSV**, **Excel (`.xlsx` / `.xls`)**, **JSON**, **PDF** (including multi-vendor dossiers without strict colon formatting), and **Images (`.png`, `.jpg`, `.jpeg`, `.webp`)** via Tesseract OCR.
* **5-Stage Verification Pipeline:**
  1. **Intake & Deduplication:** Validates mandatory identifiers (`Vendor ID`, `Legal Entity Name`), email format, active duplicate guard, and resubmission tracking.
  2. **Sanctions & Risk Flag:** Evaluates watchlist/sanctions flags raised during intake.
  3. **Statutory Tax Verification:** Validates Indian PAN syntax, GSTIN syntax and state code, and cross-links the 10-character PAN embedded inside the 15-character GSTIN. Non-Indian (`country != IN`) vendors route to manual cross-border review (`PENDING`).
  4. **Banking & Beneficiary Control:** Normalizes corporate suffixes (e.g., `Pvt. Ltd.` vs. `Private Limited`, `LLP`) to verify bank account holder alignment, alongside domestic IFSC/account length or international SWIFT/IBAN checks.
  5. **Document Completeness:** Verifies required attachments (`GST / Tax Certificate`, `Cancelled Cheque / Bank Proof`, `Certificate of Incorporation`).
* **Deterministic Decision Engine:** Classifies every submission into **`APPROVED`**, **`PENDING`**, or **`REJECTED`** with full stage-by-stage rule audit logs.
* **Automated Vendor Communication:** Drafts tailored approval, follow-up, or rejection emails (with optional Gemini API polishing when `GEMINI_API_KEY` is configured).
* **Session-Isolated Audit Trail:** Tracks runs per user session with one-click CSV export so every new user starts with a clean slate.

---

## Project Structure

```text
vendorgate-onboarding/
├── app.py                # Streamlit UI, multi-format parsers (CSV/XLSX/JSON/PDF/OCR), and session state
├── validator.py          # 5-stage compliance engine, entity normalization, and email generation
├── requirements.txt      # Python dependencies
├── packages.txt          # System-level packages for Streamlit Cloud (tesseract-ocr)
└── README.md             # Project documentation
```

---

## Local Setup & Installation

### 1. Clone the Repository
```bash
git clone https://github.com/sourabhsahu99/vendorgate-onboarding.git
cd vendorgate-onboarding
```

### 2. Install Python Dependencies
```bash
pip install -r requirements.txt
```

*(Optional)* For image OCR support on Windows, install [Tesseract OCR](https://github.com/UB-Mannheim/tesseract/wiki) to `C:\Program Files\Tesseract-OCR\tesseract.exe`.

### 3. Run the Application
```bash
streamlit run app.py
```

---

## Deployment (Streamlit Community Cloud)

1. Push `app.py`, `validator.py`, `requirements.txt`, and `packages.txt` to the `main` branch on GitHub.
2. Connect the repository in [Streamlit Community Cloud](https://share.streamlit.io/) with `app.py` as the entry point.
3. *(Optional)* Add `GEMINI_API_KEY = "your-api-key"` under **App Settings → Secrets** to enable AI-polished vendor email drafts.

---

## Decision Matrix

| Outcome | Trigger Condition | System Action |
| :--- | :--- | :--- |
| **`APPROVED`** | All required checks across Stages 1–5 pass. | Marks vendor ready for master onboarding and drafts approval email. |
| **`PENDING`** | Missing attachments, active duplicate ID, borderline beneficiary match, or non-IN cross-border vendor. | Places packet on hold and drafts an actionable follow-up request. |
| **`REJECTED`** | Missing mandatory fields, watchlist hit, invalid PAN/GSTIN/IFSC format, PAN–GSTIN mismatch, or beneficiary mismatch. | Blocks onboarding and drafts a compliance rejection notice. |
