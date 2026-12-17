from dataclasses import dataclass, field
from email.utils import parseaddr
from html.parser import HTMLParser
import re
import unicodedata
from urllib.parse import urlparse

DANGEROUS_EXTENSIONS = {
    ".exe", ".scr", ".bat", ".cmd", ".vbs", ".js", ".iso", ".jar", ".ps1"
}

KNOWN_BRANDS = {
    "eurostars": ["eurostarshotels.com", "eurostarshotels.es"],
    "booking": ["booking.com"],
    "amazon": ["amazon.es", "amazon.com"],
    "paypal": ["paypal.es", "paypal.com"],
    "microsoft": ["microsoft.com", "office.com", "live.com"],
    "apple": ["apple.com", "icloud.com"],
    "netflix": ["netflix.com"],
    "santander": ["santander.es", "bancosantander.es"],
    "bbva": ["bbva.es", "bbva.com"],
    "correos": ["correos.es"],
    "dhl": ["dhl.com", "dhl.es"],
    "movistar": ["movistar.es", "telefonica.com"],
    "iberdrola": ["iberdrola.es"],
    "endesa": ["endesa.es"],
    "repsol": ["repsol.es"],
    "dgt": ["dgt.es"],
    "agencia tributaria": ["agenciatributaria.gob.es", "sede.agenciatributaria.gob.es"],
    "loterías y apuestas": ["loteriasyapuestas.es"],
    "el corte inglés": ["elcorteingles.es"],
    "instagram": ["instagram.com"],
    "facebook": ["facebook.com"],
    "whatsapp": ["whatsapp.com"],
    "linkedin": ["linkedin.com"],
    "google": ["google.es", "google.com"],
    "iberia": ["iberia.com"],
    "renfe": ["renfe.com"],
}

FREEMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "hotmail.com", "outlook.com", "live.com",
    "msn.com", "yahoo.com", "yahoo.es", "icloud.com", "me.com", "aol.com",
    "proton.me", "protonmail.com", "zoho.com", "gmx.com", "mail.com",
}

ACTION_DEMAND_PATTERNS = (
    r"\bconfirm",
    r"\bverific",
    r"\bverify\b",
    r"\bactuali",
    r"\bren(?:uev|ov)",
    r"\brestabl",
    r"\bvalidate\b",
    r"\bupdate your\b",
    r"\baction required\b",
    r"\bneeds? (?:confirmation|action)\b",
    r"\bpending confirmation\b",
)


def _strip_accents(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in normalized if not unicodedata.combining(c)).lower()


def _domain_token(domain: str) -> str:
    return re.sub(r"[^a-z0-9]", "", _strip_accents(domain))


def _brand_words(brand: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", _strip_accents(brand)) if w]


def _is_freemail(domain: str) -> bool:
    domain = (domain or "").strip().lower()
    return any(domain == free or domain.endswith("." + free) for free in FREEMAIL_DOMAINS)


class _HTMLLinkExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links: list[tuple[str, str]] = []  # (href, text)
        self._current_href: str | None = None
        self._current_text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            attrs_dict = dict(attrs)
            self._current_href = attrs_dict.get("href")
            self._current_text = []

    def handle_data(self, data):
        if self._current_href is not None:
            self._current_text.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "a" and self._current_href is not None:
            text = "".join(self._current_text).strip()
            self.links.append((self._current_href, text))
            self._current_href = None
            self._current_text = []


def _extract_domain(email_address: str | None) -> str:
    if not email_address or "@" not in email_address:
        return ""
    return email_address.rsplit("@", 1)[1].strip().lower()


def _normalize_address(raw_from: str | None) -> str:
    if not raw_from:
        return ""
    _, address = parseaddr(raw_from)
    return (address or "").strip().lower()


@dataclass
class SecuritySignals:
    spf_status: str = "unknown"
    dkim_status: str = "unknown"
    dmarc_status: str = "unknown"
    from_address: str = ""
    from_domain: str = ""
    reply_to_address: str | None = None
    reply_to_domain: str | None = None
    sender_discrepancy: bool = False
    suspicious_links: list[str] = field(default_factory=list)
    dangerous_attachments: list[str] = field(default_factory=list)
    brand_sender_mismatch: list[str] = field(default_factory=list)
    action_demand: list[str] = field(default_factory=list)

    @property
    def auth_passed(self) -> bool:
        has_pass = self.spf_status == "pass" or self.dkim_status == "pass"
        no_fail = self.dmarc_status != "fail" and self.spf_status != "fail"
        return has_pass and no_fail

    @property
    def auth_failed(self) -> bool:
        if self.dmarc_status == "fail":
            return True
        if self.spf_status == "fail" and self.dkim_status in ("fail", "none", "unknown"):
            return True
        if self.dkim_status == "fail" and self.spf_status in ("fail", "none", "unknown"):
            return True
        return False

    @property
    def has_objective_risk(self) -> bool:
        if self.auth_failed:
            return True
        if self.suspicious_links:
            return True
        if self.dangerous_attachments:
            return True
        if self.brand_sender_mismatch:
            return True
        if self.sender_discrepancy and not self.auth_passed:
            return True
        return False

    @property
    def has_fraud_indicators(self) -> bool:
        return bool(self.brand_sender_mismatch) and bool(self.action_demand)

    def to_summary_dict(self) -> dict:
        return {
            "spf": self.spf_status,
            "dkim": self.dkim_status,
            "dmarc": self.dmarc_status,
            "auth_passed": self.auth_passed,
            "auth_failed": self.auth_failed,
            "from": self.from_address,
            "reply_to": self.reply_to_address,
            "sender_discrepancy": self.sender_discrepancy,
            "suspicious_links": self.suspicious_links,
            "dangerous_attachments": self.dangerous_attachments,
            "brand_sender_mismatch": self.brand_sender_mismatch,
            "action_demand": self.action_demand,
            "has_objective_risk": self.has_objective_risk,
            "has_fraud_indicators": self.has_fraud_indicators,
        }

    def to_prompt_text(self) -> str:
        lines = [
            f"- Autenticacion remitente: SPF={self.spf_status}, DKIM={self.dkim_status}, DMARC={self.dmarc_status}",
            f"- Coincidencia remitente/respuesta: {'DISCREPANCIA SOSPECHOSA' if self.sender_discrepancy else 'OK'}",
            f"- Enlaces sospechosos detectados: {', '.join(self.suspicious_links) if self.suspicious_links else 'Ninguno'}",
            f"- Adjuntos de riesgo: {', '.join(self.dangerous_attachments) if self.dangerous_attachments else 'Ninguno'}",
            f"- Discrepancia entre marca citada y remitente: {'; '.join(self.brand_sender_mismatch) if self.brand_sender_mismatch else 'Ninguna'}",
            f"- Peticiones de accion en el asunto: {', '.join(self.action_demand) if self.action_demand else 'Ninguna'}",
        ]
        return "\n".join(lines)


def parse_auth_headers(headers: dict[str, str | list[str]]) -> tuple[str, str, str]:
    spf_status = "unknown"
    dkim_status = "unknown"
    dmarc_status = "unknown"

    # Convert headers to dict with lowercase keys and list/string values
    normalized_headers: dict[str, list[str]] = {}
    for k, v in (headers or {}).items():
        key = k.lower()
        if isinstance(v, (list, tuple)):
            normalized_headers[key] = [str(item) for item in v]
        else:
            normalized_headers[key] = [str(v)]

    # 1. Received-SPF header
    received_spf = " ".join(normalized_headers.get("received-spf", [])).lower()
    if received_spf:
        if received_spf.startswith("pass") or "spf=pass" in received_spf:
            spf_status = "pass"
        elif received_spf.startswith("fail") or "spf=fail" in received_spf:
            spf_status = "fail"
        elif "softfail" in received_spf:
            spf_status = "softfail"
        elif "neutral" in received_spf:
            spf_status = "neutral"
        elif "none" in received_spf:
            spf_status = "none"

    # 2. Authentication-Results header
    auth_results = " ".join(normalized_headers.get("authentication-results", [])).lower()
    if auth_results:
        # Check SPF in auth_results if not already pass
        if spf_status != "pass":
            if re.search(r"\bspf=pass\b", auth_results):
                spf_status = "pass"
            elif re.search(r"\bspf=fail\b", auth_results):
                spf_status = "fail"
            elif re.search(r"\bspf=softfail\b", auth_results):
                spf_status = "softfail"
            elif re.search(r"\bspf=none\b", auth_results):
                spf_status = "none"

        # Check DKIM
        if re.search(r"\bdkim=pass\b", auth_results):
            dkim_status = "pass"
        elif re.search(r"\bdkim=fail\b", auth_results):
            dkim_status = "fail"
        elif re.search(r"\bdkim=none\b", auth_results):
            dkim_status = "none"

        # Check DMARC
        if re.search(r"\bdmarc=pass\b", auth_results):
            dmarc_status = "pass"
        elif re.search(r"\bdmarc=fail\b", auth_results):
            dmarc_status = "fail"
        elif re.search(r"\bdmarc=none\b", auth_results):
            dmarc_status = "none"

    # Fallback if dkim-signature header exists but auth_results didn't mention DKIM
    if dkim_status == "unknown" and "dkim-signature" in normalized_headers:
        dkim_status = "none"

    return spf_status, dkim_status, dmarc_status


def find_suspicious_links(body_text: str | None) -> list[str]:
    if not body_text:
        return []

    suspicious = []

    # 1. Parse HTML links if present
    parser = _HTMLLinkExtractor()
    try:
        parser.feed(body_text)
        for href, text in parser.links:
            if not href or not href.startswith(("http://", "https://")):
                continue
            text_clean = text.strip()
            # If text visible is a domain or URL like paypal.com or https://banco.es
            text_domain_match = re.search(r"\b([a-z0-9-]+\.[a-z]{2,})\b", text_clean, re.I)
            if text_domain_match:
                claimed_domain = text_domain_match.group(1).lower()
                dest_domain = urlparse(href).netloc.lower()
                # Remove port if present
                if ":" in dest_domain:
                    dest_domain = dest_domain.split(":", 1)[0]
                if claimed_domain and dest_domain and not dest_domain.endswith("." + claimed_domain) and dest_domain != claimed_domain:
                    # Ignore if claimed is generic or dest is standard web host unless clearly mismatched
                    if not claimed_domain.endswith(dest_domain):
                        suspicious.append(f"Texto '{text_clean}' apunta a dominio distinto '{dest_domain}' ({href})")
    except Exception:
        pass

    # 2. Parse Markdown links [text](url)
    md_links = re.findall(r"\[([^\]]+)\]\((https?://[^\s\)]+)\)", body_text)
    for text, href in md_links:
        text_domain_match = re.search(r"\b([a-z0-9-]+\.[a-z]{2,})\b", text, re.I)
        if text_domain_match:
            claimed_domain = text_domain_match.group(1).lower()
            dest_domain = urlparse(href).netloc.lower()
            if ":" in dest_domain:
                dest_domain = dest_domain.split(":", 1)[0]
            if claimed_domain and dest_domain and not dest_domain.endswith("." + claimed_domain) and dest_domain != claimed_domain:
                entry = f"Texto '{text}' apunta a dominio distinto '{dest_domain}' ({href})"
                if entry not in suspicious:
                    suspicious.append(entry)

    return suspicious


def find_dangerous_attachments(attachment_names: list[str] | None) -> list[str]:
    if not attachment_names:
        return []

    dangerous = []
    for name in attachment_names:
        if not name:
            continue
        lower_name = name.lower().strip()
        for ext in DANGEROUS_EXTENSIONS:
            if lower_name.endswith(ext):
                dangerous.append(name)
                break
    return dangerous


def find_brand_sender_mismatch(
    subject: str | None,
    body_text: str | None,
    from_domain: str | None,
    known_brands: dict[str, list[str]] | None = None,
) -> list[str]:
    from_domain = (from_domain or "").strip().lower()
    if not from_domain or _is_freemail(from_domain):
        return []

    brands = dict(KNOWN_BRANDS)
    for brand, official in (known_brands or {}).items():
        normalized = (brand or "").strip().lower()
        if normalized:
            brands[normalized] = official

    text = _strip_accents(f"{subject or ''} {body_text or ''}")
    domain_token = _domain_token(from_domain)
    mismatches = []

    for brand, official_domains in brands.items():
        words = _brand_words(brand)
        if not words or not re.search(r"\b" + r"[\s._\-]*".join(words) + r"\b", text):
            continue
        brand_token = "".join(words)
        if brand_token and brand_token in domain_token:
            continue
        official = [(d or "").strip().lower() for d in (official_domains or [])]
        if any(from_domain == d or from_domain.endswith("." + d) for d in official if d):
            continue
        mismatches.append(
            f"El mensaje cita la marca '{brand}' pero el dominio del remitente "
            f"'{from_domain}' no le corresponde"
        )
    return mismatches


def find_action_demand(subject: str | None) -> list[str]:
    text = _strip_accents(subject or "")
    return [pattern for pattern in ACTION_DEMAND_PATTERNS if re.search(pattern, text)]


def extract_security_signals(
    headers: dict[str, str | list[str]] | None,
    body_text: str | None = None,
    attachment_names: list[str] | None = None,
    subject: str | None = None,
    from_header: str | None = None,
    known_brands: dict[str, list[str]] | None = None,
) -> SecuritySignals:
    headers = headers or {}
    spf, dkim, dmarc = parse_auth_headers(headers)

    raw_from = from_header or ""
    if not raw_from:
        for k, v in headers.items():
            if k.lower() == "from":
                raw_from = str(v[0] if isinstance(v, (list, tuple)) else v)
                break

    raw_reply_to = ""
    for k, v in headers.items():
        if k.lower() == "reply-to":
            raw_reply_to = str(v[0] if isinstance(v, (list, tuple)) else v)
            break

    if subject is None:
        for k, v in headers.items():
            if k.lower() == "subject":
                subject = str(v[0] if isinstance(v, (list, tuple)) else v)
                break

    from_addr = _normalize_address(raw_from)
    from_dom = _extract_domain(from_addr)

    reply_addr = _normalize_address(raw_reply_to) if raw_reply_to else None
    reply_dom = _extract_domain(reply_addr) if reply_addr else None

    sender_discrepancy = False
    if reply_dom and from_dom and reply_dom != from_dom:
        # Check if reply_dom is a subdomain of from_dom or vice versa
        is_sub = reply_dom.endswith("." + from_dom) or from_dom.endswith("." + reply_dom)
        if not is_sub:
            sender_discrepancy = True

    suspicious_links = find_suspicious_links(body_text)
    dangerous_attachments = find_dangerous_attachments(attachment_names)
    brand_sender_mismatch = find_brand_sender_mismatch(subject, body_text, from_dom, known_brands)
    action_demand = find_action_demand(subject)

    return SecuritySignals(
        spf_status=spf,
        dkim_status=dkim,
        dmarc_status=dmarc,
        from_address=from_addr,
        from_domain=from_dom,
        reply_to_address=reply_addr,
        reply_to_domain=reply_dom,
        sender_discrepancy=sender_discrepancy,
        suspicious_links=suspicious_links,
        dangerous_attachments=dangerous_attachments,
        brand_sender_mismatch=brand_sender_mismatch,
        action_demand=action_demand,
    )
