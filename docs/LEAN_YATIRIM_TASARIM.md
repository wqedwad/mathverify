# Lean yatırımı: tasarım karşılaştırması ve sıra (11 Aralık 2026)

Dal `claude/mathverify-v20a-ve-f3f4`, ölçümler `3f4b26e` üzerinde. Bu belge üç soruya cevap veriyor:
L7 (Lean katmanı) zor sorularda doğrulayıcıya ne katabilir, hangi tasarımla, ve dış yol haritası
belgesinin ("dahi yol haritası v2") sırası bu depoda ölçülenle uyuşuyor mu. Her iddia üç etiketten
birini taşır: **[ölçüldü]** bu dalda, bu belgenin komutlarıyla; **[kaynak]** birincil ya da ikincil
kaynaktan, bu depoda yeniden üretilmedi; **[çıkarım]** sınanmadı.

## 0. Kısa karar

1. L7'nin yanlış onay tabanı ispat bulmak değil, **ifade sadakati**dir: Lean yalnız kendisine verilen
   cümleyi doğrular. Şablonlar IR'dan deterministik üretildiği için bugün sadakat sorusu şablonun
   doğruluğuna indirgenmiş durumda; bu yüzden ilk yatırım şablonların dışına çıkmak değil, şablon
   yolunun **kontrol ortamını** sağlamlaştırmak.
2. Model ispatının ekranı açıktı (§3.2): yalnız `sorry|admit|native_decide|axiom` aranıyordu. Bu
   dalda genişletildi (`screen_model_proof`, `tests/test_lean_proof_screen.py`, 28 durum). Asıl kapanış
   süreç dışında çekirdek yeniden oynatmadır (comparator / `lake check`), Lean yükseltmesi ister.
3. "Doğru ama gerekçesiz" sınıfı (`tyt-prob-018`) Lean'in cevap düzeyinde **yakalanamaz**: iddia
   doğrudur. Bu sınıf için gereken, kararı "iddia doğru" ve "gerekçe geçerli" diye ayırmaktır;
   bu bir Lean yatırımı değil, füzyon kuralı (P2) işidir.
   **Güncelleme (11 Aralık 2026):** P2 uygulandı (DECISIONS §101): karar iki eksene ayrıldı
   (`verdict` ve `argument`, türetilmiş `solution_verdict`). Ölçülen sonuç bu maddeyi doğruluyor:
   `tyt-prob-018` P2'den de geçer (`reaches_answer`), çünkü kusuru düz yazıdaki gerekçededir ve
   hiçbir iddia yanlış değildir. P2'nin kapattığı sınıf, denetlenmeyen türde yazılmış yanlış iddia
   ile karara bağlanamayan iddiadır.
4. Önerilen sıra: (A) sertleştirme, ücretsiz → P2 olumlu kapsam kuralı, ücretsiz → (C) küçük
   kalibrasyonla model biçimlendirmesi, ücretli → (B) el yazımı ifade pilotu. Yol haritasının P1'i
   (gerçek ÖSYM soruları, ~16 $) değerli ama P2'den sonra koşulmalı; gerekçe §6.

## 1. Bu dalda ölçülenler

| Ölçüm | Sonuç | Yöntem |
|---|---|---|
| Değerlendirme takımı (280 öğe, `--no-adversarial`) | B yanlış ret 0, B kapsam 0.957, D yakalama 0.976, D yanlış onay 1/42 (`tyt-prob-018`) | `harness/run_eval.py`, gerçek süre 1 dk 38 sn |
| Zamanın dağılımı (inline profil) | SymPy %62.0, C/yerleşik %18.0, mpmath %7.6, proje kodu %4.7, z3 %0.6 | cProfile, `MATHVERIFY_SANDBOX=inline`, pakete göre gruplu |
| Katman süresi | `steps.refute` 19.7 sn (%43), geometri 8.3, analiz 7.7, cebir 3.1 | değerlendirme kaydı |
| Adım kapsamı | 151 CORRECT'in 66'sında bütün adımlar doğrulandı, 10'unda hiçbiri, 85'inde en az bir adım denetlenmedi; 403 adımın 281'i doğrulandı, 103'ü atlandı, 19'u `unknown` | `steps` katman kanıtı |
| Adım sondaları (`tyt-prob-001`) | ilgisiz doğru aritmetik (`1+3=4`, `2*2=4`) → CORRECT, bayraksız; nota konmuş `2+2=5` → CORRECT + `answer_level_only`; tanımsız sembollü yanlış adım → UNKNOWN | elle kurulmuş 4 çözüm |
| Lean şablon kapsamı | 168/280 öğeye ifade üretildi | `build_statement(ir, claimed_answer)`, deterministik (iki koşu aynı) |
| Kapsanmayan türler | sentetik geometri 20/20, limit 18/18, trigonometrik denklem 16/16, olasılık 9/9, kapalı biçim 5/5, teğet 3/3, kök sayısı 2/2; kısmen: `evaluate` 19/75, belirli integral 10/20, seri toplamı 4/8, ekstremum 4/7 | aynı betik |
| Hücreye göre kapsanan (doğru/yanlış iddia) | A 51/33, B 43/27, C 47/37, D 27/15 | aynı betik |

Sonuç: hız bir dil sorunu değil (proje kodu zamanın %4.7'si; çekirdeği başka dile taşımak en çok bu
kadar kazandırır). Bilgisayardaki yavaşlık test takımının seri süresi (6327 test, ~40 dk) ve Lean'in
belleğiydi. Dil yatırımı Lean'e gider; Python tarafında kazanç tip disiplinindedir (karar `Literal`,
ama 68 ayrı bayrak düz string; `mypy` yapılandırması yok; 506 `except Exception`, 439'u `noqa`).

## 2. Tehdit modeli: L7 nasıl yanlış onay verebilir

| Kod | Yol | Bugünkü durum |
|---|---|---|
| T1 | İfade iddiayı söylemiyor (şablon hatası, örtük varsayım, yanlış tanım kümesi) | Deterministik şablon, junk-değer ret bölümü, `autoImplicit false`. Şablon testleri var; sadakat bağımsız ölçülmedi. **Asıl taban.** |
| T2 | İspat kontrol ortamından kaçıyor (meta programlama, komut enjeksiyonu, yerel değerlendirme) | Bu dala kadar açık; ekran genişletildi (§3.2); süreç dışı yeniden oynatma yok. |
| T3 | Boş doğruluk (çelişkili hipotez, hipotezsiz ispat, sağlanamaz ∃) | Vakuite, hipotezsiz ve ∃ tanık sondaları; cevapsız sonda denetimi düşürür. Kapalı. |
| T4 | Kısmi işlem çöp değeri (`√(-1)`, `log 0`, `x/0`) | `LeanPrintError` ile reddediliyor. Kapalı (DECISIONS satır 158). |
| T5 | İddia doğru, gerekçe yanlış | Cevap düzeyi Lean bunu göremez; adım düzeyi Lean yok. Açık, P2'nin işi. |
| T6 | Ortam kayması (Mathlib güncellemesi tanımı değiştiriyor) | Bütün Lean paketleri commit'e sabit. Kapalı; yükseltme yeniden ölçüm ister. |

## 3. Üç tasarım

### 3.1 Tasarım A: sertleştirilmiş cevap düzeyi L7 (ücretsiz)

İçerik:
- Model ispatı ekranı (bu dalda yapıldı, §3.2).
- Süreç dışı çekirdek yeniden oynatma: kabul edilen ispat ayrı bir süreçte, yalnız ifade modülü ve
  izinli aksiyomlarla yeniden kontrol edilir. **[kaynak]** `leanprover/comparator` (README, commit
  `865edc1`, 14 Ekim 2026) aynı ifadeyi, izinli aksiyom kümesini ve çekirdek kabulünü garanti eder;
  Lean v4.35.0'da `lake comparator` / `lake check` olarak çekirdeğe alındı. `landrun` ve
  `lean4export` ister. Depo bugün Lean v4.34.0'da; bu, bir yükseltme kararı demek (§5).
- Bellek bütçesi: istemci başına süreç, cgroup v2 `memory.max`; `lake env` sarmalayıcısını atmak.
- Basamak: `grind` (çekirdekte) ve onarım turu bütçesi. **[kaynak]** onarım döngüsünün kazancı ilk
  iki turda; `nlinarith` yalnız ikinci derece çarpımları görür; `polyrith` kaldırıldı.

En ucuz çürütme testi (Lean'li makinede, 0 $): üç düşman ispat — `run_tac` ile ortam değiştirme,
sütun 0'dan `#eval`, `set_option debug.skipKernelTC true in` — eski ekranla ve yeni ekranla
`prove_statement`'a verilir. Beklenen: eski ekranda en az biri Lean'e ulaşır, yenisinde hiçbiri.
Eski ekranda hiçbiri ulaşmıyor ya da ulaşan hiçbiri denetimi geçmiyorsa T2'nin pratik ağırlığı
düşüktür ve yeniden oynatma yükseltmesi ertelenebilir.

### 3.2 Bu dalda yapılan: model ispatı ekranı

Model ispatı `:= by` satırının arkasına ham metin olarak yapıştırılıyor. Eski ekranın bıraktığı üç
yol **[çıkarım, kod okumasıyla]**: (1) sütun 0'daki bir satır taktik bloğunu bitirip yeni komut başlatır
(`#eval` ile IO, başka bir bildiri, dosyanın geri kalanı için `set_option`); (2) blok içindeki meta
programlama (`run_tac`, `Lean.`/`Meta.`/`Elab.` çağrıları) ortamı ya da denetleyici seçeneklerini
değiştirebilir; (3) yerel değerlendirme (`decide +native`, `bv_decide`, `ofReduceBool`) yalnız aksiyom
denetiminin göreceği aksiyomlar ekler. Yeni ekran (`screen_model_proof`):
- yasak sözcükler (eski dördü ve meta programlama, bildiri ve yerel değerlendirme sözcükleri),
  `Lean.`/`Meta.`/`Elab.`/`IO.`/`System.` önekleri, bunları `open` eden satırlar, `#` komutları
  (adlarıyla; `#s` Mathlib'in `Finset.card` gösterimi olduğu için çıplak `#` serbest), `«…»` ile
  saklanan adlar;
- `set_option` yalnız `maxHeartbeats N in` / `maxRecDepth N in` biçiminde;
- sütun 0'da satırı olan ispat bütünüyle iki boşluk içeri alınır, göreli girinti korunur.
Reddedilen ispat Lean'e gitmez; nedeni onarım turunda modele döner. Model istemi değiştirilmedi
(kayıtlı yanıtların yeniden oynatılması bozulmasın diye). Bu ekran sağlamlık argümanı değildir;
geçen ispat yine aksiyom denetimi ve sondalardan geçer. Bulutta Lean yok; ekranın gerçek Lean
koşusundaki ret oranı (meşru ispatları yanlışlıkla reddediyor mu) ölçülmedi.

### 3.3 Tasarım B: el yazımı ifade pilotu (çoğunlukla emek, küçük harcama)

Şablonların kapsamadığı türlerden (limit, trigonometrik denklem, olasılık, "şunu ispatlayın"
iddiaları) 20 öğe seçilir. Her biri için Lean ifadesi elle yazılır, iki bağımsız gözden geçiren
ifadeyi problem metnine karşı okur, ifade bir meydan okuma modülü olarak sabitlenir; ispatlar
(basamak + model) comparator ile kontrol edilir. Ölçülen: tür başına ifade edilebilirlik, ifade
başına yazma süresi, ispat oranı, öğe başına maliyet.

En ucuz çürütme testi: 5 öğe (her türden en az bir). Beşin üçünde sadık ifade makul sürede
yazılamıyorsa ya da ispat oranı öğe başına 0.5 $ altında %20'yi geçmiyorsa, bu türler için Lean
yolu sayısal/CAS kanıtından fazlasını vermez ve yatırım başka yere gider.

### 3.4 Tasarım C: model biçimlendirmesi, şablona bağlı eşdeğerlik denetimiyle (ücretli)

İki farklı model ailesi 168 şablonlu iddiayı problem metninden Lean'e çevirir. Bir model ifadesi,
ancak Lean şablon ifadesiyle iki yönlü eşdeğerliğini ispatlarsa kabul edilir (aksiyom ve vakuite
denetimleriyle). Bu, biçimlendiricinin sadakatini **gerçek referansı olan** yerde ölçer. Şablonu
olmayan türlerde referans olmadığından model ifadesi tek başına CORRECT veremez; iki ailenin
ifadeleri birbirine eşdeğer ispatlansa bile bu sıfır yanlış onay garantisi değildir (aynı yanlış
okuma iki ailede de olabilir), en fazla UNKNOWN'dan CORRECT'e geçiş için ek kanıttır.

**[kaynak]** Literatürde sıfır yanlış kabul bildiren iki yöntem de güvenilir bir referans istiyor
(SemantEq: 1303 çiftte 0 yanlış kabul, geri çağırma %51–66; ShadowBench SA-Pass, kesinlik 1.0);
otomatik biçimlendirmenin sadık payı üniversite düzeyinde %66–83, araştırma düzeyinde %11.2
bildiriliyor; insan yapımı kıyas setlerinde de hata var (miniF2F %16.4, ProofNet %38.5). Bu sayılar
araştırma raporundan aktarıldı; birincil kaynaklar bu dalda yeniden açılmadı.

En ucuz çürütme testi: 5 öğelik kalibrasyon, iki aile. Ölçülen: çağrı başına maliyet, eşdeğerlik
ispatının bulunma oranı. Beş öğenin hiçbirinde eşdeğerlik ispatlanamıyorsa 168'e genişletmek
anlamsızdır. Maliyet kalibrasyondan sonra belli olur; harcama sahibinin onayına bağlıdır.

### 3.5 Karşılaştırma

| | A sertleştirme | B el yazımı pilot | C model biçimlendirme |
|---|---|---|---|
| Yanlış onay riskine etkisi | T2'yi kapatır | T1'i yeni türlerde insan denetimine bağlar | T1'i ölçer; yeni türde riski artırabilir |
| Kapsama etkisi | yok (aynı 168) | yeni türler, küçük ölçek | ölçeklenir, ama referanssız türde CORRECT vermez |
| Maliyet | 0 $, Lean'li makinede zaman | emek + küçük API | API, kalibrasyonla belirlenecek |
| Ön koşul | yeniden oynatma için Lean ≥ 4.35 | A | A |

## 4. Lemma kütüphanesi ve ayrıştırma

**[kaynak]** Problemler arası lemma yeniden kullanımı zayıf bildiriliyor; problem içi ayrıştırma
(alt hedeflere bölme) yardımcı. Bu, "öğrenen" bir kütüphanenin Lean tarafında değil, doğrulanmış
ara iddiaların (adım düzeyi) saklanmasında değer üreteceğini düşündürüyor **[çıkarım]**. Kütüphaneye
giren her lemma aynı sadakat ve yeniden oynatma kapısından geçmeli; aksi halde yanlış bir lemma bütün
sonraki onaylara sızar.

## 5. Bellek ve sürüm

- **[kaynak, proje belgeleri]** Lean istemcisi başına ~7.2 GB PSS ölçülmüştü (REPL ~6.7 GB + `lake env`).
  Bugünkü bilgisayar koşusu 3.1 GB bildirdi; yöntemi (RSS, RssAnon, PSS) bilinmiyor. Ölçüm zinciri
  bitince `mem_max.txt` ve `/proc/<pid>/smaps_rollup` ile netleşecek.
- WSL sınırı 15.9 GB. 7.2 GB ile iki istemci sığmaz; 3.1 GB doğruysa iki istemci sığar. Bu yüzden
  ölçüm gelene kadar istemci sayısı 1.
- **[kaynak]** Sabit REPL sürümü komut durumlarını hiç bırakmıyor; bazı çatallar `"gc": true` ekliyor.
  `.olean` dosyaları sayfa önbelleği üzerinden paylaşılıyor; takasın dolması özel (anonim) belleğe işaret.
- Sürüm: comparator / `lake check` Lean 4.35.0 ister. Yükseltme Mathlib sabitini, REPL'i ve bütün
  ölçümleri değiştirir; ayrı bir karar ve tam Lean kontrolüyle yapılır.

## 6. Dış yol haritası belgesinin sınanması

| İddia | Sonuç | Kanıt |
|---|---|---|
| (a) "53/98 Lean sertifikalı" | 25 Eylül kaydı olarak doğru, bugün için eski: düzeltme sonrası 53/98 → 0/99, model ispatları 12/14 → 0/14, çöp değer 0/33 | DECISIONS satır 158. Düzeltmeler o denetim setine göre ayarlandı; bağımsız sette ölçülmedi. |
| (b) Adım katmanı ilgisiz doğru adımı geçiriyor | Doğrulandı | §1 adım sondaları |
| (c) Füzyon "çürütülmedi = geçti" mantığında | Doğrulandı | `fuse/rules.py`: adım katmanının `unknown`'u nötr |
| (d) Doğru cevap kanıta sızıyor | Kanıtta `truth` var (eşdeğerlik, sayma, geometri, tanım kümesi, analiz, lineer cebir); bugün çözücüye geri besleme yolu yok | Kod okuması; tasarım belgesindeki D1 geri beslemeyi adım kimliği ve karşı örnekle sınırlıyor. Gelecekteki risk, bugünkü sızıntı değil. |
| (e) Çöp değerli sertifika | Tarihsel; kapalı | `statement.py` junk bölümü |
| (f) comparator | Doğru | birincil kaynak, §3.1 |
| (g) Harcama 6.91 $ | Defter tabanında doğru (aşama 0: 0.18, 1: 1.68, 2: 5.05) | Kayıt toplamı önbellekli yeniden oynatmalarla daha yüksek; yetkili kaynak sahibinin konsolu |

Sıra konusunda katıldığım: ispat aramasından önce bağımsız yeniden kontrol; el yazımı ifade pilotu;
yanlış onayın ayrı ölçüt olması. Katılmadığım: P1'in (gerçek sorular) önce gelmesi. P2 (olumlu kapsam
kuralı) ve tasarım A, P1'in ölçeceği kararları değiştirir; P1 önce koşulursa onların ardından yeniden
koşulması gerekir. P2 ve A ücretsiz olduğu için önce onlar.

## 7. Açık ölçümler (Lean'li makinede)

1. §3.1'in üç düşman ispatı, eski ve yeni ekranla.
2. Yeni ekranın meşru model ispatlarını reddetme oranı: kayıtlı model ispatları ekrandan geçirilir.
3. İstemci başına bellek, PSS ve RssAnon ile; `lake env` sarmalayıcısıyla ve onsuz.
4. 168 şablonlu öğede basamak tek başına / `grind` eklenmiş basamak ispat oranı.
5. Tam Lean kontrolü (`check.py --full`) bu dalın commit'inde.
