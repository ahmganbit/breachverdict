"""Curated high-intent vendor pages backed by the local HHS OCR snapshot.

Only vendors with verified name matches in the bundled snapshot are listed.
Each page states explicitly that name matching is broad and is not a finding
that the vendor caused a breach or is non-compliant.
"""

VENDOR_PAGES = (
    {"slug": "change-healthcare", "name": "Change Healthcare", "vendor_type": "billing"},
    {"slug": "athenahealth", "name": "athenahealth", "vendor_type": "ehr"},
    {"slug": "cerner", "name": "Cerner", "vendor_type": "ehr"},
    {"slug": "veradigm", "name": "Veradigm", "vendor_type": "ehr"},
    {"slug": "greenway-health", "name": "Greenway Health", "vendor_type": "ehr"},
    {"slug": "carecloud", "name": "CareCloud", "vendor_type": "ehr"},
    {"slug": "modernizing-medicine", "name": "Modernizing Medicine", "vendor_type": "ehr"},
    {"slug": "waystar", "name": "Waystar", "vendor_type": "billing"},
    {"slug": "r1-rcm", "name": "R1 RCM", "vendor_type": "billing"},
    {"slug": "zelis", "name": "Zelis", "vendor_type": "billing"},
    {"slug": "trizetto-provider-solutions", "name": "TriZetto Provider Solutions", "vendor_type": "billing"},
    {"slug": "optum", "name": "Optum", "vendor_type": "other"},
    {"slug": "nuance-communications", "name": "Nuance Communications", "vendor_type": "other"},
    {"slug": "ciox-health", "name": "Ciox Health", "vendor_type": "other"},
    {"slug": "datavant", "name": "Datavant", "vendor_type": "other"},
    {"slug": "cognizant", "name": "Cognizant", "vendor_type": "other"},
    {"slug": "sutherland-healthcare-solutions", "name": "Sutherland Healthcare Solutions", "vendor_type": "other"},
    {"slug": "infosys", "name": "Infosys", "vendor_type": "other"},
    {"slug": "conduent", "name": "Conduent", "vendor_type": "other"},
    {"slug": "meddata", "name": "MedData", "vendor_type": "other"},
    {"slug": "labcorp", "name": "LabCorp", "vendor_type": "other"},
    {"slug": "quest-diagnostics", "name": "Quest Diagnostics", "vendor_type": "other"},
    {"slug": "bioreference", "name": "BioReference", "vendor_type": "other"},
    {"slug": "philips-respironics", "name": "Philips Respironics", "vendor_type": "other"},
    {"slug": "zoll-medical", "name": "ZOLL Medical", "vendor_type": "other"},
    {"slug": "mckesson", "name": "McKesson", "vendor_type": "other"},
    {"slug": "iron-mountain", "name": "Iron Mountain", "vendor_type": "other"},
    {"slug": "shred-it", "name": "Shred-it", "vendor_type": "other"},
    {"slug": "xerox", "name": "Xerox", "vendor_type": "other"},
    {"slug": "canon-business-process-services", "name": "Canon Business Process Services", "vendor_type": "other"},
)

_BY_SLUG = {vendor["slug"]: vendor for vendor in VENDOR_PAGES}


def get_vendor_page(slug):
    """Return a curated vendor definition for an exact known slug."""
    return _BY_SLUG.get(str(slug or "").strip().lower())


def related_vendors(slug, limit=6):
    """Return other vendor pages in the same category, then alphabetical."""
    current = get_vendor_page(slug)
    if not current:
        return []
    same = [
        vendor
        for vendor in VENDOR_PAGES
        if vendor["slug"] != slug and vendor["vendor_type"] == current["vendor_type"]
    ]
    others = [
        vendor
        for vendor in VENDOR_PAGES
        if vendor["slug"] != slug and vendor["vendor_type"] != current["vendor_type"]
    ]
    return (same + others)[:limit]
