from datetime import datetime, timezone

from breach_data import HHSBreachData


VENDOR_TYPES = {
    "ehr": "EHR / EMR Software",
    "billing": "Medical Billing",
    "cloud_storage": "Cloud Storage",
    "email_service": "Email Service",
    "telehealth": "Telehealth Platform",
    "other": "Other",
}
HIGH_RISK_TYPES = {"ehr", "cloud_storage", "email_service", "billing"}
MAX_VENDOR_NAME_LENGTH = 120


class VendorRiskScanner:
    """Turn HHS breach history into a transparent, reproducible risk indicator.

    The score reflects only two things: inherent risk from the vendor category
    and the number of matching reports in the public HHS OCR breach portal. It
    is a screening tool, not a legal opinion or a determination of HIPAA
    compliance.
    """

    def __init__(self, breach_db=None):
        self.breach_db = breach_db or HHSBreachData()

    def scan_vendor(self, vendor_name: str, vendor_type: str = "other") -> dict:
        if not isinstance(vendor_name, str):
            raise ValueError("Vendor name is required.")
        vendor_name = " ".join(vendor_name.split())
        if len(vendor_name) < 2:
            raise ValueError("Enter a vendor name with at least 2 characters.")
        if len(vendor_name) > MAX_VENDOR_NAME_LENGTH:
            raise ValueError(
                f"Vendor name must be {MAX_VENDOR_NAME_LENGTH} characters or fewer."
            )
        vendor_type = (vendor_type or "other").strip().lower()
        if vendor_type not in VENDOR_TYPES:
            raise ValueError(f"Unknown vendor type: {vendor_type}")

        breach_data = self.breach_db.get_breach_data(vendor_name)
        risk_score = self._calculate_risk_score(breach_data, vendor_type)
        risk_level = self._get_risk_level(risk_score)
        return {
            "vendor_name": vendor_name,
            "vendor_type": vendor_type,
            "vendor_type_label": VENDOR_TYPES[vendor_type],
            "scan_date": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "risk_score": risk_score,
            "risk_level": risk_level,
            "risk_factors": self._get_risk_factors(breach_data, vendor_type),
            "breach_history": breach_data,
            "required_actions": self._get_required_actions(risk_level, vendor_type),
            "data_as_of": breach_data.get("data_as_of"),
            "methodology": (
                "Screening score: 20 points (other vendor) or 40 points "
                "(EHR, billing, cloud storage, or email vendor), plus up to "
                "60 points for matching HHS OCR breach reports. This is not "
                "a HIPAA compliance determination or legal opinion. A missing "
                "report does not prove compliance or security."
            ),
        }

    def _calculate_risk_score(self, breach_data: dict, vendor_type: str) -> int:
        score = 40 if vendor_type in HIGH_RISK_TYPES else 20
        if breach_data["vendor_found"]:
            score += min(60, breach_data["breach_count"] * 20)
        return min(100, score)

    @staticmethod
    def _get_risk_level(score: int) -> str:
        if score >= 80:
            return "CRITICAL"
        if score >= 60:
            return "HIGH"
        if score >= 40:
            return "MEDIUM"
        return "LOW"

    @staticmethod
    def _get_risk_factors(breach_data: dict, vendor_type: str) -> list[str]:
        factors = []
        if vendor_type in HIGH_RISK_TYPES:
            factors.append(
                f"{VENDOR_TYPES[vendor_type]} vendors handle information in a "
                "higher-risk category."
            )
        else:
            factors.append("Base screening risk for this vendor category.")
        if breach_data["vendor_found"]:
            count = breach_data["breach_count"]
            factors.append(
                f"{count} matching breach report{'s' if count != 1 else ''} "
                "found in the HHS OCR Breach Portal."
            )
        else:
            factors.append("No matching reports found in the current HHS snapshot.")
        return factors

    @staticmethod
    def _get_required_actions(risk_level: str, vendor_type: str) -> list[str]:
        actions = {
            "CRITICAL": [
                "Request the current Business Associate Agreement (BAA) and verify it covers this service.",
                "Ask the vendor for its latest SOC 2 Type II or equivalent independent security report and evidence of encryption.",
                "Escalate the finding to your compliance officer/privacy officer and document the decision.",
                "Review whether interim safeguards or suspension of data sharing is appropriate.",
            ],
            "HIGH": [
                "Request an updated SOC 2 Type II report and the vendor's breach response procedures.",
                "Verify the BAA, encryption in transit and at rest, and access controls.",
                "Ask for written confirmation of the remediation steps taken after reported incidents.",
                "Set a date for the next vendor security review.",
            ],
            "MEDIUM": [
                "Obtain current security certifications or independent assessment evidence.",
                "Update the vendor risk assessment file with this report and the vendor's responses.",
                "Include the vendor in the next scheduled HIPAA risk review.",
            ],
            "LOW": [
                "Complete the standard scheduled vendor review.",
                "Keep this report and the vendor's due-diligence evidence on file.",
            ],
        }
        return actions.get(risk_level, [])
