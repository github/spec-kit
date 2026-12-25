<div align="center">
    <img src="https://raw.githubusercontent.com/github/spec-kit/main/media/logo_large.webp" alt="Logo de Spec Kit" width="200" height="200"/>
    <h1>🌱 Spec Kit</h1>
    <h3><em>Construye a partir de una especificación, corrige un error o evalúa una idea con tu agente de programación.</em></h3>
</div>

<p align="center">
    <a href="https://github.com/github/spec-kit/releases/latest"><img src="https://img.shields.io/github/v/release/github/spec-kit" alt="Última versión"/></a>
    <a href="https://github.com/github/spec-kit/stargazers"><img src="https://img.shields.io/github/stars/github/spec-kit?style=social" alt="Estrellas en GitHub"/></a>
    <a href="https://github.com/github/spec-kit/blob/main/LICENSE"><img src="https://img.shields.io/github/license/github/spec-kit" alt="Licencia"/></a>
    <a href="https://github.github.io/spec-kit/"><img src="https://img.shields.io/badge/docs-GitHub_Pages-blue" alt="Documentación"/></a>
</p>

<p align="center">
    <a href="./README.md">English</a> ·
    <a href="./README.zh-CN.md">简体中文</a> ·
    <a href="./README.ja.md">日本語</a> ·
    <a href="./README.ko.md">한국어</a> ·
    <strong>Español</strong>
</p>

Spec Kit es un conjunto de herramientas de código abierto que da a los agentes de
programación con IA procesos estructurados, plantillas reutilizables y resultados documentados.
Empieza con un proceso ya preparado, personalízalo o trae el tuyo.

## Elige tu proceso

| Lo que necesitas | Proceso | Resultado |
| --- | --- | --- |
| Construir una función o una aplicación | [Desarrollo guiado por especificaciones](#desarrollo-guiado-por-especificaciones) | Una especificación que se mantiene durante la planificación, la implementación y la convergencia |
| Diagnosticar y reparar algo que no funciona | [Corrección de errores](#corrección-de-errores) | Una causa evaluada, una corrección acotada y una verificación registrada |
| Decidir si vale la pena invertir en una idea | [Evaluación de ideas](#evaluación-de-ideas) | Una decisión basada en evidencia: seguir, aclarar o detenerse |
| Adoptar o crear otro proceso | [Tu propio proceso](#capacidades) | Un proceso adaptado o armado con piezas reutilizables |

Son puntos de entrada independientes, no fases obligatorias. El desarrollo guiado por especificaciones (SDD)
viene en el núcleo; la corrección de errores y la evaluación son extensiones incluidas que instalas cuando
las necesitas, y las piezas de abajo te permiten adoptar o crear otros procesos.

## Capacidades

Spec Kit combina procesos listos para usar con mecanismos que puedes combinar:

| Capacidad | Mecanismo de Spec Kit |
| --- | --- |
| Conectar un agente de programación o cambiar de uno a otro | [Integración](https://github.github.io/spec-kit/integrations/index.html) |
| Añadir un comando, un control de calidad o un proceso completo | [Extensión](https://github.github.io/spec-kit/extensions/overview.html) |
| Conectar un proceso con una herramienta o un servicio externo | [Extensión](https://github.github.io/spec-kit/extensions/overview.html) |
| Reaccionar a eventos del ciclo de vida del agente de programación | [Evento en tiempo de ejecución de una extensión](https://github.github.io/spec-kit/extensions/api.html#extension-runtime-events) |
| Ejecutar comandos de una extensión antes o después de los comandos de Spec Kit | [Hook de extensión](https://github.github.io/spec-kit/extensions/api.html#hook-configuration) |
| Adaptar plantillas, comandos, terminología o metodología | [Preset](https://github.github.io/spec-kit/presets/overview.html) |
| Hacer cumplir normas de la organización o regulatorias | [Preset](https://github.github.io/spec-kit/presets/overview.html) |
| Reemplazar una plantilla en un solo proyecto | [Reemplazo local del proyecto](https://github.github.io/spec-kit/how-to/customization.html#project-local-overrides-and-resolution) |
| Automatizar prompts, comandos, controles y tareas de shell | [Workflow](https://github.github.io/spec-kit/workflows/overview.html) |
| Modificar un workflow instalado sin hacer un fork | [Overlay de workflow](https://github.github.io/spec-kit/workflows/overlays.html) |
| Añadir a los workflows comportamiento ejecutable y reutilizable | [Paso de workflow](https://github.github.io/spec-kit/workflow-steps/developing.html#custom-step-packages) |
| Instalar una configuración preparada para un rol o un equipo | [Bundle](https://github.github.io/spec-kit/bundles/overview.html) |
| Descubrir componentes de la comunidad | [Catálogo](https://github.github.io/spec-kit/overview/catalogs.html) |
| Alojar un catálogo privado de componentes aprobados | [Catálogo](https://github.github.io/spec-kit/overview/catalogs.html) |
| Acceder a catálogos privados y descargar sus componentes | [Autenticación](https://github.github.io/spec-kit/reference/authentication.html) |
| Trabajar sin conexión o detrás de un firewall | [Fuentes locales y catálogos autoalojados](https://github.github.io/spec-kit/install/air-gapped.html) |
| Ver qué capa proporciona un comando, una plantilla o un script | [Inventario de artefactos](https://github.github.io/spec-kit/overview/artifacts.html) |

Busca en los catálogos activos con comandos como `specify extension search`,
`specify preset search`, `specify workflow search` y `specify bundle search`.
Spec Kit incluye catálogos de la comunidad, y las organizaciones pueden añadir sus propias
fuentes. Que algo aparezca en un catálogo no significa que esté auditado ni recomendado, así que
revisa el código fuente de la comunidad antes de instalarlo o ejecutarlo.

<a id="-get-started"></a>
<a id="-prerequisites"></a>

## Primeros pasos

Necesitas Python 3.11+, [uv](https://github.github.io/spec-kit/install/uv.html)
y un agente de programación con IA compatible en Linux, macOS o Windows.
Los scripts de PowerShell, los predeterminados en Windows, requieren
[PowerShell 7+](https://github.github.io/spec-kit/installation.html#installing-powershell-7-or-later).

Ejecuta estos comandos en tu terminal para instalar Spec Kit y crear un proyecto.
Este ejemplo usa GitHub Copilot.

```bash
uv tool install specify-cli
specify init my-project --integration copilot
cd my-project
```

<a id="-supported-ai-coding-agent-integrations"></a>

Después de instalar la CLI Specify y crear tu proyecto, abre tu agente de programación
en el directorio del proyecto y elige uno de los procesos de abajo.

Para otras configuraciones:

- [Instalación](https://github.github.io/spec-kit/installation.html): versiones fijas, otros instaladores, CI y solución de problemas.
- [Proyectos existentes](https://github.github.io/spec-kit/how-to/existing-projects.html): para empezar con código que ya tienes.
- [Otros agentes](https://github.github.io/spec-kit/integrations/index.html): claves de integración y [sintaxis de invocación](https://github.github.io/spec-kit/integrations/cli.html#command-invocation).
- [Actualización](https://github.github.io/spec-kit/upgrade.html): para actualizar una instalación existente.

<a id="-what-is-spec-driven-development"></a>
<a id="sdd-quickstart"></a>

## Desarrollo guiado por especificaciones

Define qué construir y por qué, y después convierte la especificación en un plan, tareas
y código que funciona.

Abajo se muestra el flujo mínimo. Crea una constitución una vez por proyecto y repite
los demás pasos para cada función. Ejecuta estas skills en el chat de tu agente, no en la
terminal, de una en una, y revisa cada resultado antes de continuar.

Este ejemplo usa la sintaxis de skills predeterminada de GitHub Copilot. Para otro agente,
usa su [sintaxis de invocación equivalente](https://github.github.io/spec-kit/integrations/cli.html#command-invocation).

```text
/speckit-constitution Crea principios centrados en la calidad del código, las pruebas y el mantenimiento.
/speckit-specify Crea un organizador de fotos con álbumes agrupados por fecha y una vista previa en mosaico de cada álbum.
/speckit-plan Usa Vite con JavaScript puro. Guarda las imágenes en local y los metadatos en SQLite.
/speckit-tasks
/speckit-implement
/speckit-converge
```

Repite implement y converge hasta que la convergencia indique `Converged`.
Para aclaraciones, listas de verificación y análisis de consistencia, consulta el tutorial de SDD.

[Tutorial de SDD](https://github.github.io/spec-kit/quickstart.html) ·
[Referencia de comandos](https://github.github.io/spec-kit/reference/agentic-sdd.html)

<a id="-bug-fixing-with-spec-kit"></a>
<a id="bug-fix-quickstart"></a>

## Corrección de errores

Evalúa la causa, corrige el error y verifica que el síntoma original quedó resuelto.
No hace falta pasar antes por el flujo de SDD.

Instala la extensión de corrección de errores en tu terminal, desde el directorio del proyecto:

```bash
specify extension add bug
```

Ejecuta estas skills en el chat de tu agente, no en la terminal, de una en una,
y revisa cada resultado antes de continuar.

Este ejemplo usa la sintaxis de skills predeterminada de GitHub Copilot. Para otro agente,
usa su [sintaxis de invocación equivalente](https://github.github.io/spec-kit/integrations/cli.html#command-invocation).

```text
/speckit-bug-assess "Enviar una contraseña vacía hace fallar el formulario de inicio de sesión." slug=login-crash
/speckit-bug-fix slug=login-crash
/speckit-bug-test slug=login-crash
```

Revisa los informes en `.specify/bugs/login-crash/`. El veredicto final es
`verified`, `partial` o `failed`; solo `verified` confirma que la corrección funcionó.

[Tutorial de corrección de errores](https://github.github.io/spec-kit/guides/bugfix.html) ·
[Referencia de comandos](https://github.github.io/spec-kit/reference/agentic-bugfix.html)

<a id="-assessing-ideas-with-spec-kit"></a>
<a id="idea-assessment-quickstart"></a>

## Evaluación de ideas

Reúne evidencia para decidir si vale la pena seguir con una idea.
No hace falta código fuente ni el flujo de SDD.

Instala la extensión de evaluación en tu terminal, desde el directorio del proyecto:

```bash
specify extension add assess
```

Ejecuta estas skills en el chat de tu agente, no en la terminal, de una en una,
y revisa cada resultado antes de continuar.

Este ejemplo usa la sintaxis de skills predeterminada de GitHub Copilot. Para otro agente,
usa su [sintaxis de invocación equivalente](https://github.github.io/spec-kit/integrations/cli.html#command-invocation).

```text
/speckit-assess-intake "Permitir que los usuarios trabajen sin conexión y sincronicen al reconectarse." slug=offline-mode
/speckit-assess-research slug=offline-mode
/speckit-assess-define slug=offline-mode
/speckit-assess-shape slug=offline-mode
/speckit-assess-decide slug=offline-mode
```

Revisa los artefactos en `.specify/assessments/offline-mode/` y la decisión final:
`go`, `needs-clarification` o `kill`. Resuelve las dudas editando los archivos Markdown
que ya existen, por tu cuenta o con tu agente, en lugar de repetir etapas completas. Si decides
construir una idea de software con una decisión `go`, crea una constitución del proyecto
si hace falta y pasa a `/speckit-specify` el resumen de traspaso de `decision.md`.
Detenerse con una razón documentada también es un
resultado útil.

[Tutorial de evaluación](https://github.github.io/spec-kit/guides/assessment.html) ·
[Referencia de comandos](https://github.github.io/spec-kit/reference/agentic-assessment.html)

<a id="-making-spec-kit-your-own-extensions--presets"></a>
<a id="-bundles-role-based-setups"></a>
<a id="-community"></a>

## Personaliza o trae tu propio proceso

Personaliza el desarrollo guiado por especificaciones, la corrección de errores o la evaluación
de ideas según las normas de tu equipo. O trae tu propio proceso sin adoptar ninguno de ellos.
Combina las [capacidades de arriba](#capacidades) según tu objetivo:

- Adapta un proceso existente con un preset, por ejemplo para exigir trazabilidad regulatoria en los planes. Usa un reemplazo local del proyecto para un cambio puntual en una plantilla.
- Trae tu propio proceso: añade sus comandos con una extensión y ponlos a disposición de tu agente de programación con una integración.
- Automatiza comandos y comprobaciones en un workflow. Usa overlays para adaptar un workflow instalado sin hacer un fork, o añade pasos personalizados cuando los tipos incluidos no basten.
- Comparte una configuración reutilizable empaquetando sus extensiones, presets, workflows y pasos de workflow en un bundle.

Empieza con el cambio más pequeño que cubra tus necesidades; no tienes que reemplazar
todo el proceso.

[Guía de personalización](https://github.github.io/spec-kit/how-to/customization.html) ·
[Componentes y tutoriales de la comunidad](https://github.github.io/spec-kit/community/overview.html)

<a id="-specify-cli-reference"></a>
<a id="available-slash-commands"></a>
<a id="-learn-more"></a>
<a id="-core-philosophy"></a>
<a id="-development-phases"></a>
<a id="-experimental-goals"></a>
<a id="-does-spec-kit-use-spec-kit"></a>

## Documentación

- [Referencia de la CLI](https://github.github.io/spec-kit/index.html#specify-cli) y [comandos de los procesos](https://github.github.io/spec-kit/reference/agentic-sdd.html#command-overview)
- [Guías prácticas](https://github.github.io/spec-kit/how-to/index.html) para aplicar Spec Kit en tus proyectos
- [Filosofía de SDD](https://github.github.io/spec-kit/how-to/sdd.html), [metodología completa](./spec-driven.md) y [cómo evolucionar especificaciones existentes](https://github.github.io/spec-kit/how-to/evolving-specs.html)
- [Historia del proyecto](https://github.github.io/spec-kit/overview/history.html)
- [Cómo usa Spec Kit a Spec Kit](./CONTRIBUTING.md#does-spec-kit-use-spec-kit)

## En las noticias

- [From User Story to Pull Request: Harness Engineering with GitHub Copilot](https://medium.com/@dkarthik2912/from-user-story-to-pull-request-harness-engineering-with-github-copilot-2a6cd8c51529) (30 de noviembre de 2026) — Dinesh Kumar muestra cómo los artefactos de Spec Kit apoyan un flujo de ingeniería con Copilot.
- [How to set up GitHub Spec Kit (Windows, macOS and Linux)](https://www.pluginstackai.com/guides/spec-kit-setup/) (27 de noviembre de 2026) — PluginStack explica la instalación y la configuración en las plataformas compatibles.
- [Getting Started with GitHub Spec Kit](https://www.tvaidyan.com/2026/11/25/getting-started-with-github-spec-kit/) (25 de noviembre de 2026) — Tom Vaidyan recorre paso a paso una exportación de pedidos a CSV con Spec Kit.
- [Build Flappy Ghost with Spec Kit, GitHub Copilot and Test-Driven Development](https://cloud-authority.com/build-flappy-ghost-with-spec-kit-github-copilot-and-test-driven-development) (20 de noviembre de 2026) — Siddhesh Prabhugaonkar crea un juego de navegador con Spec Kit y desarrollo guiado por pruebas.
- [Spec Kit now stamps a version on every skill it generates. Here's why that matters](https://dev.to/louis_esterhuizen_8aa8bb8/spec-kit-now-stamps-a-version-on-every-skill-it-generates-heres-why-that-matters-25oe) (17 de noviembre de 2026) — Louis Esterhuizen explica por qué ahora cada skill generada indica su versión de origen.

## Historial de estrellas

<p align="center">
    <a href="https://www.star-history.com/#github/spec-kit&Date">
        <picture>
            <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=github%2Fspec-kit&type=Date&theme=dark"/>
            <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=github%2Fspec-kit&type=Date"/>
            <img src="https://api.star-history.com/svg?repos=github%2Fspec-kit&type=Date" alt="Gráfico del historial de estrellas de Spec Kit"/>
        </picture>
    </a>
</p>

<p align="center">
    <em>Gracias a todas las personas que ayudan a que Spec Kit brille.</em>
</p>

<a id="-support"></a>

## Soporte y contribuciones

[Informa de un error o pide una función](https://github.com/github/spec-kit/issues/new) ·
[Guía de contribución](./CONTRIBUTING.md) · [Código de conducta](./CODE_OF_CONDUCT.md)

<a id="-license"></a>

Spec Kit se publica bajo la [licencia MIT](./LICENSE).
