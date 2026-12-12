# -*- coding: utf-8 -*-
"""
UÇAK BİLETİ KONTROL BOTU - BULUT TARAFI
=======================================
Bu dosya GitHub Actions üzerinde her 10 dakikada bir çalışır (PC kapalı olsa bile).
Yapay zeka KULLANMAZ, yani AI limitini hiç yemez.

Yaptığı iş:
  1) ayarlar.json dosyasındaki rotaları okur
  2) Aviasales (Travelpayouts) API'den en ucuz gidiş-dönüş biletlerini çeker
  3) Senin esnek kurallarına (tarih aralığı, kalış süresi, gün, aktarma) göre süzer
  4) En ucuz bilet eşiğin altındaysa Google Flights'tan canlı fiyatla doğrular
  5) Telegram ve/veya e-posta ile bildirim gönderir
  6) Aynı bilet için 10 dakikada bir tekrar tekrar mesaj atmamak için durum.json'a not alır
"""

import json          # JSON dosyalarını okuyup yazmak için
import os            # Ortam değişkenlerini (GitHub Secrets) okumak için
import smtplib       # E-posta göndermek için
import ssl           # Güvenli e-posta bağlantısı için
import sys           # Konsola hata yazmak için
import time          # Bekleme (rate limit) için
from datetime import date, datetime, timedelta, timezone
from email.mime.text import MIMEText
from pathlib import Path

import requests      # İnternetten veri çekmek için

# ---------------------------------------------------------------------------
# DOSYA YOLLARI
# ---------------------------------------------------------------------------
# Bu dosya "bulut/" klasöründe; ayarlar ve durum dosyaları deponun kök klasöründe
KOK = Path(__file__).resolve().parent.parent
AYAR_DOSYASI = KOK / "ayarlar.json"          # Masaüstü panelden gönderilen ayarlar
DURUM_DOSYASI = KOK / "durum.json"           # Hangi fiyat için bildirim attığımızın kaydı
SONUC_DOSYASI = KOK / "son_sonuclar.json"    # Panelde gösterilecek son bulunan fiyatlar

# ---------------------------------------------------------------------------
# GİZLİ BİLGİLER (GitHub Secrets'tan ortam değişkeni olarak gelir)
# ---------------------------------------------------------------------------
TP_TOKEN = os.getenv("TP_TOKEN", "").strip()                  # Travelpayouts API anahtarı
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()      # Telegram bot anahtarı
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()  # Mesajın gideceği sohbet
MAIL_ADRES = os.getenv("MAIL_ADRES", "").strip()              # Gönderen Gmail adresi
MAIL_SIFRE = os.getenv("MAIL_SIFRE", "").strip()              # Gmail "uygulama şifresi"
MAIL_ALICI = os.getenv("MAIL_ALICI", "").strip() or MAIL_ADRES  # Alıcı (boşsa kendine)
TEST_MODU = os.getenv("TEST_BILDIRIM", "").lower() == "true"  # Panelden "Test" basılınca

AVIASALES_URL = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
GUN_ADLARI = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"]


# ---------------------------------------------------------------------------
# YARDIMCI FONKSİYONLAR
# ---------------------------------------------------------------------------
def json_oku(yol, varsayilan):
    """JSON dosyasını okur; dosya yoksa ya da bozuksa varsayılan değeri döndürür."""
    try:
        return json.loads(yol.read_text(encoding="utf-8"))
    except Exception:
        return varsayilan


def json_yaz(yol, veri):
    """Veriyi Türkçe karakterleri bozmadan, okunaklı biçimde JSON olarak yazar."""
    yol.write_text(json.dumps(veri, ensure_ascii=False, indent=2), encoding="utf-8")


def tarih_coz(metin):
    """'2027-03-15' gibi bir metni date nesnesine çevirir."""
    return datetime.strptime(metin[:10], "%Y-%m-%d").date()


def aylari_listele(ilk, son):
    """İki tarih arasındaki ayları '2027-03' biçiminde listeler (API ay bazında arar)."""
    aylar = []
    y, a = ilk.year, ilk.month
    while (y, a) <= (son.year, son.month):
        aylar.append(f"{y:04d}-{a:02d}")
        a += 1
        if a == 13:          # Aralıktan sonra yeni yıla geç
            y, a = y + 1, 1
    return aylar


def para(fiyat, birim="TRY"):
    """5000 -> '5.000 TL' biçiminde okunaklı fiyat yazar."""
    simge = {"TRY": "TL", "EUR": "€", "USD": "$"}.get(birim, birim)
    return f"{int(round(fiyat)):,}".replace(",", ".") + f" {simge}"


def kodlar(deger):
    """'IST, SAW' veya ['IST','SAW'] -> ['IST','SAW'] (büyük harf, boşluksuz)."""
    if isinstance(deger, str):
        deger = deger.split(",")
    return [k.strip().upper() for k in deger if k.strip()]


# ---------------------------------------------------------------------------
# 1) AVIASALES'TEN FİYAT ÇEKME
# ---------------------------------------------------------------------------
def aviasales_ara(kalkis, varis, ay, birim, sadece_direkt):
    """
    Belirli bir ayda kalkan gidiş-dönüş biletlerini çeker.
    Not: Bu veriler Aviasales kullanıcılarının son 48 saatteki aramalarından gelir
    (canlı değil); bu yüzden ucuz bulunca Google ile doğruluyoruz.
    """
    parametreler = {
        "origin": kalkis,
        "destination": varis,
        "departure_at": ay,               # Örn. 2027-03 -> Mart ayının tamamı
        "one_way": "false",               # Gidiş-dönüş
        "direct": "true" if sadece_direkt else "false",
        "sorting": "price",               # Ucuzdan pahalıya
        "unique": "false",
        "limit": 1000,
        "page": 1,
        "currency": birim.lower(),
        "token": TP_TOKEN,
    }
    for deneme in range(3):               # Ağ hatasında 3 kez dene
        try:
            yanit = requests.get(AVIASALES_URL, params=parametreler, timeout=30)
            if yanit.status_code == 429:  # Çok sık istek -> biraz bekle
                time.sleep(5)
                continue
            yanit.raise_for_status()
            veri = yanit.json()
            if not veri.get("success", True):
                raise RuntimeError(veri.get("error", "Aviasales hata döndürdü"))
            return veri.get("data", [])
        except Exception as hata:
            son_hata = hata
            time.sleep(2)
    raise RuntimeError(f"Aviasales {kalkis}->{varis} {ay}: {son_hata}")


def bilet_uygun_mu(bilet, rota):
    """Bir biletin rotadaki esnek kurallara uyup uymadığını kontrol eder."""
    if not bilet.get("return_at"):        # Dönüşü olmayan bileti atla
        return False
    gidis = tarih_coz(bilet["departure_at"])
    donus = tarih_coz(bilet["return_at"])

    # Gidiş tarihi seçilen aralıkta mı?
    if not (tarih_coz(rota["gidis_ilk"]) <= gidis <= tarih_coz(rota["gidis_son"])):
        return False

    # Kalış süresi (gece sayısı) min-max arasında mı?
    gece = (donus - gidis).days
    if not (int(rota.get("kalis_min", 1)) <= gece <= int(rota.get("kalis_max", 30))):
        return False

    # Sadece belirli günlerde gitmek istiyorsa (boş liste = her gün olur)
    gidis_gunleri = rota.get("gidis_gunleri") or []
    if gidis_gunleri and gidis.weekday() not in gidis_gunleri:
        return False
    donus_gunleri = rota.get("donus_gunleri") or []
    if donus_gunleri and donus.weekday() not in donus_gunleri:
        return False

    # Aktarma sayısı sınırı (9 = fark etmez)
    en_fazla = int(rota.get("max_aktarma", 9))
    if int(bilet.get("transfers", 0)) > en_fazla or int(bilet.get("return_transfers", 0)) > en_fazla:
        return False
    return True


def rota_en_ucuz(rota, birim):
    """Bir rotadaki tüm kalkış/varış/ay kombinasyonlarını tarayıp en ucuz uygun bileti bulur."""
    ilk, son = tarih_coz(rota["gidis_ilk"]), tarih_coz(rota["gidis_son"])
    bugun = date.today()
    if son < bugun:                       # Tarih aralığı geçmişte kalmışsa arama yapma
        return None, 0
    ilk = max(ilk, bugun)

    sadece_direkt = int(rota.get("max_aktarma", 9)) == 0
    en_iyi, toplam = None, 0
    for kalkis in kodlar(rota["kalkis"]):
        for varis in kodlar(rota["varis"]):
            for ay in aylari_listele(ilk, son):
                for bilet in aviasales_ara(kalkis, varis, ay, birim, sadece_direkt):
                    toplam += 1
                    if bilet_uygun_mu(bilet, rota) and (en_iyi is None or bilet["price"] < en_iyi["price"]):
                        en_iyi = bilet
                time.sleep(0.3)           # API'ye nazik davran
    return en_iyi, toplam


# ---------------------------------------------------------------------------
# 2) GOOGLE FLIGHTS İLE CANLI DOĞRULAMA (sadece eşik altı bulununca çalışır)
# ---------------------------------------------------------------------------
def google_dogrula(bilet, rota, birim, canli=True):
    """
    Aviasales'in bulduğu tarihler için Google Flights'taki güncel en düşük
    gidiş-dönüş fiyatını getirir. Hata olursa (engellenme vb.) None döner,
    bot yine de çalışmaya devam eder.
    Dönen değer: (fiyat veya None, google linki)
    """
    gidis = bilet["departure_at"][:10]
    donus = bilet["return_at"][:10]
    kalkis = bilet.get("origin_airport") or bilet["origin"]
    varis = bilet.get("destination_airport") or bilet["destination"]
    # Her durumda tıklanabilir bir Google araması linki hazırla
    link = ("https://www.google.com/travel/flights?q="
            + requests.utils.quote(f"Flights from {kalkis} to {varis} on {gidis} through {donus}"))
    if not canli:                                # Doğrulama kapalıysa sadece linki ver
        return None, link
    try:
        from fast_flights import FlightQuery, Passengers, create_query, get_flights

        en_fazla = int(rota.get("max_aktarma", 9))
        aktarma = None if en_fazla >= 9 else en_fazla
        sorgu = create_query(
            flights=[
                FlightQuery(date=gidis, from_airport=kalkis, to_airport=varis, max_stops=aktarma),
                FlightQuery(date=donus, from_airport=varis, to_airport=kalkis, max_stops=aktarma),
            ],
            trip="round-trip",
            seat="economy",
            passengers=Passengers(adults=1),
            language="tr",
            currency=birim,
        )
        link = sorgu.url()                       # Birebir aynı aramanın linki
        sonuclar = get_flights(sorgu)
        fiyatlar = [s.price for s in sonuclar if getattr(s, "price", 0)]
        return (min(fiyatlar) if fiyatlar else None), link
    except Exception as hata:
        print(f"  Google doğrulaması yapılamadı: {hata}", file=sys.stderr)
        return None, link


# ---------------------------------------------------------------------------
# 3) BİLDİRİM GÖNDERME
# ---------------------------------------------------------------------------
def telegram_gonder(metin):
    """Telegram botu üzerinden telefona mesaj gönderir."""
    if not (TELEGRAM_TOKEN and TELEGRAM_CHAT_ID):
        print("  Telegram bilgileri eksik, atlandı.", file=sys.stderr)
        return False
    yanit = requests.post(
        f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
        json={"chat_id": TELEGRAM_CHAT_ID, "text": metin, "parse_mode": "HTML",
              "disable_web_page_preview": True},
        timeout=20,
    )
    if not yanit.ok:
        print(f"  Telegram hatası: {yanit.text}", file=sys.stderr)
    return yanit.ok


def eposta_gonder(konu, metin_html):
    """Gmail üzerinden e-posta gönderir (Gmail 'uygulama şifresi' gerekir)."""
    if not (MAIL_ADRES and MAIL_SIFRE):
        print("  E-posta bilgileri eksik, atlandı.", file=sys.stderr)
        return False
    mesaj = MIMEText(metin_html.replace("\n", "<br>"), "html", "utf-8")
    mesaj["Subject"] = konu
    mesaj["From"] = MAIL_ADRES
    mesaj["To"] = MAIL_ALICI
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context()) as sunucu:
            sunucu.login(MAIL_ADRES, MAIL_SIFRE)
            sunucu.send_message(mesaj)
        return True
    except Exception as hata:
        print(f"  E-posta hatası: {hata}", file=sys.stderr)
        return False


def bildir(ayarlar, konu, metin):
    """Ayarlarda açık olan tüm kanallardan bildirim gönderir."""
    kanallar = ayarlar.get("bildirim", {})
    basarili = False
    if kanallar.get("telegram", True):
        basarili |= telegram_gonder(f"<b>{konu}</b>\n\n{metin}")
    if kanallar.get("eposta", False):
        basarili |= eposta_gonder(konu, metin)
    return basarili


def mesaj_hazirla(rota, bilet, birim, google_fiyat, google_link):
    """Telefona gidecek bildirim metnini hazırlar."""
    gidis = tarih_coz(bilet["departure_at"])
    donus = tarih_coz(bilet["return_at"])
    aktarma = lambda n: "direkt" if int(n) == 0 else f"{n} aktarma"
    satirlar = [
        f"✈️ {bilet['origin']} ⇄ {bilet['destination']}  ({rota.get('ad', '')})",
        f"💰 <b>{para(bilet['price'], birim)}</b>  (eşik: {para(rota['esik'], birim)})",
        f"🛫 Gidiş: {gidis:%d.%m.%Y} {GUN_ADLARI[gidis.weekday()]} – {aktarma(bilet.get('transfers', 0))}",
        f"🛬 Dönüş: {donus:%d.%m.%Y} {GUN_ADLARI[donus.weekday()]} – {aktarma(bilet.get('return_transfers', 0))}",
        f"🌙 {(donus - gidis).days} gece   🏷️ Havayolu: {bilet.get('airline', '?')}",
    ]
    if google_fiyat:
        isaret = "✅" if google_fiyat <= rota["esik"] else "⚠️"
        satirlar.append(f"{isaret} Google Flights şu an: {para(google_fiyat, birim)}")
    else:
        satirlar.append("ℹ️ Google'da doğrulanamadı, linkten kontrol et.")
    satirlar.append("")
    satirlar.append(f'🔗 <a href="https://www.aviasales.com{bilet.get("link", "")}">Aviasales\'te aç</a>')
    satirlar.append(f'🔗 <a href="{google_link}">Google Flights\'ta aç</a>')
    return "\n".join(satirlar)


# ---------------------------------------------------------------------------
# 4) ANA AKIŞ
# ---------------------------------------------------------------------------
def main():
    ayarlar = json_oku(AYAR_DOSYASI, {})
    durum = json_oku(DURUM_DOSYASI, {})
    eski_sonuc = json_oku(SONUC_DOSYASI, {})
    birim = ayarlar.get("para_birimi", "TRY")
    tekrar_saat = float(ayarlar.get("tekrar_bildirim_saat", 24))
    simdi = datetime.now(timezone.utc)

    # Panelden "Test bildirimi" istendiyse sadece test mesajı gönder
    if TEST_MODU:
        ok = bildir(ayarlar, "Test bildirimi ✅",
                    "Uçak bileti botun çalışıyor. Ucuz bilet bulunca buraya mesaj gelecek. 🎉")
        print("Test bildirimi gönderildi." if ok else "Test bildirimi gönderilemedi!")
        return

    if not TP_TOKEN:
        print("HATA: TP_TOKEN (Travelpayouts anahtarı) tanımlı değil.", file=sys.stderr)

    sonuclar, hatalar = [], []
    for rota in ayarlar.get("rotalar", []):
        if not rota.get("aktif", True):
            continue
        anahtar = rota.get("id") or rota.get("ad")
        print(f"▶ {rota.get('ad')} taranıyor...")
        try:
            bilet, toplam = rota_en_ucuz(rota, birim)
        except Exception as hata:
            hatalar.append(f"{rota.get('ad')}: {hata}")
            print(f"  HATA: {hata}", file=sys.stderr)
            continue
        print(f"  {toplam} bilet incelendi.")

        if bilet is None:
            sonuclar.append({"id": anahtar, "ad": rota.get("ad"), "bulundu": False})
            continue

        esik_alti = bilet["price"] <= float(rota["esik"])
        sonuclar.append({
            "id": anahtar, "ad": rota.get("ad"), "bulundu": True,
            "fiyat": bilet["price"], "esik": rota["esik"], "esik_altinda": esik_alti,
            "kalkis": bilet.get("origin_airport") or bilet["origin"],
            "varis": bilet.get("destination_airport") or bilet["destination"],
            "gidis": bilet["departure_at"][:10], "donus": bilet["return_at"][:10],
            "havayolu": bilet.get("airline"), "aktarma": bilet.get("transfers", 0),
            "link": "https://www.aviasales.com" + bilet.get("link", ""),
        })

        if not esik_alti:
            # Fiyat tekrar eşiğin üstüne çıktıysa kaydı sil; tekrar düşünce yine haber verilsin
            durum.pop(anahtar, None)
            continue

        # Aynı fiyat için tekrar tekrar mesaj atmamak:
        # - daha önce bildirim yoksa, veya
        # - fiyat önceki bildirimden en az %2 daha düştüyse, veya
        # - son bildirimden bu yana ayarlanan saat geçtiyse -> bildir
        onceki = durum.get(anahtar)
        bildirilsin = True
        if onceki:
            gecen_saat = (simdi - datetime.fromisoformat(onceki["zaman"])).total_seconds() / 3600
            daha_ucuz = bilet["price"] < onceki["fiyat"] * 0.98
            bildirilsin = daha_ucuz or gecen_saat >= tekrar_saat
        if not bildirilsin:
            print("  Eşik altında ama zaten bildirildi.")
            continue

        # Google doğrulaması açıksa canlı fiyata bak; kapalıysa sadece link hazırla
        google_fiyat, google_link = google_dogrula(
            bilet, rota, birim, canli=ayarlar.get("google_dogrulama", True))

        # İstenirse: Google pahalı gösteriyorsa (fiyat gitmiş) bildirim atma
        if (ayarlar.get("sadece_dogrulananlar", False) and google_fiyat
                and google_fiyat > float(rota["esik"])):
            print(f"  Google fiyatı ({google_fiyat}) eşiğin üstünde, bildirim atılmadı.")
            continue

        metin = mesaj_hazirla(rota, bilet, birim, google_fiyat, google_link)
        if bildir(ayarlar, f"🔥 Ucuz bilet: {para(bilet['price'], birim)}", metin):
            durum[anahtar] = {"fiyat": bilet["price"], "zaman": simdi.isoformat()}
            print("  Bildirim gönderildi.")

    # GitHub, 60 gün hiç değişiklik olmayan depolarda zamanlayıcıyı durdurur.
    # Bunu engellemek için ayda bir küçük bir değişiklik yapıyoruz.
    durum["_canli_tut"] = simdi.strftime("%Y-%m")
    json_yaz(DURUM_DOSYASI, durum)

    # Sonuç dosyasını sadece içerik değiştiyse yaz (gereksiz kayıt olmasın)
    yeni_sonuc = {"rotalar": sonuclar, "hatalar": hatalar}
    if {k: eski_sonuc.get(k) for k in ("rotalar", "hatalar")} != yeni_sonuc:
        yeni_sonuc["guncelleme"] = simdi.isoformat()
        json_yaz(SONUC_DOSYASI, yeni_sonuc)
    print("Bitti.")


if __name__ == "__main__":
    main()
