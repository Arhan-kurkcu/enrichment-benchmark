"""Provider registry: config.yaml refers to providers by these keys."""
from __future__ import annotations

from .companyenrich import CompanyEnrich
from .coresignal import Coresignal
from .exa import Exa
from .peopledatalabs import PeopleDataLabs
from .thecompaniesapi import TheCompaniesAPI

REGISTRY = {cls.name: cls for cls in (CompanyEnrich, TheCompaniesAPI, Exa, PeopleDataLabs, Coresignal)}
