"""Shared, conservative stock classification for FirstCry pages."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from html.parser import HTMLParser
import json


class StockStatus(str, Enum):
    IN_STOCK = "in_stock"
    OUT_OF_STOCK = "out_of_stock"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class StockClassification:
    status: StockStatus
    reason: str
    matched_phrase: str | None = None


BLOCK_OR_ERROR_MARKERS = (
    "verify you are human",
    "captcha",
    "access denied",
    "request blocked",
    "unusual traffic",
    "security check",
    "service unavailable",
    "site maintenance",
    "temporarily down",
    "something went wrong",
)

OUT_OF_STOCK_MARKERS = (
    "out of stock",
    "sold out",
    "currently unavailable",
    "notify me when available",
    "notify me",
)

IN_STOCK_MARKERS = (
    "add to cart",
    "buy now",
    "add to bag",
)


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _first_marker(text: str, markers: tuple[str, ...]) -> str | None:
    return next((marker for marker in markers if marker in text), None)


def classify_stock_text(text: str) -> StockClassification:
    """Classify visible page text, prioritizing active in-stock buttons over stray page text."""
    normalized = _normalize(text)
    if not normalized:
        return StockClassification(StockStatus.UNKNOWN, "empty_page")

    marker = _first_marker(normalized, BLOCK_OR_ERROR_MARKERS)
    if marker:
        return StockClassification(StockStatus.UNKNOWN, "blocked_or_error_page", marker)

    marker = _first_marker(normalized, IN_STOCK_MARKERS)
    if marker:
        return StockClassification(StockStatus.IN_STOCK, "in_stock_signal", marker)

    marker = _first_marker(normalized, OUT_OF_STOCK_MARKERS)
    if marker:
        return StockClassification(StockStatus.OUT_OF_STOCK, "out_of_stock_signal", marker)

    return StockClassification(StockStatus.UNKNOWN, "no_known_stock_signal")


class _VisibleTextParser(HTMLParser):
    """Collect visible-ish text without requiring the scraper dependency stack."""

    HIDDEN_TAGS = {"script", "style", "noscript", "template"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden_depth = 0

    def handle_starttag(self, tag: str, _attrs):
        if tag.lower() in self.HIDDEN_TAGS:
            self.hidden_depth += 1

    def handle_endtag(self, tag: str):
        if tag.lower() in self.HIDDEN_TAGS and self.hidden_depth:
            self.hidden_depth -= 1

    def handle_data(self, data: str):
        if not self.hidden_depth:
            self.parts.append(data)


def _extract_url_product_id(url: str | None) -> str | None:
    if not url:
        return None
    match = re.search(r"/(\d+)/product-detail", url)
    return match.group(1) if match else None


def _classify_from_json_ld(html: str, expected_sku: str | None = None) -> StockClassification | None:
    """Check schema.org Product offer availability when SKU matches the requested URL."""
    match = re.search(
        r'<script[^>]*id=["\']scriptschema["\'][^>]*>(.*?)</script>',
        html,
        re.DOTALL | re.IGNORECASE,
    )
    if not match:
        return None
    try:
        data = json.loads(match.group(1).strip())
    except (ValueError, TypeError):
        return None

    nodes = data.get("@graph", []) if isinstance(data, dict) else []
    for node in nodes:
        if not isinstance(node, dict) or node.get("@type") != "Product":
            continue
        sku = str(node.get("sku") or "").strip()
        if expected_sku and sku and sku != expected_sku:
            return StockClassification(
                StockStatus.UNKNOWN,
                f"schema_sku_mismatch:{sku}!={expected_sku}",
            )
        offers = node.get("offers") or {}
        availability = str(offers.get("availability") or "").lower()
        if "instock" in availability:
            return StockClassification(StockStatus.IN_STOCK, "schema_in_stock", availability)
        if "outofstock" in availability or "soldout" in availability:
            return StockClassification(StockStatus.OUT_OF_STOCK, "schema_out_of_stock", availability)
    return None


def classify_stock_html(html: str, url: str | None = None) -> StockClassification:
    """Prefer exact-SKU JSON-LD availability; fall back to visible text."""
    if not html or not html.strip():
        return StockClassification(StockStatus.UNKNOWN, "no_matching_schema_sku")

    expected_sku = _extract_url_product_id(url)
    schema_result = _classify_from_json_ld(html, expected_sku=expected_sku)
    if schema_result is not None:
        return schema_result

    try:
        parser = _VisibleTextParser()
        parser.feed(html)
        parser.close()
        text = " ".join(parser.parts)
    except Exception:
        return StockClassification(StockStatus.UNKNOWN, "html_parse_error")
    return classify_stock_text(text)


def coerce_stock_status(value: object) -> StockStatus:
    try:
        return StockStatus(value)
    except (TypeError, ValueError):
        return StockStatus.UNKNOWN


def stock_label(value: object) -> str:
    return {
        StockStatus.IN_STOCK: "In Stock",
        StockStatus.OUT_OF_STOCK: "Out of Stock",
        StockStatus.UNKNOWN: "Unknown — could not verify",
    }[coerce_stock_status(value)]


def stock_emoji(value: object) -> str:
    return {
        StockStatus.IN_STOCK: "✅",
        StockStatus.OUT_OF_STOCK: "❌",
        StockStatus.UNKNOWN: "❔",
    }[coerce_stock_status(value)]
