"""Exa - https://exa.ai/docs  (AI web search; company data is synthesized from live web pages)

Exa is not a stored company database like the other providers: every request
searches the web and an LLM extracts the fields we ask for. Two modes:

  mode: deep      (default) POST /search with type "deep" + outputSchema.
                  This is the approach of Exa's own company-enrichment demo. Returns
                  per-field citations and confidence ("grounding"). ~$12 per 1k requests,
                  charged for EVERY request (found or not). Slower: several seconds.
  mode: entities  POST /search with category "company" restricted to the domain itself,
                  reading Exa's structured company entity. Cheaper and faster, but has
                  no industry or LinkedIn field.

Auth header: x-api-key. 402 = out of credits.
"""
from __future__ import annotations

import json
from typing import Any

from ..domain_utils import clean_domain
from ..schema import is_empty
from .base import ERROR, HALT, Provider, Request

# Exa allows at most 10 properties in outputSchema, so revenue and phone are left out.
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "company_found": {"type": "boolean",
                          "description": "true only if a real company that owns/operates this website was identified"},
        "name": {"type": "string", "description": "company name, empty string if unknown"},
        "domain": {"type": "string", "description": "the company's main website domain, e.g. example.com"},
        "employee_count": {"type": "integer", "description": "total employees of the whole company, 0 if unknown"},
        "industry": {"type": "string", "description": "main industry, empty string if unknown"},
        "hq_country": {"type": "string", "description": "headquarters country, empty string if unknown"},
        "hq_city": {"type": "string", "description": "headquarters city, empty string if unknown"},
        "linkedin_url": {"type": "string", "description": "LinkedIn company page URL, empty string if unknown"},
        "founded_year": {"type": "integer", "description": "year founded, 0 if unknown"},
        "description": {"type": "string", "description": "one or two sentence description, empty string if unknown"},
    },
    "required": ["company_found", "name", "domain", "employee_count", "industry", "hq_country", "hq_city",
                 "linkedin_url", "founded_year", "description"],
}

SYSTEM_PROMPT = (
    "Identify the company that owns and operates the given website. Prefer the company's own website, "
    "its LinkedIn company page and official company registries. Report the global headquarters, not a "
    "subsidiary or country office, and the headcount of the whole company. If the website does not belong "
    "to an identifiable company (parked, for sale, dead), set company_found to false and leave the other "
    "fields empty. Never guess."
)

DEEP_MAP = {
    "name": ["name"], "domain": ["domain"], "employees_exact": ["employee_count"], "employees_range": [],
    "employees_alt": [], "industry": ["industry"], "country": ["hq_country"], "city": ["hq_city"],
    "linkedin_url": ["linkedin_url"], "founded_year": ["founded_year"], "revenue": [],
    "description": ["description"], "phone": [],
}
ENTITY_MAP = {
    "name": ["name"], "domain": ["_domain"], "employees_exact": ["workforce.total"], "employees_range": [],
    "employees_alt": [], "industry": [], "country": ["headquarters.country"], "city": ["headquarters.city"],
    "linkedin_url": [], "founded_year": ["foundedYear"], "revenue": ["financials.revenueAnnual"],
    "description": ["description"], "phone": [],
}


DEEP_DEPTH = {   # only what our output schema asks for (Exa allows at most 10 schema fields)
    "name": ["name"], "domain_website": ["domain"], "description": ["description"], "industry": ["industry"],
    "employee_count_or_range": ["employee_count"], "founded_year": ["founded_year"],
    "location": ["hq_country", "hq_city"], "linkedin": ["linkedin_url"],
}


class Exa(Provider):
    name = "exa"
    env_key = "EXA_API_KEY"
    defaults = {"requests_per_minute": 60, "concurrency": 3, "timeout_s": 180, "max_retries": 3,
                "mode": "deep", "search_type": "deep"}
    FIELD_MAP = DEEP_MAP

    def __init__(self, api_key: str, settings: dict | None = None):
        super().__init__(api_key, settings)
        self.mode = str(self.settings.get("mode", "deep")).lower()
        if self.mode not in ("deep", "entities"):
            raise SystemExit(f"exa: unknown mode '{self.mode}' in config.yaml (use deep or entities)")
        self.FIELD_MAP = DEEP_MAP if self.mode == "deep" else ENTITY_MAP
        self.DEPTH_MAP = DEEP_DEPTH if self.mode == "deep" else {}

    def build_request(self, value: str) -> Request:
        headers = {"x-api-key": self.api_key, "Content-Type": "application/json", "Accept": "application/json"}
        if self.mode == "deep":
            body = {
                "query": f"Company profile of the organization that owns the website {value.strip()}",
                "type": self.settings.get("search_type", "deep"),
                "numResults": 5,
                "systemPrompt": SYSTEM_PROMPT,
                "outputSchema": OUTPUT_SCHEMA,
            }
        else:
            domain = clean_domain(value) or value.strip()
            body = {"query": f"{domain} company", "type": "auto", "category": "company",
                    "includeDomains": [domain], "numResults": 1}
        body.update(self.extra_params)
        return Request("POST", "https://api.exa.ai/search", headers=headers, json=body)

    def classify(self, status: int, body: Any) -> str:
        if status == 402:
            return HALT                      # out of credits / over budget
        if status == 400:
            return ERROR
        return super().classify(status, body)

    def company_obj(self, body: Any) -> Any:
        if not isinstance(body, dict):
            return None
        if self.mode == "deep":
            content = (body.get("output") or {}).get("content")
            if isinstance(content, str):                 # schema output delivered as a JSON string
                try:
                    content = json.loads(content)
                except json.JSONDecodeError:
                    return None
            if not isinstance(content, dict) or content.get("company_found") is False:
                return None
            return content if not is_empty(content.get("name")) else None
        for result in body.get("results") or []:
            for ent in result.get("entities") or []:
                if ent.get("type") == "company" and ent.get("properties"):
                    props = dict(ent["properties"])
                    props["_domain"] = clean_domain(result.get("url", ""))
                    return props
        return None

    cost_basis = "request"

    def credits(self, record: dict) -> float | None:
        body = record.get("body")
        if isinstance(body, dict) and (body.get("costDollars") or {}).get("total") is not None:
            return None            # Exa bills in dollars (x_cost_usd), not credits
        return 1.0 if record.get("http_status") is not None else 0.0

    def extras(self, body: Any) -> dict:
        out = {}
        if isinstance(body, dict):
            out["x_cost_usd"] = (body.get("costDollars") or {}).get("total")
            schema_to_field = {v[0]: k for k, v in DEEP_MAP.items() if v}
            for g in (body.get("output") or {}).get("grounding") or []:
                f = schema_to_field.get(g.get("field"))
                if f in ("employees_exact",):
                    f = "employees_range"          # the count is compared as a size bucket
                if f:
                    out[f"x_conf_{f}"] = g.get("confidence")
        return out

    def has_company(self, body: Any) -> bool:
        return self.company_obj(body) is not None
