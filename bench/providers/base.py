"""Base class for provider adapters.

An adapter answers four questions about one API:
  1. how to build the HTTP request for one input value     -> build_request()
  2. what a response means (found / not found / retry ...) -> classify()
  3. how to map a found response into the common schema    -> normalize()
  4. which env variable holds the API key                  -> env_key

Adding a provider = one new file with a subclass + one line in providers/__init__.py.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..schema import (DEPTH_FIELDS, FIELDS, as_text, employees_to_bucket, first_of, is_empty,
                      normalize_linkedin, to_int, year_from)

# Outcome labels used everywhere downstream
FOUND, NOT_FOUND, ERROR = "found", "not_found", "error"
RETRY, HALT = "retry", "halt"   # internal: try again later / stop calling this provider


@dataclass
class Request:
    method: str
    url: str
    params: dict = field(default_factory=dict)
    headers: dict = field(default_factory=dict)
    json: Any = None


class Provider:
    name: str = "base"
    env_key: str = ""
    # canonical field -> candidate JSON paths (first non-empty wins)
    FIELD_MAP: dict[str, list[str]] = {}
    # default throttle settings; config.yaml overrides them
    defaults: dict = {"requests_per_minute": 60, "concurrency": 1, "timeout_s": 30, "max_retries": 4}

    def __init__(self, api_key: str, settings: dict | None = None):
        self.api_key = api_key
        self.settings = {**self.defaults, **(settings or {})}
        self.extra_params: dict = dict(self.settings.get("params") or {})

    # ---- 1. request -------------------------------------------------------------------
    def build_request(self, value: str) -> Request:
        raise NotImplementedError

    # ---- 2. classification ------------------------------------------------------------
    def classify(self, status: int, body: Any) -> str:
        """Default rules; adapters override for API-specific quirks."""
        if status in (401, 403):
            return HALT                       # bad key / plan does not allow endpoint
        if status == 402:
            return HALT                       # out of credits
        if status == 429 or status >= 500:
            return RETRY
        if status == 404:
            return NOT_FOUND
        if status in (400, 422):
            return ERROR                      # input rejected (often messy input) - don't retry
        if 200 <= status < 300:
            return FOUND if self.has_company(body) else NOT_FOUND
        return ERROR

    def has_company(self, body: Any) -> bool:
        return isinstance(body, dict) and not is_empty(self.company_obj(body))

    def company_obj(self, body: Any) -> Any:
        """Where the company record lives inside the response body."""
        return body

    # ---- 3. normalization -------------------------------------------------------------
    def normalize(self, body: Any) -> dict:
        obj = self.company_obj(body)
        raw = {f: first_of(obj, self.FIELD_MAP.get(f, [])) for f in FIELDS}
        out = {
            "name": as_text(raw["name"]),
            "domain": as_text(raw["domain"]),
            "employees_exact": to_int(raw["employees_exact"]),
            "employees_range": employees_to_bucket(raw["employees_range"])
                               or employees_to_bucket(to_int(raw["employees_exact"])),
            "employees_alt": employees_to_bucket(raw["employees_alt"]),
            "industry": as_text(raw["industry"]),
            "country": as_text(raw["country"]),
            "city": as_text(raw["city"]),
            "linkedin_url": normalize_linkedin(raw["linkedin_url"]),
            "founded_year": year_from(raw["founded_year"]),
            "revenue": as_text(raw["revenue"]),
            "description": as_text(raw["description"]),
            "phone": as_text(raw["phone"]),
        }
        return self.post_normalize(obj, out)

    def post_normalize(self, obj: Any, out: dict) -> dict:
        """Hook for adapter-specific fixes after the generic mapping."""
        return out

    # ---- data depth: CompanyEnrich's 27-field method (schema.DEPTH_FIELDS) ---------------
    # canonical depth field -> JSON paths; a field counts as present when any path has a value.
    # Empty = the provider has no such field (counted as absent, like in CompanyEnrich's benchmark).
    DEPTH_MAP: dict[str, list[str]] = {}

    def depth(self, body: Any) -> dict:
        if not self.DEPTH_MAP:
            return {}
        obj = self.company_obj(body)
        if obj is None:
            return {}
        return {f: int(not is_empty(first_of(obj, self.DEPTH_MAP.get(f, [])))) for _, f in DEPTH_FIELDS}

    def credits(self, record: dict) -> float | None:
        """Credits this saved answer cost (None = unknown). Default: 1 per company found."""
        return 1.0 if record.get("status") == "found" else 0.0

    def needs_refetch(self, record: dict) -> bool:
        """With `fetch --refetch <provider>`: should this saved answer be requested again?
        Default: yes for every row (the old answer is kept in raw_previous/)."""
        return True

    # ---- 4. extra facts for the report (not part of the field comparison) --------------
    # How the provider charges: "found" = only when a company is returned, "request" = every call
    cost_basis: str = "found"

    def extras(self, body: Any) -> dict:
        """Optional extra columns (prefixed x_ in normalized.csv): record date, cost, confidence ...

        Known keys: x_updated_at (when the provider last refreshed the record),
        x_cost_usd (charged for this request, if the API says), x_conf_<field> (provider's own
        confidence), x_headcount_source (which headcount field was used)."""
        return {}
