"""Pure HTML parsing for CMS detection, conversion signals, and follow-up links."""

from collections.abc import Mapping
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from prospector.models import CMS, HtmlSignals
from prospector.normalize import extract_host, is_host_in_set

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_EXCLUDED_EMAIL_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico")
_SHARE_MARKERS = ("/sharer", "/share/", "/sharing", "/intent/", "sharearticle", "share?")
_EXCLUDED_FORM_MARKERS = ("search", "newsletter", "subscribe")


def detect_cms(html: str, headers: Mapping[str, str] | None = None) -> CMS:
    """Identify the website CMS/builder from response headers and HTML."""
    headers_lower = {k.lower(): v.lower() for k, v in (headers or {}).items()}
    html_lower = html.lower()

    soup = BeautifulSoup(html, "html.parser")
    generator_tag = soup.find("meta", attrs={"name": re.compile(r"^generator$", re.I)})
    generator = ""
    if generator_tag is not None:
        content = generator_tag.get("content")
        if isinstance(content, str):
            generator = content.lower()

    if (
        "x-wix-request-id" in headers_lower
        or "wixstatic.com" in html_lower
        or "wix.com" in generator
    ):
        return CMS.WIX
    if "static1.squarespace.com" in html_lower or "squarespace" in generator:
        return CMS.SQUARESPACE
    if "/wp-content/" in html_lower or "wordpress" in generator:
        return CMS.WORDPRESS
    if "data-wf-site" in html_lower or "webflow" in generator:
        return CMS.WEBFLOW
    if "cdn.shopify.com" in html_lower or "shopify" in generator:
        return CMS.SHOPIFY
    return CMS.CUSTOM


def _is_valid_email(addr: str) -> bool:
    lowered = addr.strip().lower()
    if "@" not in lowered:
        return False
    _, domain = lowered.split("@", 1)
    if "example." in domain or "sentry" in lowered:
        return False
    if lowered.endswith(_EXCLUDED_EMAIL_SUFFIXES):
        return False
    return True


def _is_share_link(url: str) -> bool:
    parsed = urlsplit(url)
    path_and_query = f"{parsed.path}?{parsed.query}".lower()
    return any(marker in path_and_query for marker in _SHARE_MARKERS)


def _has_whatsapp_signal(soup: BeautifulSoup) -> bool:
    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"]).strip().lower()
        if (
            "wa.me/" in href
            or "api.whatsapp.com" in href
            or href.startswith("whatsapp:")
        ):
            return True

    for tag in soup.find_all(True):
        tag_id = str(tag.get("id") or "").lower()
        raw_classes = tag.get("class")
        if isinstance(raw_classes, list):
            class_str = " ".join(str(c) for c in raw_classes).lower()
        else:
            class_str = str(raw_classes or "").lower()
        if "whatsapp" in tag_id or "whatsapp" in class_str:
            return True
    return False


def _has_enquiry_form(soup: BeautifulSoup) -> bool:
    for form in soup.find_all("form"):
        meta_parts: list[str] = []
        for attr in ("id", "name", "action", "role", "aria-label"):
            val = form.get(attr)
            if isinstance(val, str):
                meta_parts.append(val)
        classes = form.get("class")
        if isinstance(classes, list):
            meta_parts.extend(str(c) for c in classes)
        elif isinstance(classes, str):
            meta_parts.append(classes)

        meta_blob = " ".join(meta_parts).lower()
        if any(marker in meta_blob for marker in _EXCLUDED_FORM_MARKERS):
            continue

        inputs = form.find_all("input")
        if any(str(inp.get("type") or "").strip().lower() == "search" for inp in inputs):
            continue

        text_like_count = 0
        for inp in inputs:
            input_type = str(inp.get("type") or "text").strip().lower()
            if input_type == "tel":
                return True
            if input_type in ("text", "email"):
                text_like_count += 1

        text_like_count += len(form.find_all("textarea"))
        if text_like_count >= 2:
            return True
    return False


def extract_html_signals(
    html: str,
    *,
    base_url: str,
    is_homepage: bool = True,
) -> HtmlSignals:
    """Extract conversion and social signals from HTML using html.parser only."""
    soup = BeautifulSoup(html, "html.parser")

    has_whatsapp = _has_whatsapp_signal(soup)
    has_clickable_phone = False
    has_email = False
    instagram_url: str | None = None
    linkedin_url: str | None = None
    behance_or_houzz_url: str | None = None

    for anchor in soup.find_all("a", href=True):
        raw_href = str(anchor["href"]).strip()
        if not raw_href:
            continue
        href_lower = raw_href.lower()

        if href_lower.startswith("tel:"):
            has_clickable_phone = True
            continue
        if href_lower.startswith("mailto:"):
            addr = raw_href.split(":", 1)[1].split("?", 1)[0]
            if _is_valid_email(addr):
                has_email = True
            continue

        resolved = urljoin(base_url, raw_href)
        scheme = urlsplit(resolved).scheme.lower()
        if scheme not in ("http", "https"):
            continue
        host = extract_host(resolved)
        if not host or _is_share_link(resolved):
            continue

        if instagram_url is None and is_host_in_set(host, ("instagram.com",)):
            instagram_url = resolved
        elif linkedin_url is None and is_host_in_set(host, ("linkedin.com",)):
            linkedin_url = resolved
        elif behance_or_houzz_url is None and is_host_in_set(
            host, ("behance.net", "houzz.com", "houzz.in")
        ):
            behance_or_houzz_url = resolved

    if not has_email:
        for text_node in soup.find_all(string=True):
            parent_name = text_node.parent.name if text_node.parent else None
            if parent_name in ("script", "style", "noscript"):
                continue
            for match in _EMAIL_RE.findall(str(text_node)):
                if _is_valid_email(match):
                    has_email = True
                    break
            if has_email:
                break

    has_enquiry_form = _has_enquiry_form(soup)
    has_mobile_viewport = False
    if is_homepage:
        has_mobile_viewport = (
            soup.find("meta", attrs={"name": re.compile(r"^viewport$", re.I)})
            is not None
        )

    return HtmlSignals(
        has_whatsapp=has_whatsapp,
        has_clickable_phone=has_clickable_phone,
        has_email=has_email,
        has_enquiry_form=has_enquiry_form,
        has_mobile_viewport=has_mobile_viewport,
        instagram_url=instagram_url,
        linkedin_url=linkedin_url,
        behance_or_houzz_url=behance_or_houzz_url,
    )


def find_followup_url(html: str, base_url: str) -> str | None:
    """Return one same-domain contact link, or fallback to one about link."""
    soup = BeautifulSoup(html, "html.parser")
    base_host = extract_host(base_url)
    if not base_host:
        return None
    base_clean = base_url.split("#", 1)[0].rstrip("/")

    contact_candidate: str | None = None
    about_candidate: str | None = None

    for anchor in soup.find_all("a", href=True):
        raw_href = str(anchor["href"]).strip()
        if not raw_href or raw_href.startswith("#"):
            continue
        resolved = urljoin(base_url, raw_href).split("#", 1)[0]
        split = urlsplit(resolved)
        if split.scheme.lower() not in ("http", "https"):
            continue
        if extract_host(resolved) != base_host:
            continue
        if resolved.rstrip("/") == base_clean:
            continue

        haystack = f"{split.path} {anchor.get_text(' ', strip=True)}".lower()
        if contact_candidate is None and "contact" in haystack:
            contact_candidate = resolved
            break
        if about_candidate is None and "about" in haystack:
            about_candidate = resolved

    return contact_candidate or about_candidate


def merge_signals(home: HtmlSignals, sub: HtmlSignals) -> HtmlSignals:
    """Merge homepage signals with contact/about page signals (viewport stays homepage-only)."""
    return HtmlSignals(
        has_whatsapp=home.has_whatsapp or sub.has_whatsapp,
        has_clickable_phone=home.has_clickable_phone or sub.has_clickable_phone,
        has_email=home.has_email or sub.has_email,
        has_enquiry_form=home.has_enquiry_form or sub.has_enquiry_form,
        has_mobile_viewport=home.has_mobile_viewport,
        instagram_url=home.instagram_url or sub.instagram_url,
        linkedin_url=home.linkedin_url or sub.linkedin_url,
        behance_or_houzz_url=home.behance_or_houzz_url or sub.behance_or_houzz_url,
    )
