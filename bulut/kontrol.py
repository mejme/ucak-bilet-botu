# -*- coding: utf-8 -*-
"""
UÇAK BİLETİ KONTROL BOTU - BULUT TARAFI (v2)
===========================================
GitHub Actions üzerinde her 10 dakikada bir çalışır (PC kapalı olsa bile).
Yapay zeka KULLANMAZ, AI limitini hiç yemez.

v2 yenilikleri:
  - Varış olarak ülke yazılabilir (örn. GR = Yunanistan'ın tüm havalimanları)
  - "Tüm dünya" modu: varış yeri vermeden dünyanın her yerine bakar
  - En fazla X saat uçuş süresi filtresi
  - Sadece Türkiye pasaportuyla gidilebilen ülkeler filtresi
  - Birden fazla uygun yer varsa hepsini tek tek listeler
  - Birden fazla e-posta alıcısı, rota bazında alıcı seçimi
  - Tarih modu: "kalış süresi" VEYA "gidiş/dönüş günleri" (ikisi aynı anda değil)
"""

import json
import math
import os
import smtplib
import ssl
import sys
import time
from datetime import date, datetime, timezone
from email.mime.text import MIMEText
from pathlib import Path

import requests

SURUM = 2   # Panel bu sayıya bakarak buluttaki kodun güncel olup olmadığını anlar

# ---------------------------------------------------------------------------
# DOSYA YOLLARI
# ---------------------------------------------------------------------------
KOK = Path(__file__).resolve().parent.parent
AYAR_DOSYASI = KOK / "ayarlar.json"
DURUM_DOSYASI = KOK / "durum.json"
SONUC_DOSYASI = KOK / "son_sonuclar.json"
VERI_DOSYASI = Path(__file__).resolve().parent / "havalimanlari.json"   # Havalimanı/ülke veritabanı

# ---------------------------------------------------------------------------
# GİZLİ BİLGİLER (GitHub Secrets)
# ---------------------------------------------------------------------------
TP_TOKEN = os.getenv("TP_TOKEN", "").strip()
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
MAIL_ADRES = os.getenv("MAIL_ADRES", "").strip()
MAIL_SIFRE = os.getenv("MAIL_SIFRE", "").strip()
MAIL_ALICI = os.getenv("MAIL_ALICI", "").strip()          # v1'den kalan tek alıcı (geriye uyum)
MAIL_ALICILAR = os.getenv("MAIL_ALICILAR", "").strip()    # v2: "Ben=a@x.com;Babam=b@y.com"
TEST_MODU = os.getenv("TEST_BILDIRIM", "").lower() == "true"

AVIASALES_URL = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
GUN_ADLARI = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"]
GOOGLE_EN_FAZLA = 5        # Bir turda en fazla kaç seçenek Google'da doğrulansın (engellenmemek için)


# ---------------------------------------------------------------------------
# HAVALİMANI VERİTABANI
# ---------------------------------------------------------------------------
class Veritabani:
    """Havalimanı kodu -> ülke, koordinat bilgilerini tutar."""

    def __init__(self, yol):
        veri = json.loads(Path(yol).read_text(encoding="utf-8")) if Path(yol).exists() else {}
        self.ulke_adlari = veri.get("ulkeler", {})
        self.yer = {}                      # kod -> (ülke, enlem, boylam, şehir adı)
        self.ulke_havalimanlari = {}       # ülke -> [(kod, büyüklük)]
        for kod, sehir, _ad, ulke, enlem, boylam, tip in veri.get("havalimanlari", []):
            self.yer[kod] = (ulke, enlem, boylam, sehir)
            self.ulke_havalimanlari.setdefault(ulke, []).append((kod, tip))
        # Çok havalimanlı şehir kodları (LON, PAR...) - havalimanı kodlarını ezmesin
        for kod, (ad, ulke, enlem, boylam) in veri.get("metro", {}).items():
            self.yer.setdefault(kod, (ulke, enlem, boylam, ad))
        # Türkçe şehir adları (Atina, Selanik...): kod -> Türkçe ad
        self.turkce = {}
        for ad, kod in veri.get("takma", {}).items():
            self.turkce.setdefault(kod, ad)

    def ulke(self, *kodlar):
        """Verilen kodlardan ilk bilinenin ülkesini döndürür."""
        for k in kodlar:
            if k and k in self.yer:
                return self.yer[k][0]
        return None

    def ulke_adi(self, ulke):
        return self.ulke_adlari.get(ulke, ulke or "?")

    def sehir(self, *kodlar):
        """Kodun şehir adını verir; Türkçe adı varsa onu tercih eder."""
        for k in kodlar:
            if k and k in self.turkce:
                return self.turkce[k]
        for k in kodlar:
            if k and k in self.yer:
                return self.yer[k][3]
        return ""

    def mesafe_km(self, a, b):
        """İki kod arasındaki kuş uçuşu mesafe (km). Bilinmiyorsa None."""
        if a not in self.yer or b not in self.yer:
            return None
        _, e1, b1, _ = self.yer[a]
        _, e2, b2, _ = self.yer[b]
        e1, b1, e2, b2 = map(math.radians, (e1, b1, e2, b2))
        h = math.sin((e2 - e1) / 2) ** 2 + math.cos(e1) * math.cos(e2) * math.sin((b2 - b1) / 2) ** 2
        return 6371 * 2 * math.asin(math.sqrt(h))

    def buyuk_havalimanlari(self, ulke):
        """Bir ülkedeki büyük ve orta boy havalimanlarının kodları (kalkış ülkesi için)."""
        return [k for k, tip in self.ulke_havalimanlari.get(ulke, []) if tip >= 2]


VT = Veritabani(VERI_DOSYASI)


# ---------------------------------------------------------------------------
# YARDIMCI FONKSİYONLAR
# ---------------------------------------------------------------------------
def json_oku(yol, varsayilan):
    try:
        return json.loads(yol.read_text(encoding="utf-8"))
    except Exception:
        return varsayilan


def json_yaz(yol, veri):
    yol.write_text(json.dumps(veri, ensure_ascii=False, indent=2), encoding="utf-8")


def tarih_coz(metin):
    return datetime.strptime(metin[:10], "%Y-%m-%d").date()


def aylari_listele(ilk, son):
    """İki tarih arasındaki ayları '2027-03' biçiminde listeler."""
    aylar, y, a = [], ilk.year, ilk.month
    while (y, a) <= (son.year, son.month):
        aylar.append(f"{y:04d}-{a:02d}")
        a += 1
        if a == 13:
            y, a = y + 1, 1
    return aylar


def para(fiyat, birim="TRY"):
    """50000 -> '50.000 ₺' (küsurat yok, binlik ayırıcı nokta)."""
    simge = {"TRY": "₺", "EUR": "€", "USD": "$"}.get(birim, birim)
    return f"{int(round(float(fiyat))):,}".replace(",", ".") + f" {simge}"


def kod_listesi(deger):
    """'IST, GR' veya liste -> ['IST','GR']"""
    if isinstance(deger, str):
        deger = deger.split(",")
    return [k.strip().upper() for k in deger if k and k.strip()]


def kalkis_kodlari(rota):
    """Kalkış kodlarını çözer: 3 harf = şehir/havalimanı, 2 harf = o ülkenin büyük havalimanları."""
    sonuc = []
    for k in kod_listesi(rota.get("kalkis", "")):
        sonuc.extend(VT.buyuk_havalimanlari(k) if len(k) == 2 else [k])
    return list(dict.fromkeys(sonuc))           # Tekrarları at, sırayı koru


# ---------------------------------------------------------------------------
# 1) AVIASALES'TEN FİYAT ÇEKME
# ---------------------------------------------------------------------------
def aviasales_ara(kalkis, varis, ay, birim, sadece_direkt):
    """
    Belirli bir ayda kalkan gidiş-dönüş biletlerini çeker.
    varis=None verilirse "her yere" arar (Aviasales en ucuz varış yerlerini döndürür).
    """
    parametreler = {
        "origin": kalkis, "departure_at": ay, "one_way": "false",
        "direct": "true" if sadece_direkt else "false", "sorting": "price",
        "unique": "false", "limit": 1000, "page": 1,
        "currency": birim.lower(), "token": TP_TOKEN,
    }
    if varis:
        parametreler["destination"] = varis
    son_hata = None
    for _ in range(3):                           # Ağ hatasında 3 kez dene
        try:
            yanit = requests.get(AVIASALES_URL, params=parametreler, timeout=30)
            if yanit.status_code == 429:         # Çok sık istek: bekle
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
    raise RuntimeError(f"Aviasales {kalkis}->{varis or 'her yer'} {ay}: {son_hata}")


def ucus_saati(bilet):
    """Gidiş yönündeki uçuş süresi (saat). API vermezse mesafeden tahmin eder."""
    dakika = bilet.get("duration_to")
    if dakika:
        return float(dakika) / 60
    km = VT.mesafe_km(bilet.get("origin_airport") or bilet.get("origin"),
                      bilet.get("destination_airport") or bilet.get("destination"))
    return None if km is None else km / 800 + 0.5      # ~800 km/sa + kalkış/iniş payı


def bilet_uygun_mu(bilet, rota, pasaport_ulkeleri):
    """Bir biletin rotadaki tüm esnek kurallara uyup uymadığını kontrol eder."""
    if not bilet.get("return_at"):
        return False
    gidis, donus = tarih_coz(bilet["departure_at"]), tarih_coz(bilet["return_at"])
    if not (tarih_coz(rota["gidis_ilk"]) <= gidis <= tarih_coz(rota["gidis_son"])):
        return False
    gece = (donus - gidis).days

    # --- Tarih modu: kalış süresi VEYA gün seçimi ---
    # Eski (v1) ayarlarda "tarih_modu" yok; o zaman ikisini de uygula (eski davranış)
    mod = rota.get("tarih_modu")
    if mod in (None, "kalis"):
        if not (int(rota.get("kalis_min", 1)) <= gece <= int(rota.get("kalis_max", 30))):
            return False
    if mod in (None, "gun"):
        gidis_gunleri = rota.get("gidis_gunleri") or []
        donus_gunleri = rota.get("donus_gunleri") or []
        if gidis_gunleri and gidis.weekday() not in gidis_gunleri:
            return False
        if donus_gunleri and donus.weekday() not in donus_gunleri:
            return False
        if mod == "gun" and not (1 <= gece <= 7):    # Gün modunda dönüş, gidişten sonraki 7 gün içinde
            return False

    # --- Aktarma sınırı (9 = fark etmez) ---
    en_fazla = int(rota.get("max_aktarma", 9))
    if int(bilet.get("transfers", 0)) > en_fazla or int(bilet.get("return_transfers", 0)) > en_fazla:
        return False

    # --- Uçuş süresi sınırı (0 = sınır yok) ---
    max_saat = float(rota.get("max_ucus_saat", 0) or 0)
    if max_saat > 0:
        saat = ucus_saati(bilet)
        if saat is None or saat > max_saat:
            return False

    # --- Pasaport filtresi: sadece Türk pasaportuyla gidilebilen ülkeler ---
    if rota.get("sadece_pasaport"):
        ulke = VT.ulke(bilet.get("destination_airport"), bilet.get("destination"))
        if ulke not in pasaport_ulkeleri:
            return False
    return True


def rota_tara(rota, birim, pasaport_ulkeleri):
    """
    Rotayı tarar ve her varış şehri için en ucuz uygun bileti döndürür.
    Dönen değer: (varış şehri -> bilet sözlüğü, incelenen bilet sayısı, sorgu sayısı)
    """
    ilk, son = tarih_coz(rota["gidis_ilk"]), tarih_coz(rota["gidis_son"])
    bugun = date.today()
    if son < bugun:
        return {}, 0, 0
    ilk = max(ilk, bugun)
    aylar = aylari_listele(ilk, son)
    sadece_direkt = int(rota.get("max_aktarma", 9)) == 0

    # Varış kodlarını ayır: 3 harf = şehir/havalimanı, 2 harf = ülke
    dunya = rota.get("varis_modu") == "dunya"
    varislar = [] if dunya else kod_listesi(rota.get("varis", ""))
    sehir_kodlari = [k for k in varislar if len(k) == 3]
    ulke_kodlari = {k for k in varislar if len(k) == 2}

    en_iyi, incelenen, sorgu = {}, 0, 0

    def degerlendir(bilet, ulke_filtresi=None):
        """Bileti kurallardan geçir; geçerse o şehrin en ucuzu mu diye bak."""
        nonlocal incelenen
        incelenen += 1
        if ulke_filtresi is not None:
            if VT.ulke(bilet.get("destination_airport"), bilet.get("destination")) not in ulke_filtresi:
                return
        if not bilet_uygun_mu(bilet, rota, pasaport_ulkeleri):
            return
        anahtar = bilet.get("destination")
        if anahtar not in en_iyi or bilet["price"] < en_iyi[anahtar]["price"]:
            en_iyi[anahtar] = bilet

    for kalkis in kalkis_kodlari(rota):
        for ay in aylar:
            # a) Belirli şehir/havalimanı kodları: her biri için ayrı sorgu
            for varis in sehir_kodlari:
                sorgu += 1
                for b in aviasales_ara(kalkis, varis, ay, birim, sadece_direkt):
                    degerlendir(b)
                time.sleep(0.3)
            # b) Ülke kodları veya "tüm dünya": tek bir "her yere" sorgusu, sonra süz
            if dunya or ulke_kodlari:
                sorgu += 1
                for b in aviasales_ara(kalkis, None, ay, birim, sadece_direkt):
                    # Kendi ülkesine dönen garip sonuçları ve kalkışla aynı yeri at
                    if b.get("destination") == b.get("origin"):
                        continue
                    degerlendir(b, None if dunya else ulke_kodlari)
                time.sleep(0.3)
    return en_iyi, incelenen, sorgu


# ---------------------------------------------------------------------------
# 2) GOOGLE FLIGHTS İLE CANLI DOĞRULAMA
# ---------------------------------------------------------------------------
def google_dogrula(bilet, rota, birim, canli=True):
    """Google Flights'taki güncel en düşük fiyatı ve linki döndürür: (fiyat veya None, link)."""
    gidis, donus = bilet["departure_at"][:10], bilet["return_at"][:10]
    kalkis = bilet.get("origin_airport") or bilet["origin"]
    varis = bilet.get("destination_airport") or bilet["destination"]
    link = ("https://www.google.com/travel/flights?q="
            + requests.utils.quote(f"Flights from {kalkis} to {varis} on {gidis} through {donus}"))
    if not canli:
        return None, link
    try:
        from fast_flights import FlightQuery, Passengers, create_query, get_flights
        en_fazla = int(rota.get("max_aktarma", 9))
        aktarma = None if en_fazla >= 9 else en_fazla
        sorgu = create_query(
            flights=[FlightQuery(date=gidis, from_airport=kalkis, to_airport=varis, max_stops=aktarma),
                     FlightQuery(date=donus, from_airport=varis, to_airport=kalkis, max_stops=aktarma)],
            trip="round-trip", seat="economy", passengers=Passengers(adults=1),
            language="tr", currency=birim)
        link = sorgu.url()
        fiyatlar = [s.price for s in get_flights(sorgu) if getattr(s, "price", 0)]
        return (min(fiyatlar) if fiyatlar else None), link
    except Exception as hata:
        print(f"  Google doğrulaması yapılamadı: {hata}", file=sys.stderr)
        return None, link


# ---------------------------------------------------------------------------
# 3) BİLDİRİM GÖNDERME
# ---------------------------------------------------------------------------
def telegram_gonder(metin):
    """Telegram'a mesaj atar. 4096 karakter sınırı için uzun mesajı parçalara böler."""
    if not (TELEGRAM_TOKEN and TELEGRAM_CHAT_ID):
        print("  Telegram bilgileri eksik, atlandı.", file=sys.stderr)
        return False
    parcalar, parca = [], ""
    for blok in metin.split("\n\n"):              # Blokları bölmeden parçala
        if len(parca) + len(blok) + 2 > 3800:
            parcalar.append(parca)
            parca = ""
        parca += blok + "\n\n"
    parcalar.append(parca)
    basarili = True
    for p in [p.strip() for p in parcalar if p.strip()]:
        yanit = requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
                              json={"chat_id": TELEGRAM_CHAT_ID, "text": p, "parse_mode": "HTML",
                                    "disable_web_page_preview": True}, timeout=20)
        if not yanit.ok:
            print(f"  Telegram hatası: {yanit.text}", file=sys.stderr)
            basarili = False
    return basarili


def eposta_rehberi():
    """Gizli MAIL_ALICILAR değerini {etiket: adres} sözlüğüne çevirir."""
    rehber = {}
    for parca in MAIL_ALICILAR.replace("\n", ";").split(";"):
        if "=" in parca:
            etiket, adres = parca.split("=", 1)
            if adres.strip():
                rehber[etiket.strip()] = adres.strip()
        elif "@" in parca:
            rehber[parca.strip()] = parca.strip()
    if not rehber:                                # v1 uyumu: tek alıcı veya kendine
        tek = MAIL_ALICI or MAIL_ADRES
        if tek:
            rehber["Varsayılan"] = tek
    return rehber


def eposta_gonder(konu, metin_html, etiketler):
    """Seçili alıcılara Gmail üzerinden e-posta atar (etiketler boşsa herkese)."""
    if not (MAIL_ADRES and MAIL_SIFRE):
        print("  E-posta bilgileri eksik, atlandı.", file=sys.stderr)
        return False
    rehber = eposta_rehberi()
    alicilar = [rehber[e] for e in etiketler if e in rehber] if etiketler else list(rehber.values())
    alicilar = list(dict.fromkeys(alicilar))
    if not alicilar:
        print("  Seçili e-posta alıcısı bulunamadı.", file=sys.stderr)
        return False
    mesaj = MIMEText(metin_html.replace("\n", "<br>"), "html", "utf-8")
    mesaj["Subject"] = konu
    mesaj["From"] = MAIL_ADRES
    mesaj["To"] = ", ".join(alicilar)
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context()) as sunucu:
            sunucu.login(MAIL_ADRES, MAIL_SIFRE)
            sunucu.send_message(mesaj, to_addrs=alicilar)
        return True
    except Exception as hata:
        print(f"  E-posta hatası: {hata}", file=sys.stderr)
        return False


def bildir(ayarlar, konu, metin, etiketler=None):
    """Ayarlarda açık olan kanallardan bildirim gönderir."""
    kanallar = ayarlar.get("bildirim", {})
    basarili = False
    if kanallar.get("telegram", True):
        basarili |= telegram_gonder(f"<b>{konu}</b>\n\n{metin}")
    if kanallar.get("eposta", False):
        basarili |= eposta_gonder(konu, metin, etiketler or [])
    return basarili


def secenek_metni(sira, bilet, birim, esik, google_fiyat, google_link, denendi=True):
    """Tek bir uçuş seçeneğinin bildirim metni."""
    gidis, donus = tarih_coz(bilet["departure_at"]), tarih_coz(bilet["return_at"])
    aktarma = lambda n: "direkt" if int(n or 0) == 0 else f"{n} aktarma"
    varis_kodu = bilet.get("destination_airport") or bilet["destination"]
    ulke = VT.ulke(bilet.get("destination_airport"), bilet.get("destination"))
    sehir = VT.sehir(bilet.get("destination"), bilet.get("destination_airport"))
    saat = ucus_saati(bilet)
    satirlar = [
        f"<b>{sira}) {bilet['origin']} ⇄ {sehir} ({varis_kodu}) – {VT.ulke_adi(ulke)}</b>",
        f"💰 <b>{para(bilet['price'], birim)}</b>  (eşik: {para(esik, birim)})",
        f"🛫 {gidis:%d.%m.%Y} {GUN_ADLARI[gidis.weekday()]} – {aktarma(bilet.get('transfers'))}"
        + (f", ~{saat:.1f} sa" if saat else ""),
        f"🛬 {donus:%d.%m.%Y} {GUN_ADLARI[donus.weekday()]} – {aktarma(bilet.get('return_transfers'))}",
        f"🌙 {(donus - gidis).days} gece   🏷️ {bilet.get('airline', '?')}",
    ]
    if google_fiyat:
        isaret = "✅" if google_fiyat <= esik else "⚠️"
        satirlar.append(f"{isaret} Google Flights şu an: {para(google_fiyat, birim)}")
    elif denendi:                                 # Doğrulama denendi ama sonuç alınamadı
        satirlar.append("ℹ️ Google'da doğrulanamadı, linkten kontrol et.")
    satirlar.append(f'🔗 <a href="https://www.aviasales.com{bilet.get("link", "")}">Aviasales</a>'
                    f'  |  <a href="{google_link}">Google Flights</a>')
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
    pasaport = set(ayarlar.get("pasaport_ulkeler", []))
    simdi = datetime.now(timezone.utc)

    if TEST_MODU:
        ok = bildir(ayarlar, "Test bildirimi ✅",
                    "Uçak bileti botun çalışıyor (v2). Ucuz bilet bulunca buraya mesaj gelecek. 🎉")
        print("Test bildirimi gönderildi." if ok else "Test bildirimi gönderilemedi!")
        return
    if not TP_TOKEN:
        print("HATA: TP_TOKEN (Travelpayouts anahtarı) tanımlı değil.", file=sys.stderr)

    sonuclar, hatalar = [], []
    google_hakki = GOOGLE_EN_FAZLA if ayarlar.get("google_dogrulama", True) else 0

    for rota in ayarlar.get("rotalar", []):
        if not rota.get("aktif", True):
            continue
        rid = rota.get("id") or rota.get("ad")
        esik = float(rota["esik"])
        print(f"▶ {rota.get('ad')} taranıyor...")
        try:
            sehirler, incelenen, sorgu = rota_tara(rota, birim, pasaport)
        except Exception as hata:
            hatalar.append(f"{rota.get('ad')}: {hata}")
            print(f"  HATA: {hata}", file=sys.stderr)
            continue
        print(f"  {sorgu} sorgu, {incelenen} bilet incelendi, {len(sehirler)} uygun yer.")

        # Ucuzdan pahalıya sırala; panelde göstermek için ilk 10'u sakla
        sirali = sorted(sehirler.values(), key=lambda b: b["price"])
        sonuclar.append({
            "id": rid, "ad": rota.get("ad"), "bulundu": bool(sirali), "esik": esik,
            "secenekler": [{
                "fiyat": b["price"], "esik_altinda": b["price"] <= esik,
                "kalkis": b.get("origin_airport") or b["origin"],
                "varis": b.get("destination_airport") or b["destination"],
                "sehir": VT.sehir(b.get("destination"), b.get("destination_airport")),
                "ulke": VT.ulke_adi(VT.ulke(b.get("destination_airport"), b.get("destination"))),
                "gidis": b["departure_at"][:10], "donus": b["return_at"][:10],
                "havayolu": b.get("airline"), "aktarma": b.get("transfers", 0),
                "link": "https://www.aviasales.com" + b.get("link", ""),
            } for b in sirali[:10]],
        })

        # --- Bildirim: eşik altındaki her yer için ayrı ayrı (tekrarları engelleyerek) ---
        max_secenek = int(rota.get("max_secenek", 10))
        yeni = []
        for b in [b for b in sirali if b["price"] <= esik][:max_secenek]:
            anahtar = f"{rid}:{b['destination']}"
            onceki = durum.get(anahtar)
            if onceki:
                gecen = (simdi - datetime.fromisoformat(onceki["zaman"])).total_seconds() / 3600
                if not (b["price"] < onceki["fiyat"] * 0.98 or gecen >= tekrar_saat):
                    continue                     # Bu yer için yakın zamanda zaten haber verildi
            yeni.append((anahtar, b))

        # Fiyatı eşiğin üstüne çıkan yerlerin kaydını sil (tekrar düşünce yine haber verilsin)
        hala_ucuz = {f"{rid}:{b['destination']}" for b in sirali if b["price"] <= esik}
        for anahtar in [k for k in durum if k.startswith(f"{rid}:") and k not in hala_ucuz]:
            durum.pop(anahtar)
        durum.pop(rid, None)                     # v1'den kalan eski kayıt biçimini temizle

        if not yeni:
            continue
        bloklar = []
        for sira, (anahtar, b) in enumerate(yeni, 1):
            canli = google_hakki > 0
            google_fiyat, google_link = google_dogrula(b, rota, birim, canli=canli)
            if canli:
                google_hakki -= 1
            if (ayarlar.get("sadece_dogrulananlar") and google_fiyat and google_fiyat > esik):
                print(f"  {b['destination']}: Google fiyatı eşik üstünde, atlandı.")
                continue
            bloklar.append((anahtar, b, secenek_metni(sira, b, birim, esik, google_fiyat, google_link, canli)))
        if not bloklar:
            continue

        baslik = (f"🔥 {rota.get('ad')}: {len(bloklar)} ucuz seçenek" if len(bloklar) > 1
                  else f"🔥 Ucuz bilet: {para(bloklar[0][1]['price'], birim)} ({rota.get('ad')})")
        if bildir(ayarlar, baslik, "\n\n".join(m for _, _, m in bloklar), rota.get("eposta_alicilari")):
            for anahtar, b, _ in bloklar:
                durum[anahtar] = {"fiyat": b["price"], "zaman": simdi.isoformat()}
            print(f"  {len(bloklar)} seçenek bildirildi.")

    # GitHub 60 gün değişiklik olmayan depoda zamanlayıcıyı durdurur; ayda bir küçük değişiklik
    durum["_canli_tut"] = simdi.strftime("%Y-%m")
    json_yaz(DURUM_DOSYASI, durum)

    yeni_sonuc = {"rotalar": sonuclar, "hatalar": hatalar, "surum": SURUM}
    if {k: eski_sonuc.get(k) for k in ("rotalar", "hatalar", "surum")} != yeni_sonuc:
        yeni_sonuc["guncelleme"] = simdi.isoformat()
        json_yaz(SONUC_DOSYASI, yeni_sonuc)
    print("Bitti.")


if __name__ == "__main__":
    main()
