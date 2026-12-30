import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Image as RLImage
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_REPORT_DIR = BASE_DIR / "reports"


def _safe_filename_part(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", value).strip("_")
    return (cleaned[:40] or "vendor")


def _display_date(value: str | None) -> str:
    if not value:
        return "Not recorded"
    try:
        return datetime.fromisoformat(value).strftime("%d %b %Y")
    except (TypeError, ValueError):
        return str(value)


def _format_utc(value: str | None) -> str:
    if not value:
        return "Not recorded"
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc).strftime(
            "%d %b %Y, %H:%M UTC"
        )
    except (TypeError, ValueError):
        return str(value)


def generate_pdf(result: dict, report_dir=None, owner_token=None, brand_name=None) -> str:
    """Generate a vendor breach-history screening PDF and return its path.

    Filenames are generated safely and never use raw, user-supplied vendor text.
    """
    brand_name = (
        brand_name or os.environ.get("BRAND_NAME") or "BreachVerdict"
    ).strip()
    report_dir = Path(
        report_dir or os.environ.get("REPORT_DIR") or DEFAULT_REPORT_DIR
    )
    report_dir.mkdir(parents=True, exist_ok=True)
    owner_part = ""
    if owner_token:
        cleaned_owner = re.sub(r"[^A-Za-z0-9_-]", "", str(owner_token))
        if cleaned_owner:
            owner_part = f"{cleaned_owner}_"
    filename = (
        f"vendor_risk_{_safe_filename_part(result['vendor_name'])}_{owner_part}"
        f"{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}_"
        f"{uuid.uuid4().hex[:8]}.pdf"
    )
    destination = (report_dir / filename).resolve()
    doc = SimpleDocTemplate(
        str(destination),
        pagesize=letter,
        rightMargin=54,
        leftMargin=54,
        topMargin=54,
        bottomMargin=54,
        title=f"Vendor Risk Screening - {result['vendor_name']}",
        author=brand_name,
    )
    styles = getSampleStyleSheet()
    title = ParagraphStyle(
        "ReportTitle",
        parent=styles["Title"],
        fontName="Helvetica-Bold",
        fontSize=22,
        leading=26,
        textColor=colors.HexColor("#0b1220"),
    )
    subtitle = ParagraphStyle(
        "ReportSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=11,
        leading=15,
        textColor=colors.HexColor("#64748b"),
    )
    h2 = ParagraphStyle(
        "ReportHeading",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=14,
        leading=18,
        spaceBefore=10,
        spaceAfter=6,
        textColor=colors.HexColor("#6d28d9"),
    )
    body = ParagraphStyle(
        "ReportBody",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=10,
        leading=14,
        spaceAfter=4,
    )
    small = ParagraphStyle(
        "ReportSmall",
        parent=body,
        fontSize=8,
        leading=11,
        textColor=colors.HexColor("#64748b"),
    )
    brand_style = ParagraphStyle(
        "ReportBrand",
        parent=body,
        fontName="Helvetica-Bold",
        fontSize=17,
        leading=19,
        textColor=colors.HexColor("#0b1220"),
        spaceAfter=1,
    )
    brand_tagline = ParagraphStyle(
        "ReportBrandTagline",
        parent=small,
        fontName="Helvetica-Bold",
        fontSize=6.8,
        leading=8,
        textColor=colors.HexColor("#64748b"),
    )
    story = []

    vendor_name = escape(str(result["vendor_name"]))
    vendor_type = escape(str(result.get("vendor_type_label") or result["vendor_type"]))

    logo_path = BASE_DIR / "static" / "logo-mark.png"
    brand_cell = [
        Paragraph(escape(brand_name), brand_style),
        Paragraph("VENDOR RISK INTELLIGENCE", brand_tagline),
    ]
    if logo_path.exists():
        header_data = [[RLImage(str(logo_path), width=42, height=42), brand_cell]]
    else:
        header_data = [[Paragraph("", body), brand_cell]]
    header_table = Table(header_data, colWidths=[54, 450])
    header_table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    story.append(header_table)
    story.append(Spacer(1, 7))
    accent = Table(
        [["", "", ""]],
        colWidths=[168, 168, 168],
        rowHeights=[3],
        style=TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, 0), colors.HexColor("#06b6d4")),
                ("BACKGROUND", (1, 0), (1, 0), colors.HexColor("#7c3aed")),
                ("BACKGROUND", (2, 0), (2, 0), colors.HexColor("#db2777")),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        ),
    )
    story.append(accent)
    story.append(Spacer(1, 18))

    story.append(Paragraph("Vendor Risk Screening", title))
    story.append(
        Paragraph("HHS OCR breach-history screen for vendor due diligence", subtitle)
    )
    story.append(Spacer(1, 16))

    level_colors = {
        "CRITICAL": "#be123c",
        "HIGH": "#c2410c",
        "MEDIUM": "#a16207",
        "LOW": "#15803d",
    }
    level_color = level_colors.get(result["risk_level"], "#334155")

    story.append(Paragraph(f"<b>Vendor:</b> {vendor_name}", body))
    story.append(Paragraph(f"<b>Vendor type:</b> {vendor_type}", body))
    story.append(
        Paragraph(
            f"<b>Scan generated:</b> {_format_utc(result.get('scan_date'))}", body
        )
    )
    story.append(
        Paragraph(
            f"<b>HHS data retrieved:</b> {_format_utc(result.get('data_as_of'))}", body
        )
    )
    story.append(Spacer(1, 10))

    story.append(
        Paragraph(
            f"Risk level: <font color='{level_color}'><b>{escape(result['risk_level'])}</b></font> "
            f"({int(result['risk_score'])}/100)",
            styles["Heading3"],
        )
    )
    story.append(
        Paragraph(
            "This is a screening indicator based on the public HHS breach report "
            "list and the vendor category. It is not a HIPAA compliance "
            "determination, legal opinion, or security certification.",
            body,
        )
    )
    story.append(Spacer(1, 8))

    factors = result.get("risk_factors") or []
    if factors:
        story.append(Paragraph("Risk factors", h2))
        for factor in factors:
            story.append(Paragraph(f"&bull; {escape(str(factor))}", body))
        story.append(Spacer(1, 6))

    breach_history = result["breach_history"]
    story.append(Paragraph("HHS OCR breach-history results", h2))
    if breach_history.get("vendor_found"):
        story.append(
            Paragraph(
                f"<font color='#be123c'><b>{breach_history['breach_count']} matching "
                "breach report(s)</b></font> were found in the current HHS OCR snapshot.",
                body,
            )
        )
        story.append(
            Paragraph(
                f"Total individuals affected across the matching reports: "
                f"{int(breach_history.get('individuals_affected', 0)):,}. "
                "This is the sum reported by the submitting organizations, not a "
                "count of unique people.",
                body,
            )
        )
        rows = breach_history.get("breaches") or []
        if rows:
            data = [["Report date", "Entity named by HHS", "Affected", "Breach type", "Status"]]
            for breach in rows:
                data.append(
                    [
                        _display_date(breach.get("date")),
                        Paragraph(
                            escape(str(breach.get("entity") or "")), small
                        ),
                        f"{int(breach.get('affected') or 0):,}",
                        Paragraph(escape(str(breach.get("type") or "")), small),
                        Paragraph(escape(str(breach.get("status") or "")), small),
                    ]
                )
            table = Table(
                data,
                colWidths=[62, 176, 52, 118, 92],
                repeatRows=1,
            )
            table.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0b1220")),
                        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                        ("FONTSIZE", (0, 0), (-1, 0), 8),
                        ("FONTNAME", (0, 1), (0, -1), "Helvetica"),
                        ("FONTNAME", (2, 1), (2, -1), "Helvetica"),
                        ("FONTSIZE", (0, 1), (0, -1), 8),
                        ("FONTSIZE", (2, 1), (2, -1), 8),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#dbe3ef")),
                        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                        ("LEFTPADDING", (0, 0), (-1, -1), 4),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                        ("TOPPADDING", (0, 0), (-1, -1), 4),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ]
                )
            )
            story.append(Spacer(1, 6))
            story.append(table)
            if breach_history["breach_count"] > len(rows):
                story.append(
                    Paragraph(
                        f"Showing the {len(rows)} most recent reports of "
                        f"{breach_history['breach_count']} matches.",
                        small,
                    )
                )
    else:
        story.append(
            Paragraph(
                "No matching reports were found in the current HHS OCR Breach Portal "
                "snapshot.",
                body,
            )
        )
        story.append(
            Paragraph(
                "A missing report does not establish that a vendor is secure or "
                "HIPAA compliant. Continue standard due diligence.",
                body,
            )
        )
    story.append(Spacer(1, 8))

    story.append(Paragraph("Suggested next actions", h2))
    for action in result["required_actions"]:
        story.append(Paragraph(f"&bull; {escape(str(action))}", body))
    story.append(Spacer(1, 10))

    story.append(Paragraph("Source and limitations", h2))
    story.append(
        Paragraph(
            "Source: U.S. Department of Health and Human Services, Office for Civil "
            "Rights, Breach Portal (reports affecting 500 or more individuals). "
            "HHS publishes reports after review, so recently submitted events may "
            "not yet appear. Matching is based on the vendor name supplied and may "
            "include related or unrelated entities with similar names. Verify the "
            "entity identity and review the original HHS records before relying on "
            "this report.",
            small,
        )
    )
    story.append(
        Paragraph(
            f"Methodology: {escape(str(result.get('methodology', 'See application documentation.')))}",
            small,
        )
    )
    story.append(Spacer(1, 10))
    story.append(
        Paragraph(
            f"Generated by {escape(brand_name)}. This report supports vendor "
            "due-diligence documentation and is not legal advice.",
            small,
        )
    )

    doc.build(story)
    return str(destination)
