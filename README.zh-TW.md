<div align="center">
    <img src="https://raw.githubusercontent.com/github/spec-kit/main/media/logo_large.webp" alt="Spec Kit 標誌" width="200" height="200"/>
    <h1>🌱 Spec Kit</h1>
    <h3><em>與你的程式開發助理一起，依據規格開發、修復錯誤，或評估想法。</em></h3>
</div>

<p align="center">
    <a href="https://github.com/github/spec-kit/releases/latest"><img src="https://img.shields.io/github/v/release/github/spec-kit" alt="最新版本"/></a>
    <a href="https://github.com/github/spec-kit/stargazers"><img src="https://img.shields.io/github/stars/github/spec-kit?style=social" alt="GitHub stars"/></a>
    <a href="https://github.com/github/spec-kit/blob/main/LICENSE"><img src="https://img.shields.io/github/license/github/spec-kit" alt="授權條款"/></a>
    <a href="https://github.github.io/spec-kit/"><img src="https://img.shields.io/badge/docs-GitHub_Pages-blue" alt="文件"/></a>
</p>

<p align="center">
    <a href="./README.md">English</a> ·
    <a href="./README.zh-CN.md">简体中文</a> ·
    <strong>繁體中文</strong> ·
    <a href="./README.ja.md">日本語</a> ·
    <a href="./README.ko.md">한국어</a>
</p>

Spec Kit 是一個開源工具組，為 AI 程式開發助理提供結構化流程、
可重複使用的範本，以及有紀錄可查的成果。你可以從現成的流程開始、
依需求自訂，或導入你自己的流程。

## 選擇你的流程

| 你的需求 | 流程 | 成果 |
| --- | --- | --- |
| 建置功能或應用程式 | [規格驅動開發](#規格驅動開發) | 一份規格貫穿規劃、實作與收斂 |
| 診斷並修復異常行為 | [錯誤修復](#錯誤修復) | 經評估的原因、範圍明確的修復與驗證紀錄 |
| 判斷一個想法是否值得投入 | [想法評估](#想法評估) | 以證據為依據，決定推進、釐清或停止 |
| 採用或建立不同的流程 | [你自己的流程](#功能與機制) | 由可重複使用的基本元件調整或組裝而成的流程 |

這些是彼此獨立的切入點，不是必須依序走完的階段。SDD 內建於核心；
錯誤修復與想法評估是隨附的擴充功能，需要時再安裝；下方的
基本元件則讓你採用或建立其他流程。

## 功能與機制

Spec Kit 結合了可直接使用的流程與可組合的機制：

| 功能 | Spec Kit 機制 |
| --- | --- |
| 連接或切換程式開發助理 | [整合](https://github.github.io/spec-kit/integrations/index.html) |
| 新增指令、品質關卡或完整流程 | [擴充功能](https://github.github.io/spec-kit/extensions/overview.html) |
| 將流程連接到外部工具或服務 | [擴充功能](https://github.github.io/spec-kit/extensions/overview.html) |
| 回應程式開發助理的生命週期事件 | [擴充功能執行階段事件](https://github.github.io/spec-kit/extensions/api.html#extension-runtime-events) |
| 在 Spec Kit 指令之前或之後執行擴充功能指令 | [擴充功能掛鉤](https://github.github.io/spec-kit/extensions/api.html#hook-configuration) |
| 調整範本、指令、用語或方法論 | [預設組](https://github.github.io/spec-kit/presets/overview.html) |
| 落實組織或法規標準 | [預設組](https://github.github.io/spec-kit/presets/overview.html) |
| 為單一專案覆寫範本 | [專案本機覆寫](https://github.github.io/spec-kit/how-to/customization.html#project-local-overrides-and-resolution) |
| 自動化提示、指令、關卡與 Shell 工作 | [工作流程](https://github.github.io/spec-kit/workflows/overview.html) |
| 不需 fork 即可修改已安裝的工作流程 | [工作流程覆疊](https://github.github.io/spec-kit/workflows/overlays.html) |
| 為工作流程新增可重複使用的可執行行為 | [工作流程步驟](https://github.github.io/spec-kit/workflow-steps/developing.html#custom-step-packages) |
| 安裝為特定角色或團隊精選的設定 | [套裝組合](https://github.github.io/spec-kit/bundles/overview.html) |
| 探索社群元件 | [目錄](https://github.github.io/spec-kit/overview/catalogs.html) |
| 架設經核准元件的私人目錄 | [目錄](https://github.github.io/spec-kit/overview/catalogs.html) |
| 存取私人目錄與元件下載 | [身分驗證](https://github.github.io/spec-kit/reference/authentication.html) |
| 離線工作或位於防火牆後方 | [本機來源與自架目錄](https://github.github.io/spec-kit/install/air-gapped.html) |
| 檢視指令、範本或指令碼由哪一層提供 | [產出項目清單](https://github.github.io/spec-kit/overview/artifacts.html) |

使用 `specify extension search`、`specify preset search`、
`specify workflow search`、`specify bundle search` 等指令搜尋
目前啟用的目錄。Spec Kit 內含社群目錄，組織也可以加入自己
精選的來源。目錄上架並不代表經過稽核或背書，安裝或執行
社群程式碼前請先自行檢閱。

<a id="-get-started"></a>
<a id="-prerequisites"></a>

## 開始使用

你需要在 Linux、macOS 或 Windows 上準備 Python 3.11+、
[uv](https://github.github.io/spec-kit/install/uv.html)，以及一個
受支援的 AI 程式開發助理。Windows 預設使用的 PowerShell 指令碼需要
[PowerShell 7+](https://github.github.io/spec-kit/installation.html#installing-powershell-7-or-later)。

在終端機執行以下指令，安裝 Spec Kit 並建立專案。
此範例使用 GitHub Copilot。

```bash
uv tool install specify-cli
specify init my-project --integration copilot
cd my-project
```

<a id="-supported-ai-coding-agent-integrations"></a>

安裝 Specify CLI 並建立專案後，在專案目錄中啟動你的
程式開發助理，然後選擇下方的流程。

其他設定方式：

- [安裝](https://github.github.io/spec-kit/installation.html)：固定版本、其他安裝方式、CI 與疑難排解。
- [現有專案](https://github.github.io/spec-kit/how-to/existing-projects.html)：從你已有的程式碼開始。
- [其他助理](https://github.github.io/spec-kit/integrations/index.html)：整合金鑰與[呼叫語法](https://github.github.io/spec-kit/integrations/cli.html#command-invocation)。
- [升級](https://github.github.io/spec-kit/upgrade.html)：更新現有的安裝。

<a id="-what-is-spec-driven-development"></a>
<a id="sdd-quickstart"></a>

## 規格驅動開發

先定義要建置什麼、為什麼建置，再將規格轉化為計畫、工作項目
與可運作的程式碼。

下方是最小流程。每個專案建立一次憲章（constitution），
其餘步驟則為每個功能重複執行。這些技能要在助理的對話中執行，
不要在終端機執行；一次執行一個，檢視每一步的結果後再繼續。

此範例使用 GitHub Copilot 預設的技能語法。若使用其他助理，
請改用其[對應的呼叫語法](https://github.github.io/spec-kit/integrations/cli.html#command-invocation)。

```text
/speckit-constitution 建立聚焦於程式碼品質、測試與可維護性的原則。
/speckit-specify 建置一個照片整理工具，相簿依日期分組，每本相簿顯示磚塊式預覽。
/speckit-plan 使用 Vite 與原生 JavaScript。圖片保存在本機，中繼資料存入 SQLite。
/speckit-tasks
/speckit-implement
/speckit-converge
```

重複執行 implement 與 converge，直到收斂檢查回報 `Converged`。
如需釐清、檢查清單與一致性分析，請參閱 SDD 導覽。

[SDD 導覽](https://github.github.io/spec-kit/quickstart.html) ·
[指令參考](https://github.github.io/spec-kit/reference/agentic-sdd.html)

<a id="-bug-fixing-with-spec-kit"></a>
<a id="bug-fix-quickstart"></a>

## 錯誤修復

評估原因、修復錯誤，並驗證原始症狀已消失。
不需先走 SDD 功能流程。

在專案目錄的終端機中安裝錯誤修復擴充功能：

```bash
specify extension add bug
```

在助理的對話中執行這些技能，不要在終端機執行；一次執行一個，
檢視每一步的結果後再繼續。

此範例使用 GitHub Copilot 預設的技能語法。若使用其他助理，
請改用其[對應的呼叫語法](https://github.github.io/spec-kit/integrations/cli.html#command-invocation)。

```text
/speckit-bug-assess "送出空白密碼會讓登入表單當掉。" slug=login-crash
/speckit-bug-fix slug=login-crash
/speckit-bug-test slug=login-crash
```

檢視 `.specify/bugs/login-crash/` 中的報告。最終結論為
`verified`、`partial` 或 `failed`；只有 `verified` 代表修復成功。

[錯誤修復導覽](https://github.github.io/spec-kit/guides/bugfix.html) ·
[指令參考](https://github.github.io/spec-kit/reference/agentic-bugfix.html)

<a id="-assessing-ideas-with-spec-kit"></a>
<a id="idea-assessment-quickstart"></a>

## 想法評估

蒐集證據，判斷一個想法是否值得投入。
不需原始碼，也不需 SDD 功能流程。

在專案目錄的終端機中安裝評估擴充功能：

```bash
specify extension add assess
```

在助理的對話中執行這些技能，不要在終端機執行；一次執行一個，
檢視每一步的結果後再繼續。

此範例使用 GitHub Copilot 預設的技能語法。若使用其他助理，
請改用其[對應的呼叫語法](https://github.github.io/spec-kit/integrations/cli.html#command-invocation)。

```text
/speckit-assess-intake "讓使用者離線工作，重新連線時再同步。" slug=offline-mode
/speckit-assess-research slug=offline-mode
/speckit-assess-define slug=offline-mode
/speckit-assess-shape slug=offline-mode
/speckit-assess-decide slug=offline-mode
```

檢視 `.specify/assessments/offline-mode/` 中的產出項目與最終決定：
`go`、`needs-clarification` 或 `kill`。如有未解問題，直接編輯
現有的 Markdown 產出項目，或請助理協助編輯，不要重跑整個階段。
若決定建置獲得 `go` 的軟體想法，先視需要建立專案憲章，
再將 `decision.md` 的交接摘要傳給 `/speckit-specify`。以有紀錄的
理由停止，同樣是有價值的成果。

[評估導覽](https://github.github.io/spec-kit/guides/assessment.html) ·
[指令參考](https://github.github.io/spec-kit/reference/agentic-assessment.html)

<a id="-making-spec-kit-your-own-extensions--presets"></a>
<a id="-bundles-role-based-setups"></a>
<a id="-community"></a>

## 自訂或導入你自己的流程

依團隊標準自訂規格驅動開發、錯誤修復或想法評估，
或在不採用其中任何一個的情況下導入你自己的流程。
結合[上方的功能](#功能與機制)來達成目標：

- 用預設組調整現有流程，例如要求計畫具備法規追溯性。一次性的範本變更則使用專案本機覆寫。
- 透過擴充功能加入自己的指令，再經由整合提供給程式開發助理，藉此導入你自己的流程。
- 在工作流程中自動化指令與檢查。用覆疊調整已安裝的工作流程而不需 fork，或在內建類型不足時新增自訂工作流程步驟。
- 將擴充功能、預設組、工作流程與工作流程步驟打包成套裝組合，分享可重複使用的設定。

從能滿足需求的最小變更開始；你不需要取代整個流程。

[自訂指南](https://github.github.io/spec-kit/how-to/customization.html) ·
[社群元件與導覽](https://github.github.io/spec-kit/community/overview.html)

<a id="-specify-cli-reference"></a>
<a id="available-slash-commands"></a>
<a id="-learn-more"></a>
<a id="-core-philosophy"></a>
<a id="-development-phases"></a>
<a id="-experimental-goals"></a>
<a id="-does-spec-kit-use-spec-kit"></a>

## 文件

- [CLI 參考](https://github.github.io/spec-kit/index.html#specify-cli)與[流程指令](https://github.github.io/spec-kit/reference/agentic-sdd.html#command-overview)
- [操作指南](https://github.github.io/spec-kit/how-to/index.html)：將 Spec Kit 套用到你的專案工作
- [SDD 理念](https://github.github.io/spec-kit/how-to/sdd.html)、[完整方法論](./spec-driven.md)與[演進現有規格](https://github.github.io/spec-kit/how-to/evolving-specs.html)
- [專案歷史](https://github.github.io/spec-kit/overview/history.html)
- [Spec Kit 如何使用 Spec Kit](./CONTRIBUTING.md#does-spec-kit-use-spec-kit)

## 相關報導

- [From User Story to Pull Request: Harness Engineering with GitHub Copilot](https://medium.com/@dkarthik2912/from-user-story-to-pull-request-harness-engineering-with-github-copilot-2a6cd8c51529)（2026 年 11 月 30 日）— Dinesh Kumar 展示 Spec Kit 產出項目如何支援 Copilot 開發流程。
- [How to set up GitHub Spec Kit (Windows, macOS and Linux)](https://www.pluginstackai.com/guides/spec-kit-setup/)（2026 年 11 月 27 日）— PluginStack 逐步說明各平台的安裝與設定。
- [Getting Started with GitHub Spec Kit](https://www.tvaidyan.com/2026/11/25/getting-started-with-github-spec-kit/)（2026 年 11 月 25 日）— Tom Vaidyan 以訂單 CSV 匯出為例示範 Spec Kit。
- [Build Flappy Ghost with Spec Kit, GitHub Copilot and Test-Driven Development](https://cloud-authority.com/build-flappy-ghost-with-spec-kit-github-copilot-and-test-driven-development)（2026 年 11 月 20 日）— Siddhesh Prabhugaonkar 以 Spec Kit、GitHub Copilot 與測試驅動開發建置瀏覽器遊戲。
- [Spec Kit now stamps a version on every skill it generates. Here's why that matters](https://dev.to/louis_esterhuizen_8aa8bb8/spec-kit-now-stamps-a-version-on-every-skill-it-generates-heres-why-that-matters-25oe)（2026 年 11 月 17 日）— Louis Esterhuizen 說明為產生的技能加入版本來源資訊的意義。

## Star 歷史

<p align="center">
    <a href="https://www.star-history.com/#github/spec-kit&Date">
        <picture>
            <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=github%2Fspec-kit&type=Date&theme=dark"/>
            <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=github%2Fspec-kit&type=Date"/>
            <img src="https://api.star-history.com/svg?repos=github%2Fspec-kit&type=Date" alt="Spec Kit star 歷史圖表"/>
        </picture>
    </a>
</p>

<p align="center">
    <em>感謝每一位讓 Spec Kit 發光發熱的人。</em>
</p>

<a id="-support"></a>

## 支援與貢獻

[回報錯誤或提出功能需求](https://github.com/github/spec-kit/issues/new) ·
[貢獻指南](./CONTRIBUTING.md) · [行為準則](./CODE_OF_CONDUCT.md)

<a id="-license"></a>

Spec Kit 採用 [MIT 授權](./LICENSE)。
