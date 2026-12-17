from datetime import datetime, timezone

from mail_assistant.classifier.service import ClassifierService
from mail_assistant.config.models import ClassifierRules, Thresholds
from mail_assistant.imap.models import EmailHeader
from mail_assistant.llm.base import LLMClassificationResult, LLMProvider
from mail_assistant.rules.base import Category
from mail_assistant.rules.engine import RuleEngine
from mail_assistant.utils.security import (
    extract_security_signals,
    find_action_demand,
    find_brand_sender_mismatch,
)

CASO_REAL_FROM = "drkuranoreply@medicalservices.io"
CASO_REAL_SUBJECT = "Your reservation at Eurostars Patios de Córdoba needs confirmation"


class _Session:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class _Client:
    def __init__(self, headers, body=""):
        self._headers = headers
        self._body = body

    def session(self):
        return _Session()

    def get_unread_emails(self, limit=100, on_progress=None):
        return self._headers

    def get_email_body_preview(self, uid):
        return self._body


class _LLM(LLMProvider):
    def __init__(self, category, explanation):
        self.category = category
        self.explanation = explanation
        self.model = "mock_llm"

    def classify_email(self, email, signals, body_preview=None):
        return LLMClassificationResult(category=self.category, explanation=self.explanation)


def _header(from_=CASO_REAL_FROM, subject=CASO_REAL_SUBJECT, headers=None):
    return EmailHeader(
        uid="301",
        from_=from_,
        subject=subject,
        date=datetime.now(timezone.utc),
        message_id="<msg301>",
        headers=headers
        or {
            "From": from_,
            "Authentication-Results": "dkim=pass; spf=pass; dmarc=pass",
        },
        flags=set(),
    )


def _service(header, llm, body="", whitelist=None):
    rules_config = ClassifierRules(
        score_thresholds=Thresholds(important=60, discard=-30),
        whitelist_domains=whitelist or [],
    )
    return ClassifierService(_Client([header], body), RuleEngine(rules_config), llm)


def test_detecta_discrepancia_marca_remitente_en_el_caso_real():
    mismatches = find_brand_sender_mismatch(CASO_REAL_SUBJECT, "", "medicalservices.io")
    assert len(mismatches) == 1
    assert "eurostars" in mismatches[0]
    assert "medicalservices.io" in mismatches[0]


def test_sin_discrepancia_cuando_el_dominio_pertenece_a_la_marca():
    assert (
        find_brand_sender_mismatch(
            "Tu resguardo virtual en Loterías y Apuestas", "", "loteriasyapuestas.es"
        )
        == []
    )


def test_sin_discrepancia_en_subdominio_legitimo_de_la_marca():
    assert find_brand_sender_mismatch("Estrenos de Movistar Plus+ esta semana", "", "mail.movistar.es") == []


def test_sin_discrepancia_para_remitentes_de_correo_personal():
    assert find_brand_sender_mismatch(CASO_REAL_SUBJECT, "", "gmail.com") == []


def test_sin_discrepancia_cuando_no_se_cita_ninguna_marca():
    body = "Tu reserva está disponible. Puedes recuperar el préstamo aquí: https://u112203269.ct.eu.sendgrid.net/ls/click"
    assert find_brand_sender_mismatch("Tu préstamo: Sangre de dragón", body, "cantookstation.eu") == []


def test_las_marcas_configurables_amplian_las_marcas_internas():
    mismatches = find_brand_sender_mismatch(
        "Confirma tu reserva en Acme Hotels",
        "",
        "dominio-ajeno.net",
        known_brands={"acme hotels": ["acme.example"]},
    )
    assert len(mismatches) == 1
    assert "acme hotels" in mismatches[0]


def test_peticion_de_accion_en_asunto_sospechoso():
    assert find_action_demand(CASO_REAL_SUBJECT)
    assert find_action_demand("Actualice sus datos de pago en Netflix")
    assert find_action_demand("Caducidad de contraseña de Office 365") == []
    assert find_action_demand("Estrenos de esta semana") == []


def test_senales_objetivas_de_fraude_en_el_caso_real():
    header = _header()
    signals = extract_security_signals(header.headers, subject=header.subject)
    assert signals.brand_sender_mismatch
    assert signals.action_demand
    assert signals.has_objective_risk is True
    assert signals.has_fraud_indicators is True


def test_guardrail_escala_el_fraude_social_a_peligroso():
    llm = _LLM(Category.IMPORTANTE, "El correo exige una acción para confirmar la reserva de un hotel.")
    service = _service(_header(), llm)
    results = service.process_unread(limit=10, use_llm=True)

    res = results[0]
    assert res["category"] == Category.PELIGROSO
    assert res["rule_or_stage"] == "guardrail:upgraded_fraud_evidence"
    assert "suplantacion" in res["explanation"]


def test_guardrail_conserva_peligroso_del_llm_con_indicios_de_fraude():
    llm = _LLM(Category.PELIGROSO, "Suplantación del hotel Eurostars con dominio no relacionado.")
    service = _service(_header(), llm)
    results = service.process_unread(limit=10, use_llm=True)

    res = results[0]
    assert res["category"] == Category.PELIGROSO
    assert res["rule_or_stage"] == "llm:mock_llm"


def test_guardrail_no_escala_remitentes_en_lista_blanca():
    llm = _LLM(Category.IMPORTANTE, "Comunicación de un remitente de confianza.")
    service = _service(_header(), llm, whitelist=["medicalservices.io"])
    results = service.process_unread(limit=10, use_llm=True)

    res = results[0]
    assert res["category"] == Category.IMPORTANTE
    assert res["rule_or_stage"] == "rule:whitelist"


def test_guardrail_no_escala_sin_peticion_de_accion():
    header = _header(subject="Novedades de Eurostars para este verano")
    llm = _LLM(Category.DESCARTABLE, "Boletín informativo.")
    service = _service(header, llm)
    results = service.process_unread(limit=10, use_llm=True)

    res = results[0]
    assert res["category"] != Category.PELIGROSO
    assert res["rule_or_stage"] == "llm:mock_llm"
