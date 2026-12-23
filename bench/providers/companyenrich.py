"""CompanyEnrich - https://docs.companyenrich.com/api-reference/v2/get-companies-enrich

GET https://api.companyenrich.com/v2/companies/enrich?domain=...   (Authorization: Bearer <key>)
1 credit per company returned; 404 = not found.

CompanyEnrich gives two headcounts:
  reportedEmployees  the headcount range the company reports itself (e.g. on LinkedIn)
  employees          CompanyEnrich's own estimate
Both are recorded, each left empty when the API does not return it:
  employees_range = the headcount that gets compared (config: companyenrich.headcount,
                    "reported" = reportedEmployees, agreed for this benchmark; or "estimate")
  employees_alt   = the other one
normalized.csv also keeps the exact text the API returned (x_raw_employees_range / _alt).
headcount_fallback: true would fill an empty headcount from the other figure (off by default,
so the two figures are never mixed).

Paid expansions (config: companyenrich.expand): financial, keywords, naicsCodes, technologies
(and workforce) each add 1 credit per company returned. They are what CompanyEnrich's own
benchmark counts for funding, keywords, NAICS and technologies, so the data-depth comparison
needs them. `fetch --refetch companyenrich` re-requests only rows saved without them.
"""
from __future__ import annotations

from typing import Any

from ..schema import first_of, is_empty
from .base import Provider, Request

_REPORTED = ["reportedEmployees"]
_ESTIMATE = ["employees", "workforce.employeeCountRange"]


class CompanyEnrich(Provider):
    name = "companyenrich"
    env_key = "COMPANYENRICH_API_KEY"
    defaults = {"requests_per_minute": 30, "concurrency": 1, "timeout_s": 60, "max_retries": 4,
                "headcount": "reported", "headcount_fallback": False, "expand": []}

    FIELD_MAP = {
        "name": ["name", "legalName"],
        "domain": ["domain", "website"],
        "employees_exact": ["workforce.observedEmployeeCount"],   # only with expand=workforce
        "employees_range": _REPORTED,
        "employees_alt": _ESTIMATE,
        "industry": ["industry", "industries"],
        "country": ["location.country.name", "location.country.code"],
        "city": ["location.city.name"],
        "linkedin_url": ["socials.linkedinUrl", "socials.linkedinId"],
        "founded_year": ["foundedYear"],
        "revenue": ["revenue"],
        "description": ["description"],
        "phone": ["location.phone"],
    }

    def __init__(self, api_key: str, settings: dict | None = None):
        super().__init__(api_key, settings)
        mode = str(self.settings.get("headcount", "reported")).lower()
        if mode not in ("reported", "estimate"):
            raise SystemExit(f"companyenrich: headcount must be 'reported' or 'estimate', not '{mode}'")
        self.headcount = mode
        primary, other = (_REPORTED, _ESTIMATE) if mode == "reported" else (_ESTIMATE, _REPORTED)
        fallback = bool(self.settings.get("headcount_fallback"))
        self.FIELD_MAP = {**self.FIELD_MAP, "employees_range": primary + (other if fallback else []),
                          "employees_alt": other}
        self._primary = primary

    DEPTH_MAP = {
        "company_id": ["id"], "name": ["name", "legalName"], "domain_website": ["domain", "website"],
        "description": ["description"], "logo": ["logoUrl"],
        "industry": ["industry", "industries", "reportedIndustry"],
        "employee_count_or_range": ["employees", "reportedEmployees", "workforce.observedEmployeeCount"],
        "revenue": ["revenue"], "founded_year": ["foundedYear"], "company_type": ["type"],
        "location": ["location.country.name", "location.city.name", "location.address"],
        "phone": ["location.phone"], "email": ["email", "emails"],
        "linkedin": ["socials.linkedinUrl", "socials.linkedinId"], "facebook": ["socials.facebookUrl"],
        "twitter_x": ["socials.twitterUrl"], "instagram": ["socials.instagramUrl"],
        "youtube": ["socials.youtubeUrl"], "crunchbase": ["socials.crunchbaseUrl"], "follower_count": [],
        "categories": ["categories"], "keywords_tags_specialties": ["keywords"],
        "naics": ["naicsCodes", "naics"], "sic": [], "technologies": ["technologies"],
        "funding_data": ["financial.funding", "financial.fundingRounds", "financial.totalFunding",
                         "financial.fundingStage"],
        "corporate_relations": ["subsidiaries", "parentCompany", "parent"],
    }

    @property
    def expand(self) -> list[str]:
        e = self.settings.get("expand") or []
        return [e] if isinstance(e, str) else list(e)

    def build_request(self, value: str) -> Request:
        params = {"domain": value, **self.extra_params}
        if self.expand:
            params["expand"] = self.expand          # sent as expand=a&expand=b
        return Request(
            "GET", "https://api.companyenrich.com/v2/companies/enrich",
            params=params,
            headers={"Authorization": f"Bearer {self.api_key}", "Accept": "application/json"},
        )

    def _saved_expand(self, record: dict) -> list[str]:
        e = (record.get("request_params") or {}).get("expand") or []
        return [e] if isinstance(e, str) else list(e)

    def credits(self, record: dict) -> float | None:
        if record.get("status") != "found":
            return 0.0
        return 1.0 + len(self._saved_expand(record))

    def needs_refetch(self, record: dict) -> bool:
        """Only rows saved without the expansions now in config.yaml (no double charges)."""
        return bool(set(self.expand) - set(self._saved_expand(record)))

    def extras(self, body: Any) -> dict:
        obj = self.company_obj(body) or {}
        used_primary = not is_empty(first_of(obj, self._primary))
        has_any = used_primary or not is_empty(first_of(obj, self.FIELD_MAP["employees_range"]))
        source = None
        if has_any:
            source = self.headcount if used_primary else \
                "fallback_" + ("estimate" if self.headcount == "reported" else "reported")
        return {"x_updated_at": obj.get("updatedAt") if isinstance(obj, dict) else None,
                "x_headcount_source": source}
