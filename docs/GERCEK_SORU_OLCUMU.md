# Gerçek soru ölçümü (P1)

Bu belge yol haritasının P1 maddesini, yani ÖSYM 2025 ve 2026 YKS matematik sorularıyla (TYT Temel Matematik + AYT
Matematik, yaklaşık 160 soru) yapılacak ölçümü anlatır: soruların nasıl yazılacağı, ölçümün nasıl koşulacağı, harcamanın
nasıl sınırlandığı ve çıkan her sayının ne anlama geldiği. Kod `harness/p1_items.py` (şema, denetleyici),
`harness/run_p1.py` (koşu) ve `harness/p1_metrics.py` (tanımlar, rapor). Karar kaydı DECISIONS §102.

**Depo herkese açık.** Soru metni, şık metni ve cevap anahtarı depoya, `reports/*.md` dosyalarına ya da bir issue'ya
girmez. Sorular depo dışında, özel bir klasörde durur (örnek: `C:\Users\kullanici\p1_ozel\sorular`). Koşunun LLM önbelleği
de soru metnini içerir; o da aynı özel klasörde durur (`C:\Users\kullanici\p1_ozel\cache`). Koşucu, depo içindeki bir soru
klasörünü ve depo içindeki bir önbellek klasörünü reddeder. `reports/<etiket>_results.json` ve `_calibration.json`
gitignore'dadır (çıkarılan IR'lar ve anahtar harfleri onlarda); `reports/arsiv/` altına kopyalanmaz. Depoya girebilen
yalnız `<etiket>_report.md` ve `<etiket>_progress.jsonl`'dur, ikisi de yalnız kimlik ve sayı taşır.

## 1. Ne ölçülür

Her soru için:

1. Soru metni ve beş şık, mevcut iki aileli gidiş-dönüş çıkarımına (`extract_ir`, en çok iki onarım) verilir. Anahtar
   harfi hatta hiç girmez; yalnız koşucu tutar ve yalnız metrik kodu okur.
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
 "answer_key": "C", "figure": false, "figure_description": ""}
```

| Alan | Kural |
|---|---|
| `id` | 1–64 karakter; harf, rakam, `.`, `_`, `-`. Önerilen biçim `yıl-sınav-numara` (`2026-tyt-14`). Benzersiz. |
| `exam`, `section` | `TYT` ile `Temel Matematik`, `AYT` ile `Matematik`. |
| `year`, `number` | Tamsayı. Numara kitapçıktaki soru numarası (1–80). Aynı sınav, yıl ve numara iki kez olamaz. |
| `question_tr` | Soru kökü, kitapçıktaki gibi (§3). Boş olamaz. |
| `options` | Tam olarak A, B, C, D, E; hepsi dolu, ikisi aynı olamaz. |
| `answer_key` | Büyük harf, A–E. Yalnız bu alanda. |
| `figure` | `true`/`false`, zorunlu (§3.4). |
| `figure_description` | İsteğe bağlı; yalnız `--with-figure-description` ile hatta girer. |
| `notes` | İsteğe bağlı, hatta girmez. |

Sentetik setin alanları (`problem_ir`, `solution`, `gold_answer`...) gerçek öğede hatadır. Anahtar alanının adı
bilerek `answer_key`: bu ad `ir.FORBIDDEN_KEYS` içinde, öğe yanlışlıkla IR olarak verilirse doğrulayıcı sızıntı hatası verir.

Denetleyici (API'siz, soru metni yazmaz; çıktısı bir issue'ya yapıştırılabilir):

```
.venv\Scripts\python.exe -m harness.p1_items C:\Users\kullanici\p1_ozel\sorular
```

Hata: eksik ya da fazla alan, şık sayısı, A–E dışı anahtar, yinelenen kimlik ya da dosya adı uyuşmazlığı, aynı sınav ve
numara iki kez, aynı soru ve şıklar iki kez, soru metninde ya da şekil açıklamasında anahtar ("Cevap: C"), şıkta işaret
(✓, "(doğru)"), depo içinde klasör. Uyarı: aynı soru metni farklı şıklarla, %92 ve üstü benzer iki metin (iki kez yazılmış
soru), şekilli ama açıklamasız soru, 2025/2026 dışı yıl. Hatalı klasörle ölçüm başlamaz.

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
3. **Anahtar yalnız `answer_key`'de.** Soru metnine, şıklara, şekil açıklamasına ya da dosya adına yazılmaz; şıkta işaret yok.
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
`--second-family meta` ile gerekir.

**Kalibrasyon** (sınav × şekil gruplarından dönüşümlü 5 soru, tohumlu):

```
.venv\Scripts\python.exe -m harness.run_p1 --items C:\Users\kullanici\p1_ozel\sorular --calibrate 5 --max-cost 3 --tag p1_kalib
```

Ekrana ve `reports/p1_kalib_calibration.json`'a ölçülen öğe başı taze harcamayı (defterden), en pahalı öğeyi ve bütün
küme için öngörüyü (öğe sayısı × öğe başı × 1,5) yazar.

**Tam koşu** (kalibrasyonun önbelleğini sürdürür; kalibre edilen 5 soru bedava tekrarlanır):

```
.venv\Scripts\python.exe -m harness.run_p1 --items C:\Users\kullanici\p1_ozel\sorular --calibration reports\p1_kalib_calibration.json --max-cost <öngörü + pay> --tag p1 --resume-cache
```

İsteğe bağlı bayraklar: `--second-extraction [--second-family anthropic|anthropic_b|meta]` (§6.4; maliyeti yaklaşık
ikiye katlar, kalibrasyon da aynı bayrakla yapılmalı), `--with-figure-description`, `--ids`, `--limit`, `--workers` (4).

### 4.1 Harcama koruması

- Ücretli koşu (`live` çıkarım, önbellek kipi `replay` değil) `harness/preflight.py`'nin denetimlerinden geçer:
  `--max-cost` zorunlu; çağrılan her ailenin modeli adıyla verilmiş, fiyatlı, ölçüm listesinde, Haiku değil; iki hakem
  farklı model; koşuya ait boş bir önbellek klasörü (ya da `--resume-cache`); etiket kullanılmamış.
- Kalibrasyon dışındaki ücretli koşu `--calibration` ister. Kalibrasyonun yapılandırması (profil, modeller, ikinci çıkarım,
  şekil açıklaması) bu koşununkiyle aynı değilse, kalibrasyon hiç taze harcama ölçmemişse ya da öngörü `--max-cost`'u
  aşıyorsa koşu ilk çağrıdan önce durur.
- Koşu sırasında süreç defteri (önbellekten gelmeyen her çağrı) sınıra varınca yeni öğe başlamaz; kredi ya da yetki hatası
  koşuyu durdurur. Rapor bunu yazar.
- Öğe başı maliyet, öğenin kendi iş parçacığındaki çağrılardan okunur (`SpendLedger.scope`); paralel işçiler birbirinin
  harcamasını öğeye yazmaz.

### 4.2 Ücretsiz kuru koşu

Sentetik 280 öğe gerçek soru gibi okunabilir (soru başına bir öğe, el IR'ı ve çözümler atılır, anahtar doğru çözümün
şıkkından):

```
.venv\Scripts\python.exe -m harness.run_p1 --items evalset\items --extraction hand --include-exemplars --out <depo dışı> --tag kuru_el
.venv\Scripts\python.exe -m harness.run_p1 --items evalset\items --extraction archive --archive reports\arsiv\2026-09-24\f3_results.json --out <depo dışı> --tag kuru_arsiv
```

`hand` el IR'ını kullanır (metrik kodunun ve doğrulayıcının tabanı, okuma ölçümü değil). `archive` bitmiş bir run_f3
koşusunun çıkardığı IR'ları okur. `live` ile `MATHVERIFY_LLM_CACHE=replay` önbelleği yalnız tekrar oynatır; kaydı olmayan
soru "koşmadı" sayılır, hata değil.

## 5. Kararlar ve paydalar

Bir öğe üç durumdan birindedir:

- **ölçüldü**: çıkarım bir sonuç verdi (kabul ya da ret);
- **ölçüm değil**: API hatası (`llm_error`), kredi/yetki hatası ya da düzenek istisnası. Paydaların hiçbirinde yok; kimliği
  ve nedeni listelenir;
- **koşmadı**: kaynakta çıkarım yok (önbellek kaçağı, arşivde kayıt yok) ya da koşu durdu.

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
