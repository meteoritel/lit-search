"""多源文献检索 Python 包。"""

from ._version import __version__ as __version__
from .cli import main
from .client import SearchClient
from .config import load_config
from .http import Http, RetryPolicy
from .models import (
    Candidate,
    Config,
    ConfigError,
    Diagnostic,
    LitsearchError,
    NetworkError,
    OutputError,
    QueryExecution,
    QueryPlan,
    Record,
    Report,
    ScreeningRules,
    SearchCancelled,
    SearchProgress,
    SearchResult,
    UsageError,
)
from .screening import ScreeningResult, Snapshot

__all__ = [
    "Config",
    "QueryPlan",
    "Record",
    "SearchClient",
    "SearchResult",
    "Report",
    "Diagnostic",
    "QueryExecution",
    "Http",
    "RetryPolicy",
    "LitsearchError",
    "UsageError",
    "ConfigError",
    "NetworkError",
    "OutputError",
    "load_config",
    "main",
    "Candidate",
    "Snapshot",
    "ScreeningRules",
    "ScreeningResult",
    "SearchCancelled",
    "SearchProgress",
]
