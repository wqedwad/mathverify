# Çözücü ajan tasarımı (10 Aralık 2026; tasarım, denenmedi)

Bu belge, mathverify doğrulayıcısını kapı olarak kullanan bir **çözücü ajanın** mimarisini, öğrenme biçimini, strateji
kütüphanesini, model dağılımını, inceleme düzenini ve ilk ölçümünü tanımlar. Kod değildir; her bölüm uygulanmadan önce
ölçülebilir bir kabul ölçütüne bağlanır. İşaretler: **[tasarım, denenmedi]** = önerilen ve hiç koşmamış; **[benim
çıkarımım]** = kaynaktan değil akıl yürütmeden; kaynakla desteklenen cümlede kaynak adı geçer (liste §10).

## 0. Hedef ve iki sabit kural

Hedef: kesin çözülen soru oranı yüksek, **onaylanmış yanlış cevap oranı sıfıra yakın** bir çözücü.

1. **Uydurma yok.** Bütçe bittiğinde çıktı "çözemedim"dir (UNKNOWN), yanında yalnız kanıtlanmış ara sonuçlar etiketli
   olarak durur. Kanıtlanmamış bir sayı "cevap" diye sunulmaz. Bu, doğrulayıcının ilkesinin (olası yanlış cevaba asla
   CORRECT) çözücüye taşınmış hâlidir.
2. **Öğrenme ağırlıkta değil, doğrulanmış dış bellektedir.** Model eğitilmez; ajan, doğrulayıcının onayladığı lemma ve
   yöntemleri kaynağıyla birlikte bir kütüphaneye yazar ve sonraki sorularda geri çağırır (§3). Karşılaştırma:
   DeepSeekMath-V2 doğrulayıcıyı ve üreticiyi **eğitir**; bu tasarım bunu yapmaz, çünkü eğitim hem ölçülemeyen bir maliyet
   hem de doğrulayıcının yanlışlarını modele gömme riski taşır [benim çıkarımım].

Neden bağımsız denetim şart: Huang ve ark. (2310.01798) büyük dil modellerinin **dış geri bildirim olmadan** kendi
akıl yürütmelerini düzeltmekte zorlandığını gösterir. FunSearch'te (Nature 625) değerlendirici, modelin uydurmalarına karşı
koruma işlevi görür. Bu tasarımda dış geri bildirim mathverify'ın deterministik kararıdır.

## 1. Döngü

```
soru ──► (1) anlama: IR çıkarımı + round-trip ─────────────► IR reddi → UNKNOWN ("soruyu biçimselleştiremedim")
            │
            ▼
        (2) strateji seçimi (§4, tetiklere göre en çok 3)
            │
            ▼
        (3) çözüm üretimi: k aday (yapılandırılmış adımlar)
            │
            ▼
        (4) bağımsız denetçi: akıl yürütmeyi görmez ───────► itiraz → teşhis (6)
            │
            ▼
        (5) mathverify kapısı ─► CORRECT ─► cevap + sertifika; doğrulanmış lemma kütüphaneye (§3)
            │            └─► INCORRECT / UNKNOWN
            ▼
        (6) teşhisli yeniden deneme (hata atfı) ── bütçe biterse ──► "çözemedim" + kanıtlı ara sonuçlar
```

**(1) Anlama.** Pólya'nın ilk sorusu: bilinmeyen ne, veriler ne, koşul ne? Bu, mevcut IR çıkarıcısının işidir (F3).
Biçimselleştirme hatası en tehlikeli hatadır: yanlış bir IR'a karşı "doğru" bir çözüm sertifikalanabilir. MAGENTA
(2609.11319 v1) bu yüzden ayrı bir **ifade yargıcı** kullanır ve "statement adjudication is essential for preventing false
certificates" der. Burada karşılığı: iki ailenin round-trip yargısı (mevcut) + soru metniyle IR arasında ayrı bir
geri-çeviri denetimi; ikisi de geçmezse ajan çözmeye başlamaz.

**(2) Strateji seçimi.** IR'ın özelliklerinden (görev türü, değişken türü, parametre varlığı, simetri, tam sayılık) tetiklenen
en çok üç strateji kartı çözücü istemine eklenir (§4). Kart sayısı sınırlıdır; her kartın katkısı ayrıca ölçülür.

**(3) Üretim.** k aday (başlangıç k = 2). Adaylar aynı stratejiyle değil, farklı kartlarla üretilir; böylece aynı yanlışın
tekrarı azalır [benim çıkarımım].

**(4) Bağımsız denetçi.** Denetçi soruyu, IR'ı, adayın **adım iddialarını ve nihai cevabını** görür; çözücünün düz metin
gerekçesini görmez. Amaç ikna edici anlatımın denetçiyi sürüklemesini engellemektir [benim çıkarımım]. HOA (2610.13632)
ayrı bir gözden geçirme aşaması kullanır; o gözden geçiricinin neyi gördüğü bu belgede doğrulanmadı ve bu tasarım kararı
ona dayanmaz (10 Aralık paneli, matematik bulgusu 11). Denetçinin gördüğü metin kodda tek bir işlevden geçer (§11, D3). Denetçi başka aileden seçilir (mevcut L4
deseni). Denetçinin itirazı karar değildir, yalnız teşhise girdi olur: kararı yalnız kapı verir.

**(5) Kapı.** mathverify'ın deterministik kararı; LLM katmanları kararı yalnız daha temkinli yapar (mevcut ilke).

**(6) Teşhisli yeniden deneme.** Kapının ilk kötü adımı ve gerekçesi bir **hata atfına** çevrilir (MAGENTA'nın hata atfı
yargıcının yaptığı ayrım):
- *akıl yürütme hatası* (adım çürütüldü) → aynı IR'la, yalnız çürütülen adımın kimliği ve karşı örnek söylenerek
  yeniden türetme; kapının gerekçe metni, öbür adımların durumu ve bayraklar çözücüye verilmez (§11, D1);
- *biçimselleştirme hatası* (IR şüpheli; denetçi ile kapı çelişiyor, ya da cevap şıklarla uyuşmuyor) → (1)'e dönüş, soru
  başına en çok bir kez; yeni IR kayda `ir_revised` bayrağıyla geçer (§11, D2);
- *kapsam dışı* (doğrulayıcı UNKNOWN, kapsam nedeni) → yeniden deneme yok, doğrudan "çözemedim (doğrulanamadı)";
- *sertifika bulunamadı* (cevap muhtemelen doğru ama kanıt yok) → farklı yöntemle ikinci türetme (Pólya: "sonucu başka
  yoldan türetebilir misin?"); iki bağımsız türetme yine de kanıt değildir, yalnız "akla yatkın" düzeyine çıkar (§2).

Bütçe: soru başına en çok N tur ve D dolar (ilk ölçümde N = 4, D ilk ölçüm planında, §7). Bütçe bitince çıkış "çözemedim".

## 2. Epistemik düzeyler

Ajanın her çıktısı tek bir düzey taşır; kullanıcıya düzeyiyle birlikte gösterilir.

| Düzey | Koşul | Sunuluş |
|---|---|---|
| Kanıtlandı | mathverify CORRECT (sertifika) ya da Lean kanıtı | "Cevap" |
| Akla yatkın | iki bağımsız türetme aynı, sayısal denemeler tutarlı, kanıt yok | "Kanıtlanmadı; en olası değer …" etiketiyle, cevap diye değil |
| Bilinmiyor | geri kalan her şey | "Çözemedim" |

Dayanak: Pólya (*Mathematics and Plausible Reasoning*) kanıtlayıcı ve akla yatkın akıl yürütmeyi ayırır; bir sonucun
sonuçlarını doğrulamak onu güçlendirir ama kanıtlamaz (Pólya'nın örneği: bir sanının çok sayıda özel durumda tutması
onu kanıtlamaz; burada başka sözcüklerle aktarıldı, çünkü daha önce tırnak içinde verilen cümlenin sayfası bulunamadı,
10 Aralık paneli, matematik bulgusu 8).
Poincaré (*Science and Method*, s. 56) ve Hadamard (s. 56) aydınlanma anındaki kesinlik duygusunun yanıltabileceğini,
sonucun sonradan doğrulanması gerektiğini yazar. Bu yüzden "akla yatkın" düzey hiçbir zaman "kanıtlandı"ya kendiliğinden
yükselmez.

## 3. Doğrulanmış lemma ve yöntem kütüphanesi (dış bellek)

**Giriş koşulu.** Bir kayıt kütüphaneye yalnız kapı CORRECT dediğinde (ya da Lean kanıtıyla) girer. Modelin "öğrendim"
demesi giriş koşulu değildir. Kaynaktan (makale, kitap, web) gelen bir iddia, doğrulanana kadar yalnız "akla yatkın"
bölümüne girer ve çözümde kanıt yerine kullanılamaz.

**Kayıt alanları.** IR parçası (önermenin biçimsel hâli), doğrulama türü (sertifika adı / Lean teoremi), doğrulayıcı
commit'i, kaynak soru, ilk kullanım tarihi, kullanım ve başarı sayacı, kaynak (varsa birincil kaynak ve sayfa).

**Geri çağırma.** Yeni sorunun IR özellikleriyle (görev türü, fonksiyon aileleri, değişken türleri) eşleşen kayıtlar
çözücüye "denenebilecek yöntem" ipucu olarak verilir; öncül değildir, kapı kayıttaki sonucu her çözümde
yeniden doğrular (§11, D6). **Düzeltme (10 Aralık):** eski metin "bilinen doğrulanmış sonuçlar" diyordu; D6 ile çelişiyordu. Pólya'nın "aynı bilinmeyenli bir problem biliyor musun?" sorusunun
makine karşılığı budur.

**Çürüme ve yeniden doğrulama.** Doğrulayıcı değiştiğinde (yeni commit) kütüphanenin tamamı yeniden doğrulanır; kararı
değişen kayıt askıya alınır. Bu, `fark.py`'nin 558 kararlık önce/sonra kıyasının kütüphaneye uygulanmasıdır.

**Kirlenme koruması.** Ölçüm kümelerinin (§7) soruları kütüphaneye kaynak olamaz; kütüphane yalnız geliştirme kümesinden
ve ölçüm dışı sorulardan beslenir. HOA'nın "Wiki" bileşeni benzer bir oturumlar arası bilgi deposudur; bu tasarımın farkı
girişin doğrulayıcıya bağlı olmasıdır.

## 4. Strateji kütüphanesi: matematikçilerin öğütleri, ölçülebilir kartlar

Her kart: **kaynak + kısa alıntı → tetik (IR'dan okunabilen koşul) → eylem (çözücüye talimat ya da araç çağrısı) →
ölçüm (katkı)**. Alıntılar birincil kaynaktan doğrulandı (10 Aralık); doğrulanamayan öğütler listeye alınmadı (§10 sonu).

| # | Kaynak | Öğüt (kısa) | Tetik | Eylem |
|---|---|---|---|---|
| S1 | Pólya, *How to Solve It* | Bilinmeyen ne? Veri ne? Koşul ne? | her soru | IR'ı çözümden önce kendi cümleleriyle yeniden yazdır; IR ile çelişirse dur |
| S2 | Pólya | Şekil çiz, uygun gösterim seç | geometri, analitik geometri | koordinat/vektör gösterimi seçimini ilk adım yaptır |
| S3 | Pólya | Aynı bilinmeyenli bir problem biliyor musun? | kütüphanede eşleşen kayıt | kaydı (§3) çözücüye "denenebilecek yöntem" ipucu olarak ver; öncül değil (D6) |
| S4 | Pólya | Yardımcı problem: daha genel, daha özel, benzer | parametreli ya da genel n | önce n = 1, 2, 3 özel durumlarını çözdür, sonra genelle |
| S5 | Pólya | Koşulun bir kısmını bırak | çok koşullu sistemler | gevşetilmiş problemi çöz, sonra bırakılan koşulu uygula |
| S6 | Pólya | Bütün verileri kullandın mı? | her aday | kullanılmayan veri varsa adayı "şüpheli" işaretle |
| S7 | Pólya | Her adımı denetle; sonucu başka yoldan türet | "sertifika bulunamadı" teşhisi | ikinci bağımsız türetme (§1-6) |
| S8 | Pólya, *Plausible Reasoning* | Önce tahmin et, sonra kanıtla | sayı soran sorular | sayısal tahmin → kanıt aranacak hedef; tahmin cevap değildir (§2) |
| S9 | Tao, *Solving Mathematical Problems* | Özel, uç ve dejenere durumlara bak | eşitsizlik, ekstremum, limit | sınır ve dejenere noktaları (0, ±∞, eşitlik durumu) ayrıca hesaplat |
| S10 | Tao (blog) | Kendi işinden kuşkulan: karşı örnek ara, varsayımı silip argümanı yeniden koş | her CORRECT öncesi denetçi | denetçiye "bu iddiaya karşı örnek bul" görevi |
| S11 | Tao (blog) | Kendine aptalca sorular sor (hipotezi sil, ne olur?) | kullanılmayan hipotez (S6) | hipotez gerçekten gerekli mi, ona göre sonucu yeniden yorumla |
| S12 | Halmos (Ewing, *Notices* 2007, Halmos'un kendi sözlerinden derleme) | Sonlu boyutlu, 2–3 boyutlu durumla başla. ("İyi, zor örnekler" ölçütünü Halmos, Adrian Albert'e atfederek aktarır; Halmos'un kendi öğüdü değildir.) | lineer cebir, matrisler | 2×2 / 3×3 örnekle iddiayı sına |
| S13 | Engel, *Problem-Solving Strategies* | Tekrar varsa değişmeyeni ara | süreç, oyun, yineleme | değişmez (invariant) aday listesi çıkarttır |
| S14 | Engel (uç ilke bölümü; bölüm numarası **[doğrulanmadı]**) | En büyük (uç) elemanı seç | kombinatorik, sayılar kuramı | uç ilke ile argüman denet |
| S15 | Hamming, *You and Your Research* | Tek problemi değil sınıfı çöz | aynı yöntemle çözülen tekrar eden sorular | başarılı yöntemi kütüphanede genelleştirilmiş kayıt olarak sakla |
| S16 | Rota, *Ten Lessons* | Feynman'ın on iki sevdiği problemi; "Even Hilbert had only a few tricks!" | — (ölçüm yöntemi) | sabit bir "sevilen problemler" kümesi = stratejilerin regresyon kıyas kümesi |
| S17 | Poincaré, *Science and Method* | Bilinçdışı uzun hesabı vermez; sonuç sonradan doğrulanır | "akla yatkın" çıktı | sezgisel sonucu cevap diye değil, kanıt hedefi diye işaretle |

**Ölçüm (her kart için).** Eşleşmiş ablasyon: aynı sorular, kart açık / kapalı, aynı bütçe. Katkı = kapalıda çözülemeyip
açıkta kanıtlanarak çözülen soru sayısı eksi tersi; anlamlılık McNemar testiyle. Kart, yalnız ölçülen katkısı pozitif ve
anlamlıysa varsayılan olur; örneklem yetmiyorsa durumu "kanıtlanmadı"dır ve kart isteğe bağlı kalır. Kartların hepsini
birden açmak ölçülmüş bir şey değildir; Rota'nın "birkaç numara" gözlemi kart sayısını sınırlı tutmanın gerekçesidir
[benim çıkarımım]. Kartın tetiği yalnız geliştirme kümesinde ayarlanır, katkısı mühürlü kümede ölçülür.

## 5. Model dağılımı (geliştirme ve ürün)

**Geliştirmede (bu projeyi yürüten ajanlar).**
- **Yönetici: Fable 5.2**, yalnız kritik noktalarda: kapsam içi/dışı kararları, sembol gibi ölçüm geçerliliği kararları,
  mimari yön, başarısız ölçümün kök nedeni, `master` öncesi son inceleme. Yöneticiye kısa, kendi kendine yeten bir özet ve
  karar sorusu verilir; karar DECISIONS.md'ye yazılır. Rutin iş yöneticiye gitmez.
- **Uygulayıcı: Opus 5.5.** Kod, test, ölçüm betikleri, belgeler.
- **Saldırı sondaları: Opus.** Sonnet'e ancak aynı bütçeyle yapılan kıyasta eşit sayıda ayrı gerçek bulgu getirdiği
  ölçülürse geçer.
- **Sonnet 5.5** yalnız günlük ve test çıktısı özeti, ön ayıklama.
- **Haiku kullanılmaz.**
- Testler, kapılar ve ölçümler betikle koşar; modeller yalnız sonuçları okur.
- **Kalite bekçisi:** mühürlü kümede yanlış onay oranı. Bir model değişikliği bu sayıyı kötüleştiriyorsa geri alınır.
- **Fable sınırı:** yönetici rolü Opus'la da çalışacak biçimde yazılır (özet + soru); Fable erişilemezse karar Opus'la
  verilir ve bu not edilir. En ucuz deney: bir iş paketini tamamen Fable'la, bir eşini katmanlı düzenle yap; mühürlü
  kümedeki yanlış onay ve harcanan kullanım kıyaslanır **[tasarım, denenmedi]**.

**Üründe (çözücü ajanın kendisi).** Çözücü ve denetçi farklı ailelerden (ilişkili hataları azaltmak için; mevcut L4
deseni). Hangi modelin çözücü olacağı ilk ölçümün (§7) bir koludur, önceden seçilmez.

## 6. Kilometre taşı inceleme paneli

**Ne zaman:** F3/F4 harcamasından önce, `master` birleştirmesinden önce, bu tasarım belgesi bittiğinde, ilk çözücü döngüsü
ölçümünden sonra.

**Kim:** iki ya da üç bağımsız Fable incelemecisi, ayrı odaklarla: (1) matematiksel doğruluk ve kapsam, (2) ölçüm
geçerliliği, (3) mimari ve bakım. Birbirlerinin ve uygulayıcının akıl yürütmesini görmezler; yalnız donmuş ürünü ve
DECISIONS.md'yi okurlar; gerekirse hedefli birincil kaynak araştırması yaparlar.

**Çıktı:** her incelemeci kanıta dayalı karar verir: onay / şartlı onay / ret; her bulgu için yer, kanıt, istenen düzeltme.

**Bitiş kuralı:** kapsam dışı bulgular "bilinen sınır" listesine girer, yeni denetim turu açmaz. Panel bir aşamayı en çok
bir kez reddedebilir; ikinci ret proje sahibine karar olarak gider. Panel sonuçları rapora ve DECISIONS'a eklenir.

**Ek kurallar (10 Aralık paneli, mimari bulgusu F10).** Bir incelemecinin reddi aşamanın reddidir; çoğunluk oyu yoktur.
Şartlı onayda şartın karşılandığını **o şartı koyan incelemeci rolü** dar bir turda karar verir: yalnız kendi şartları,
ilgili fark ve test çıktısı; yeni tam inceleme açılmaz. İncelemecinin girdisi bir commit kimliği ve kararlardan arındırılmış
bir özettir (ne değişti, nerede); uygulayıcının gerekçesi ve önceki panel hükümleri verilmez.

## 7. İlk ölçüm: 30 zor AYT + 30 üniversite sorusu

**Soru:** döngü, aynı modelin tek başına çalışmasına göre (a) kullanıcıya sunulan yanlış cevabı azaltıyor mu, (b) kanıtlı
çözülen soru sayısını ne kadar koruyor?

**Kollar (eşleşmiş, aynı sorular):**
- **K0, model tek başına:** tek çağrı, cevap anahtarla harness'te puanlanır.
- **K0+, hesap eşitlenmiş model:** K1'in ortalama harcamasına eşit bütçeyle çoğunluk oylaması (aynı parayla adil kıyas).
- **K1, döngü:** §1 tam hâliyle, strateji kartları kapalı.
- **K2, döngü + kartlar:** K1 + ölçümü yapılacak kartlar (ilk turda en çok üç kart).

**Ölçütler:** sunulan cevaplar içinde yanlış oran (birincil; K1/K2'de yalnız "Kanıtlandı" düzeyi cevap sayılır), kanıtlı
çözülen sayı, "çözemedim" sayısı, soru başına harcama. Kesin sayılar ve güven aralıklarıyla; kollar arası fark McNemar
ile. 60 soru küçük bir örneklemdir: bu ölçüm yön gösterir, oran iddiası için yeterli değildir.

**Güç (10 Aralık paneli, ölçüm bulgusu F13).** Mühürlü yarı 30 sorudur. Hesaplar kesin binom üzerinden:

| Soru | Sıfır yanlış sunulduğunda yanlış oranının %95 tek yanlı üst sınırı |
|---|---|
| 15 | %18,1 |
| 30 | %9,5 |
| 60 | %4,87 |

| Uyuşmayan çift (birinde çözüldü, ötekinde çözülemedi) | İki yanlı p < 0,05 için ters yöndeki en çok çift |
|---|---|
| 6–8 | 0 |
| 9–11 | 1 |
| 12–13 | 2 |

Yani 30 soruda iki kol arasında anlamlı bir fark ancak en az 6 uyuşmayan çiftin hepsi aynı yöndeyse görülür. Küçük bir
etki bu ölçümde görülemez; "fark yok" sonucu "etki yok" diye yazılmaz. Kartların tek tek ablasyonu (§4) bu ölçekte güçsüzdür;
kart katkısı daha büyük bir kümeye kadar "kanıtlanmadı" kalır.

**Sorular:** eğitim verisine sızmış olma olasılığı düşük olsun diye yeni yayımlanmış ya da yeniden yazılmış (sayıları
değiştirilmiş) sorular; mevcut 280'lik set ve istem örnekleri dışarıda. Her sorunun anahtarı elle ve SymPy ile ayrıca
doğrulanır. Soruların yarısı geliştirme (döngü ayarı), yarısı mühürlü.

**Maliyet:** soru başına döngü ~4 tur × birkaç çağrı; tahmin 60 soru × 4 kol için 40–90 $ **[benim çıkarımım; önce 5
soruluk kalibrasyon]**. Harcama proje sahibinin onayından sonra, F3/F4 planındaki aşama ve tavan kurallarıyla
(`docs/F3F4_OLCUM_PLANI.md` §4–§5).

**Önkoşul:** F3 ölçümü. Döngünün (1) adımı F3'ün IR çıkarıcısıdır; çıkarıcının hatası bilinmeden döngünün hatası
yorumlanamaz.

## 8. Riskler

- **Biçimselleştirme hatası** (yanlış IR'a karşı sertifika): §1-(1) ikinci denetim; F3'ün karar uyumu sayısı bu riskin
  ölçüsüdür.
- **İlişkili hatalar** (çözücü ve denetçi aynı yanlışı yapar): farklı aile; kararı yalnız kapı verir.
- **Kütüphane kirlenmesi:** yalnız kapıdan geçen kayıt; doğrulayıcı değişince yeniden doğrulama; ölçüm soruları dışarıda.
- **Kıyas kümesine aşırı uyum:** geliştirme/mühürlü ayrımı; mühürlü kümeye göre düzeltme yapılırsa küme yenilenir.
- **Kapsam:** doğrulayıcının kapsamı dışındaki sorularda döngü yalnız "çözemedim (doğrulanamadı)" diyebilir; kapsam genişledikçe
  döngü güçlenir. Bu bilinçli bir bedeldir.

## 9. Uygulama sırası

**Düzeltme (10 Aralık 2026, panel, mimari bulgusu F14).** Önceki sıra kütüphaneyi karttan önce koyuyordu ve ücretsiz bir
ilk adımı atlıyordu. Yeni sıra:

1. **Ücretsiz uyarlanır kapı tekrarı.** Önbellekteki çözümlerle kapının bir arama kâhini gibi kullanıldığında ne kadar yanlış
   onay verdiği (D1'deki uyarlanır ölçüt): aynı çözümün k farklı bozulmuş sürümü kapıya sırayla sunulur, ilk CORRECT
   alınır. API harcaması yok.
2. Döngü iskeleti (1)–(6) `src/mathverify/agent/` altında, kartsız, kütüphanesiz; birim testleri kayıtlı çağrılarla.
3. `harness/run_loop.py` (koşu düzeneği, `run_f3`'ün ön kontrol ve defter kurallarıyla).
4. F3/F4 ölçümleri, 2–3 ile paralel (plan ayrı belgede).
5. Kart altyapısı (veri olarak, §11 D8) ve S1–S17'nin tetik/eylem tanımları.
6. Kütüphane (§3) en son, yeniden doğrulama betiğiyle.
7. İlk ölçüm (§7), önce 5 soruluk kalibrasyon. Her adımın sonunda panel (§6) ve proje sahibinin harcama onayı.

## 10. Kaynaklar (10 Aralık 2026'da birincil kaynaktan kontrol edildi)

- Zhang ve ark., "Humanize Olympiad Agents: A Multi-Session Workflow for Olympiad Problem Solving with Solve, Review, Wiki,
  Verify", arXiv 2610.13632 (v1, 9 Ekim 2026).
- Leang ve ark., "Magenta: Closing the Loop Between Mathematical Reasoning and Lean Verification", arXiv 2609.11319 (v1,
  10 Eylül 2026).
- Shao ve ark., DeepSeekMath-V2, arXiv 2511.22570 (27 Kasım 2025).
- Huang ve ark., "Large Language Models Cannot Self-Correct Reasoning Yet", arXiv 2310.01798.
- Lightman ve ark., "Let's Verify Step by Step", arXiv 2305.20050; ProcessBench, arXiv 2412.06559.
- AlphaGeometry, *Nature* 625:476–482 (2024); FunSearch, *Nature* 625:468–475 (2024); AlphaProof, *Nature* (2025).
- G. Pólya, *How to Solve It*; *Mathematics and Plausible Reasoning*. T. Tao, *Solving Mathematical Problems: A Personal
  Perspective* ve blog yazıları ("be sceptical of your own work", "ask yourself dumb questions"). J. Hadamard, *The
  Psychology of Invention in the Mathematical Field*. H. Poincaré, *Science and Method*. J. Ewing, "Paul Halmos: In His
  Own Words", *Notices of the AMS* (2007). A. Engel, *Problem-Solving Strategies*. R. Hamming, "You and Your Research"
  (1986). G.-C. Rota, "Ten Lessons I Wish I Had Been Taught" (1997).
- STAR-PólyaMath (arXiv 2605.19338) bir orkestratör çalışmasıdır, Pólya'nın sezgisel kurallarını uygulamaz; bu yüzden
  kartlara kaynak yapılmadı.
- Birincil kaynağı bulunamadığı için kullanılmayanlar: Pólya'ya atfedilen "çözebileceğin daha kolay bir problem vardır,
  onu bul"; Halmos'a atfedilen "bütün büyük matematiğin kaynağı özel durumdur"; "Don't just read it; fight it!" (yalnız
  ikincil kaynakta); Grothendieck'in "yükselen deniz"i; Zeitz'ın metni; Engel'in 3./4. bölüm girişleri; Poincaré'nin
  Fransızca özgün metni.

## 11. Değişmezler ve arayüzler (10 Aralık paneli; döngü kodundan önce)

Mimari incelemecinin şartları. Döngü kodu yazılmadan önce bunlar tasarımın değişmezleridir; her biri bir testle korunur.
Hepsi **[tasarım, denenmedi]**.

- **D1, kapı arama kâhini olmaz.** Kapı yanlış adayları reddederken çözücüye bilgi sızdırırsa, döngü kapının zayıf
  noktalarını arayıp bulan bir arama olur: tek bir çözümde %0 olan yanlış onay, k denemede birikir. Bu yüzden (i) çözücüye
  yalnız çürütülen adımın kimliği ve karşı örnek gider; (ii) yanlış onay ölçütü uyarlanırdır: soru başına bütün denemeler
  içinde herhangi biri yanlış cevaba CORRECT aldıysa soru yanlış onaylıdır; (iii) deneme sayısı (N) raporda her oranın
  yanında durur; (iv) kurulacak kabul kapısı `solution_verdict`'i okuyacak, `verdict`'i değil (DECISIONS §101); bugün
  kodda bir kabul kapısı yok, `solution_verdict`'i yalnız `harness/metrics.py` okur (§103, §106). `argument` ve
  `argument_gaps` çözücüye **hiç** gönderilmez: durum, yazılan bir değerin sertifikalı cevaba eşit olup olmadığını
  (`reaches_answer` / `claims_verified`) ve hangi iddianın okunamadığını söyler, yani tam olarak bir kâhinin vereceği
  bilgidir. `unchecked_claim_refuted` da çözücüye iletilmez; (i)'deki çürütülen adım kimliği yalnız `eq`/`compute`
  adımları içindir.
- **D2, IR donar.** IR çıkarımından sonra IR'ın özeti (hash) kayda yazılır; döngü boyunca değişmez. Özet, IR'ın
  kanonik serileştirmesinin SHA-256'sıdır: `json.dumps(ir, sort_keys=True, ensure_ascii=False, separators=(",", ":"))`,
  UTF-8; sayılar metin olarak (SymPy `srepr`) tutulur ki kayan nokta biçimi özeti değiştirmesin. Biçimselleştirme
  hatası teşhisinde en çok bir yeniden çıkarım yapılır ve kayıt `ir_revised` bayrağı taşır. Bayraklı sorular ayrı sayılır.
- **D3, denetçi tek bir görünümden okur.** Denetçinin gördüğü metin `redacted_view(candidate)` adlı tek işlevden geçer
  (bugün bu iş dağınık: `critic/critique.py` içindeki `_steps_text`, `resolve/cross_family.py` içindeki `_sanitize`;
  ikisi bu işlevde birleşir). Testi:
  düz metin gerekçe hiçbir denetçi isteminde görünmez.
- **D4, aile ayrımı kodda doğrulanır.** Çözücü ve denetçi aynı aileden seçilirse koşu başlamaz (bugünkü L4 kuralının döngüye
  taşınması).
- **D5, paket ve sınırlar.** Döngü `src/mathverify/agent/` paketindedir. Bağımlılık tek yönlüdür: `agent` doğrulayıcıyı
  çağırır, doğrulayıcı `agent`'ı içe aktarmaz (içe aktarma yönü testi). Bütçe bir nesnedir ve çağrıdan **önce** tahmini
  maliyeti ayırır; ayrılamazsa çağrı yapılmaz. Aynı istemin k örneği önbellekte ayrı tutulsun diye örnek sırası önbellek
  anahtarına girer. Her deneme tek bir kayıt türüdür (aday, kapı kararı, teşhis, maliyet, model).
- **D6, kütüphane kaydı ipucudur, öncül değildir.** Geri çağrılan kayıt çözücüye "denenebilecek yöntem" olarak verilir; kapı
  kaydı kanıt yerine kabul etmez, kayıttaki sonuç her çözümde yeniden doğrulanır.
- **D7, kütüphane çürümeyi bilir.** Her kayıt doğrulayıcı commit'ini ve kapı sürümünü taşır; `scripts/reverify.py` bütün
  kayıtları yeni commit'te yeniden doğrular. Mühürlü kümenin dosya özetleri bir manifestte tutulur; kütüphaneye mühürlü bir
  sorudan kayıt girerse test düşer.
- **D8, kartlar veridir.** Strateji kartları kodda dallanma değil, veri dosyasıdır; çözücüye mevcut `method_hint` alanından
  verilir, soru başına en çok 3 kart. Kart eklemek kod değişikliği gerektirmez; her kartın kimliği kayda yazılır.
- **D9, model kilidi.** İzin verilen modeller tek bir listede (`ALLOWED_MODELS`; Haiku yok). Hizmet veren model istenenden
  farklıysa kayıt bayraklanır ve önbelleğe yazılmaz; ücretli koşu ön kontrolden geçmeden başlamaz. Bu maddenin F3 kısmı
  10 Aralık'ta kodlandı (`llm/base.py`: `SpendLedger`, `cacheable`; `harness/run_f3.py`: `_preflight`).
  **Düzeltme (10 Aralık, ikinci teyit turu):** listenin adı `MEASUREMENT_MODELS`'tir ve tek yeri `llm/base.py`'dir
  (`ALLOWED_MODELS` adı hiç kodlanmadı). Ön kontrol iki ücretli düzeneğin ortak modülündedir (`harness/preflight.py`):
  `run_f3` ve aşama 4'ün harcadığı `run_solver` aynı denetimleri koşar; sabitlenmiş (override) bir sağlayıcı
  istemcisinin modeli de denetlenir. Tarihli kimlik (`claude-opus-5-5-20261201` gibi) fiyat ve önbellek için takma
  ada indirgenir (`canonical_model`); aynı takma adın iki farklı tarihli sürümü aynı sayılır, bu bilinen bir sınırdır.

## 12. Dış öneri değerlendirmesi (11 Aralık 2026)

Bir başka ajanın üç önerisi (gerçek hata kaynağı, deneme sınırı ve iki kapı, aynı sağlayıcıdan hakemler) bu belge,
`docs/F3F4_OLCUM_PLANI.md` §3 (S2a, S2b) ve §11 D1 ile karşılaştırıldı. Aritmetik kesin binom üst sınırıyla
(1 − 0,05^(1/n)) yeniden hesaplandı: 0/129 → %2,30; %1 için 299; %0,3 için 998; deneme sınırları 0,43 / 1,01 / 3,35;
k = 8 için 2385, hepsi doğru. Tek düzeltme: p = %2,4, k = 8 için 1 − (1 − p)^k = %17,7 (öneride %17,5). Ek bilgi:
sentetik yakalama 18/22'nin Wilson %95 aralığı %61,5–%92,7'dir; sentetik yakalama gücü de dar bilinmiyor.

**Zaten planda olanlar.** Gerçek çözücü hataları S2a'dır (düşük çaba ve başka aile); geliştirme/mühürlü bölme, soru
düzeyinde bölme ve ≥ 299 hedefi S2b'dedir; S2b'nin doğrulayıcının en iyi bildiği hatalara kaydığı (panel F7) yazılıdır.
Deneme sayısıyla biriken yanlış onay D1'dir; ölçütü zaten uyarlanır (soru başına herhangi bir denemede yanlış CORRECT)
ve ücretsiz ölçümü §9 adım 1'dir. Aynı sağlayıcı sınırı F3 raporunda işaretlidir.

**Reddedilen kısım.** 1 − (1 − p)^k bir güvenlik sınırı olarak kullanılmaz; "k ≤ 3,35" gibi bir deneme sınırı
yazılmaz [benim çıkarımım]. Formül denemelerin bağımsız ve p'nin sabit olduğunu varsayar; ikisi de tutmaz. Bir sorunun
denemeleri aynı IR'ı ve aynı deterministik çekirdeği paylaşır, bu yüzden bağımlıdır; bu riski formülün altına iter.
Döngü kapının geri bildirimine göre aday değiştirir, bu yüzden pasif hatalarda ölçülen p seçilmiş adaylar için geçmez;
bu riski formülün üstüne iter. Hangi etkinin baskın olduğu ölçülmeden bilinemez. Geçerli tek sayı D1'in uyarlanır
ölçütüdür.

**Benimsenenler (hepsi [tasarım, denenmedi]).**

- **E1, iki kapı.** Döngü içindeki kapı *geri bildirim kapısıdır* ve sınırsız sorgulanabilir; hatası yalnız verimi
  düşürür. *Kabul kapısını* döngü hiç sorgulamaz: son aday için bir kez çağrılır ve reddi **kesindir** (yeniden deneme
  yok, çıkış "çözemedim"). Kesin olmazsa kabul kapısı da k kez sorgulanır ve ayrım anlamını yitirir.
- **E2, kabul kapısında bağımsız IR.** Kabul kapısı IR'ı soru metninden farklı bir istemle (mümkünse başka bir modelle)
  yeniden çıkarır ve D2'deki dondurulmuş IR'la karşılaştırır. Karşılaştırma ham özetle değil `harness/align.py`'nin
  eşlemesiyle yapılır: ham özet yalnız değişken adları farklı olan doğru çıkarımlarda da ayrışır (aşama 2'de 14 kayıt ad
  farkı taşıyordu) ve gereksiz çekimserlik üretir. Eşleme `unique` değilse çıkış "çözemedim (biçimselleştirme
  belirsiz)"dir. Gerekçe: aşama 2'deki tek yanlış onay (`tyt-say-016`) el IR'ıyla çürütülen bir adımın çıkarılmış IR'la
  okunmadan geçmesiydi; IR adlandırması ile adım bağlama birlikte (DECISIONS §98, §99).
- **E3, çekirdeği paylaşmayan bir denetim.** İki kapı aynı deterministik çekirdeği paylaşır, yani ortak kör noktaları
  vardır. Kabul kapısına çekirdekten geçmeyen bir denetim eklenir: nihai cevabın, yeniden çıkarılan IR'ın koşullarına
  sayısal yerine konması. Kör noktayı kapatmaz, yalnız daraltır.
- **E4, ölçülecek koşullu oran.** Kabul kapısının yanlış onay oranı pasif hatalarda değil, **geri bildirim kapısından
  geçmiş adaylarda** ölçülür, çünkü kabul kapısına yalnız bunlar ulaşır. §9 adım 1'in tekrarı bu oranı ücretsiz verir:
  geri bildirim kapısının ilk CORRECT verdiği bozulmuş adaylardan kaçını kabul kapısının reddettiği. Bu yüzden §9 adım 1,
  gerçek hata üretiminden (aşağıda E5) önce koşar; sonucu E5'in hangi hata sınıflarına ağırlık vereceğini belirler.
- **E5, gerçek hata kümesine iki tabaka.** S2a'ya ek olarak güçlü çözücünün **kendi** hataları, onu yanıltacak kadar
  zor sorularda toplanır. Zayıf model veya düşük çaba hataları ayrı tabaka olarak raporlanır, havuzlanmaz; iki tabaka
  farklı hata dağılımlarıdır. Örneklem hedefleri soru değil **mühürlü yarıdaki yanlış çözüm** sayısıdır: %1 iddiası
  için 299, %0,3 için 998 yanlış çözüm. Bu yüzden üretimden önce verim (soru başına yanlış çözüm oranı) ve maliyet kalan
  bütçeye karşı küçük bir kalibrasyonla tahmin edilir; harcama proje sahibinin onayıyla.
- **E6, "doğru cevap, yanlış akıl yürütme".** Ne S2a (adım etiketi yok) ne S2b (yalnız SymPy'nin kanıtlayabildiği
  bozmalar) bu sınıfı ölçer. Aşama 2'de gözlenen tek yanlış onay tam bu sınıftandır (`tyt-say-016`: doğru cevap,
  yanlış `3*n = 74` adımı; DECISIONS §98.2), yani bu sınıf varsayımsal değil, şimdiye dek görülen tek kaçaktır.
  Etiketi SymPy veremez; insan etiketi gerekir. Önce tanım: kapı **cevabı** mı onaylar,
  **çözümü** mü? Çözüm onaylanıyorsa yanlış adımlı doğru cevap bir yanlış onaydır. Hazır dış aday: ProcessBench (arXiv
  2412.06559; insan etiketli ilk hatalı adım). Yalnız özeti okundu; İngilizce yarışma soruları olduğu ve IR çıkarımı API
  harcaması gerektirdiği için kullanımı ayrı bir maliyet kararıdır.
- **E7, oranın tanımı.** "%1 yanlış onay" iki şey olabilir: yanlış aday başına ya da soru başına (D1). Örneklem
  büyüklüğü buna göre değişir; her raporda hangisi olduğu yazılır.
- **E8, aynı sağlayıcı.** Başka bir model ailesi yeni bir anahtar ve harcama demektir, proje sahibinin kararıdır.
  O karara kadar her raporda iki hakemin de aynı sağlayıcıdan olduğu sınır olarak yazılır. E2'nin yeniden çıkarımı başka
  aile kullanabilirse en çok orada değer üretir.

**Sıra.** §9 adım 1 (ücretsiz, E4'ün ölçümüyle) → HANDOFF'taki ücretsiz yeniden denetim → aşama 3 → E5/E6 (kalibrasyon
ve onaydan sonra) → döngü iskeleti (E1–E3 arayüzleriyle). E8 her aşamada not edilir.
