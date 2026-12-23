from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest
import yaml
from pydantic import ValidationError

from mail_assistant.cli import configure, scan
from mail_assistant.config.defaults import (
    DEFAULT_GEMINI_PROMPT,
    DEFAULT_OLLAMA_DECISION_PROMPT,
    DEFAULT_OLLAMA_PROMPT,
)
from mail_assistant.config.manager import ConfigManager
from mail_assistant.config.models import ClassifierRules, LLMConfig, Thresholds
from mail_assistant.imap.models import EmailHeader
from mail_assistant.llm.base import LLMUnavailableError
from mail_assistant.llm.decision import DecisionClassificationResult, OllamaDecisionProvider
from mail_assistant.rules.base import Category


def make_email():
    return EmailHeader(
        uid="1",
        from_="remitente@ejemplo.com",
        subject="Asunto de prueba",
        date=datetime(2026, 12, 21, 12, 0, 0),
        message_id="<1@ejemplo.com>",
        headers={},
        flags=set(),
    )


class FakeResponse:
    def __init__(self, payload=None, status_code=200, error_body=None):
        self.payload = payload
        self.status_code = status_code
        self.error_body = error_body

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            request = httpx.Request("POST", "http://localhost:11434/v1/systemone")
            response = httpx.Response(
                self.status_code,
                json=self.error_body or {"error": "fallo simulado"},
                request=request,
            )
            raise httpx.HTTPStatusError(
                f"status {self.status_code}", request=request, response=response
            )


class RecordingClient:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, json=None):
        self.calls.append({"url": url, "json": json})
        if not self.responses:
            raise AssertionError("No quedan respuestas simuladas.")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def decision_response(choice="IMPORTANTE", probabilities=None, confidence=0.9):
    if probabilities is None:
        probabilities = {
            "IMPORTANTE": 0.9,
            "PELIGROSO": 0.02,
            "DESCARTABLE": 0.05,
            "DUDOSO": 0.03,
        }
    answer = {"type": "choice", "choice": choice, "probabilities": probabilities}
    if confidence is not None:
        answer["confidence"] = confidence
    return FakeResponse({"model": "nimble", "answers": {"category": answer}, "usage": {}})


def make_provider(client, **overrides):
    params = {
        "base_url": "http://localhost:11434",
        "model": "nimble",
        "prompt": "Instrucciones de prueba",
        "user_context": "Gestiona reservas de hotel",
        "body_preview_limit": 20,
        "min_probability": 0.5,
        "max_retries": 3,
    }
    params.update(overrides)
    provider = OllamaDecisionProvider(**params)
    provider.client = client
    return provider


def write_config(tmp_path):
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        "account:\n  name: 'x'\n  host: 'imap.ejemplo.com'\n"
        "llm:\n  provider: 'gemini'\n  model: 'gemini-2.5-flash'\n"
        "classifier_rules:\n  score_thresholds:\n    important: 60\n    discard: -30\n",
        encoding="utf-8",
    )
    return config_file


def record_sleeps(monkeypatch):
    sleeps = []
    monkeypatch.setattr("mail_assistant.llm.decision.time.sleep", sleeps.append)
    return sleeps


def test_peticion_incluye_state_completo_y_pregunta_category():
    client = RecordingClient(decision_response())
    provider = make_provider(client)
    provider.classify_email(
        make_email(), {"security_prompt": "sin incidencias"}, "cuerpo muy largo que debe truncarse"
    )

    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["url"] == "http://localhost:11434/v1/systemone"
    payload = call["json"]
    assert payload["model"] == "nimble"
    assert payload["keep_alive"] == "10m"
    state = payload["state"]
    assert state["asunto"] == "Asunto de prueba"
    assert state["remitente"] == "remitente@ejemplo.com"
    assert state["senales_de_seguridad"] == "sin incidencias"
    assert state["vista_previa_cuerpo"] == "cuerpo muy largo que"
    assert state["contexto_usuario"] == "Gestiona reservas de hotel"
    question = payload["questions"]["category"]
    assert question["type"] == "choice"
    assert question["instructions"] == "Instrucciones de prueba"
    assert list(question["criteria"]) == ["IMPORTANTE", "PELIGROSO", "DESCARTABLE", "DUDOSO"]
    assert all(question["criteria"].values())


def test_state_omite_contexto_si_vacio():
    client = RecordingClient(decision_response())
    provider = make_provider(client, user_context=None)
    provider.classify_email(make_email(), {}, None)
    assert "contexto_usuario" not in client.calls[0]["json"]["state"]


@pytest.mark.parametrize(
    "choice,expected",
    [
        ("IMPORTANTE", Category.IMPORTANTE),
        ("PELIGROSO", Category.PELIGROSO),
        ("DESCARTABLE", Category.DESCARTABLE),
        ("DUDOSO", Category.DUDOSO),
    ],
)
def test_mapeo_de_choice_a_categoria(choice, expected):
    client = RecordingClient(decision_response(choice=choice, probabilities={choice: 0.8}))
    provider = make_provider(client)
    result = provider.classify_email(make_email(), {}, None)
    assert result.category == expected


def test_resultado_incluye_explicacion_y_confianza():
    client = RecordingClient(decision_response())
    provider = make_provider(client)
    result = provider.classify_email(make_email(), {}, None)
    assert isinstance(result, DecisionClassificationResult)
    assert result.confidence == "high"
    assert "IMPORTANTE" in result.explanation
    assert "probabilidad 90 %" in result.explanation
    assert "confianza alta" in result.explanation


def test_umbral_degrada_a_dudoso():
    client = RecordingClient(
        decision_response(probabilities={"IMPORTANTE": 0.4}, confidence=0.4)
    )
    provider = make_provider(client, min_probability=0.5)
    result = provider.classify_email(make_email(), {}, None)
    assert result.category == Category.DUDOSO
    assert "se degrada a DUDOSO" in result.explanation
    assert "umbral 50 %" in result.explanation


def test_umbral_no_degrada_cuando_alcanza():
    client = RecordingClient(
        decision_response(probabilities={"IMPORTANTE": 0.6}, confidence=0.6)
    )
    provider = make_provider(client, min_probability=0.5)
    result = provider.classify_email(make_email(), {}, None)
    assert result.category == Category.IMPORTANTE
    assert "se degrada" not in result.explanation


def test_dudoso_elegido_se_conserva_sin_degradacion():
    client = RecordingClient(
        decision_response(choice="DUDOSO", probabilities={"DUDOSO": 0.3}, confidence=0.3)
    )
    provider = make_provider(client, min_probability=0.5)
    result = provider.classify_email(make_email(), {}, None)
    assert result.category == Category.DUDOSO
    assert "se degrada" not in result.explanation


@pytest.mark.parametrize(
    "confidence,level",
    [(0.9, "high"), (0.7, "medium"), (0.3, "low")],
)
def test_confianza_se_traduce_a_nivel(confidence, level):
    client = RecordingClient(decision_response(confidence=confidence))
    provider = make_provider(client)
    result = provider.classify_email(make_email(), {}, None)
    assert result.confidence == level


def test_confianza_derivada_de_la_probabilidad_si_falta():
    client = RecordingClient(
        decision_response(probabilities={"IMPORTANTE": 0.45}, confidence=None)
    )
    provider = make_provider(client, min_probability=0.3)
    result = provider.classify_email(make_email(), {}, None)
    assert result.confidence == "low"


def test_umbral_fuera_de_rango_rechazado():
    with pytest.raises(ValidationError):
        LLMConfig(provider="ollama-decision", model="nimble", decision_min_probability=1.5)
    with pytest.raises(ValidationError):
        LLMConfig(provider="ollama-decision", model="nimble", decision_min_probability=-0.1)


def test_proveedor_rechaza_url_base_vacia():
    with pytest.raises(ValueError):
        OllamaDecisionProvider(base_url="", model="nimble", prompt="x")


def test_reintenta_tras_peticiones_excesivas(monkeypatch):
    sleeps = record_sleeps(monkeypatch)
    retries = []
    client = RecordingClient(FakeResponse(status_code=429), decision_response())
    provider = make_provider(client, on_retry=lambda *args: retries.append(args))
    result = provider.classify_email(make_email(), {}, None)
    assert result.category == Category.IMPORTANTE
    assert len(client.calls) == 2
    assert len(retries) == 1
    assert retries[0][0] == 1
    assert retries[0][1] == 3
    assert len(sleeps) == 1


def test_reintenta_tras_error_del_servidor(monkeypatch):
    record_sleeps(monkeypatch)
    client = RecordingClient(FakeResponse(status_code=500), decision_response())
    provider = make_provider(client)
    result = provider.classify_email(make_email(), {}, None)
    assert result.category == Category.IMPORTANTE
    assert len(client.calls) == 2


def test_reintenta_tras_fallo_de_transporte(monkeypatch):
    record_sleeps(monkeypatch)
    client = RecordingClient(httpx.ConnectError("sin conexion"), decision_response())
    provider = make_provider(client)
    result = provider.classify_email(make_email(), {}, None)
    assert result.category == Category.IMPORTANTE
    assert len(client.calls) == 2


def test_agota_reintentos_y_declara_no_disponible(monkeypatch):
    sleeps = record_sleeps(monkeypatch)
    retries = []
    client = RecordingClient(
        FakeResponse(status_code=500),
        FakeResponse(status_code=500),
        FakeResponse(status_code=500),
    )
    provider = make_provider(client, on_retry=lambda *args: retries.append(args))
    with pytest.raises(LLMUnavailableError):
        provider.classify_email(make_email(), {}, None)
    assert len(client.calls) == 3
    assert len(retries) == 2
    assert len(sleeps) == 2


def test_endpoint_ausente_falla_sin_reintentos_con_mensaje_claro():
    client = RecordingClient(FakeResponse(status_code=404))
    provider = make_provider(client)
    with pytest.raises(LLMUnavailableError) as excinfo:
        provider.classify_email(make_email(), {}, None)
    assert "v0.35.0" in str(excinfo.value)
    assert len(client.calls) == 1


def test_modelo_no_decisivo_informa_del_error_del_servidor():
    client = RecordingClient(
        FakeResponse(status_code=400, error_body={"error": "not a decision model"})
    )
    provider = make_provider(client)
    with pytest.raises(LLMUnavailableError) as excinfo:
        provider.classify_email(make_email(), {}, None)
    message = str(excinfo.value)
    assert "not a decision model" in message
    assert "modelo de decisión" in message
    assert len(client.calls) == 1


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"answers": {}},
        {"answers": {"category": {"type": "choice", "choice": "OTRA", "probabilities": {"OTRA": 0.9}}}},
        {"answers": {"category": {"type": "choice", "choice": "IMPORTANTE"}}},
    ],
)
def test_respuestas_invalidas_declaran_no_disponible(payload):
    client = RecordingClient(FakeResponse(payload))
    provider = make_provider(client)
    with pytest.raises(LLMUnavailableError):
        provider.classify_email(make_email(), {}, None)


def test_prompt_personalizado_prevalece(tmp_path):
    manager = ConfigManager(write_config(tmp_path))
    (tmp_path / "prompts" / "ollama-decision.txt").write_text(
        "Mi prompt propio\n", encoding="utf-8"
    )
    assert manager.get_prompt("ollama-decision") == "Mi prompt propio"


def test_prompt_personalizado_vacio_recurre_al_por_defecto(tmp_path):
    manager = ConfigManager(write_config(tmp_path))
    (tmp_path / "prompts" / "ollama-decision.txt").write_text(
        "# solo comentario\n", encoding="utf-8"
    )
    assert manager.get_prompt("ollama-decision") == DEFAULT_OLLAMA_DECISION_PROMPT.strip()


def test_prompt_por_defecto_es_el_de_cada_proveedor(tmp_path):
    manager = ConfigManager(write_config(tmp_path))
    assert manager.get_prompt("ollama-decision") == DEFAULT_OLLAMA_DECISION_PROMPT.strip()
    assert manager.get_prompt("ollama-decision") != DEFAULT_OLLAMA_PROMPT.strip()
    assert manager.get_prompt("gemini") == DEFAULT_GEMINI_PROMPT.strip()
    assert manager.get_prompt("ollama") == DEFAULT_OLLAMA_PROMPT.strip()


def test_ask_provider_ofrece_tres_opciones(monkeypatch):
    for value, expected in [
        ("1", "gemini"),
        ("2", "ollama"),
        ("3", "ollama-decision"),
        ("9", "gemini"),
    ]:
        monkeypatch.setattr("builtins.input", lambda *args, _v=value: _v)
        assert configure._ask_provider("gemini") == expected
    monkeypatch.setattr("builtins.input", lambda *args: "")
    assert configure._ask_provider("ollama-decision") == "ollama-decision"


def test_configure_model_only_configura_el_proveedor_de_decision(tmp_path, monkeypatch):
    config_file = write_config(tmp_path)
    monkeypatch.setattr(
        configure,
        "_list_ollama_models",
        lambda base_url: [
            {"name": "nimble", "capabilities": ["decision"]},
            {"name": "clef", "capabilities": ["decision"]},
        ],
    )
    answers = iter(["3", "", "1", "0.6"])
    monkeypatch.setattr("builtins.input", lambda *args: next(answers))

    configure._run_model_only(config_file)

    data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert data["llm"]["provider"] == "ollama-decision"
    assert data["llm"]["model"] == "nimble"
    assert data["llm"]["ollama_base_url"] == "http://localhost:11434"
    assert data["llm"]["decision_min_probability"] == 0.6


def test_configure_rechaza_umbral_fuera_de_rango(tmp_path, monkeypatch):
    config_file = write_config(tmp_path)
    monkeypatch.setattr(
        configure,
        "_list_ollama_models",
        lambda base_url: [
            {"name": "nimble", "capabilities": ["decision"]},
            {"name": "clef", "capabilities": ["decision"]},
        ],
    )
    answers = iter(["3", "", "1", "1.5", ""])
    monkeypatch.setattr("builtins.input", lambda *args: next(answers))

    configure._run_model_only(config_file)

    data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert data["llm"]["decision_min_probability"] == 0.5


def test_scan_rechaza_url_base_vacia_con_mensaje_claro(monkeypatch, capsys):
    rules = ClassifierRules(score_thresholds=Thresholds(important=60, discard=-30))
    manager = SimpleNamespace(
        config=SimpleNamespace(
            account=SimpleNamespace(name="x", host="imap.ejemplo.com", folder="INBOX"),
            llm=SimpleNamespace(
                provider="ollama-decision",
                model="nimble",
                ollama_base_url="",
                body_preview_limit=4096,
                decision_min_probability=0.5,
                max_retries=5,
                user_context=None,
            ),
            classifier_rules=rules,
        ),
        get_imap_password=lambda name: None,
        get_prompt=lambda provider: "prompt",
    )

    class FakeMailClient:
        def __init__(self, *args, **kwargs):
            pass

        def count_unread(self):
            return 1

    monkeypatch.setattr(scan, "ConfigManager", lambda path: manager)
    monkeypatch.setattr(scan, "MailClient", FakeMailClient)

    with pytest.raises(SystemExit) as excinfo:
        scan.run_scan(limit=10, no_llm=False, folder=None)

    assert excinfo.value.code == 1
    assert "falta la URL base" in capsys.readouterr().out


# --- Spec 018: filtrado del listado de modelos por tipo de proveedor ---

CATALOGO_MIXTO = [
    {"name": "tev1:latest", "capabilities": ["decision"]},
    {"name": "qwen3.5:latest", "capabilities": ["completion", "vision"]},
    {"name": "clef-hibrido", "capabilities": ["decision", "completion"]},
    {"name": "sin-info"},
    {"name": "qwen3-embedding:0.6b", "capabilities": ["embedding"]},
]


def test_listado_decision_solo_muestra_modelos_de_decision(tmp_path, monkeypatch, capsys):
    config_file = write_config(tmp_path)
    monkeypatch.setattr(
        configure, "_list_ollama_models", lambda base_url: [dict(e) for e in CATALOGO_MIXTO]
    )
    answers = iter(["3", "", "1", "0.6"])
    monkeypatch.setattr("builtins.input", lambda *args: next(answers))

    configure._run_model_only(config_file)

    salida = capsys.readouterr().out
    assert "tev1:latest" in salida
    assert "clef-hibrido" in salida
    assert "sin-info" in salida
    assert "qwen3.5:latest" not in salida
    assert "qwen3-embedding:0.6b" not in salida
    data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert data["llm"]["provider"] == "ollama-decision"
    assert data["llm"]["model"] == "tev1:latest"


def test_enter_conserva_el_modelo_actual_auque_no_figue_en_la_lista(tmp_path, monkeypatch):
    config_file = write_config(tmp_path)
    monkeypatch.setattr(
        configure,
        "_list_ollama_models",
        lambda base_url: [{"name": "tev1:latest", "capabilities": ["decision"]}],
    )
    answers = iter(["3", "", "", "0.6"])
    monkeypatch.setattr("builtins.input", lambda *args: next(answers))

    configure._run_model_only(config_file)

    data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert data["llm"]["model"] == "gemini-2.5-flash"


def test_listado_ollama_solo_muestra_modelos_generativos(tmp_path, monkeypatch, capsys):
    config_file = write_config(tmp_path)
    monkeypatch.setattr(
        configure, "_list_ollama_models", lambda base_url: [dict(e) for e in CATALOGO_MIXTO]
    )
    answers = iter(["2", "", "1"])
    monkeypatch.setattr("builtins.input", lambda *args: next(answers))

    configure._run_model_only(config_file)

    salida = capsys.readouterr().out
    assert "qwen3.5:latest" in salida
    assert "clef-hibrido" in salida
    assert "sin-info" in salida
    assert "tev1:latest" not in salida
    assert "qwen3-embedding:0.6b" not in salida
    data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert data["llm"]["provider"] == "ollama"
    assert data["llm"]["model"] == "qwen3.5:latest"


def test_catalogo_sin_capacidades_muestra_todo_con_aviso(tmp_path, monkeypatch, capsys):
    config_file = write_config(tmp_path)
    monkeypatch.setattr(
        configure,
        "_list_ollama_models",
        lambda base_url: [{"name": "llama3"}, {"name": "mistral"}],
    )
    answers = iter(["3", "", "1", "0.6"])
    monkeypatch.setattr("builtins.input", lambda *args: next(answers))

    configure._run_model_only(config_file)

    salida = capsys.readouterr().out
    assert (
        "Aviso: el servidor no informa del tipo de cada modelo; "
        "se muestran todos los modelos disponibles."
    ) in salida
    assert "llama3" in salida
    assert "mistral" in salida
    data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert data["llm"]["model"] == "llama3"


def test_sin_modelos_de_decision_informa_y_permite_entrada_manual(tmp_path, monkeypatch, capsys):
    config_file = write_config(tmp_path)
    monkeypatch.setattr(
        configure,
        "_list_ollama_models",
        lambda base_url: [{"name": "qwen3.5:latest", "capabilities": ["completion"]}],
    )
    answers = iter(["3", "", "1", "mi-modelo", "0.6"])
    monkeypatch.setattr("builtins.input", lambda *args: next(answers))

    configure._run_model_only(config_file)

    salida = capsys.readouterr().out
    assert (
        "No hay modelos de decisión instalados en el servidor. "
        "Puedes especificar el nombre del modelo manualmente."
    ) in salida
    assert "1) Especificar otro modelo..." in salida
    data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert data["llm"]["model"] == "mi-modelo"


def test_sin_modelos_generativos_informa_y_permite_entrada_manual(tmp_path, monkeypatch, capsys):
    config_file = write_config(tmp_path)
    monkeypatch.setattr(
        configure,
        "_list_ollama_models",
        lambda base_url: [{"name": "tev1:latest", "capabilities": ["decision"]}],
    )
    answers = iter(["2", "", "1", "otro-modelo"])
    monkeypatch.setattr("builtins.input", lambda *args: next(answers))

    configure._run_model_only(config_file)

    salida = capsys.readouterr().out
    assert (
        "No hay modelos generativos instalados en el servidor. "
        "Puedes especificar el nombre del modelo manualmente."
    ) in salida
    data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert data["llm"]["model"] == "otro-modelo"


def test_servidor_inaccesible_conserva_el_comportamiento_actual(tmp_path, monkeypatch, capsys):
    config_file = write_config(tmp_path)

    def sin_conexion(*args, **kwargs):
        raise RuntimeError("sin conexion")

    monkeypatch.setattr("httpx.get", sin_conexion)
    answers = iter(["3", "", "1", "0.6"])
    monkeypatch.setattr("builtins.input", lambda *args: next(answers))

    configure._run_model_only(config_file)

    salida = capsys.readouterr().out
    assert "No se pudieron obtener modelos de Ollama" in salida
    assert "llama3" in salida
    assert "mistral" in salida
    data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert data["llm"]["model"] == "llama3"
