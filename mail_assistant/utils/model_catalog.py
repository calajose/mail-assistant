PROVIDER_DECISION = "ollama-decision"
PROVIDER_OLLAMA = "ollama"

KIND_DECISION = "decision"
KIND_GENERATIVE = "generativa"
KIND_MIXTA = "mixta"
KIND_INDETERMINADA = "indeterminada"
KIND_NO_APTA = "no-apta"

_PROVIDER_CRITERIA = {
    PROVIDER_DECISION: "decision",
    PROVIDER_OLLAMA: "completion",
}

_PROVIDER_LABELS = {
    PROVIDER_DECISION: "modelos de decisión",
    PROVIDER_OLLAMA: "modelos generativos",
}

AVISO_SIN_TIPO = (
    "Aviso: el servidor no informa del tipo de cada modelo; "
    "se muestran todos los modelos disponibles."
)


def _sin_tipo(capabilities) -> bool:
    return not capabilities


def classify_capabilities(capabilities) -> str:
    if isinstance(capabilities, dict):
        capabilities = capabilities.get("capabilities")
    caps = capabilities or []
    tiene_decision = "decision" in caps
    tiene_completion = "completion" in caps
    if tiene_decision and tiene_completion:
        return KIND_MIXTA
    if tiene_decision:
        return KIND_DECISION
    if tiene_completion:
        return KIND_GENERATIVE
    if _sin_tipo(capabilities):
        return KIND_INDETERMINADA
    return KIND_NO_APTA


def _classify_entry(entry) -> str:
    if not isinstance(entry, dict):
        return KIND_INDETERMINADA
    return classify_capabilities(entry)


def visible_models(entries, provider) -> tuple[list[str], str | None]:
    if provider not in _PROVIDER_CRITERIA:
        raise ValueError(f"Proveedor no soportado para el filtrado de modelos: {provider}")
    criterio = _PROVIDER_CRITERIA[provider]
    visibles_por_criterio = {
        KIND_DECISION: criterio == "decision",
        KIND_GENERATIVE: criterio == "completion",
        KIND_MIXTA: True,
        KIND_INDETERMINADA: True,
        KIND_NO_APTA: False,
    }
    nombres = [
        entry["name"] if isinstance(entry, dict) else str(entry)
        for entry in entries
        if visibles_por_criterio[_classify_entry(entry)]
    ]
    if entries and all(_classify_entry(entry) == KIND_INDETERMINADA for entry in entries):
        return nombres, AVISO_SIN_TIPO
    if not nombres:
        etiqueta = _PROVIDER_LABELS[provider]
        aviso = (
            f"No hay {etiqueta} instalados en el servidor. "
            "Puedes especificar el nombre del modelo manualmente."
        )
        return nombres, aviso
    return nombres, None
