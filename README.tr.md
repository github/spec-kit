<div align="center">
    <img src="https://raw.githubusercontent.com/github/spec-kit/main/media/logo_large.webp" alt="Spec Kit logosu" width="200" height="200"/>
    <h1>🌱 Spec Kit</h1>
    <h3><em>Kodlama ajanınızla spesifikasyona (gereksinime) dayalı yazılım geliştirin, hataları düzeltin ya da fikirleri değerlendirin.</em></h3>
</div>

<p align="center">
    <a href="https://github.com/github/spec-kit/releases/latest"><img src="https://img.shields.io/github/v/release/github/spec-kit" alt="Son sürüm"/></a>
    <a href="https://github.com/github/spec-kit/stargazers"><img src="https://img.shields.io/github/stars/github/spec-kit?style=social" alt="GitHub yıldızları"/></a>
    <a href="https://github.com/github/spec-kit/blob/main/LICENSE"><img src="https://img.shields.io/github/license/github/spec-kit" alt="Lisans"/></a>
    <a href="https://github.github.io/spec-kit/"><img src="https://img.shields.io/badge/docs-GitHub_Pages-blue" alt="Dokümantasyon"/></a>
</p>

<p align="center">
    <a href="./README.md">English</a> ·
    <a href="./README.zh-CN.md">简体中文</a> ·
    <a href="./README.ja.md">日本語</a> ·
    <a href="./README.ko.md">한국어</a> ·
    <strong>Türkçe</strong>
</p>

Spec Kit, yapay zeka kodlama ajanlarına yapılandırılmış süreçler, yeniden
kullanılabilir şablonlar ve belgelenmiş sonuçlar sunan açık kaynaklı bir araç
setidir. Hazır bir süreçle başlayın, onu ihtiyacınıza göre uyarlayın ya da kendi
sürecinizi kullanın.

> **Çeviri notu:** “Spesifikasyon” (specification) sözcüğü Türkçede doğru
> anlaşılmayabileceği için parantez içinde daha anlaşılır bir ifade olan
> “gereksinim” kullanılmıştır.

## Sürecinizi seçin

| Neye ihtiyacınız var | Süreç | Sonuç |
| --- | --- | --- |
| Bir özellik ya da uygulama geliştirmek | [Spesifikasyon (Gereksinim) Odaklı Geliştirme](#spesifikasyon-gereksinim-odaklı-geliştirme) (Spec-Driven Development, SDD) | Planlama, uygulama ve yakınsama boyunca izlenen bir spesifikasyon (gereksinim) |
| Hatalı davranışın nedenini belirleyip düzeltmek | [Hata düzeltme](#hata-düzeltme) | Hatanın nedenine ilişkin bir değerlendirme, kapsamı belirlenmiş bir düzeltme ve belgelenmiş doğrulama |
| Bir fikrin yatırıma değip değmediğine karar vermek | [Fikir değerlendirme](#fikir-değerlendirme) | Kanıta dayalı bir karar: devam et, netleştir ya da dur |
| Farklı bir süreci benimsemek ya da oluşturmak | [Kendi süreciniz](#yetenekler) | Yeniden kullanılabilir yapı taşlarından uyarlanmış ya da kurulmuş bir süreç |

Bunlar birbirinden bağımsız başlangıç noktalarıdır, zorunlu aşamalar değildir.
SDD çekirdekle birlikte gelir; hata düzeltme ve değerlendirme, ihtiyaç
duyduğunuzda kurduğunuz paketlenmiş eklentilerdir. Aşağıdaki yapı taşları da
başka süreçleri benimsemenizi ya da oluşturmanızı sağlar.

## Yetenekler

Spec Kit, kullanıma hazır süreçlerin yanı sıra birleştirilebilir mekanizmalar
sunar:

| Yetenek | Spec Kit mekanizması |
| --- | --- |
| Kodlama ajanlarına bağlanmak ya da aralarında geçiş yapmak | [Entegrasyon](https://github.github.io/spec-kit/integrations/index.html) |
| Bir komut, kalite kontrol noktası (quality gate) ya da eksiksiz bir süreç eklemek | [Eklenti](https://github.github.io/spec-kit/extensions/overview.html) |
| Bir süreci harici bir araç ya da hizmete bağlamak | [Eklenti](https://github.github.io/spec-kit/extensions/overview.html) |
| Kodlama ajanının yaşam döngüsü olaylarına tepki vermek | [Eklenti çalışma zamanı olayı](https://github.github.io/spec-kit/extensions/api.html#extension-runtime-events) |
| Spec Kit komutlarından önce ya da sonra eklenti komutları çalıştırmak | [Eklenti hook'u](https://github.github.io/spec-kit/extensions/api.html#hook-configuration) |
| Şablonları, komutları, terminolojiyi ya da metodolojiyi uyarlamak | [Preset](https://github.github.io/spec-kit/presets/overview.html) |
| Kurumsal ya da yasal standartları zorunlu kılmak | [Preset](https://github.github.io/spec-kit/presets/overview.html) |
| Bir şablonun projeye özel sürümünü kullanmak | [Projeye özel şablon (override)](https://github.github.io/spec-kit/how-to/customization.html#project-local-overrides-and-resolution) |
| İstemleri, komutları, kontrol ve onay adımlarını ve kabuk görevlerini otomatikleştirmek | [İş akışı](https://github.github.io/spec-kit/workflows/overview.html) |
| Kurulu bir iş akışını fork etmeden değiştirmek | [İş akışı katmanı (overlay)](https://github.github.io/spec-kit/workflows/overlays.html) |
| İş akışlarına yeniden kullanılabilir, çalıştırılabilir davranış eklemek | [İş akışı adımı](https://github.github.io/spec-kit/workflow-steps/developing.html#custom-step-packages) |
| Bir rol ya da ekip için özenle seçilmiş bir kurulumu yüklemek | [Paket (bundle)](https://github.github.io/spec-kit/bundles/overview.html) |
| Topluluk bileşenlerini keşfetmek | [Katalog](https://github.github.io/spec-kit/overview/catalogs.html) |
| Onaylı bileşenlerden oluşan özel bir katalog barındırmak | [Katalog](https://github.github.io/spec-kit/overview/catalogs.html) |
| Özel kataloglara ve bileşen indirmelerine erişmek | [Kimlik doğrulama](https://github.github.io/spec-kit/reference/authentication.html) |
| Çevrimdışı ya da bir güvenlik duvarının arkasında çalışmak | [Yerel kaynaklar ve kendi barındırdığınız kataloglar](https://github.github.io/spec-kit/install/air-gapped.html) |
| Bir komutu, şablonu ya da betiği hangi katmanın sağladığını incelemek | [Geliştirme varlıkları envanteri (artifact inventory)](https://github.github.io/spec-kit/overview/artifacts.html) |

Etkin kataloglarda `specify extension search`, `specify preset search`,
`specify workflow search` ve `specify bundle search` gibi komutlarla arama
yapabilirsiniz. Spec Kit topluluk kataloglarıyla birlikte gelir; kurumlar da
kendi seçtikleri kaynakları ekleyebilir. Katalogda listelenmek bir denetim ya da
onay anlamına gelmez; bu yüzden topluluk kaynak kodunu kurmadan ya da
çalıştırmadan önce inceleyin.

<a id="-get-started"></a>
<a id="-prerequisites"></a>

## Başlarken

Linux, macOS ya da Windows üzerinde Python 3.11+,
[uv](https://github.github.io/spec-kit/install/uv.html) ve desteklenen bir
yapay zeka kodlama ajanına ihtiyacınız var.

Spec Kit'i kurmak ve bir proje oluşturmak için terminalinizde şu komutları
çalıştırın. Bu örnek GitHub Copilot kullanır.

```bash
uv tool install specify-cli
specify init my-project --integration copilot
cd my-project
```

<a id="-supported-ai-coding-agent-integrations"></a>

Specify CLI aracını kurup projenizi oluşturduktan sonra kodlama ajanınızı proje
klasöründe başlatın, ardından aşağıdan bir süreç seçin.

Diğer kurulumlar için:

- Belirli bir sürüme sabitlenmiş kurulumlar, diğer kurulum yöntemleri, CI ve sorun giderme için [Kurulum](https://github.github.io/spec-kit/installation.html).
- Mevcut kodunuzla başlamak için [Mevcut projeler](https://github.github.io/spec-kit/how-to/existing-projects.html).
- Entegrasyon anahtarları ve [komut çağırma biçimi](https://github.github.io/spec-kit/integrations/cli.html#command-invocation) için [Diğer ajanlar](https://github.github.io/spec-kit/integrations/index.html).
- Mevcut bir kurulumu güncellemek için [Yükseltme](https://github.github.io/spec-kit/upgrade.html).

<a id="-what-is-spec-driven-development"></a>
<a id="sdd-quickstart"></a>

## Spesifikasyon (Gereksinim) Odaklı Geliştirme

Neyi ve neden geliştireceğinizi tanımlayın, ardından spesifikasyonu (gereksinimi) bir
plana, görevlere ve çalışan koda dönüştürün.

En sade akış aşağıda gösteriliyor. Proje ilkelerini (constitution) her proje için bir
kez oluşturun, kalan adımları her özellik için tekrarlayın. Bu ajan becerilerini
(skill) terminalinizde değil, ajanınızın sohbet penceresinde, birer birer
çalıştırın ve devam etmeden önce her sonucu gözden geçirin.

Bu örnek, GitHub Copilot'un varsayılan skill sözdizimini kullanır. Başka bir
ajan için [ilgili ajanın desteklediği komut çağırma biçimini](https://github.github.io/spec-kit/integrations/cli.html#command-invocation) kullanın.

```text
/speckit-constitution Create principles focused on code quality, testing, and maintainability.
/speckit-specify Build a photo organizer with albums grouped by date and a tile preview of each album.
/speckit-plan Use Vite with vanilla JavaScript. Keep images local and store metadata in SQLite.
/speckit-tasks
/speckit-implement
/speckit-converge
```

Sonuç `Converged` olana kadar `/speckit-implement` ve `/speckit-converge`
komutlarını tekrarlayın. Netleştirme, kontrol listeleri ve tutarlılık analizi için SDD
adım adım rehberine bakın.

[SDD adım adım rehberi](https://github.github.io/spec-kit/quickstart.html) ·
[Komut başvurusu](https://github.github.io/spec-kit/reference/agentic-sdd.html)

<a id="-bug-fixing-with-spec-kit"></a>
<a id="bug-fix-quickstart"></a>

## Hata düzeltme

Nedeni değerlendirin, hatayı düzeltin ve asıl belirtinin ortadan kalktığını
doğrulayın. Önce bir SDD özellik iş akışı yürütmeniz gerekmez.

Hata düzeltme eklentisini terminalinizde, proje klasöründeyken kurun:

```bash
specify extension add bug
```

Bu skill'leri terminalinizde değil, ajanınızın sohbet penceresinde, birer birer
çalıştırın ve devam etmeden önce her sonucu gözden geçirin.

Bu örnek, GitHub Copilot'un varsayılan skill sözdizimini kullanır. Başka bir
ajan için [ilgili ajanın desteklediği komut çağırma biçimini](https://github.github.io/spec-kit/integrations/cli.html#command-invocation) kullanın.

```text
/speckit-bug-assess "Submitting an empty password crashes the login form." slug=login-crash
/speckit-bug-fix slug=login-crash
/speckit-bug-test slug=login-crash
```

`.specify/bugs/login-crash/` içindeki raporları gözden geçirin. Nihai karar
`verified`, `partial` ya da `failed` olur; düzeltmenin başarılı olduğunu yalnızca
`verified` doğrular.

[Hata düzeltme rehberi](https://github.github.io/spec-kit/guides/bugfix.html) ·
[Komut başvurusu](https://github.github.io/spec-kit/reference/agentic-bugfix.html)

<a id="-assessing-ideas-with-spec-kit"></a>
<a id="idea-assessment-quickstart"></a>

## Fikir değerlendirme

Bir fikrin peşinden gitmeye değip değmediğine karar vermek için kanıt toplayın.
Kaynak kod ya da bir SDD özellik iş akışı gerekmez.

Değerlendirme eklentisini terminalinizde, proje klasöründeyken kurun:

```bash
specify extension add assess
```

Bu skill'leri terminalinizde değil, ajanınızın sohbet penceresinde, birer birer
çalıştırın ve devam etmeden önce her sonucu gözden geçirin.

Bu örnek, GitHub Copilot'un varsayılan skill sözdizimini kullanır. Başka bir
ajan için [ilgili ajanın desteklediği komut çağırma biçimini](https://github.github.io/spec-kit/integrations/cli.html#command-invocation) kullanın.

```text
/speckit-assess-intake "Let users work offline and sync when they reconnect." slug=offline-mode
/speckit-assess-research slug=offline-mode
/speckit-assess-define slug=offline-mode
/speckit-assess-shape slug=offline-mode
/speckit-assess-decide slug=offline-mode
```

`.specify/assessments/offline-mode/` içindeki değerlendirme belgelerini ve nihai kararı gözden
geçirin: `go`, `needs-clarification` ya da `kill`. Belirsizlikleri, aşamaları
baştan çalıştırmak yerine mevcut Markdown belgelerini doğrudan ya da ajanınızla
düzenleyerek giderin. `go` kararı alan bir yazılım fikrini geliştirmeye karar
verirseniz, gerekiyorsa proje ilkelerini (constitution) oluşturun, ardından `decision.md`
içindeki aktarım özetini `/speckit-specify` komutuna verin. Gerekçesi belgelenmiş
bir şekilde durmak da faydalı bir sonuçtur.

[Değerlendirme rehberi](https://github.github.io/spec-kit/guides/assessment.html) ·
[Komut başvurusu](https://github.github.io/spec-kit/reference/agentic-assessment.html)

<a id="-making-spec-kit-your-own-extensions--presets"></a>
<a id="-bundles-role-based-setups"></a>
<a id="-community"></a>

## Özelleştirin ya da kendi sürecinizi kullanın

Spesifikasyon (Gereksinim) Odaklı Geliştirme, hata düzeltme ya da fikir
değerlendirme süreçlerini ekibinizin standartlarına göre özelleştirin. Ya da bunların hiçbirini
benimsemeden kendi sürecinizi kullanın. Hedefinize uygun olarak
[yukarıdaki yetenekleri](#yetenekler) birleştirin:

- Mevcut bir süreci bir preset ile uyarlayın; örneğin planlarda mevzuat gereklilikleriyle izlenebilir bağlantılar kurulmasını zorunlu kılın. Tek seferlik bir şablon değişikliği için projeye özel şablon (override) kullanın.
- Sürecinizin komutlarını bir eklentiyle ekleyin ve bir entegrasyon aracılığıyla kodlama ajanınızın kullanımına sunun.
- Komutları ve kontrolleri bir iş akışında otomatikleştirin. Kurulu bir iş akışını fork etmeden uyarlamak için katmanları (overlay) kullanın ya da yerleşik türler yetmediğinde özel iş akışı adımları ekleyin.
- Eklentileri, preset'leri, iş akışlarını ve iş akışı adımlarını bir pakette (bundle) toplayarak yeniden kullanılabilir bir kurulumu paylaşın.

İhtiyacınızı karşılayan en küçük değişiklikle başlayın; tüm süreci değiştirmeniz
gerekmez.

[Özelleştirme rehberi](https://github.github.io/spec-kit/how-to/customization.html) ·
[Topluluk bileşenleri ve rehberleri](https://github.github.io/spec-kit/community/overview.html)

<a id="-specify-cli-reference"></a>
<a id="available-slash-commands"></a>
<a id="-learn-more"></a>
<a id="-core-philosophy"></a>
<a id="-development-phases"></a>
<a id="-experimental-goals"></a>
<a id="-does-spec-kit-use-spec-kit"></a>

## Dokümantasyon

- [CLI başvurusu](https://github.github.io/spec-kit/index.html#specify-cli) ve [süreç komutları](https://github.github.io/spec-kit/reference/agentic-sdd.html#command-overview)
- Spec Kit'i proje çalışmalarınıza uygulamak için [nasıl yapılır rehberleri](https://github.github.io/spec-kit/how-to/index.html)
- [SDD felsefesi](https://github.github.io/spec-kit/how-to/sdd.html), [metodolojinin tamamı](./spec-driven.md) ve [mevcut spesifikasyonları (gereksinimleri) güncel tutmak ve geliştirmek](https://github.github.io/spec-kit/how-to/evolving-specs.html)
- [Projenin geçmişi](https://github.github.io/spec-kit/overview/history.html)
- [Spec Kit, Spec Kit'i nasıl kullanıyor](./CONTRIBUTING.md#does-spec-kit-use-spec-kit)

## Basında Spec Kit

- [Open Source Friday: Spec Kit Part 2](https://www.youtube.com/watch?v=8hHCpNVLhmI) (16 Ekim 2026) — Manfred Riem ve Nicole Haugen, Spec Kit 1.0'ı ve genişletilmiş araç setini konuşuyor.
- [Living Specs in SpecKit](https://www.alfredo-perez.dev/blog/2026-10-15-living-specs) (15 Ekim 2026) — Alfredo Perez, bir proje geliştikçe yetenek düzeyindeki spesifikasyonların (gereksinimlerin) nasıl güncel tutulacağını inceliyor.
- [Spec Kit Customization Series](https://jesseliberty.com/2026/10/08/4-solutions-to-spec-kit-issues/) (8–10 Ekim 2026) — Jesse Liberty, test ve yayınlama dahil olmak üzere preset'leri ve eklenti geliştirmeyi adım adım anlatıyor.
- [From Spec-First to Enterprise-Ready: Extending GitHub Spec Kit](https://developer.microsoft.com/blog/from-spec-first-to-enterprise-ready-extending-github-spec-kit/) (7 Ekim 2026) — Apoorv Gupta; preset'ler, eklentiler, paketler, iş akışları ve belirlenmiş politikalarla yönetilen kataloglarla kurumsal özelleştirmeyi açıklıyor.
- [Open Source Friday with Spec Kit](https://www.youtube.com/watch?v=2IArMAhkJcE) (8 Mayıs 2026) — Manfred Riem ile bir tanıtım ve SDD gösterimi.

## Yıldız geçmişi

<p align="center">
    <a href="https://www.star-history.com/#github/spec-kit&Date">
        <picture>
            <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=github%2Fspec-kit&type=Date&theme=dark"/>
            <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=github%2Fspec-kit&type=Date"/>
            <img src="https://api.star-history.com/svg?repos=github%2Fspec-kit&type=Date" alt="Spec Kit yıldız geçmişi grafiği"/>
        </picture>
    </a>
</p>

<p align="center">
    <em>Spec Kit'in parlamasına yardım eden herkese teşekkürler.</em>
</p>

<a id="-support"></a>

## Destek ve katkı

[Hata bildirin ya da özellik isteyin](https://github.com/github/spec-kit/issues/new) ·
[Katkı rehberi](./CONTRIBUTING.md) · [Davranış kuralları](./CODE_OF_CONDUCT.md)

<a id="-license"></a>

Spec Kit [MIT lisanslıdır](./LICENSE).
