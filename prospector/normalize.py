"""Pure normalization helpers for Indian phone numbers, hosts, and domain keys."""

from collections.abc import Sequence
from urllib.parse import urlsplit

MULTI_PART_TLDS: frozenset[str] = frozenset(
    {
        "co.in",
        "org.in",
        "net.in",
        "firm.in",
        "gen.in",
        "ind.in",
        "co.uk",
        "com.au",
    }
)

_TOLL_FREE_PREFIXES: tuple[str, ...] = ("1800", "1860")


def normalize_phone(raw: str | None) -> str | None:
    """Normalize an Indian phone number to +91XXXXXXXXXX or return None."""
    if not raw:
        return None
    digits = "".join(ch for ch in raw if ch.isdigit())
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if (
        len(digits) == 10
        and digits[0] != "0"
        and not digits.startswith(_TOLL_FREE_PREFIXES)
    ):
        return f"+91{digits}"
    return None


def _split_url(raw_url: str | None) -> tuple[str | None, str]:
    if not raw_url:
        return None, ""
    cleaned = raw_url.strip()
    if not cleaned:
        return None, ""
    if "://" in cleaned:
        scheme = cleaned.split("://", 1)[0].lower()
        if scheme not in ("http", "https"):
            return None, ""
        candidate = cleaned
    else:
        if ":" in cleaned.split("/", 1)[0]:
            prefix = cleaned.split(":", 1)[0].lower()
            if prefix in ("mailto", "tel", "javascript", "data"):
                return None, ""
        candidate = f"http://{cleaned}"
    parsed = urlsplit(candidate)
    try:
        hostname = parsed.hostname
    except ValueError:
        return None, ""
    if not hostname:
        return None, ""
    host = hostname.lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return None, ""
    return host, parsed.path


def extract_host(website_url: str | None) -> str | None:
    """Extract lowercase hostname without scheme, www., port, path, or query."""
    host, _ = _split_url(website_url)
    return host


def is_host_in_set(host: str | None, entries: Sequence[str]) -> bool:
    """Return True if host equals or is a subdomain of any configured entry."""
    if not host:
        return False
    normalized_host = host.lower().rstrip(".")
    if normalized_host.startswith("www."):
        normalized_host = normalized_host[4:]
    for raw_entry in entries:
        entry = raw_entry.strip().lower().rstrip(".")
        if entry.startswith("www."):
            entry = entry[4:]
        if not entry:
            continue
        if normalized_host == entry or normalized_host.endswith(f".{entry}"):
            return True
    return False


def is_free_builder_domain(
    domain_key: str | None,
    free_domain_suffixes: Sequence[str],
) -> bool:
    """Return True if domain_key belongs to a free-builder host."""
    if not domain_key:
        return False
    host = domain_key.split("/", 1)[0].lower()
    return is_host_in_set(host, free_domain_suffixes)


def extract_domain_key(
    website_url: str | None,
    *,
    social_hosts: Sequence[str],
    blocklist: Sequence[str],
    free_domain_suffixes: Sequence[str],
) -> str | None:
    """Compute a dedupe domain_key from website_url, or None for social/blocklisted hosts."""
    host, path = _split_url(website_url)
    if not host or "." not in host:
        return None

    if is_host_in_set(host, social_hosts) or is_host_in_set(host, blocklist):
        return None

    if is_host_in_set(host, free_domain_suffixes):
        if host == "sites.google.com":
            segments = [seg for seg in path.split("/") if seg]
            if segments:
                return f"{host}/{'/'.join(segments[:2])}"
            return host
        return host

    labels = host.split(".")
    if len(labels) >= 3 and ".".join(labels[-2:]) in MULTI_PART_TLDS:
        return ".".join(labels[-3:])
    if len(labels) >= 2:
        return ".".join(labels[-2:])
    return host
