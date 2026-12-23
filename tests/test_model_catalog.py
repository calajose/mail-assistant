import pytest

from mail_assistant.utils.model_catalog import (
    KIND_DECISION,
    KIND_GENERATIVE,
    KIND_INDETERMINADA,
    KIND_MIXTA,
    KIND_NO_APTA,
    classify_capabilities,
    visible_models,
)


def entry(name, capabilities=None):
    model = {"name": name}
    if capabilities is not None:
        model["capabilities"] = capabilities
    return model


CATALOGO_MIXTO = [
    entry("tev1:latest", ["decision"]),
    entry("qwen3.5:latest", ["completion", "vision", "tools", "thinking"]),
    entry("clef-hibrido", ["decision", "completion"]),
    entry("sin-info"),
    entry("qwen3-embedding:0.6b", ["tools", "thinking", "embedding"]),
]

AVISO_SIN_TIPO = (
    "Aviso: el servidor no informa del tipo de cada modelo; "
    "se muestran todos los modelos disponibles."
)
AVISO_SIN_DECISION = (
    "No hay modelos de decisión instalados en el servidor. "
    "Puedes especificar el nombre del modelo manualmente."
)
AVISO_SIN_GENERATIVOS = (
    "No hay modelos generativos instalados en el servidor. "
    "Puedes especificar el nombre del modelo manualmente."
)


# Fase 2, T003: clasificación por tipo (tabla de data-model.md)


@pytest.mark.parametrize(
    "capabilities, esperado",
    [
        (["decision"], KIND_DECISION),
        (["decision", "vision"], KIND_DECISION),
        (["completion", "vision", "tools", "thinking"], KIND_GENERATIVE),
        (["completion"], KIND_GENERATIVE),
        (["decision", "completion"], KIND_MIXTA),
        (None, KIND_INDETERMINADA),
        ([], KIND_INDETERMINADA),
        (["tools", "thinking", "embedding"], KIND_NO_APTA),
    ],
)
def test_clasificacion_por_capacidades(capabilities, esperado):
    assert classify_capabilities(capabilities) == esperado


def test_clasificacion_acepta_entradas_sin_campo_capabilities():
    assert classify_capabilities(entry("sin-info")) == KIND_INDETERMINADA


# Fase 2, T005: visibilidad por proveedor y degradación (contracts/configure-flow.md)


def test_visibilidad_ollama_decision_solo_modelos_de_decision():
    nombres, aviso = visible_models(CATALOGO_MIXTO, "ollama-decision")
    assert nombres == ["tev1:latest", "clef-hibrido", "sin-info"]
    assert aviso is None


def test_visibilidad_ollama_solo_modelos_generativos():
    nombres, aviso = visible_models(CATALOGO_MIXTO, "ollama")
    assert nombres == ["qwen3.5:latest", "clef-hibrido", "sin-info"]
    assert aviso is None


def test_mixtos_visibles_en_ambos_proveedores():
    assert "clef-hibrido" in visible_models(CATALOGO_MIXTO, "ollama-decision")[0]
    assert "clef-hibrido" in visible_models(CATALOGO_MIXTO, "ollama")[0]


def test_indeterminados_visibles_en_ambos_proveedores():
    assert "sin-info" in visible_models(CATALOGO_MIXTO, "ollama-decision")[0]
    assert "sin-info" in visible_models(CATALOGO_MIXTO, "ollama")[0]


def test_no_aptos_no_visibles_en_ningun_proveedor():
    assert "qwen3-embedding:0.6b" not in visible_models(CATALOGO_MIXTO, "ollama-decision")[0]
    assert "qwen3-embedding:0.6b" not in visible_models(CATALOGO_MIXTO, "ollama")[0]


def test_orden_del_catalogo_se_conserva():
    nombres, _ = visible_models(CATALOGO_MIXTO, "ollama")
    assert nombres == sorted(nombres, key=lambda n: [e["name"] for e in CATALOGO_MIXTO].index(n))


def test_catalogo_sin_informacion_de_tipo_muestra_todo_con_aviso():
    catalogo = [entry("llama3"), entry("mistral")]
    for proveedor in ("ollama", "ollama-decision"):
        nombres, aviso = visible_models(catalogo, proveedor)
        assert nombres == ["llama3", "mistral"]
        assert aviso == AVISO_SIN_TIPO


def test_tipo_requerido_vacio_informa_y_permite_entrada_manual():
    solo_generativos = [entry("qwen3.5:latest", ["completion"])]
    nombres, aviso = visible_models(solo_generativos, "ollama-decision")
    assert nombres == []
    assert aviso == AVISO_SIN_DECISION

    solo_decision = [entry("tev1:latest", ["decision"])]
    nombres, aviso = visible_models(solo_decision, "ollama")
    assert nombres == []
    assert aviso == AVISO_SIN_GENERATIVOS


def test_catalogo_vacio_da_aviso_de_tipo_ausente():
    nombres, aviso = visible_models([], "ollama-decision")
    assert nombres == []
    assert aviso == AVISO_SIN_DECISION


def test_proveedor_no_ollama_rechazado():
    with pytest.raises(ValueError):
        visible_models(CATALOGO_MIXTO, "gemini")
