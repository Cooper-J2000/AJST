'Fitting-engine package: importing it registers all built-in engines.'
from .base import BaseEngine, get_engine, list_engines  # noqa: F401
from . import vegas_unified  # noqa: F401 registers the vegas_unified engine
