import logging
import random
import time
from collections.abc import Callable
from typing import Literal

import httpx

from .base import LLMProvider, LLMClassificationResult, LLMUnavailableError
from ..imap.models import EmailHeader
from ..rules.base import Category

logger = logging.getLogger(__name__)

CATEGORY_ORDER = ("IMPORTANTE", "PELIGROSO", "DESCARTABLE", "DUDOSO")

_CATEGORY_CRITERIA = {
    "IMPORTANTE": "Correo legítimo que exige atención o acción del usuario.",
    "PELIGROSO": "Fraude, phishing o amenaza que debe tratarse como riesgo.",
    "DESCARTABLE": "Sin valor para el usuario: publicidad, boletines y avisos automáticos.",
    "DUDOSO": "No hay evidencia suficiente para decidir con confianza.",
}

_LEVEL_LABELS = {"high": "alta", "medium": "media", "low": "baja"}

_MALFORMED = "El servidor de decisión devolvió una respuesta vacía o malformada."
_MALFORMED_CATEGORY = (
    "El servidor de decisión no devolvió una decisión válida para la pregunta 'category'."
)


class _TransientError(Exception):
    """Fallo transitorio de red o de servicio que admite reintento."""


def _confidence_level(value: float) -> str:
    if value >= 0.8:
        return "high"
    if value >= 0.55:
        return "medium"
    return "low"


def _synthesize_explanation(
    choice: str, probability: float, level: str, degraded: bool, threshold: float
) -> str:
    pct = probability * 100
    conf = _LEVEL_LABELS[level]
    if degraded:
        return (
            f"Decisión del modelo de decisión local: {choice} (probabilidad {pct:.0f} %, confianza {conf}); "
            f"al quedar por debajo del umbral {threshold * 100:.0f} % se degrada a DUDOSO."
        )
    return (
        f"Decisión del modelo de decisión local: {choice} "
        f"(probabilidad {pct:.0f} %, confianza {conf})."
    )


class DecisionClassificationResult(LLMClassificationResult):
    confidence: Literal["high", "medium", "low"]


class OllamaDecisionProvider(LLMProvider):
    def __init__(
        self,
        base_url: str,
        model: str,
        prompt: str,
        timeout: int = 180,
        user_context: str | None = None,
        body_preview_limit: int = 4096,
        min_probability: float = 0.5,
        max_retries: int = 5,
        on_retry: Callable[[int, int, str, float], None] | None = None,
    ):
        self.base_url = (base_url or "").rstrip("/")
        if not self.base_url:
            raise ValueError(
                "Falta la dirección del servidor de Ollama para el proveedor de decisión."
            )
        self.model = model
        self.timeout = timeout
        self.prompt_intro = prompt.strip()
        self.user_context = user_context.strip() if user_context else None
        self.body_preview_limit = body_preview_limit
        self.min_probability = min_probability
        self.max_retries = max(1, max_retries)
        self.on_retry = on_retry
        self.client = httpx.Client(timeout=timeout)

    def _sleep_before_retry(self, attempt: int, reason: str) -> None:
        wait_seconds = min(2 ** attempt, 30) + random.uniform(0, 1)
        if self.on_retry:
            self.on_retry(attempt, self.max_retries, reason, wait_seconds)
        time.sleep(wait_seconds)

    def _build_payload(
        self, email: EmailHeader, signals: dict, body_preview: str | None
    ) -> dict:
        body = (body_preview or "")[: self.body_preview_limit]
        sec_prompt = signals.get("security_prompt", "") if isinstance(signals, dict) else ""
        state = {
            "asunto": email.subject,
            "remitente": email.from_,
            "senales_de_seguridad": sec_prompt,
            "vista_previa_cuerpo": body,
        }
        if self.user_context:
            state["contexto_usuario"] = self.user_context
        return {
            "model": self.model,
            "state": state,
            "questions": {
                "category": {
                    "type": "choice",
                    "instructions": self.prompt_intro,
                    "criteria": {key: _CATEGORY_CRITERIA[key] for key in CATEGORY_ORDER},
                }
            },
            "keep_alive": "10m",
        }

    def _error_message(self, exc: httpx.HTTPStatusError) -> str:
        code = exc.response.status_code
        detail = ""
        try:
            body = exc.response.json()
        except ValueError:
            body = None
        if isinstance(body, dict) and body.get("error"):
            detail = f" Detalle del servidor: {body['error']}."
        if code == 404:
            return (
                "El servidor no expone el endpoint de decisión /v1/systemone. "
                "Se requiere Ollama v0.35.0 o superior." + detail
            )
        return (
            f"El servidor de decisión rechazó la petición (código {code}).{detail} "
            f"Comprueba que '{self.model}' es un modelo de decisión (p. ej. nimble o clef)."
        )

    def _query(self, payload: dict) -> dict:
        try:
            response = self.client.post(f"{self.base_url}/v1/systemone", json=payload)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            if code == 429 or code >= 500:
                raise _TransientError(f"El servidor de decisión respondió {code}.") from exc
            raise LLMUnavailableError(self._error_message(exc)) from exc
        except httpx.TransportError as exc:
            raise _TransientError(f"Fallo de red con el servidor de decisión: {exc}") from exc
        except httpx.HTTPError as exc:
            raise _TransientError(f"Error HTTP con el servidor de decisión: {exc}") from exc

        try:
            data = response.json()
        except ValueError as exc:
            raise LLMUnavailableError(_MALFORMED) from exc
        if not isinstance(data, dict):
            raise LLMUnavailableError(_MALFORMED)
        return data

    def _to_result(self, data: dict) -> DecisionClassificationResult:
        answers = data.get("answers")
        answer = answers.get("category") if isinstance(answers, dict) else None
        if not isinstance(answer, dict):
            raise LLMUnavailableError(_MALFORMED_CATEGORY)
        choice = answer.get("choice")
        if choice not in _CATEGORY_CRITERIA:
            raise LLMUnavailableError(_MALFORMED_CATEGORY)
        probabilities = answer.get("probabilities")
        probability = probabilities.get(choice) if isinstance(probabilities, dict) else None
        if isinstance(probability, bool) or not isinstance(probability, (int, float)):
            raise LLMUnavailableError(_MALFORMED_CATEGORY)
        probability = float(probability)
        confidence = answer.get("confidence")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
            confidence = None
        level = _confidence_level(float(confidence) if confidence is not None else probability)
        category = Category(choice)
        degraded = probability < self.min_probability and category is not Category.DUDOSO
        if degraded:
            category = Category.DUDOSO
        explanation = _synthesize_explanation(
            choice, probability, level, degraded, self.min_probability
        )
        return DecisionClassificationResult(
            category=category, explanation=explanation, confidence=level
        )

    def classify_email(
        self, email: EmailHeader, signals: dict, body_preview: str | None = None
    ) -> DecisionClassificationResult:
        payload = self._build_payload(email, signals, body_preview)
        last_reason = "No se pudo obtener una decisión válida del modelo de decisión."
        for attempt in range(1, self.max_retries + 1):
            try:
                data = self._query(payload)
            except _TransientError as exc:
                last_reason = str(exc)
                if attempt < self.max_retries:
                    self._sleep_before_retry(attempt, last_reason)
                    continue
                raise LLMUnavailableError(last_reason) from exc
            return self._to_result(data)
        raise LLMUnavailableError(last_reason)
