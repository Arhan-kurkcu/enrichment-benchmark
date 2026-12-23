"""Coresignal Multi-source Company API - https://docs.coresignal.com

GET https://api.coresignal.com/cdapi/v2/company_multi_source/enrich?website=...   (apikey: <key>)
Core company data costs 10 credits per successful record; the free trial
(7 days) is therefore only enough for roughly 200 records.
Field names below are best guesses until checked against a real response -
fix them here after the smoke test (re-normalizing is free, no new API calls).
"""
from __future__ import annotations

from .base import Provider, Request


class Coresignal(Provider):
    name = "coresignal"
    env_key = "CORESIGNAL_API_KEY"
    defaults = {"requests_per_minute": 60, "concurrency": 1, "timeout_s": 60, "max_retries": 4}

    FIELD_MAP = {
        "name": ["company_name", "name"],
        "domain": ["website", "company_website"],
        "employees_exact": ["employees_count", "employees_count_inferred"],
        "employees_range": ["size_range", "size"],
        "industry": ["industry", "categories_and_keywords"],
        "country": ["hq_country", "hq_location.country", "location_hq_country"],
        "city": ["hq_city", "hq_location.city", "location_hq_city"],
        "linkedin_url": ["linkedin_url", "professional_network_url", "url"],
        "founded_year": ["founded_year", "founded"],
        "revenue": ["revenue_annual_range", "revenue_annual", "revenue"],
        "description": ["description", "description_enriched"],
        "phone": ["company_phone_numbers.0", "phone_numbers.0"],
    }

    def build_request(self, value: str) -> Request:
        return Request(
            "GET", "https://api.coresignal.com/cdapi/v2/company_multi_source/enrich",
            params={"website": value, **self.extra_params},
            headers={"apikey": self.api_key, "Accept": "application/json"},
        )
