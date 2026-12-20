"""検索と取得のツール。"""

from __future__ import annotations

from typing import Any

from ancilla_bot.tools.fetch_page import fetch_page
from ancilla_bot.tools.schemas import _schema
from ancilla_bot.tools.search import search as web_search_impl
from ancilla_bot.tools.search_arxiv import search_arxiv as search_arxiv_impl
from ancilla_bot.tools.spec import ToolSpec, register


def web_search(
    query: str,
    hypothesis: str = "",
    max_results: int = 5,
    **kwargs: Any,
) -> str:
    """Web 検索を行う。投げる query は query のみ（hypothesis は検索しない）。"""
    _ = hypothesis, kwargs
    q = (query or "").strip()
    if not q:
        return "Error: query is required."
    return web_search_impl(query=q, max_results=max_results)


def search_arxiv(query: str, max_results: int = 5, **kwargs: Any) -> str:
    return search_arxiv_impl(query=query, max_results=max_results, **kwargs)


register(ToolSpec(
    "web_search",
    "Search the web. Only query is sent to the search API; hypothesis is not searched. "
    "max_results optional (default 5).",
    _schema(
        {
            "query": {"type": "string", "description": "What to look up (sent to the search API)"},
            "hypothesis": {
                "type": "string",
                "description": "Optional guess; not included in the search query",
            },
            "max_results": {"type": "integer", "description": "Max results (default 5)"},
        },
        required=["query"],
    ),
    "external_read", "web",
    web_search,
))

register(ToolSpec(
    "fetch_page",
    "Fetch the main text of a web page (HTML stripped). "
    "Only http/https; private IPs and localhost are rejected.",
    _schema(
        {
            "url": {"type": "string", "description": "HTTP or HTTPS URL"},
            "max_chars": {"type": "integer", "description": "Max characters to return"},
        },
        required=["url"],
    ),
    "external_read", "web",
    fetch_page,
))

register(ToolSpec(
    "search_arxiv",
    "Search arXiv papers.",
    _schema(
        {
            "query": {"type": "string", "description": "arXiv search query"},
            "max_results": {"type": "integer", "description": "Max papers (default 5)"},
        },
        required=["query"],
    ),
    "external_read", "web",
    search_arxiv,
))
