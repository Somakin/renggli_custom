"""Swiss QR bill and appended payment slip for Sales Invoice (Frappe/ERPNext v16).

The Sales Invoice format is configurable via site_config.json key
``renggli_invoice_print_format``. If omitted, the Sales Invoice default is used.

The "QR Zahlteil" Jinja Print Format remains editable in ERPNext. It is rendered
*without* the full Frappe print-page wrapper, which was shown to produce blank PDFs
with wkhtmltopdf on the current stack.
"""

import base64
import io
import re

import frappe
import qrcode
from bs4 import BeautifulSoup
from frappe.utils.file_manager import save_file
from frappe.utils.pdf import get_pdf
from pypdf import PdfReader, PdfWriter

QR_FIELD = "custom_qr_code_image"
QR_PRINT_FORMAT = "QR Zahlteil"
PRINT_FORMAT_CONFIG_KEY = "renggli_invoice_print_format"


def split_street(address):
    if not address:
        return "", ""
    match = re.match(r"^(.*?)(\d+\w*)$", address.strip())
    if match:
        return match.group(1).strip(), match.group(2).strip()
    return address.strip(), ""


def build_swiss_qr_payload(
    iban,
    creditor_name,
    creditor_street,
    creditor_number,
    creditor_pincode,
    creditor_city,
    creditor_country,
    amount,
    currency,
    debtor_name,
    debtor_street,
    debtor_number,
    debtor_pincode,
    debtor_city,
    debtor_country,
    message,
):
    # Keep the existing, deployed Swiss QR payload fields unchanged.
    return "\n".join(
        [
            "SPC", "0200", "1", iban,
            "S", creditor_name, creditor_street, creditor_number,
            creditor_pincode, creditor_city, creditor_country,
            "", "", "", "", "", "", "",
            f"{amount:.2f}", currency,
            "S", debtor_name, debtor_street, debtor_number,
            debtor_pincode, debtor_city, debtor_country,
            "NON", "", message, "EPD", "", "",
        ]
    )


def _get_qr_payload(doc):
    """Return payload if all required invoice master data is present; else None."""
    if not doc.company_address or not doc.customer_address:
        return None

    company = frappe.get_doc("Company", doc.company)
    if not company.default_bank_account:
        return None

    bank = frappe.get_doc("Account", company.default_bank_account)
    if not bank.iban:
        return None

    cmp_addr = frappe.get_doc("Address", doc.company_address)
    pay_addr = frappe.get_doc("Address", doc.customer_address)
    if not cmp_addr.country or not pay_addr.country:
        return None

    cmp_country = frappe.get_doc("Country", cmp_addr.country)
    pay_country = frappe.get_doc("Country", pay_addr.country)
    creditor_street, creditor_number = split_street(cmp_addr.address_line1)
    debtor_street, debtor_number = split_street(pay_addr.address_line1)

    return build_swiss_qr_payload(
        iban=(bank.iban or "").replace(" ", ""),
        creditor_name=doc.company or "",
        creditor_street=creditor_street,
        creditor_number=creditor_number,
        creditor_pincode=cmp_addr.pincode or "",
        creditor_city=cmp_addr.city or "",
        creditor_country=(cmp_country.code or "").upper(),
        amount=doc.grand_total or 0,
        currency=doc.currency or "CHF",
        debtor_name=doc.customer or "",
        debtor_street=debtor_street,
        debtor_number=debtor_number,
        debtor_pincode=pay_addr.pincode or "",
        debtor_city=pay_addr.city or "",
        debtor_country=(pay_country.code or "").upper(),
        message=doc.name or "",
    )


def _make_qr_png(payload):
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=2,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _qr_file_by_url(file_url):
    if not file_url:
        return None
    matches = frappe.get_all(
        "File",
        filters={"file_url": file_url},
        fields=["name", "file_name", "attached_to_doctype", "attached_to_name"],
        order_by="creation desc",
        limit=10,
    )
    # QR images are deliberately unattached: they must not enter the DMS export.
    for file in matches:
        if not file.attached_to_doctype and not file.attached_to_name and file.file_name.startswith("qr_code_"):
            return frappe.get_doc("File", file.name)
    return None


def _set_qr_url(doc, url):
    """Keep database AND in-memory document in sync without recursive save hooks."""
    if doc.get(QR_FIELD) != url:
        frappe.db.set_value("Sales Invoice", doc.name, QR_FIELD, url, update_modified=False)
    doc.set(QR_FIELD, url)


def _remove_obsolete_qr_file(docname, old_url, safe_file_prefix):
    """Remove only an unlinked QR file belonging to this invoice and used nowhere else."""
    if not old_url:
        return
    file_doc = _qr_file_by_url(old_url)
    if not file_doc or not file_doc.file_name.startswith(safe_file_prefix):
        return
    referenced = frappe.get_all(
        "Sales Invoice",
        filters={QR_FIELD: old_url},
        fields=["name"],
        limit=1,
    )
    if not referenced:
        frappe.delete_doc("File", file_doc.name, ignore_permissions=True)


def generate_qr_code(doc, method=None):
    """Idempotent QR generation; called by Sales Invoice after_insert/on_update."""
    if doc.docstatus == 2:  # Never regenerate on cancellation.
        return

    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", doc.name)
    prefix = f"qr_code_{safe_name}"
    old_url = doc.get(QR_FIELD)
    payload = _get_qr_payload(doc)

    if not payload:
        # Never leave a stale payment QR in a draft after required data is removed.
        if old_url:
            _set_qr_url(doc, None)
            _remove_obsolete_qr_file(doc.name, old_url, prefix)
        return

    png = _make_qr_png(payload)
    existing_file = _qr_file_by_url(old_url)
    if existing_file:
        try:
            if existing_file.get_content() == png:
                # URL already stored, just sync in-memory representation.
                doc.set(QR_FIELD, old_url)
                return old_url
        except (OSError, IOError):
            pass

    # Do not delete the old file until the new one is saved and linked via field.
    new_file = save_file(
        f"{prefix}.png", png, None, None, is_private=0, decode=False
    )
    _set_qr_url(doc, new_file.file_url)

    if old_url and old_url != new_file.file_url:
        _remove_obsolete_qr_file(doc.name, old_url, prefix)

    return new_file.file_url


def _resolve_invoice_print_format():
    """Optional per-site override; otherwise the DocType's configured default."""
    requested = (frappe.conf.get(PRINT_FORMAT_CONFIG_KEY) or "").strip()
    if not requested:
        requested = frappe.get_meta("Sales Invoice").default_print_format or "Standard"

    if requested != "Standard":
        if not frappe.db.exists("Print Format", requested):
            frappe.throw(f"Rechnungsdruckformat '{requested}' existiert nicht.")
        fmt = frappe.get_doc("Print Format", requested)
        if fmt.doc_type != "Sales Invoice" or fmt.disabled:
            frappe.throw(f"Rechnungsdruckformat '{requested}' ist nicht aktiv oder nicht für Ausgangsrechnungen.")
    return requested


def _get_qr_pdf(doc):
    """Render the QR Jinja print format directly, bypassing Frappe's print wrapper."""
    qr_url = doc.get(QR_FIELD)
    file_doc = _qr_file_by_url(qr_url)
    if not file_doc:
        frappe.throw(f"QR-Bild fehlt bei Rechnung {doc.name}. QR-Code erneut erzeugen.")

    fmt = frappe.get_doc("Print Format", QR_PRINT_FORMAT)
    if fmt.disabled or fmt.doc_type != "Sales Invoice" or fmt.print_format_type != "Jinja":
        frappe.throw("QR-Druckformat 'QR Zahlteil' ist nicht als aktives Jinja-Format eingerichtet.")

    # Confirmed successful in live read-only diagnosis: direct Jinja -> get_pdf.
    qr_html = frappe.render_template(fmt.html, {"doc": doc})
    soup = BeautifulSoup(qr_html, "html.parser")
    matching_images = [
        img for img in soup.find_all("img")
        if (img.get("src", "").split("?", 1)[0] == qr_url)
        or img.get("src", "").split("?", 1)[0].endswith(qr_url or "#nomatch")
    ]
    if len(matching_images) != 1:
        frappe.throw("QR-Druckformat muss genau ein Bild mit dem QR-Dateipfad enthalten.")

    png = file_doc.get_content()
    if not png.startswith(b"\x89PNG\r\n\x1a\n"):
        frappe.throw("QR-Bild ist keine gültige PNG-Datei.")
    matching_images[0]["src"] = "data:image/png;base64," + base64.b64encode(png).decode("ascii")

    pdf = get_pdf(str(soup))
    reader = PdfReader(io.BytesIO(pdf))
    if len(reader.pages) != 1:
        frappe.throw(f"QR-Zahlteil hat {len(reader.pages)} statt einer PDF-Seite.")

    text = (reader.pages[0].extract_text() or "").strip()
    if "Empfangsschein" not in text or "Zahlteil" not in text:
        frappe.throw("QR-Zahlteil ist leer oder enthält keinen erkennbaren Zahlteil.")
    if not reader.pages[0].images:
        frappe.throw("QR-Zahlteil enthält kein eingebettetes QR-Bild.")
    return pdf


def get_invoice_with_qr_pdf(name):
    doc = frappe.get_doc("Sales Invoice", name)
    if not doc.get(QR_FIELD):
        frappe.throw(f"QR-Bild bei {name} fehlt; PDF wurde nicht erstellt.")

    invoice_format = _resolve_invoice_print_format()
    invoice_pdf = frappe.get_print(
        "Sales Invoice",
        name,
        print_format=invoice_format,
        as_pdf=True,
        no_letterhead=0,
    )
    qr_pdf = _get_qr_pdf(doc)

    invoice_reader = PdfReader(io.BytesIO(invoice_pdf))
    if not invoice_reader.pages:
        frappe.throw("Rechnungsdruckformat hat keine PDF-Seiten erzeugt.")

    writer = PdfWriter()
    for page in invoice_reader.pages:
        writer.add_page(page)
    for page in PdfReader(io.BytesIO(qr_pdf)).pages:
        writer.add_page(page)

    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


@frappe.whitelist()
def download_invoice_with_qr(name):
    doc = frappe.get_doc("Sales Invoice", name)
    doc.check_permission("read")
    pdf_bytes = get_invoice_with_qr_pdf(name)
    safe_name = name.replace("/", "_")
    frappe.local.response.filename = f"{safe_name}_mit_qr.pdf"
    frappe.local.response.filecontent = pdf_bytes
    frappe.local.response.type = "download"


def download_and_attach_invoice_with_qr(docname):
    pdf_bytes = get_invoice_with_qr_pdf(docname)
    file_name = f"{docname.replace('/', '_')}_mit_qr.pdf"

    # Replace only an app-generated attachment with this exact name.
    existing = frappe.get_all(
        "File",
        filters={
            "attached_to_doctype": "Sales Invoice",
            "attached_to_name": docname,
            "file_name": file_name,
        },
        pluck="name",
    )

    # Save first, then clean up exact old attachment(s), so errors retain old PDFs.
    new_file = save_file(
        file_name, pdf_bytes, "Sales Invoice", docname,
        is_private=1, decode=False,
    )
    for file_id in existing:
        if file_id != new_file.name:
            frappe.delete_doc("File", file_id, ignore_permissions=True)
    return new_file


def attach_invoice_with_qr_on_submit(doc, method=None):
    # Submission may change totals/taxes; ensure QR payload is up to date.
    generate_qr_code(doc)
    if not doc.get(QR_FIELD):
        frappe.throw("QR-Zahlteil konnte nicht erstellt werden: Anschriften oder IBAN prüfen.")
    return download_and_attach_invoice_with_qr(doc.name)
