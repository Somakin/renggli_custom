"""Swiss QR bill for submitted Sales Invoices (Frappe/ERPNext v16).

The invoice format is configurable via renggli_invoice_print_format in site_config.json.
The editable Jinja format 'QR Zahlteil' receives qr_image (a PNG data URI)
and qr_amount (the amount used in the QR payload). No QR File is created.
"""

import base64
import io
import re
from decimal import Decimal, ROUND_HALF_UP

import frappe
import qrcode
from bs4 import BeautifulSoup
from frappe.utils.file_manager import save_file
from frappe.utils.pdf import get_pdf
from pypdf import PdfReader, PdfWriter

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
    iban, creditor_name, creditor_street, creditor_number, creditor_pincode,
    creditor_city, creditor_country, amount, currency, debtor_name,
    debtor_street, debtor_number, debtor_pincode, debtor_city, debtor_country,
    message,
):
    # Preserve the deployed payload structure; change only the amount source.
    return "\n".join([
        "SPC", "0200", "1", iban,
        "S", creditor_name, creditor_street, creditor_number,
        creditor_pincode, creditor_city, creditor_country,
        "", "", "", "", "", "", "",
        f"{amount:.2f}", currency,
        "S", debtor_name, debtor_street, debtor_number,
        debtor_pincode, debtor_city, debtor_country,
        "NON", "", message, "EPD", "", "",
    ])


def _get_payment_amount(doc):
    if doc.docstatus != 1:
        frappe.throw("QR-Rechnungen können nur für gebuchte Rechnungen erstellt werden.")
    if doc.is_return:
        return Decimal("0.00")
    if doc.outstanding_amount is None:
        frappe.throw("Der ausstehende Rechnungsbetrag konnte nicht ermittelt werden.")
    amount = Decimal(str(doc.outstanding_amount)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    if amount <= 0:
        return Decimal("0.00")
    if doc.currency not in ("CHF", "EUR"):
        frappe.throw("Der Schweizer QR-Zahlteil unterstützt nur CHF und EUR.")
    if doc.party_account_currency != doc.currency:
        frappe.throw("Rechnungs- und Debitorenkontowährung müssen für den QR-Zahlteil übereinstimmen.")
    return amount


def _get_qr_payload(doc, amount):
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
        amount=amount,
        currency=doc.currency,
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


def _resolve_invoice_print_format():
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


def _get_qr_pdf(doc, amount):
    payload = _get_qr_payload(doc, amount)
    if not payload:
        frappe.throw("QR-Zahlteil konnte nicht erstellt werden: Anschriften oder IBAN prüfen.")
    png = _make_qr_png(payload)
    qr_image = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
    fmt = frappe.get_doc("Print Format", QR_PRINT_FORMAT)
    if fmt.disabled or fmt.doc_type != "Sales Invoice" or fmt.print_format_type != "Jinja":
        frappe.throw("QR-Druckformat 'QR Zahlteil' ist nicht als aktives Jinja-Format eingerichtet.")
    # Fail explicitly if the DB-managed template was not updated with the module.
    if "qr_amount" not in (fmt.html or "") or "qr_image" not in (fmt.html or ""):
        frappe.throw("Druckformat 'QR Zahlteil' muss auf qr_amount und qr_image umgestellt werden.")
    qr_html = frappe.render_template(fmt.html, {
        "doc": doc, "qr_image": qr_image, "qr_amount": float(amount),
    })
    soup = BeautifulSoup(qr_html, "html.parser")
    matching_images = [img for img in soup.find_all("img") if img.get("src") == qr_image]
    if len(matching_images) != 1:
        frappe.throw("QR-Druckformat muss genau ein eingebettetes QR-Bild enthalten.")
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
    # Reload from DB after the standard ERPNext submission/ledger logic.
    doc = frappe.get_doc("Sales Invoice", name)
    amount = _get_payment_amount(doc)
    invoice_pdf = frappe.get_print(
        "Sales Invoice", name,
        print_format=_resolve_invoice_print_format(),
        as_pdf=True, no_letterhead=0,
    )
    invoice_reader = PdfReader(io.BytesIO(invoice_pdf))
    if not invoice_reader.pages:
        frappe.throw("Rechnungsdruckformat hat keine PDF-Seiten erzeugt.")
    if amount <= 0:
        return invoice_pdf
    qr_pdf = _get_qr_pdf(doc, amount)
    writer = PdfWriter()
    for page in invoice_reader.pages:
        writer.add_page(page)
    for page in PdfReader(io.BytesIO(qr_pdf)).pages:
        writer.add_page(page)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def _invoice_filename(name):
    return name.replace("/", "_").replace("\\", "_") + ".pdf"


@frappe.whitelist()
def download_invoice_with_qr(name):
    """Render a new download using today's outstanding balance; never replace an attachment."""
    doc = frappe.get_doc("Sales Invoice", name)
    doc.check_permission("read")
    pdf_bytes = get_invoice_with_qr_pdf(name)
    frappe.local.response.filename = _invoice_filename(name)
    frappe.local.response.filecontent = pdf_bytes
    frappe.local.response.type = "download"


def download_and_attach_invoice_with_qr(docname):
    """Archive once on submit; do not overwrite an existing invoice PDF."""
    file_name = _invoice_filename(docname)
    if frappe.db.exists("File", {
        "attached_to_doctype": "Sales Invoice",
        "attached_to_name": docname,
        "file_name": file_name,
    }):
        frappe.throw(f"PDF '{file_name}' ist bereits angehängt und wird nicht überschrieben.")
    pdf_bytes = get_invoice_with_qr_pdf(docname)
    return save_file(
        file_name, pdf_bytes, "Sales Invoice", docname,
        is_private=1, decode=False,
    )


def attach_invoice_with_qr_on_submit(doc, method=None):
    if doc.docstatus == 1:
        return download_and_attach_invoice_with_qr(doc.name)
