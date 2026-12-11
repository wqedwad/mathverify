# F3/F4 ölçüm planı (10 Aralık 2026; harcama yapılmadı)

Bu belge kredili F3 (soru metninden IR çıkaran LLM'li hat, L4, L5) ve F4 (L6 eleştirmeni ve meta-doğrulama) ölçümlerinin
**ne zaman, neyle, kaç öğeyle, ne kadar harcamayla ve hangi kuralla durdurulacağını** önceden sabitler. Plan koşudan önce
yazıldı ki sonuca bakıp eşik ya da örneklem değiştirilmesin. Koşu sahibinin açık onayı olmadan başlamaz (CLAUDE.md; HANDOFF
§4.4 madde 2). Bağlantılar: HANDOFF K1–K4, DECISIONS §95 (sembol kararı A), `reports/f3_report.md` (18 Eylül, eski).

## 1. Ne ölçülüyor, hangi sayı belirleyici

**Birincil uç nokta: kapsam içi yanlış onay oranı.** Yanlış onay = etiketi olumsuz olan bir çözüme (C: yanlış cevap,
D: doğru cevap + geçersiz adım) CORRECT kararı. "Kapsam içi" = öğenin görev türü ve cevap biçimi `docs/QUALITY.md`'nin
kapsamında; kapsam dışı öğe UNKNOWN vermek zorundadır, CORRECT verirse o da yanlış onay sayılır (kapsamın kendisi de denetlenir).
Doğrulayıcının değeri bu sayıdadır; kapsama ve haksız red ikincil.

İkincil: kapsama (UNKNOWN olmayan oran; A/B/C/D ve TYT/AYT/UNI ayrı), B hücresinde haksız red, D tespiti, IR çıkarım kabulü ve
karar uyumu (çıkarılan IR ile elle IR), UNKNOWN nedenleri, öğe başına maliyet ve süre. F4'te ek olarak: doğru çözümde yanlış
suçlama oranı, sertifikanın iptal ettiği kritik rapor sayısı (V1), D tespitine L6'nın katkısı.

**Neden 280 öğe yetmez.** Olumsuz örnek sayısı belirleyicidir. F3 örneklemi örnek (exemplar) olmayan 238 öğe; bunların
olumsuzları C 84 + D 42 = **126**. Tek yönlü %95 Clopper–Pearson üst sınırı, yanlış onay x / n gözlenince:

| Gözlenen yanlış onay | Üst sınır ≤ %1 için gereken n | 126 olumsuzla üst sınır |
|---|---|---|
| 0 | 299 (1 − 0,05^(1/n) ≤ 0,01; "üç kuralı" 3/n) | %2,35 |
| 1 | 473 | %3,71 |
| 2 | 628 | %4,91 |

Yani 126 olumsuzla en iyi durumda bile söylenebilecek olan "yanlış onay oranı %2,35'ten küçük (%95)"tir. "%1'in altında" demek
için **en az 299 olumsuz** ve sıfır yanlış onay gerekir. Bu sınırlar tek bir dağılım içindir: sentetik C/D ile gerçek çözücü
hataları aynı dağılımdan değildir, ikisi ayrı raporlanır ve **birleştirilip 299'a tamamlanmaz** (§3).

**Düzeltme (10 Aralık 2026, inceleme paneli, ölçüm F1 ve F3).** Yukarıdaki tablo öğeleri bağımsız sayar; değiller:

- *Kümelenme.* Bir sorunun A/B/C/D öğeleri aynı IR'ı (aynı çıkarımı) kullanır; IR'daki bir hata o sorunun bütün
  olumsuzlarını birlikte geçirir. 126 olumsuz 82 ayrı soruya dağılır. **Birincil analiz soru düzeyindedir**: bir soru,
  olumsuzlarından en az biri CORRECT aldıysa "yanlış onaylı" sayılır. Sıfır gözlemde üst sınır 82 soruda **%3,59**.
  Öğe düzeyi oran ikincil olarak verilir.
- *Sızıntı.* Çıkarıcının istemindeki 42 örnek (exemplar) 42 ayrı sorudan gelir ve istem o sorunun metnini elle yazılmış
  IR'ıyla birlikte gösterir. Örnek öğeyi dışarıda bırakmak yetmez: aynı soruyu paylaşan öbür hücreler de sızıntılıdır.
  238 öğenin 99'u (126 olumsuzun 64'ü) böyle. **Sızıntısız örneklem: 139 öğe, 44 soru, 62 olumsuz (42 soruda)**; birincil
  sayı buradan, sızıntılı 99 öğe ayrı satırda. Sıfır gözlemde soru düzeyinde üst sınır 42 soruda **%6,88**.
  `harness/run_f3.py` artık soru metnine göre dışarıda bırakıyor (`exemplar_questions`; testi `tests/test_f3_harness.py`).
- *Sonuç.* Bu setle "%1'in altında" iddiası erişilemez: soru düzeyinde yaklaşık 299 **ayrı soru** gerekir. Bu bir
  **bilinen sınır**dır; F3/F4'ün bu turdaki amacı oran iddiası değil, yanlış onayları bulup sınıflamak ve kaba bir üst
  sınır vermektir.

## 2. Ön koşullar (hepsi sağlanmadan para harcanmaz)

1. **Kod dondurulur**: ölçülen commit'in kimliği raporun başına yazılır; koşu sırasında `src/` değişmez. `check.py --full`
   (Lean'li) o commit'te 24/24.
   **Düzeltme (11 Aralık 2026, aşama 2).** Sahibinin bilgisayarında Lean çalışmadı (WSL açılmıyor, sanallaştırma kapalı);
   sahibinin seçimiyle aşama 2 Lean'siz hızlı `check.py` (12/12) ile koşuldu. Ölçülen yol Lean'i kullanmıyor (`use_l7`
   kapalı). Lean'li `--full` master birleştirmesinden önce şart olarak kalıyor (DECISIONS §98.1).
2. **Model açıkça seçilir ve fiyat tablosunda bulunur.** `MATHVERIFY_ANTHROPIC_MODEL` boşsa istemci `claude-opus-5` kullanır;
   ücretli bir `run_f3` koşusu artık bu durumda hiç başlamaz (`_preflight`: model adı zorunlu, fiyatı tabloda olmalı, Haiku
   reddedilir, `--max-cost` zorunlu, önbellek dizini koşuya özel, aynı etiketin sonuçlarının üzerine yazılmaz).
   Öneri: `claude-opus-5-5` (güncel Opus, $4 / $20 milyon token; Opus 5 $5 / $25). 10 Aralık'a kadar `PRICING` tablosunda
   `claude-opus-5-5` ve `claude-fable-5-2` **yoktu**; `cost_usd` tabloda olmayan model için 0 döndürdüğünden `--max-cost`
   sınırı o modelle **sessizce devre dışı kalırdı**. Bu dalda giderildi (DECISIONS §95 madde 6): üç model (Opus 5.5, Fable 5.2, Sonnet 5.5) tabloya eklendi ve
   tabloda olmayan model artık tablodaki en yüksek fiyatla sayılıyor (sınır erken durur, geç değil). Model değişikliği ölçülen
   şeyi değiştirir; K4 ve 18 Eylül sayılarıyla doğrudan kıyas yapılmaz.
3. **İstem sürümü sabit.** Sembol kararı A (DECISIONS §95 madde 7): çözücü istemi bu turda değişmez. `llm_cache/` istek hash'iyle
   anahtarlı; istem değişirse önbellek geçersizleşir ve yeniden ücretlenir. Her donmuş commit kendi
   `MATHVERIFY_LLM_CACHE_DIR`'ını kullanır: eski bir koşunun önbellekteki cevabı yeni ölçüme karışmaz. Önbellekten tekrar
   edilen çağrı harcama defterine yazılmaz, ayrı sayılır; reddedilen ya da `max_tokens` ile kesilen cevap önbelleğe girmez;
   hizmet veren model istenen modelden farklıysa kayıt bayraklanır ve önbelleğe girmez (panel F11, mimari F9).
   **Bilinen sınır (teyit turu):** defter yalnız istemcinin gördüğü son cevabı sayar; SDK'nın kendi içindeki yeniden
   denemeleri ve Meta istemcisinin yarım kalan akışı yeniden istemesi deftere girmez. Bu yüzden her aşamanın sonunda
   sağlayıcı konsolundaki gerçek harcama defterle karşılaştırılır ve fark rapora yazılır; tavan bu farkı payı kadar
   düşük tutulur (aşama tavanları §4'te).
4. **Bakiye ve hata oranı ön kontrolü.** 18 Eylül koşusunda 218 öğenin 151'i `anthropic API error 400` ile düştü (büyük
   olasılıkla bakiye; **[DOĞRULANMADI]**). Bu yüzden önce 1 öğelik duman koşusu, sonra kalibrasyon; kalibrasyonda API
   hatası > %5 ise tam koşu başlamaz.
5. **Kilometre taşı paneli** (DECISIONS §95 madde 11): harcamadan önce üç bağımsız incelemeci bu planı ve donmuş kodu okur;
   ret varsa koşu başlamaz. 10 Aralık incelemesinin sonucu §8'de.
6. **Kapsam etiketleri koşudan önce.** Her öğe için "kapsam içi / kapsam dışı" etiketi `docs/QUALITY.md`'ye göre koşudan
   önce yazılır ve commit'lenir; koşudan sonra bir yanlış onayı "kapsam dışı" diye yeniden sınıflamak yasaktır (panel F2).
   Bilinen bir yanlış onay önceden kayda geçer: `tyt-prob-018` (D hücresi) elle yazılmış IR'la da CORRECT alıyor; bu
   öğe sonuçta yanlış onay olarak sayılır, "bilinen" notuyla. **Bu etiket dosyası henüz yazılmadı; aşama 2'den önce gerekli.**
   Düzeltme (11 Aralık 2026): etiket dosyası yazıldı, `evalset/scope_labels.json` (`harness/scope_labels.py`, kural
   DECISIONS §97 madde 2): sızıntısız 139 öğenin 139'u kapsam içi; aşama 2 dosya güncel değilse başlamaz.

## 3. Örneklem

**S1. Mevcut set (F3 ve F4 ortak).** Örnek olmayan 238 öğe (A 42, B 70, C 84, D 42) 84 ayrı sorudan; birincil analiz
sızıntısız 139 öğe / 44 soru üzerinde (§1 düzeltmesi). IR çıkarımı soru başına yapılır; aynı sorunun A/B/C/D çözümleri
aynı IR'ı kullanır (**[DOĞRULANMADI]**: çıkarım isteğinin çözümden bağımsız olduğu koddan okunmalı, koşudan önce kontrol
edilecek).

**Payda kuralı (panel F8).** `llm_error`, `harness_exception` ve `llm_fatal` bayraklı öğe ölçüm değildir: paydadan çıkar,
sayısı ayrıca raporlanır. Kayıp her dağılımda (S1, S2a, S2b) kendi paydasında yazılır.
**Düzeltme (10 Aralık, teyit turu):** bu paragrafın eski son cümlesi "Bu kayıp için ek olumsuz hedefi 330'dur"
idi; 330 farklı dağılımların olumsuzlarını tek paydada toplamaya dayanıyordu, bu da §1'deki havuzlamama kuralıyla
çelişir. Hedef artık yalnız S2b mühürlü kümesi için, o kümenin kendi paydasında tanımlıdır (aşağıda).

**S2. Ek olumsuzlar.** İki kaynak, ayrı raporlanır ve S1 ile havuzlanmaz. Sayısal hedef yalnız S2b mühürlü
kümesindedir: kayıp düşüldükten sonra **≥ 299 değerlendirilebilir bozma** (0 yanlış onayda %95 üst sınır ≤ %1, yalnız
o dağılım için). **Düzeltme (10 Aralık, teyit turu):** eski başlık "en az 173, hedef 200; toplam ≥ 299" idi; "toplam"
S1'in 126 olumsuzunu S2 ile toplamayı ima ediyordu, bu havuzlama §1'e aykırıdır ve kaldırıldı. İki kaynak:
- **S2a, gerçek çözücü hataları.** K4'te Muse Spark 1.3 hiç yanlış cevap vermedi, yani gerçek hatalara karşı direnç
  ölçülmedi (HANDOFF K4 e). Hata üretmeye yatkın yapılandırma: aynı sorular, düşük çaba (`--effort low`) ve başka aile
  (Anthropic). Yanlış cevaplar cevap anahtarıyla harness'te etiketlenir (D2: anahtar doğrulama yoluna girmez). Kaç yanlış
  çıkacağı önceden bilinmez; S2a bir hedef değil, gözlemdir. Haiku kullanılmaz. S2a örneklem dışı değildir (aynı 84
  soru) ve adım etiketi yoktur: yalnız cevap düzeyinde yanlış onayı ölçer, D benzeri hatayı ölçmez (panel F7).
- **S2b, metamorfik bozmalar (ücretsiz üretim).** K4'ün 278 doğru çözümünden ve setin A/B çözümlerinden kurallı bozma:
  son cevabı ±1, işaret, eksik kök, yanlış şık; tek bir adımın iddiasını bozma (D benzeri). Her bozmanın gerçekten yanlış
  olduğu SymPy ile kanıtlanır, kanıtlanamayan atılır. Üretim kodu `denetim/` altında, tohumlu ve tekrarlanabilir.
  **Bölme:** S2b ikiye ayrılır: geliştirme kümesi (bulgu düzeltmek için okunabilir) ve **mühürlü küme** (yalnız donmuş
  commit'te bir kez koşar; bulgu düzeltildikten sonra yeni mühürlü kümeyle yeniden ölçülür). Aynı mühürlü kümeye göre
  düzeltme yapılırsa o küme artık mühürlü sayılmaz. Bölme **soru düzeyinde** yapılır (bir sorunun bütün bozmaları aynı
  tarafta); mühürlü kümenin dosya özetleri (hash) koşudan önce commit'lenir. Üreteç ve mühürlü küme henüz yok.
  Bilinen yanlılık: SymPy'nin yanlışlığını kanıtlayabildiği bozmalar seçildiği için S2b doğrulayıcının en iyi bildiği
  hatalara kayar; S2b'deki sıfır, gerçek hatalarda sıfır anlamına gelmez (panel F7).

## 4. Aşamalar, maliyet ve sınırlar

Fiyatlar: Opus 5.5 $4 / $20, Opus 5 $5 / $25, Fable 5.2 $8 / $40 (milyon token; Anthropic birinci taraf liste fiyatları,
2026-11-03 tarihli tablodan; koşudan önce yeniden kontrol edilecek), Muse Spark 1.3 $1,25 / $4,25 (`PRICING`'deki değer,
**[DOĞRULANMADI]**). Önbellek okuma/yazma farkı hesaplanmıyor (tahmin üst sınıra yakın).

| Aşama | Komut (özet) | Sınır (`--max-cost`) | Tahmin | Durdurma |
|---|---|---|---|---|
| 0. Duman | `run_f3 --limit 1 --workers 1 --tag f3_duman` | 1 $ | < 0,5 $ | hata → dur |
| 1. Kalibrasyon | `run_f3 --sample 20 --seed 20261210 --workers 3 --pathb --no-l6 --tag f3_kalib` | 5 $ | 2–6 $ | API hatası > %5 ya da öğe başı maliyet > 0,30 $ → dur, rapor |
| 2. F3 tam (S1) | `run_f3 --workers 6 --pathb --no-l6 --tag f3_tam` | 20 $ | 15–30 $ **[çıkarım]** | §5 |
| 3. F4 (S1, L6 açık) | `run_f3 --solver-family <sabit değer> --tag f4` | 20 $ | 15–25 $ (HANDOFF K2) | §5 |
| 4. Ek olumsuzlar (S2a + S2b) | `run_solver --effort low` + F3 hattı | 14 $ | 8–20 $ **[çıkarım]** | §5 |

Toplam tavan: **60 $**; aşama sınırlarının toplamı da 60 $ (1 + 5 + 20 + 20 + 14). Kalibrasyon aşama 2'nin 20 $'ına
sığmayacağını gösterirse aşama 2 küçültülür ya da sahibine yeni tavan sorulur; tavan sessizce aşılmaz. Her aşama ayrı onay
noktası (bir aşamanın raporu okunmadan sonraki başlamaz). Kalibrasyon ilk 10 kimliği değil, hücrelere dengeli tohumlu 20
öğeyi alır (panel F10). Aşama 2 L6'yı kapatır ki F3 ile F4'ün maliyeti ve etkisi ayrılsın; aşama 3'ün `--solver-family`
değeri koşudan önce tek bir değer olarak DECISIONS'a yazılır (panel F6). 18 Eylül
koşusu 218 öğenin yalnız 64'ünü tam hattan geçirebildi ve 14,47 $ tuttu; tam hattın öğe başı maliyeti bu yüzden
bilinmiyor, kalibrasyon ölçer. Tahmin satırları bu belirsizlikle okunmalı.

**Düzeltme (11 Aralık 2026).** Bu tablo Meta ailesi ve 60 $ ile kuruldu. Meta anahtarı yok ve sahibi bütçeyi yalnız
Anthropic için 37 $ ile sınırladı; geçerli yapılandırma ve aşama sınırları DECISIONS §96'da (0: 1 $, 1: 5 $, 2: 16 $,
3: 10 $, 4 yalnız S2b: 2 $; 3 $ pay; S2a iptal). Koşu `MATHVERIFY_FAMILY_PROFILE=anthropic_only` ve
`MATHVERIFY_ANTHROPIC_B_MODEL=claude-fable-5-2` ile yapılır; gidiş-dönüş iki Anthropic modeliyle olduğundan sonuç
çapraz aile koşusundan daha zayıf okunur.

## 5. Durdurma kuralları (önceden sabit)

1. **Bütçe**: bir aşamanın sınırı dolarsa aşama durur; kısmi sonuç yalnız "kısmi" etiketiyle raporlanır, oran iddiası yapılmaz.
   Sınır kodda zorunludur ve önbellekten gelmeyen bütün çağrıları sayan süreç düzeyindeki defteri okur (yol b, yeniden
   denemeler ve sonradan hata veren öğenin harcaması dahil); işçiler her öğeden önce durdurma bayrağına bakar. Sınır anında
   sürmekte olan çağrı yine ödenir; bu yüzden sınır, kalibrasyonda ölçülen öğe başı maliyetin işçi sayısıyla çarpımı kadar
   aşılabilir (panel F5).
2. **Ara bakışla erken başarı ilanı yok**: örneklem baştan sabit; "şimdiye kadar 0 yanlış onay" diye erken durulmaz.
3. **Başarısızlık (futility)**: kapsam içi ilk yanlış onayda %1 iddiası düşer (1 gözlemle 473 olumsuz gerekir; erişilemez);
   ölçüm betimsel olarak sürer. Kapsam içi yanlış onay sayısı **3'e** ulaşırsa koşu durur, kök neden analizine geçilir
   (kritik nokta: yönetici modele danışılır, DECISIONS'a yazılır). Düzeltmeden sonra yeni donmuş commit ve **yeni mühürlü
   küme**; eski olumsuzlar regresyon testi olur.
4. **Ölçüm olmayan hata**: kredi/kimlik hatası (LLMFatalError) ölçüm değildir; koşu durur (ilke 10).
5. **Her yanlış onay tek tek okunur** ve sınıflanır: kapsam içi gerçek hata / kapsam dışı / etiket hatası. Kapsam sınıfı
   koşudan önce yazılan etikettir (§2 madde 6); koşudan sonra değiştirilmez.

Kodda uygulanan kurallar: 1 (bütçe), 4 (ölçüm olmayan hata). Elle uygulananlar: kalibrasyondaki API hatası ve öğe başı
maliyet eşiği, 3 (futility sayımı), 5. Elle uygulananlar raporun başında işaretlenir.

## 6. Koşu içinde ayrıca sayılacaklar (DECISIONS §95 kararları)

- **Simge-anlamı çakışması (harness kaynaklı).** K4'te çözücünün `n`'yi IR'dakinden farklı anlamda kullandığı 4 doğru cevap
  reddedildi. Ayrı sınıf, ham oran ve bu sınıf hariç oran birlikte. Teşhis betiği: `denetim/2026-12-10/kaydirma.py`
  (önbellekteki çözümlerde n → n + k denemesi; ücretsiz). 10 Aralık ölçümü: K4'ün 4 ret kararının dördü de yalnız k = +4'te
  CORRECT, yani K4'ün bütün haksız retleri bu sınıf. **Düzeltme (10 Aralık 2026, panel):** bu dört kayıt tek bir sorunun tek
  çözümünün dört hücreye kopyasıdır; sınıf bir soruda gözlendi, oranı bilinmiyor. Sınıflayıcı da yanlış pozitif verebiliyor
  (bilerek bozulmuş bir çözüm 20 kaydırmanın 7'sinde CORRECT oluyor); bu yüzden kayda "simge-anlamı çakışması" demek için:
  tek bir k, bütün adımlarda aynı k ve elle onay. Kök neden `resolve/cross_family.py` içindeki `_solver_user_prompt`'un
  simge adlarını anlamlarıyla vermemesi; karar A bu turda bilinçli olarak istemi değiştirmiyor.
- **Tanım kümesi sorusunun eşitsizlik diye çıkarılması.** Çıkarıcı bir "tanım kümesi" sorusunu `solve_inequality` görevi
  yaparsa 'T.K. = ∅' gibi şıklar artık UNKNOWN (YO-T2-5 düzeltmesi); sayısı raporlanır.
- **SS-OT-1**: çıkarıcının "esas argüman"ı `arg` mı `atan2` mı okuduğu.

## 7. Rapor

Rapor `harness` tarafından üretilir, elle düzenlenmez. Başlıkta: commit, model ve sürüm, istem sürümü, örneklem tanımı, aşama
sınırları ve harcanan. Birincil sayı güven aralığıyla verilir; S1, S2a, S2b ayrı satır. Kalibrasyondan sonra bu belge yalnız
"Düzeltme (tarih)" notuyla değişir.

## 8. Kilometre taşı inceleme paneli (10 Aralık 2026)

Üç bağımsız incelemeci (Fable 5.2; matematik doğruluğu ve kapsam, ölçüm geçerliliği, mimari) bu planı, tasarım belgesini ve
dalın kodunu okudu. **Üçü de şartlı onay** verdi; ret yok. Ölçüm incelemecisinin hükmü: aşama 0–1 (en çok 6 $) F1, F4, F5,
F10 ve F11 karşılandıktan sonra koşabilir; aşama 2 ve sonrası F2 (kapsam etiketleri), F7 (S2 üreteci ve mühürlü küme),
F8 (payda) ve F13 (tasarımdaki güç tablosu) için ayrıca bekler.

| Bulgu | Durum |
|---|---|
| F1 sızıntı (soru metni) | giderildi: `run_f3` soru metnine göre dışarıda bırakıyor; birincil analiz sızıntısız 139 öğe |
| F2 kapsamın sonradan yeniden sınıflanması | kural yazıldı (§2.6); etiket dosyası yazıldı ve commit'lendi (DECISIONS §97) |
| F3 kümelenme | birincil analiz soru düzeyinde (§1); %1 iddiası bilinen sınır |
| F4 durdurma kuralları yalnız kağıtta | sınır ve kimlik hatası kodda; kalanı elle, raporda işaretli (§5) |
| F5 bütçe sınırı açık kapı | giderildi: süreç düzeyinde defter, işçide durdurma, yol b dahil, `--max-cost` zorunlu |
| F6 aşama 2'de L6, çözücü ailesi | `--no-l6`; aile değeri koşudan önce DECISIONS'a |
| F7 olumsuz örneklem yanlılığı | §3'te yazıldı; üreteç ve mühürlü küme **açık** |
| F8 payda | kural yazıldı (§3) |
| F9 sandbox zaman aşımında boş bayraklı CORRECT | giderildi (DECISIONS §97 madde 3): denetimi bitmeyen adım `step_check_timed_out` (görünür) ya da `step_check_crashed` (CORRECT olmaz) bayrağı alır; aşama 2 ikisini de sayar |
| F10 kalibrasyon temsili değil | giderildi: `--sample N --seed S`, hücrelere dengeli |
| F11 önbellek karışması | giderildi: koşuya özel önbellek dizini zorunlu, tekrar ayrı sayılıyor, kesilen ve reddedilen cevap önbelleğe girmiyor, hizmet veren model raporda |
| F12 simge sınıflayıcısı | §6 düzeltmesi |
| F13 güç | tasarım belgesi §7'de |

