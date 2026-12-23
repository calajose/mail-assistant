# Historial de cambios

Todas las versiones notables de Mail Assistant se documentan en este fichero. Las notas completas de cada release se publican además en [GitHub Releases](https://github.com/calajose/mail-assistant/releases).

## v1.3.1 — Filtrado del listado de modelos de Ollama por tipo (2026-12-23)

Mejora del asistente de configuración (spec `018-ollama-model-filtering`, decisión DC-08): el listado de modelos se acota al tipo de modelo que necesita cada proveedor, en lugar de mostrar el catálogo completo del servidor.

### Añadido

- Con el proveedor «Ollama Decision» solo se listan los modelos de decisión servidos; con «Ollama», solo los modelos generativos. Los modelos de otros usos (p. ej. los de solo incrustaciones) no se ofrecen en ningún caso.
- El filtrado se aplica tanto en la configuración completa como en `configure --model-only`.
- Los modelos de tipo indeterminado se muestran en ambos listados: nada desaparece sin evidencia.

### Degradación elegante

- Si el servidor no informa del tipo de cada modelo, se muestran todos con un aviso.
- Si no hay modelos del tipo requerido, se avisa y se permite escribir el nombre del modelo manualmente; la configuración nunca se bloquea.
- El modelo actual se conserva con `Enter` aunque no figure en el listado.
- Ante servidor inaccesible se mantiene el comportamiento actual (aviso y modelos por defecto).

### Documentación

- README actualizado con el nuevo comportamiento del listado.
- Incorporación de este `CHANGELOG.md` versionado en el repositorio (a petición del aprobador; las notas completas siguen publicándose en GitHub Releases).

### Detalles

- Sin dependencias nuevas: la lógica pura de filtrado vive en `mail_assistant/utils/model_catalog.py` y solo se interviene `mail_assistant/cli/configure.py`.
- La configuración persistida, `results.json`, los reportes y los flujos `scan`/`report`/`clean` no cambian.
- Pruebas: 290 en verde (264 de línea base intactas + 26 nuevas), sin red ni credenciales. Validado contra un servidor local de Ollama (escenarios del quickstart).

## v1.3.0 — Proveedor de decisión local (ollama-decision) (2026-12-21)

- Nuevo proveedor LLM `ollama-decision` que clasifica correos con modelos de decisión (System One) servidos por Ollama, sin que el contenido salga de la máquina.
- Clasificación por elección entre IMPORTANTE, PELIGROSO, DESCARTABLE y DUDOSO, con probabilidad por opción y confianza numérica.
- Umbral configurable `llm.decision_min_probability` con degradación a DUDOSO y explicación sintetizada en español.
- Reintentos con espera creciente y mensajes claros ante endpoint ausente, modelo no decisivo o respuestas inválidas.
- Tercera opción de proveedor en `./run configure`, con prompt por defecto propio (`prompts/ollama-decision.txt`).
- Corrección: cada proveedor resuelve su propio prompt por defecto (sin cambios observables para Gemini y Ollama).

## v1.2.3 — Fraude social con suplantación de marca (2026-12-17)

- Nueva señal objetiva de discrepancia marca-remitente: se detecta cuando un correo exige acción sobre una marca citada y el dominio real del remitente no le corresponde.
- Determinista y solo con biblioteca estándar; acepta subdominios y delegaciones legítimas y no alarma con buzones personales.
- Catálogo interno de marcas ampliable desde `config.yaml` (`classifier_rules.known_brands`).
- Prompts maestros (Gemini y Ollama) reformulados para integrar la señal.

## v1.2.2 — Conexión IMAP robusta (2026-10-19)

- Toda apertura de conexión pasa por un único punto interno con reintentos (hasta 3, con esperas de 1 s y 2 s) solo ante fallos transitorios de red, TLS o protocolo.
- Sin reintentos ante credenciales rechazadas o carpeta inexistente; fallo comunicado de inmediato e interrumpible con Ctrl+C.
- Menos operaciones contra el servidor: inicio de sesión sin selección implícita de `INBOX` y una única selección de carpeta por conexión.
- Errores claros en la CLI ante problemas de conexión.

## v1.2.1 — Precisión de PELIGROSO y reglas de remitente (2026-10-13)

- Nuevo análisis técnico previo (`SecuritySignals`): cabeceras SPF/DKIM/DMARC, discrepancias entre texto visible y destino de enlaces, y adjuntos ejecutables por extensión.
- Guardarraíl de segundo nivel: sin evidencias técnicas objetivas, `PELIGROSO` se degrada a `IMPORTANTE` o `DESCARTABLE` con nota en la explicación.
- Prompts maestros reforzados con reglas categóricas (autenticación válida impide `PELIGROSO`; ante la duda, nunca `PELIGROSO`).
- Dominios de listas sin `@` coinciden también con subdominios legítimos; `whitelist_domains` se inhibe si la autenticación del remitente ha fallado.

## v1.2.0 — Categoría PELIGROSO para detección de phishing (2026-10-04)

- Nueva cuarta categoría `PELIGROSO` para la detección y aislamiento de correos con indicios de phishing, suplantación, spoofing, ingeniería social, malware o enlaces fraudulentos.
- Protección de los correos `PELIGROSO` frente a limpiezas accidentales.

## Versiones anteriores

Las versiones anteriores a 1.2.0 se documentan en [GitHub Releases](https://github.com/calajose/mail-assistant/releases).
