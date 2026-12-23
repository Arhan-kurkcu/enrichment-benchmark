"""People Data Labs Company Enrichment - https://docs.peopledatalabs.com

GET https://api.peopledatalabs.com/v5/company/enrich?website=...   (X-Api-Key: <key>)
Free plan: 100 company matches per month (no-match is free).
"""
from __future__ import annotations

from typing import Any

from ..schema import is_empty
from .base import Provider, Request


class PeopleDataLabs(Provider):
    name = "peopledatalabs"
    env_key = "PDL_API_KEY"
    defaults = {"requests_per_minute": 60, "concurrency": 1, "timeout_s": 30, "max_retries": 4}

    FIELD_MAP = {
        "name": ["display_name", "name"],
        "domain": ["website"],
        "employees_exact": ["employee_count"],
        "employees_range": ["size"],
        "industry": ["industry", "industry_v2"],
        "country": ["location.country"],
        "city": ["location.locality"],
        "linkedin_url": ["linkedin_url", "linkedin_slug"],
        "founded_year": ["founded"],
        "revenue": ["inferred_revenue"],
        "description": ["summary", "headline"],
        "phone": [],
    }

    DEPTH_MAP = {
        "company_id": ["id"], "name": ["display_name", "name"], "domain_website": ["website"],
        "description": ["summary", "headline"], "logo": [], "industry": ["industry", "industry_v2"],
        "employee_count_or_range": ["employee_count", "size"], "revenue": ["inferred_revenue"],
        "founded_year": ["founded"], "company_type": ["type"],
        "location": ["location.name", "location.country", "location.locality"], "phone": [], "email": [],
        "linkedin": ["linkedin_url", "linkedin_id"], "facebook": ["facebook_url"], "twitter_x": ["twitter_url"],
        "instagram": [], "youtube": [], "crunchbase": [], "follower_count": [],
        "categories": [], "keywords_tags_specialties": ["tags"], "naics": ["naics"], "sic": ["sic"],
        "technologies": [], "funding_data": ["number_funding_rounds", "total_funding_raised",
                                              "latest_funding_stage", "funding_stages"],
        "corporate_relations": ["affiliated_profiles", "parent", "subsidiaries"],
    }

    def depth(self, body: Any) -> dict:
        out = super().depth(body)
        obj = self.company_obj(body) or {}
        # as in CompanyEnrich's benchmark: Crunchbase only when a profile URL contains crunchbase.com
        profiles = obj.get("profiles") or [] if isinstance(obj, dict) else []
        if out:
            out["crunchbase"] = int(any("crunchbase.com" in str(p) for p in profiles if not is_empty(p)))
        return out

    def build_request(self, value: str) -> Request:
        return Request(
            "GET", "https://api.peopledatalabs.com/v5/company/enrich",
            params={"website": value, **self.extra_params},
            headers={"X-Api-Key": self.api_key, "Accept": "application/json"},
        )
