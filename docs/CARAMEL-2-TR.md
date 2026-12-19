# Caramel-2 Türkçe Uyarlama - Fizibilite Planı

> Soru: Caramel-2'yi (naklecha/Cloudy, 1.1B TTS, Apache-2.0) Türkçe konuşacak şekilde
> uyarlayabilir miyiz? Kısa cevap: **çeviri değil, model uyarlaması**. Tokenizer hazır;
> darboğaz eğitim kodu, Türkçe veri ve 6 GB VRAM. Bu doküman planı ve bilinen gerçekleri tutar.

## Model gerçekleri (doğrulanmış)

- 1.1B parametreli flow-matching TTS; iki İngilizce ses (`caramel-2-female` varsayılan, `caramel-2-male`), 6 ton, `<p:200>` duraklama ipuçları. Yalnızca İngilizce eğitilmiş.
- Orijinal kod MLX/Mac odaklı; bu makinede PyTorch portu (`.tts/caramel-2-torch`, sanjeevafk) kullanılıyor.
- Elimizdeki port **yalnızca çıkarım**: eğitim döngüsü (optimizer/backward/loss) yok - `grep` ile doğrulandı.
- Donanım: RTX 3050 Laptop, 6 GB VRAM; sürücü 617.42 (CUDA 12.x uyumlu).

## Tokenizer Türkçe kapsamı (ölçüm)

`.tts/weights/tokenizer.json` üzerinde:

| Ölçüm | Sonuç |
|---|---|
| Tip | BPE, 73.440 token |
| byte_fallback | **true** (bilinmeyen karakter baytlara düşer) |
| Türkçe karakterler (ş ğ ı İ ç ö ü Ş Ğ Ç Ö Ü â î û) | **hepsi tek token olarak var** |

Yani metin tarafı Türkçe'yi temsil edebiliyor; sorun akustik modelin Türkçe konuşma görmemiş olması.

## Uyarlamanın zorunlu bileşenleri

1. **Eğitim kodu** - elimizde yok.
   - Kaynaklar: `ncky/caramel-cuda` ("voice adapter training" iddiası), topluluk çatalları. Bulunamamazsa flow-matching + dil modeli eğitim döngüsünü kendimiz yazmamız gerekir (mimari açık, ağırlıklar safetensors).
2. **Türkçe veri** - açık lisanslı, temiz, tek konuşmacı TTS korpusu.
   - Hedef: en az 5-20 saat, 48 kHz'e yeniden örneklenebilir, transkriptli.
   - Adaylar: Common Voice TR (gürültülü, çok konuşmacı), açık Türkçe TTS setleri (lisans kontrolü şart).
3. **VRAM stratejisi** - 6 GB'de tam fine-tune gerçekçi değil.
   - Adapter/LoRA, dondurulmuş taban, gradient checkpointing, bf16.
   - En ucuz yol: yalnızca **voice embedding** (`voices.safetensors` içindeki vektör) + küçük adapter eğitimi.
4. **Değerlendirme**
   - Türkçe ASR ile WER (Türkçe tanıma için Whisper kullanılabilir - projede zaten tercih edilen STT).
   - Doğallık: UTMOS benzeri skor + dinleme testleri; ünlü uyumu ve vurgu hatalarına ayrı bakılmalı.

## Aşamalı plan

| Aşama | İş | Çıkış kriteri |
|---|---|---|
| 0 | Bu plan (fizibilite) | Karar: devam / dur |
| 1 | Eğitim kodu araştırması (caramel-cuda, çatallar, dis gönderiler) | Çalışan bir eğitim girişi bulundu mu? |
| 2 | Türkçe veri seti seçimi + lisans kontrolü | >= 5 saat temiz veri |
| 3 | Ön işleme: 48 kHz mono, transkript temizliği, train/val ayrımı | Veri hattı tekrarlanabilir |
| 4 | Adapter eğitimi (6 GB stratejisi) | En az bir anlamlı Türkçe cümle |
| 5 | Değerlendirme (WER + dinleme) | WER < %20 hedef, dinlemede kabul |
| 6 | Karar: ürüne al / Piper gibi Türkçe TTS ile devam et | - |

## Alternatifler (uyarlama pahalıysa)

- **Piper** (`tr_TR-*` sesleri): küçük, offline, CPU'da hızlı - ürün için en düşük risk.
- **XTTS v2**: çok dilli + ses klonlama; 2 GB model, 6 GB VRAM'de sınırda.

## Riskler

- Eğitim kodu bulunamaması (en büyük risk - iş 5-50x büyür).
- Veri lisansı ve kalitesi.
- 6 GB VRAM: eğitim çok yavaş olabilir; bulut GPU seçeneği kullanıcı kararıdır.
- Kalite: 1.1B model İngilizce için ayarlandı; Türkçe fonetikte (ünlü uyumu, vurgu) düşük kalite beklenir.

## Hemen yapılabilecekler (bu makinede)

- [x] Tokenizer kapsama ölçümü (yukarıdaki tablo).
- [ ] TTS kurulumu bitince çıkarım gecikmesi/VRAM ölçümü (fp32 vs bf16, cuda vs cpu).
- [ ] `ncky/caramel-cuda` içindeki eğitim/adapter kodunun incelenmesi.
- [ ] Türkçe veri seti adaylarının listelenmesi + lisans tablosu.
