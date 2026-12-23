"""The Companies API - https://www.thecompaniesapi.com/api/enrich-company-from-domain

GET https://api.thecompaniesapi.com/v2/companies/{domain}   (Authorization: Basic <key>)
1 credit per enriched company, nothing charged when no company is found
(404 {"message": "companyNotFound"}). 500 free credits at signup.
Headquarters location is only present for some companies; we do NOT fall back to
about.yearFoundedPlace (place of founding is not the HQ).
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

from .base import Provider, Request


class TheCompaniesAPI(Provider):
    name = "thecompaniesapi"
    env_key = "THECOMPANIESAPI_API_KEY"
    defaults = {"requests_per_minute": 60, "concurrency": 1, "timeout_s": 60, "max_retries": 4}

    FIELD_MAP = {
        "name": ["about.name", "name"],
        "domain": ["domain.domain", "domain"],
        "employees_exact": ["about.totalEmployeesExact"],
        "employees_range": ["about.totalEmployees"],
        "industry": ["about.industry", "about.industries"],
        "country": ["locations.headquarters.country.name", "locations.headquarters.country.code"],
        "city": ["locations.headquarters.city.name", "locations.headquarters.city"],
        "linkedin_url": ["socials.linkedin.url", "socials.linkedin.id", "socials.linkedin"],
        "founded_year": ["about.yearFounded"],
        "revenue": ["finances.revenue"],
        "description": ["descriptions.primary", "descriptions.website"],
        "phone": ["contacts.phones.0.value", "contacts.phones.0.number", "contacts.phones.0"],
    }

    DEPTH_MAP = {
        "company_id": ["meta.mysqlId", "id"], "name": ["about.name", "about.nameLegal"],
        "domain_website": ["domain.domain"], "description": ["descriptions.primary", "descriptions.website"],
        "logo": ["assets.logoSquare.src"], "industry": ["about.industry", "about.industries"],
        "employee_count_or_range": ["about.totalEmployees", "about.totalEmployeesExact"],
        "revenue": ["finances.revenue"], "founded_year": ["about.yearFounded"],
        "company_type": ["about.businessType"],
        "location": ["locations.headquarters.country.name", "locations.headquarters.city.name",
                     "locations.headquarters.address.raw"],
        "phone": ["contacts.phones"], "email": ["contacts.emails"],
        "linkedin": ["socials.linkedin.url", "socials.linkedin.idNumeric"], "facebook": ["socials.facebook.url"],
        "twitter_x": ["socials.twitter.url"], "instagram": ["socials.instagram.url"],
        "youtube": ["socials.youtube.url"], "crunchbase": ["socials.crunchbase.url"], "follower_count": [],
        "categories": [], "keywords_tags_specialties": ["about.keywords", "keywords"],
        "naics": ["codes.naics"], "sic": ["codes.sic"], "technologies": ["technologies.active", "technologies"],
        "funding_data": ["finances.funding", "finances.totalFunding", "finances.fundingRounds"],
        "corporate_relations": ["companies.subsidiaries", "companies.parent", "companies.acquiredBy"],
    }

    def build_request(self, value: str) -> Request:
        return Request(
            "GET", f"https://api.thecompaniesapi.com/v2/companies/{quote(value.strip(), safe='')}",
            params=dict(self.extra_params),
            headers={"Authorization": f"Basic {self.api_key}", "Accept": "application/json"},
        )

    def extras(self, body: Any) -> dict:
        obj = self.company_obj(body) or {}
        meta = obj.get("meta") if isinstance(obj, dict) else None
        if not isinstance(meta, dict) and isinstance(body, dict):
            meta = body.get("meta")
        return {"x_updated_at": (meta or {}).get("syncedAt")}

    def company_obj(self, body: Any) -> Any:
        if isinstance(body, dict) and isinstance(body.get("company"), dict):
            return body["company"]
        return body
