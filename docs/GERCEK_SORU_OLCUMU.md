# Gerçek soru ölçümü (P1)

Bu belge yol haritasının P1 maddesini, yani ÖSYM 2025 ve 2026 YKS matematik sorularıyla (TYT Temel Matematik + AYT
Matematik, yaklaşık 160 soru) yapılacak ölçümü anlatır: soruların nasıl yazılacağı, ölçümün nasıl koşulacağı, harcamanın
nasıl sınırlandığı ve çıkan her sayının ne anlama geldiği. Kod `harness/p1_items.py` (şema, denetleyici),
`harness/run_p1.py` (koşu) ve `harness/p1_metrics.py` (tanımlar, rapor). Karar kaydı DECISIONS §102; inceleme
kurulunun koşulları (harcama koruması, katmanlı sıra, kalibrasyon, altyapı hataları, anahtar dosyası) §104.

**Depo herkese açık.** Soru metni, şık metni ve cevap anahtarı depoya, `reports/*.md` dosyalarına ya da bir issue'ya
girmez. Sorular depo dışında, özel bir klasörde durur (örnek: `C:\Users\kullanici\p1_ozel\sorular`); anahtarlar ayrı bir
anahtar dosyasında (`C:\Users\kullanici\p1_ozel\anahtar.json`). Koşunun LLM önbelleği de soru metnini içerir; o da aynı
özel klasörde durur (`C:\Users\kullanici\p1_ozel\cache`), harcama dosyası da onun yanında
(`C:\Users\kullanici\p1_ozel\mathverify_spend_ledger.jsonl`). Koşucu depo içindeki bir soru klasörünü, anahtar dosyasını,
önbellek klasörünü ve harcama dosyasını reddeder. Gerçek soru koşusu `--out` olarak depo dışını kullanır
(`C:\Users\kullanici\p1_ozel\raporlar`): sonuç dosyası çıkarılan IR'ları ve anahtara karşı okunmuş kararları taşır. Depo içinde
bir `--out`, git'in `<etiket>_results.json` ya da `_calibration.json`'u izleyeceği bir yerse (ör. `reports/p1/`) koşu
başlamaz; `reports/` kökünde bu iki dosya gitignore'dadır. Depoya girebilen yalnız `<etiket>_report.md` ve
`<etiket>_progress.jsonl`'dur, ikisi de yalnız kimlik ve sayı taşır.

## 1. Ne ölçülür

Her soru için:

1. Soru metni ve beş şık, mevcut gidiş-dönüş çıkarımına (`extract_ir`, en çok iki onarım, iki hakem) verilir. Anahtar
   harfi hatta hiç girmez; anahtar dosyasından yalnız koşucu birleştirir ve yalnız metrik kodu okur.

   **Bu ölçümün yapılandırması tek sağlayıcılıdır.** `anthropic_only` profilinde çıkarıcı ve birinci hakem aynı modeldir
   (Claude Opus 5.5): çıkarıcı kendi çıkarımını da hakemler. Tek bağımsız hakem Claude Fable 5.2'dir ve o da aynı
   şirketin modelidir. "İki aileli gidiş-dönüş" (DECISIONS §96'daki çapraz aile koşusu) burada yoktur; kabul oranı, q ve
   yanlış onay **yalnız bu yapılandırma için** geçerlidir ve rapor başlığı bunu yazar (`roundtrip_same_vendor`).
2. Çıkarım kabul edilirse aynı IR'a karşı beş şıkkın her biri **yalnız cevap** iddiası olarak doğrulanır: çözücü yalnız
   "C" demiş gibi, adımsız (`{"claimed_answer": {"option": "C"}, "steps": []}`). Doğrulayıcı iddiayı IR'ın kendi şıkkından
   doldurur; dolayısıyla şıkkın yanlış okunması da okumanın parçasıdır.
3. Beş kararlık vektör (A..E) anahtara karşı okunur.

L4, L5, L6 kapalıdır: ölçülen, çıkarımın okuma sadakati ve sertifika kapsamıdır, bir çözücünün çözümü değil.

## 2. Öğe şeması

Klasörde her soru için bir JSON dosyası, adı `<id>.json`:

```json
{"id": "2025-ayt-07", "exam": "AYT", "year": 2025, "section": "Matematik", "number": 7,
 "question_tr": "...", "options": {"A": "...", "B": "...", "C": "...", "D": "...", "E": "..."},
 "figure": false, "figure_description": ""}
```

Anahtarlar soru dosyalarında değil, tek bir **anahtar dosyasında** durur (depo dışında; koşucu `--keys` ile okur ve
soruyla yalnız kendi içinde birleştirir):

```json
{"2025-ayt-07": "C", "2025-tyt-01": "A"}
```

| Alan | Kural |
|---|---|
| `id` | 1–64 karakter; harf, rakam, `.`, `_`, `-`. Önerilen biçim `yıl-sınav-numara` (`2026-tyt-14`). Benzersiz. |
| `exam`, `section` | `TYT` ile `Temel Matematik`, `AYT` ile `Matematik`. |
| `year`, `number` | Tamsayı. Numara kitapçıktaki soru numarası (1–80). Aynı sınav, yıl ve numara iki kez olamaz. |
| `question_tr` | Soru kökü, kitapçıktaki gibi (§3). Boş olamaz. |
| `options` | Tam olarak A, B, C, D, E; hepsi dolu, ikisi aynı olamaz. |
| anahtar | Anahtar dosyasında, kimlik → büyük harf A–E. Soru dosyasında `answer_key` alanı **hatadır**. |
| `figure` | `true`/`false`, zorunlu (§3.4). |
| `figure_description` | İsteğe bağlı; yalnız `--with-figure-description` ile hatta girer. |
| `notes` | İsteğe bağlı, hatta girmez. |

Sentetik setin alanları (`problem_ir`, `solution`, `gold_answer`...) gerçek öğede hatadır. Koşucunun birleştirdiği alanın
adı `answer_key`: bu ad `ir.FORBIDDEN_KEYS` içinde, birleşmiş öğe yanlışlıkla IR olarak verilirse doğrulayıcı sızıntı
hatası verir.

Denetleyici (API'siz, soru metni yazmaz; çıktısı bir issue'ya yapıştırılabilir):

```
.venv\Scripts\python.exe -m harness.p1_items C:\Users\kullanici\p1_ozel\sorular --keys C:\Users\kullanici\p1_ozel\anahtar.json
```

Son satırı klasörün parmak izini (ilk 12 hane) yazar; kalibrasyon bu izi kaydeder.

Hata: eksik ya da fazla alan, şık sayısı, soru dosyasında `answer_key`, anahtar dosyasında A–E dışı değer ya da eksik
kimlik, depo içinde klasör ya da anahtar dosyası, yinelenen kimlik ya da dosya adı uyuşmazlığı, aynı sınav ve numara iki
kez, aynı soru ve şıklar iki kez, anahtara benzeyen metin. Anahtar taraması büyük/küçük harf ve Türkçe İ/ı katlanmış
metinde yapılır; soru kökünde ya da şekil açıklamasında "Cevap: 16", "CEVAP ANAHTARI: C", "Doğru cevap ...", sonda tek
başına "(C)"; şıkta bunlara ek olarak ✓ ✔ ★ ← gibi işaretler, "(doğru)", "(cevap)", baştaki ya da sondaki `*` ve
"(C) 16" gibi harf öneki hata sayılır. Küçük harfler değişken sayıldığından aranmaz ("f(a) + f(c)" hata değildir);
"anahtar" sözcüğü sayma sorularında geçtiği için aranmaz. Sentetik setin 85 sorusunda tarama yanlış alarm vermez. Uyarı: aynı soru metni farklı şıklarla, %92 ve üstü benzer iki metin (iki kez yazılmış soru), şekilli
ama açıklamasız soru, 2025/2026 dışı yıl, anahtar dosyasında sorusu olmayan kimlik. Hatalı klasörle ölçüm başlamaz.

## 3. Yazım kuralları

1. **Matematik birebir.** Sayılar, harfler, işaretler kitapçıktaki gibi; sadeleştirme, çözüm ya da yorum yok. Soru kökünün
   tamamı yazılır ("Buna göre, ... kaçtır?" dahil). Öncül listesi (I, II, III) soru kökünün içinde, satır satır.
2. **Gösterim (düz metin, tek tip):**
   - kesir `(a+1)/(b-2)`; pay ya da payda tek terim değilse parantez zorunlu;
   - üs `x^2`, `2^(n+1)`; üs tek sembol değilse parantez;
   - kök `√x`, `√(x+1)`, küp kök `∛(x)`; n. kök `x^(1/n)` değil, kitapçıktaki gibi `ⁿ√(x)` ya da `kök(n, x)`; tek bir
     yazım seçilir ve bütün kümede o kullanılır;
   - mutlak değer `|x-1|`, faktöriyel `n!`, kombinasyon `C(n, r)`, logaritma `log_2(x)`, `ln x`;
   - çarpma `·` ya da `*`; kitapçıkta yan yana yazılan çarpım (`2x`) olduğu gibi;
   - eşitsizlik `≤ ≥ <`, küme `{1, 2, 3}`, aralık `[a, b)`, açı `°`.
   Şıklar aynı kurallarla; yalnız şıkkın kendisi ("A)" öneki yok).
3. **Anahtar yalnız anahtar dosyasında.** Soru metnine, şıklara, şekil açıklamasına ya da dosya adına yazılmaz; şıkta
   işaret yok.
   Anahtar ÖSYM'nin yayımladığı kesin anahtardan alınır; iptal edilen soru kümeye girmez.
4. **Şekle bağlılık.** `figure: true`: soruyu çözmek için gereken bir bilgi (uzunluk, açı, konum, grafik, tablo, sayı doğrusu,
   desen) yalnız şekilde ya da tabloda. Metin her şeyi söylüyor ve şekil yalnız süs ise `false`. Kararsız kalınırsa `true`.
   Tablo metne dökülebiliyorsa yine `true` işaretlenir ve tablo `figure_description`'a yazılır.
5. **Şekil açıklaması** (`figure_description`) yalnız şekilde görüneni söyler ("ABC üçgeni, |AB| = 6, B açısı 90°, D
   noktası [BC] üzerinde, |BD| = 2"); şekilden çıkarılan sonuç ya da cevap yazılmaz. Varsayılan koşu açıklamayı göndermez;
   şekilli sorular o zaman çoğunlukla UNKNOWN ya da ret olur ve bu bir ölçümdür (§6).
6. Dosya UTF-8; Türkçe karakterler olduğu gibi.

## 4. Koşu

Ortam (PowerShell; değerler sahibinin `.env`'inde ya da oturumda; anahtar değerleri hiçbir dosyaya ve çıktıya yazılmaz):

```
$env:MATHVERIFY_FAMILY_PROFILE = "anthropic_only"
$env:MATHVERIFY_ANTHROPIC_MODEL = "claude-opus-5-5"      # çıkarıcı ve 1. hakem
$env:MATHVERIFY_ANTHROPIC_B_MODEL = "claude-fable-5-2"   # 2. hakem
$env:MATHVERIFY_LLM_CACHE_DIR = "C:\Users\kullanici\p1_ozel\cache"
```

Gerekli anahtar: Anthropic (`ANTHROPIC_API_KEY`, `.env`'de). Meta anahtarı yalnız `cross_vendor` profilinde ya da
`--second-family meta` ile gerekir. Modeller DECISIONS §102'deki gibi kalır: Opus 5.5 hem en ucuz izinli çıkarıcı hem
çıkarımın ayarlandığı aile; ikinci hakemi Sonnet 5.5'e indirmek maliyeti biraz düşürür ama ölçülen yapılandırmayı ve
hakemin gücünü değiştirir.

**1. Klasör ve anahtar dosyası** (API yok): §2'deki komut. "SONUÇ: GEÇTİ" görülmeden ücretli koşu başlamaz.

**2. Kalibrasyon** (sınav × şekil gruplarından dönüşümlü 5 soru, tohumlu, **her zaman tek işçi**):

```
.venv\Scripts\python.exe -m harness.run_p1 --items C:\Users\kullanici\p1_ozel\sorular --keys C:\Users\kullanici\p1_ozel\anahtar.json --calibrate 5 --max-cost 4 --budget-total 16 --out C:\Users\kullanici\p1_ozel\raporlar --tag p1_kalib
```

Ekrana ve `p1_kalib_calibration.json`'a şunları yazar: geçerli mi (ve değilse neden), klasörün parmak izi, öğe başı
taze harcama (önbellek yazımı hariç; hamı da yanında), önbellek yazım primi, okunan/yazılan önbellek token'ı, en pahalı
öğe, en büyük çağrı sınırı, bütün küme için iki işçiyle öngörü. **Geçerli kalibrasyon**: planlanan 5 öğenin hepsi
ölçüldü (ölçülen = denenen = planlanan), hiç API hatası yok, hiçbir çağrı sınırını aşmadı, taze harcama > 0, tek işçi.
Bir API hatası kalibrasyonu hemen durdurur ve geçersiz yapar. Okunan önbellek token'ı 0 ise önbellek tutmamıştır: öğe
başı maliyet o zaman önbelleksiz maliyettir (§4.2), öngörü buna göre büyür.

Önbellek ısınması: çıkarıcının sistem istemi (talimat + 42 örnek, ≈ 23 200 token) `cache_control` taşır; ilk çağrı
önbelleğe yazar (≈ $0,12), sonrakiler okur (≈ $0,005). Ayrı bir ısıtma çağrısı yapılmaz (yapılandırılmış çıktıyla
`max_tokens: 0` kabul edilmez); kalibrasyon yazım primini yanıtların `cache_creation_input_tokens`'ından ölçüp öğe başı
maliyetten çıkarır ve öngörüye işçi başına bir yazım olarak ekler.

**3. Ölçüm koşusu** (varsayılan plan: `--sample auto`):

```
.venv\Scripts\python.exe -m harness.run_p1 --items C:\Users\kullanici\p1_ozel\sorular --keys C:\Users\kullanici\p1_ozel\anahtar.json --calibration C:\Users\kullanici\p1_ozel\raporlar\p1_kalib_calibration.json --sample auto --workers 1 --max-cost 16 --budget-total 16 --out C:\Users\kullanici\p1_ozel\raporlar --tag p1 --resume-cache
```

`--sample auto`, harcama dosyasında kalanla (16 − kalibrasyon) sığan en büyük katmanlı örneklemi seçer; bütün küme
sığıyorsa bütün kümeyi. 30 sorudan azı sığıyorsa koşu başlamaz. `--resume-cache` kalibrasyonun önbelleğini sürdürür:
kalibre edilen 5 soru bedava tekrarlanır. `--workers 1` aynı paraya en çok soruyu sığdırır (sonda tutulan pay işçi
sayısıyla büyür, §4.1); `--workers 2` duvar saatini yarıya indirir, ≈ 20 soru az sığar.

İsteğe bağlı bayraklar: `--sample N` (katmanlı sıranın ilk N sorusu), `--second-extraction [--second-family
anthropic|anthropic_b|meta]` (§6.4; maliyeti yaklaşık ikiye katlar, kalibrasyon da aynı bayrakla yapılmalı),
`--with-figure-description`, `--ids`, `--seed` (20261211), `--projection-margin` (1,5), `--max-api-error-rate` (0,2),
`--api-error-min` (3), `--spend-ledger`. Eski `--limit` (dosya adı sırasının ilk N'i) kaldırıldı; verilirse koşu durur.

### 4.1 Harcama koruması

Ücretli koşu (`live` çıkarım, önbellek kipi `replay` değil) önce `harness/preflight.py`'nin denetimlerinden geçer:
`--max-cost` ve `--budget-total` zorunlu; çağrılan her ailenin modeli adıyla verilmiş, fiyatlı, ölçüm listesinde, Haiku
değil; iki hakem farklı model; koşuya ait boş bir önbellek klasörü (ya da `--resume-cache`); etiket kullanılmamış;
`--out` git'in izlemediği bir yer. Sonra üç kat koruma:

1. **Harcama dosyası (koşular arası).** Depo dışında, önbellek klasörünün yanında `mathverify_spend_ledger.jsonl`
   (`--spend-ledger` ile başka yer). Her ücretli koşu başta dosyanın kilidini alır (`.lock`; aynı anda tek koşu; çöken
   koşunun kilidi elle silinir), toplamı okur ve her çağrıdan önce bir **ayırma**, sonra bir **kapanış** satırı ekler
   (fsync). Toplam = kapanan çağrıların ücreti + kapanmamış ayırmalar (çöken koşunun yarım çağrısı sınırıyla sayılır).
   Okunamayan bir satır toplamı bilinmez yapar: koşu başlamaz. Bu koşunun sınırı
   **min(`--max-cost`, `--budget-total` − dosyadaki toplam)**; ≤ 0 ise koşu başlamaz.
2. **Çağrı başına sınır.** Her LLM çağrısı `GuardedClient`'tan geçer. Çağrının **sınırı** (`call_bound_usd`): girdi
   metinlerinin UTF-8 bayt sayısı + 1024 token (`llm_cache/`'deki 114 Anthropic kaydının hepsinde bu, girdi token'ının en
   az iki katı; token/bayt en çok 0,83), hepsi önbellek yazım fiyatıyla (1,25×), artı `max_tokens` kadar çıktı (düşünme
   dahil; API fazlasını üretmez); fiyat istenen model ile sunucu tarafı yedek hedeflerinin (claude-opus-5,
   claude-opus-4-8) en pahalısı; tanınmayan model tablonun en pahalısı. Anthropic isteği `fallbacks: "default"` taşıdığı
   için bir çağrı iki deneme faturalayabilir (reddedilen deneme + yedek model), defter yalnız sonuncuyu görür: sınır iki
   denemeyi kapsar. Bugünkü değerler: çıkarıcı çağrısı ≈ $1,60, Opus hakemi ≈ $0,28, Fable hakemi ≈ $0,44. Çağrı ancak
   **harcanan + uçuştaki çağrıların sınırları + bu çağrının sınırı ≤ sınır** ise yapılır; değilse çağrı yapılmaz,
   koşu durur ve öğe "harcama koruması" diye ölçüm dışı kalır. Yanıt yedek modelden geldiyse görünmeyen ilk deneme
   sınırıyla harcanmış sayılır; çağrı hata verdiyse ve deftere hiçbir şey yazılmadıysa (akış kesilmesi gibi) sınırı
   harcanmış sayılır (faturalanmadığı bilinen hatalar hariç: hız sınırı, yetki, kredi, 4xx). Sınırını aşan bir ücret
   (fiyat tablosu eskimişse) ihlal olarak kaydedilir ve koşuyu durdurur.
3. **Öğe kabulü.** Yeni bir öğe ancak **harcanan + uçuştaki sınırlar + 2 × işçi × şimdiye dek en pahalı öğe ≤ sınır**
   ise başlar (en pahalı öğe kalibrasyonunkiyle başlar).

**Kanıtlanan aşım sınırı.** Her çağrının ücreti kendi sınırını aşmadıkça, bir koşunun defterdeki taze harcaması
koşunun sınırını hiçbir anda aşmaz; işçi sayısı fark etmez. Gerekçe: T = kapanan ücretler + uçuştaki sınırlar olsun.
Ayırma T'yi ancak T + b ≤ sınır iken b kadar artırır; kapanış T'yi c − b ≤ 0 kadar değiştirir. Defter her an T'den
küçük ya da eşittir (uçuştaki bir çağrının deftere yazılmış ücreti, hâlâ ayrılmış sınırından büyük değil). Bir ücret
sınırını aşarsa (c > b) yeni çağrı başlamaz; o anda uçuşta en çok işçi sayısı kadar çağrı vardır (her işçi çağrılarını
sırayla yapar), dolayısıyla **aşım ≤ işçi × en büyük (c − b)**. Aynı şey harcama dosyası için `--budget-total`'e karşı
geçerlidir. Testler (`tests/test_p1.py`) bunu 1, 4 ve 8 işçiyle, ücreti tam sınırı olan ve sınırının iki katı olan
sahte istemcilerle sınar; ayrıca uçtan uca dört işçili bir koşuyu sınırın ortasında durdurur.

**Neyin dışında kalır.** Sınır API'nin bugünkü fiyatlarına ve `max_tokens` davranışına dayanır. Defter
(`llm/anthropic_client.py`) önbellek okumasını 0,1× ile sayar (API Opus 5.5'te 0,05×, Fable 5.2'de 0,025× alır): defter
faturadan büyük ya da eşittir. Defterin yedek denemelerde `usage.iterations`'ı okumadığı bilinen bir açıktır
(DECISIONS §104); koruma bunu ikinci denemeyi sınıra katarak ve yedekten gelen yanıtta ilk denemeyi sınırıyla sayarak
kapatır.

**API hataları.** Bir öğenin çıkarımı API hatasıyla biterse öğe ölçüm dışıdır. Kalibrasyonda tek bir API hatası koşuyu
durdurur. Ölçüm koşusunda en az `--api-error-min` (3) öğe ve denenenlerin en az `--max-api-error-rate`'i (0,2) API
hatasıyla biterse koşu durur ve **geçersiz** işaretlenir; rapor başında "GEÇERSİZ KOŞU" yazar.

### 4.2 Maliyet tahmini ve dayanağı

DECISIONS §102.5'teki "≈ 43 000 karakter (≈ 12 000 token)" yanlıştı. Dayanak `llm_cache/`'deki kayıtlar (Opus 5,
aynı istek biçimi: uyarlanır düşünme, effort `max`, yapılandırılmış çıktı) ve bugünkü istem boyları:

| Kalem | Ölçülen | Kaynak |
|---|---|---|
| Çıkarıcı girdi | medyan 23 523 token (en çok 24 264); sistem istemi 42 972 karakter, ≈ 1,84 karakter/token | 26 `ir_extract` kaydı |
| Çıkarıcı çıktı | medyan 421, p90 563, en çok 632 token (düşünme dahil) | aynı kayıtlar |
| Hakem (Opus) | girdi medyan 1 166, çıktı medyan 301 / p90 380 token | 25 `roundtrip_judge` kaydı |
| Tur sayısı | 1 tur 57, 2 tur 7, 3 tur 3 (ortalama ≈ 1,19) | `reports/arsiv/2026-09-24/f3_results.json` |

Bugünkü fiyatlar (claude-api başvurusu, 3 Kasım 2026): Opus 5.5 $4 / $20, önbellek okuma $0,20; Fable 5.2 $8 / $40,
okuma $0,20 (milyon token başına); önbellek yazımı 1,25×.

Tur başına (önbellek ılık): çıkarıcı ≈ $0,0046 okuma + $0,0012 soru + $0,0084 çıktı ≈ $0,014; Opus hakemi ≈ $0,011;
Fable hakemi ≈ $0,021 (Opus'un token sayılarıyla; Fable her zaman düşünür, belirsiz). Tur ≈ $0,046.

| Senaryo | Soru başı (fatura) | Soru başı (defter) | 160 soru (defter) |
|---|---|---|---|
| düşük: 1 tur, medyan çıktılar | $0,046 | $0,051 | $8,2 |
| orta: 1,19 tur | $0,055 | $0,061 | $9,7 |
| önbellek tutmazsa (orta) | $0,160 | $0,160 | $25,6 |
| yüksek: 1,5 tur, çıkarıcı 3 000, Fable 1 500 çıktı token'ı | $0,219 | $0,226 | $36,1 |

Önbellek yazımı işçi başına bir kez ≈ $0,11 (defter). İnceleyicinin ≈ $0,11 (0,06–0,20) tahmini önbelleksiz
senaryoya denk düşer. Opus 5.5'in effort `max`'ta ne kadar düşündüğü ölçülmedi (eski kayıtlar Opus 5'indi): asıl sayı
kalibrasyondur. 5 soruluk kalibrasyon ortada ≈ $0,4, yüksekte ≈ $1,2 tutar.

**Varsayılan plan.** `--budget-total 16` kalibrasyonu da kapsar. Kalibrasyon geçerliyse ölçüm koşusu `--sample auto`
ile koşar: öngörü (öğe başı × n × 1,5 + işçi × yazım primi) + kabul payı (2 × işçi × en pahalı öğe) + işçi başına bir
çağrı sınırı kalan bütçeye sığıyorsa bütün küme, sığmıyorsa sığan en büyük katmanlı örneklem. Tek işçiyle orta
senaryoda ≈ 148 soru, önbellek tutmazsa ≈ 52, yüksekte ≈ 36 soru sığar; 30'dan azı sığarsa koşu başlamaz ve karar
sahibine kalır. Koşu yine de bütçeye takılırsa durur; sıra katmanlı olduğundan koşulanlar katmanlı bir alt örneklemdir.

### 4.3 Katmanlı sıra

Sorular dosya adı sırasıyla değil, **sınav yılı × sınav (TYT/AYT) × şekil** katmanlarına göre tohumlu bir sırayla
koşulur (`stratified_order`): her katmanın içi tohumla karıştırılır; her adımda payının en gerisinde kalan katman
(k × pay − alınan) sıradaki soruyu verir. Böylece sıranın her öneki katmanlı bir örneklemdir: ilk k soruda her katman
k × payının bir eksiği ile bir fazlası arasındadır. `--sample N` bu sıranın ilk N sorusudur; bütçe ya da hata yüzünden
kesilen koşu da öyle. Rapor her katman için klasördeki, planlanan, ölçülen, ölçüm dışı ve koşmayan soru sayısını yazar.

### 4.4 Ücretsiz kuru koşu

Sentetik 280 öğe gerçek soru gibi okunabilir (soru başına bir öğe, el IR'ı ve çözümler atılır, anahtar doğru çözümün
şıkkından):

```
.venv\Scripts\python.exe -m harness.run_p1 --items evalset\items --extraction hand --include-exemplars --out <depo dışı> --tag kuru_el
.venv\Scripts\python.exe -m harness.run_p1 --items evalset\items --extraction archive --archive reports\arsiv\2026-09-24\f3_results.json --out <depo dışı> --tag kuru_arsiv
```

`hand` el IR'ını kullanır (metrik kodunun ve doğrulayıcının tabanı, okuma ölçümü değil). `archive` bitmiş bir run_f3
koşusunun çıkardığı IR'ları okur. `live` ile `MATHVERIFY_LLM_CACHE=replay` önbelleği yalnız tekrar oynatır; kaydı olmayan
soru "koşmadı" sayılır, hata değil. Kayıt `cache_miss` alanında hangi turun hangi çağrısının kaçtığını ve önbellekteki en
yakın isteğin hangi parçada ayrıldığını yazar (soru metni yazmaz); `max_tokens`'ta kesilen, reddedilen ya da başka modelin
yanıtladığı çağrılar ayrı "uç kayıt" olarak saklanır ve yalnız `replay` onları oynatır (DECISIONS §110).

## 5. Kararlar ve paydalar

Bir öğe şu durumlardan birindedir:

- **ölçüldü**: çıkarım bir sonuç verdi (kabul ya da ret);
- **ölçüm değil**: API hatası (`extraction_api_failure`), kredi/yetki hatası (`llm_fatal`), harcama korumasının reddettiği
  çağrı (`budget_stop`), **doğrulayıcı altyapısı** (`verifier_infrastructure`) ya da düzenek istisnası. Paydaların
  hiçbirinde yok; kimliği ve nedeni listelenir;
- **koşmadı**: kaynakta çıkarım yok (önbellek kaçağı, arşivde kayıt yok);
- **başlamadı**: koşu durdu ya da kabul payı kalmadı; katman tablosunda "planlanan" ile koşulanlar arasındaki fark.

Doğrulayıcı altyapısı: bir şık UNKNOWN kaldı ve o şık doğrulanırken sandbox çalışmadı (`sandbox_unavailable`), bir CAS
çağrısı süre ya da bellek sınırına takıldı (`cas_timeout`, `cas_worker_died`) ya da bir katman istisna attı
(`layer_exception`). Bu, okumanın değil makinenin hatasıdır; soru ölçüm dışı kalır. Rapor bunların sayısını, bayraklarını
ve "sayılsalardı C" değerini (UNKNOWN anahtar kapsanmamış sayılarak) verir. Anahtar şık UNKNOWN kaldığında şıkkın
bayrakları da (çıkarımın `ir_*`/`roundtrip_*` not bayrakları hariç) soru sayısıyla dökülür.

Aralıkların hepsi kesin, iki yanlı %95 Clopper–Pearson (`p1_metrics.clopper_pearson`). Küçük n'de ve 0 ya da n'de doğru
kapsar; normal yaklaşım burada güvenilmez.

## 6. Sayılar ne anlama gelir

1. **Kapsama C** = anahtar şıkkı CORRECT olan soru / ölçülen soru. Reddedilen çıkarım C'ye karşı sayılır (son kullanıcı o
   soruda cevap alamaz); "C | IR kabul" ayrıca verilir. Şekilli/şekilsiz, TYT/AYT, yıl ve görev türüne göre ayrılır.
2. **Okuma sadakati q** = kanıtlı yanlış okuma / IR'ı kabul edilen soru. Kanıtlı yanlış okuma: anahtar şık INCORRECT
   (sertifikanın IR'dan hesapladığı cevap anahtardan farklı) ya da anahtar dışı bir şık CORRECT. İki bileşen ayrı da
   verilir. Tanım kararlar üzerindendir, çünkü her görev türü hesapladığı değeri kanıtta tutmaz (madde 5); kararlar her
   türde aynı anlamı taşır. q bir **alt sınırdır**: bütün şıkları UNKNOWN bırakan yanlış okuma görünmez. Anahtar ya da yazım
   hatası ile okuma hatası bu sayıdan ayrılamaz; listedeki her öğeye elle bakılır.
3. **Çeldiricide yanlış onay** = anahtar dışı CORRECT şık. Alıntılanacak sayı soru düzeyindekidir (en az bir yanlış şık
   CORRECT / IR'ı kabul edilen soru), çünkü bir sorunun dört şıkkı aynı IR'ı paylaşır ve bağımsız değildir; şık düzeyindeki
   oran (payda 4 × kabul) yanında verilir, aralığı iyimserdir. Sentetik taban: el IR'ıyla 85 soruda 0/340 yanlış şık CORRECT
   (11 Aralık 2026'da yeniden ölçüldü); yol haritasındaki 0/1108 (277 öğe) depoda yok, "yol haritası, yeniden ölçülmedi"
   diye alıntılanır. Gerçek soruda bu oran q ile iç içedir: IR yanlış okunduysa yanlış şık CORRECT olabilir.
4. **İki bağımsız çıkarım** (`--second-extraction`). İkinci çıkarım aynı talimatla, az-örneklerin diğer yarısıyla
   (`EXEMPLAR_IDS[1::2]`) ve istenirse başka bir aileyle yapılır. Kanıtlı çelişki: bir şık bir IR'da CORRECT, ötekinde
   INCORRECT. Bu, anahtarsız bir yanlış okuma işaretidir; ürün kararı değil. "İki IR da onaylarsa CORRECT" bir tasarım
   seçeneği olarak C ve yanlış onayla birlikte raporlanır. Maliyeti ayrı satırdadır. `anthropic_only` profilinde
   `--second-family anthropic_b` ile ikinci çıkarımı Fable yapar ama hakemleri yine Opus ve Fable'dır (çıkarıcı kendi
   çıkarımını hakemler); raporun yapılandırma satırı bunu gösterir.
5. **Kanıtta hesaplanan değer alanı**, görev türüne göre: o türün sertifikası IR'dan hesapladığı cevabı kanıtta tutuyor mu
   (`truth`, `target`, `value`...). Tutmayan türlerde (ör. `solve_equation`, `equation_of`) bir okuma hatası yalnız karar
   olarak görünür; incelemede hesaplanan değer okunamaz.
6. **Çıkarım, maliyet, süre**: kabul oranı ve ret nedenleri (`roundtrip_failed`, `validation_failed`, `extraction_failed`),
   tur dağılımı, defterden öğe başı taze harcama (birinci ve ikinci çıkarım ayrı), çıkarım ve beş şıkkın doğrulanma süresi.

## 7. Hangi sonuç öncelikleri değiştirir

- **C düşükse** (özellikle şekilsiz sorularda, ret az ve UNKNOWN çoksa): önce kapsam genişler. Görev türü tablosu hangi
  sertifikanın eksik olduğunu söyler; reddedilen çıkarım çoksa sorun çıkarımdadır, UNKNOWN çoksa sertifikadadır.
- **q yüksekse**: önce çıkarım sadakati. Kapsamı genişletmek yanlış okunan IR'ı daha çok onaylatır; yanlış onayın asıl
  kaynağı gerçek soruda okuma olur. İkinci çıkarımın çelişki oranı burada ikinci kanıttır.
- **Soru düzeyinde yanlış onay > 0**: listedeki her öğe elle incelenir (anahtar, yazım, okuma, sertifika); sertifika
  hatasıysa ürün kararı durur.
- **Şekilli sorularda C çok düşük, şekilsizde değil**: şekil desteği ayrı bir iştir; kapsam rakamı şekilsiz sorularla
  söylenir.

## 8. Bilinen sınırlar

- q alt sınırdır (§6.2); UNKNOWN'a düşen yanlış okuma sayılmaz.
- Şıklar bağımsız değil; şık düzeyindeki aralıklar iyimser.
- Ölçek: 160 soruda 0 yanlış onay, soru düzeyinde en iyi durumda yaklaşık %2,3 üst sınır verir.
- Çıkarım modeli ve az-örnekler sentetik setle ayarlandı; gerçek soru bunun dışındadır, ölçülen tam da budur.
- Sınav kitapçığı çevirisi elle yapılır; yazım hatası okuma hatası gibi görünür. Listelenen öğeler kaynakla karşılaştırılır.
- Yapılandırma tek sağlayıcılı (§1): çıkarıcı birinci hakemdir, ikinci hakem aynı şirketin modelidir. Sonuçlar çapraz
  aile gidiş-dönüşüne genellenmez.
- Bütçe bütün kümeye yetmezse örneklem katmanlıdır ama küçük katmanlar (ör. şekilli AYT) birkaç soruyla temsil edilir;
  katman tablosu bunu gösterir.
