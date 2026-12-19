# -*- coding: utf-8 -*-
"""
UÇAK BİLETİ KONTROL BOTU - BULUT TARAFI (v5)
===========================================
GitHub Actions üzerinde her 10 dakikada bir çalışır (PC kapalı olsa bile).
Yapay zeka KULLANMAZ, tamamen ÜCRETSİZ kaynaklarla çalışır.

v8 – KALKIŞ SAATİ FİLTRESİ (rota ayarı, isteğe bağlı):
  - Gidiş ve dönüş için ayrı "en erken / en geç kalkış saati". "17-19 arası" = 17:00-18:59 arası kalkan,
    "en geç 17" = 17:00'den önce kalkan uçuşlar. Google'a sorguda gönderilir (dönüş saati de dahil),
    Aviasales sonuçları bilet saatine göre süzülür; saati bilinmeyen bilet filtre açıkken elenir.

v7 – YEREL GOOGLE TARAMASI:
  - Google Flights, GitHub (ABD veri merkezi) sunucularından gelen aramalara arama sonucu yerine boş
    "keşfet" sayfası veriyor (testte 5 farklı adres biçimiyle denendi). Aynı arama evdeki bilgisayardan çalışıyor.
  - Ama her sunucuda değil: bazı turlarda Google bulutta da sonuç veriyor (17.12'de 3.888 ₺ bulundu).
  - Bu yüzden Google araması ayrıca kullanıcının bilgisayarındaki yerel_tarayici.pyw ile de yapılır; sonuçlar
    depoya yerel_google.json olarak yazılır, bu bot onları bulut ve Aviasales sonuçlarıyla birleştirir.
  - Kayıt çakışmasında durum dosyası artık kaybolmuyor (kontrol.yml).

v7 diğer düzeltmeler:
  - ÖNEMLİ: Rotada seçili alıcı (örn. "Ben") buluttaki MAIL_ALICILAR listesinde yoksa mail HİÇ gitmiyordu
    ("Seçili e-posta alıcısı bulunamadı"). Artık kendi adresine gönderilir.
  - Google isteklerin ~4'te 1'ine uçuş verisi olmayan boş sayfa döndürüyor: 3 kez yeniden denenir
  - Google'ın "tüm uçuşlar ve fiyatlar" parametresi (tfu) eklendi, fiyatsız kayıtlar sayfayı bozmaz
  - Tanı kaydı: her Google sorgusunun özeti son_sonuclar.json "google.tani" alanına yazılır
  - Sayfalar gelip hiç fiyat okunamazsa panelde uyarı çıkar

v6 düzeltmesi:
  - Google Flights taraması bulutta HİÇ çalışmıyordu: fast-flights paketi ihtiyaç duyduğu
    'typing_extensions' paketini kurulum listesine yazmamış, import hata veriyordu.
    requirements.txt'ye eklendi + eksikse yedek modül oluşturulur. Bu durumda artık panelde uyarı çıkar.

v5 düzeltmeleri:
  - Google Flights sonuçları artık TAM okunuyor: Google sayfada "En iyi uçuşlar" ve "Diğer uçuşlar"
    diye iki bölüm gösterir; eski kütüphane sadece "Diğer"ini okuyordu. Az uçuşlu hatlarda
    (örn. İzmir-Gaziantep direkt) tüm uçuşlar "En iyi" bölümünde olduğu için bot hiç bilet görmüyordu.
  - Google'da bulunan fiyatlar 2 gün hatırlanır: tarihler turlar arasında sırayla tarandığı için
    artık her turda o ana kadar bulunan EN UCUZ tarihler birlikte değerlendirilir.
  - Her şehir için en ucuz 5 farklı tarih tutulur; mesajda "Diğer uygun tarihler" listesi gelir.
  - Google çalışmazsa (engellenme vb.) panelde uyarı görünür (eskiden sessizce atlanıyordu).
  - Kampanya radarında aynı/benzer haber tekrar gönderilmez (radar.py).

v4 yenilikleri:
  - Kampanya radarı (radar.py): THY, Pegasus, AJet, SunExpress kampanya haberlerini bildirir
  - Kampanya modu: kampanya bulununca o süre boyunca Google taraması sıklaşır,
    kampanyalı havayolunun biletleri "🔥 KAMPANYA" etiketiyle gelir
  - Rota başına havayolu filtresi (örn. sadece THY + AJet)
  - Tek yön arama (kampanya fiyatları çoğu zaman tek yön)

v3 yenilikleri (daha çok bilet görmek için):
  - Aviasales'te birden fazla ülke pazarı (tr, ru, us, de, gb, kz, uz, az...)
    Her pazar, o ülkenin sitesinde yapılan aramaların kaydını tutar; birleştirince
    çok daha fazla bilet görülür.
  - Aviasales'in 4 farklı veri ucu: prices_for_dates, grouped_prices,
    get_latest_prices, month-matrix (her biri farklı kayıtları döndürebilir)
  - Google Flights'ta CANLI tarama: belirli rotalarda tarih kombinasyonlarını
    turlar arasında sırayla dolaşır (engellenmemek için her turda sınırlı sayıda)
  - Sorgular paralel ama hız sınırlı çalışır; süre yetmezse kalanlar sonraki tura kalır
  - Kaynak istatistiği: en ucuz bileti hangi kaynağın bulduğunu sayar

v2 özellikleri aynen devam eder (ülke, tüm dünya, uçuş süresi, pasaport, çoklu e-posta...).
"""

import json
import math
import os
import random
import smtplib
import ssl
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from email.mime.text import MIMEText
from pathlib import Path

import requests

import radar   # Kampanya radarı (aynı klasördeki radar.py)

SURUM = 8   # Panel buna bakarak buluttaki kodun güncel olup olmadığını anlar

# ---------------------------------------------------------------------------
# DOSYA YOLLARI
# ---------------------------------------------------------------------------
KOK = Path(__file__).resolve().parent.parent
AYAR_DOSYASI = KOK / "ayarlar.json"
DURUM_DOSYASI = KOK / "durum.json"
SONUC_DOSYASI = KOK / "son_sonuclar.json"
VERI_DOSYASI = Path(__file__).resolve().parent / "havalimanlari.json"

# ---------------------------------------------------------------------------
# GİZLİ BİLGİLER (GitHub Secrets)
# ---------------------------------------------------------------------------
TP_TOKEN = os.getenv("TP_TOKEN", "").strip()
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
MAIL_ADRES = os.getenv("MAIL_ADRES", "").strip()
MAIL_SIFRE = os.getenv("MAIL_SIFRE", "").strip()
MAIL_ALICI = os.getenv("MAIL_ALICI", "").strip()
MAIL_ALICILAR = os.getenv("MAIL_ALICILAR", "").strip()
TEST_MODU = os.getenv("TEST_BILDIRIM", "").lower() == "true"

# ---------------------------------------------------------------------------
# SABİTLER
# ---------------------------------------------------------------------------
API = "https://api.travelpayouts.com"
GUN_ADLARI = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"]
VARSAYILAN_PAZARLAR = ["tr", "ru", "us", "de", "gb", "kz", "uz", "az"]
AVIASALES_DAKIKA_SINIRI = 150   # Dakikada en fazla istek (Travelpayouts sınırlarının altında kalmak için)
AVIASALES_PARALEL = 4           # Aynı anda kaç istek
AVIASALES_SURE_BUTCESI = 330    # Saniye: bu süreyi aşarsa kalan sorgular sonraki tura kalır
GOOGLE_DOGRULAMA_HAKKI = 5
# Google sonuçlarında havayolu ADI gelir; filtre ve kampanya için IATA koduna çeviriyoruz
HAVAYOLU_ADLARI = {"turkish airlines": "TK", "thy": "TK", "türk hava yolları": "TK", "pegasus": "PC",
                   "ajet": "VF", "anadolujet": "VF", "sunexpress": "XQ"}
HAVAYOLU_GORUNEN = {"TK": "THY", "PC": "Pegasus", "VF": "AJet", "XQ": "SunExpress"}
GOOGLE_HAFIZA_SAAT = 48         # Google'da bulunan fiyat kaç saat hatırlansın (sonra yeniden taranır)
GOOGLE_HAFIZA_ROTA_BASI = 400   # Rota başına en fazla kaç tarih kombinasyonu hatırlansın
SEHIR_BASI_TARIH = 5            # Her şehir için kaç farklı ucuz tarih tutulsun      # Aviasales'in bulduğu ucuz biletlerden kaç tanesi Google'da doğrulansın


# ---------------------------------------------------------------------------
# HAVALİMANI VERİTABANI
# ---------------------------------------------------------------------------
class Veritabani:
    """Havalimanı kodu -> ülke, koordinat; havalimanı -> şehir (metro) eşleşmesi."""

    def __init__(self, yol):
        veri = json.loads(Path(yol).read_text(encoding="utf-8")) if Path(yol).exists() else {}
        self.ulke_adlari = veri.get("ulkeler", {})
        self.yer = {}                      # kod -> (ülke, enlem, boylam, şehir adı)
        self.ulke_havalimanlari = {}       # ülke -> [(kod, büyüklük)]
        self.tip = {}                      # kod -> büyüklük (3 büyük, 2 orta, 1 küçük)
        for kod, sehir, _ad, ulke, enlem, boylam, tip in veri.get("havalimanlari", []):
            self.yer[kod] = (ulke, enlem, boylam, sehir)
            self.tip[kod] = tip
            self.ulke_havalimanlari.setdefault(ulke, []).append((kod, tip))
        self.metro = veri.get("metro", {})
        for kod, (ad, ulke, enlem, boylam) in self.metro.items():
            self.yer.setdefault(kod, (ulke, enlem, boylam, ad))
        self.turkce = {}
        for ad, kod in veri.get("takma", {}).items():
            self.turkce.setdefault(kod, ad)
        # Her havalimanını, 80 km içindeki çok havalimanlı şehre bağla (STN, LHR -> LON)
        self.sehir_kodu = {}
        for kod in list(self.tip):
            for m, (_ad, ulke, _e, _b) in self.metro.items():
                if self.yer[kod][0] == ulke and (self.mesafe_km(kod, m) or 999) < 80:
                    self.sehir_kodu[kod] = m
                    break

    def ulke(self, *kodlar):
        for k in kodlar:
            if k and k in self.yer:
                return self.yer[k][0]
        return None

    def ulke_adi(self, ulke):
        return self.ulke_adlari.get(ulke, ulke or "?")

    def sehir(self, *kodlar):
        """Türkçe adı varsa onu, yoksa veritabanındaki şehir adını döndürür."""
        for k in kodlar:
            if k and k in self.turkce:
                return self.turkce[k]
        for k in kodlar:
            if k and k in self.yer:
                return self.yer[k][3]
        return ""

    def anahtar(self, *kodlar):
        """Aynı şehrin farklı havalimanlarını tek anahtarda birleştirir (STN ve LON -> LON)."""
        for k in kodlar:
            if k:
                return self.sehir_kodu.get(k, k)
        return "?"

    def mesafe_km(self, a, b):
        if a not in self.yer or b not in self.yer:
            return None
        _, e1, b1, _ = self.yer[a]
        _, e2, b2, _ = self.yer[b]
        e1, b1, e2, b2 = map(math.radians, (e1, b1, e2, b2))
        h = math.sin((e2 - e1) / 2) ** 2 + math.cos(e1) * math.cos(e2) * math.sin((b2 - b1) / 2) ** 2
        return 6371 * 2 * math.asin(math.sqrt(h))

    def buyuk_havalimanlari(self, ulke):
        return [k for k, tip in self.ulke_havalimanlari.get(ulke, []) if tip >= 2]

    def havalimanlari(self, kod):
        """Google için: şehir kodu (LON) -> büyük havalimanları [LHR, LGW, STN...]; havalimanıysa kendisi."""
        if kod in self.metro:
            liste = [k for k, m in self.sehir_kodu.items() if m == kod and self.tip.get(k, 0) >= 3]
            if kod in self.tip and kod not in liste:       # IST hem şehir hem havalimanı kodu
                liste.insert(0, kod)
            return liste or [kod]
        return [kod]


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
    return datetime.strptime(str(metin)[:10], "%Y-%m-%d").date()


def aylari_listele(ilk, son):
    aylar, y, a = [], ilk.year, ilk.month
    while (y, a) <= (son.year, son.month):
        aylar.append(f"{y:04d}-{a:02d}")
        a += 1
        if a == 13:
            y, a = y + 1, 1
    return aylar


def para(fiyat, birim="TRY"):
    """50000 -> '50.000 ₺'"""
    simge = {"TRY": "₺", "EUR": "€", "USD": "$"}.get(birim, birim)
    return f"{int(round(float(fiyat))):,}".replace(",", ".") + f" {simge}"


def kod_listesi(deger):
    if isinstance(deger, str):
        deger = deger.split(",")
    return [k.strip().upper() for k in deger if k and k.strip()]


def kalkis_kodlari(rota):
    """3 harf = şehir/havalimanı, 2 harf = o ülkenin büyük havalimanları."""
    sonuc = []
    for k in kod_listesi(rota.get("kalkis", "")):
        sonuc.extend(VT.buyuk_havalimanlari(k) if len(k) == 2 else [k])
    return list(dict.fromkeys(sonuc))


def tek_yon(rota):
    """Rota tek yön mü? (v4)"""
    return rota.get("yolculuk") == "tek_yon"


def havayolu_kodlari(bilet):
    """Biletin havayolu kodları: 'PC' -> {'PC'}, 'Turkish Airlines, Pegasus' -> {'TK', 'PC'}."""
    kodlar = set()
    for parca in str(bilet.get("airline") or "").split(","):
        parca = parca.strip()
        if len(parca) == 2 and parca.isalnum() and parca.upper() == parca:
            kodlar.add(parca)
        elif parca.lower() in HAVAYOLU_ADLARI:
            kodlar.add(HAVAYOLU_ADLARI[parca.lower()])
    return kodlar


def aviasales_linki(kalkis, gidis, varis, donus=None):
    """Aviasales arama linki: /search/IST0503LON10031 (gidiş-dönüş) veya /search/IST0503LON1 (tek yön)."""
    try:
        g = tarih_coz(gidis)
        if donus:
            return f"https://www.aviasales.com/search/{kalkis}{g:%d%m}{varis}{tarih_coz(donus):%d%m}1"
        return f"https://www.aviasales.com/search/{kalkis}{g:%d%m}{varis}1"
    except Exception:
        return "https://www.aviasales.com"


def kalis_araligi(rota):
    """Rotanın kabul ettiği gece sayısı aralığı (tarih moduna göre)."""
    if rota.get("tarih_modu") == "gun":
        return 1, 7
    return int(rota.get("kalis_min", 1)), int(rota.get("kalis_max", 30))


# ---------------------------------------------------------------------------
# 1) AVIASALES - HIZ SINIRLI İSTEK
# ---------------------------------------------------------------------------
class HizSiniri:
    """Tüm iş parçacıkları için ortak: dakikada en fazla N istek."""

    def __init__(self, dakikada):
        self.aralik = 60.0 / dakikada
        self.kilit = threading.Lock()
        self.sonraki = 0.0

    def bekle(self):
        with self.kilit:
            simdi = time.monotonic()
            bekleme = max(0.0, self.sonraki - simdi)
            self.sonraki = max(simdi, self.sonraki) + self.aralik
        if bekleme:
            time.sleep(bekleme)


HIZ = HizSiniri(AVIASALES_DAKIKA_SINIRI)


def tp_istek(yol, parametreler):
    """Travelpayouts'a istek atar; 429 (çok sık) gelirse bekleyip tekrar dener."""
    parametreler = dict(parametreler, token=TP_TOKEN)
    son_hata = None
    for deneme in range(3):
        HIZ.bekle()
        try:
            yanit = requests.get(API + yol, params=parametreler, timeout=30)
            if yanit.status_code == 429:
                time.sleep(10 + deneme * 10)
                continue
            if yanit.status_code in (400, 404):      # Bu uç bu parametreleri desteklemiyor
                return None
            yanit.raise_for_status()
            veri = yanit.json()
            if isinstance(veri, dict) and veri.get("success") is False:
                return None
            return veri.get("data") if isinstance(veri, dict) else None
        except Exception as hata:
            son_hata = hata
            time.sleep(2)
    raise RuntimeError(f"{yol}: {son_hata}")


def v3_bilet(b, kaynak):
    """prices_for_dates / grouped_prices kaydını ortak bilet biçimine çevirir."""
    if not isinstance(b, dict) or not b.get("price") or not b.get("departure_at"):
        return None
    link = b.get("link") or ""
    return {
        "origin": b.get("origin"), "destination": b.get("destination"),
        "origin_airport": b.get("origin_airport"), "destination_airport": b.get("destination_airport"),
        "price": float(b["price"]), "airline": b.get("airline") or "?",
        "departure_at": b["departure_at"], "return_at": b.get("return_at"),
        "transfers": b.get("transfers") or 0, "return_transfers": b.get("return_transfers") or 0,
        "duration_to": b.get("duration_to"),
        "link": ("https://www.aviasales.com" + link) if link.startswith("/") else
                (link or aviasales_linki(b.get("origin"), b["departure_at"], b.get("destination"), b.get("return_at"))),
        "kaynak": kaynak,
    }


def v2_bilet(b, kaynak):
    """get_latest_prices / month-matrix kaydını (value, depart_date...) ortak biçime çevirir."""
    if not isinstance(b, dict) or not b.get("value") or not b.get("depart_date"):
        return None
    aktarma = b.get("number_of_changes") or 0
    return {
        "origin": b.get("origin"), "destination": b.get("destination"),
        "origin_airport": None, "destination_airport": None,
        "price": float(b["value"]), "airline": b.get("gate") or "?",
        "departure_at": b["depart_date"], "return_at": b.get("return_date"),
        "transfers": aktarma, "return_transfers": aktarma, "duration_to": None,
        "link": aviasales_linki(b.get("origin"), b["depart_date"], b.get("destination"), b.get("return_date")),
        "kaynak": kaynak,
    }


def aviasales_gorevleri(rota, birim, pazarlar, sehir_kodlari, her_yer):
    """
    Bir rota için yapılacak tüm Aviasales sorgularını (görev listesi) hazırlar.
    Her görev: (açıklama, uç yolu, parametreler, dönüştürücü)
    """
    ilk, son = tarih_coz(rota["gidis_ilk"]), tarih_coz(rota["gidis_son"])
    ilk = max(ilk, date.today())
    kmin, kmax = kalis_araligi(rota)
    direkt = "true" if int(rota.get("max_aktarma", 9)) == 0 else "false"
    hafta = max(1, round((kmin + kmax) / 2 / 7))          # month-matrix kalışı hafta olarak ister
    tek = tek_yon(rota)
    tek_yon_mu = "true" if tek else "false"
    # Gidiş-dönüşte kalış süresi verilir; tek yönde verilmez (Aviasales o zaman tek yön döndürür)
    gun_ek = {} if tek else {"min_trip_duration": kmin, "max_trip_duration": kmax}
    matris_ek = {} if tek else {"trip_duration": hafta}
    gorevler = []
    for kalkis in kalkis_kodlari(rota):
        for pazar in pazarlar:
            ortak = {"origin": kalkis, "currency": birim.lower(), "market": pazar}
            for ay in aylari_listele(ilk, son):
                ay_basi = f"{ay}-01"
                # a) Belirli şehir/havalimanları: 4 farklı uç
                for varis in sehir_kodlari:
                    v = dict(ortak, destination=varis)
                    gorevler += [
                        (f"{kalkis}-{varis} {ay} {pazar} tarih", "/aviasales/v3/prices_for_dates",
                         dict(v, departure_at=ay, one_way=tek_yon_mu, direct=direkt, sorting="price",
                              unique="false", limit=1000, page=1), v3_bilet),
                        (f"{kalkis}-{varis} {ay} {pazar} gün", "/aviasales/v3/grouped_prices",
                         dict(v, departure_at=ay, group_by="departure_at", direct=direkt, **gun_ek), v3_bilet),
                        (f"{kalkis}-{varis} {ay} {pazar} son", "/aviasales/v3/get_latest_prices",
                         dict(v, beginning_of_period=ay_basi, period_type="month", one_way=tek_yon_mu,
                              group_by="dates", sorting="price", limit=1000, page=1), v2_bilet),
                        (f"{kalkis}-{varis} {ay} {pazar} matris", "/v2/prices/month-matrix",
                         dict(v, month=ay_basi, one_way=tek_yon_mu, show_to_affiliates="true",
                              limit=31, **matris_ek), v2_bilet),
                    ]
                # b) Ülke veya tüm dünya: varış vermeden "her yere" sorguları
                if her_yer:
                    gorevler += [
                        (f"{kalkis}-* {ay} {pazar} tarih", "/aviasales/v3/prices_for_dates",
                         dict(ortak, departure_at=ay, one_way=tek_yon_mu, direct=direkt, sorting="price",
                              unique="false", limit=1000, page=1), v3_bilet),
                        (f"{kalkis}-* {ay} {pazar} son", "/aviasales/v3/get_latest_prices",
                         dict(ortak, beginning_of_period=ay_basi, period_type="month", one_way=tek_yon_mu,
                              group_by="dates", sorting="price", limit=1000, page=1), v2_bilet),
                    ]
    return gorevler


# ---------------------------------------------------------------------------
# 2) FİLTRELER
# ---------------------------------------------------------------------------
def ucus_saati(bilet):
    """Gidiş yönü uçuş süresi (saat); yoksa mesafeden tahmin."""
    dakika = bilet.get("duration_to")
    if dakika:
        return float(dakika) / 60
    km = VT.mesafe_km(bilet.get("origin_airport") or bilet.get("origin"),
                      bilet.get("destination_airport") or bilet.get("destination"))
    return None if km is None else km / 800 + 0.5


def bilet_uygun_mu(bilet, rota, pasaport_ulkeleri):
    """Biletin rotadaki tüm esnek kurallara uyup uymadığını kontrol eder."""
    tek = tek_yon(rota)
    if tek and bilet.get("return_at"):
        return False                     # Tek yön rotada gidiş-dönüş bilet istemiyoruz
    if not tek and not bilet.get("return_at"):
        return False                     # Gidiş-dönüş rotada dönüşsüz bilet olmaz
    try:
        gidis = tarih_coz(bilet["departure_at"])
        donus = None if tek else tarih_coz(bilet["return_at"])
    except Exception:
        return False
    if not (tarih_coz(rota["gidis_ilk"]) <= gidis <= tarih_coz(rota["gidis_son"])) or gidis < date.today():
        return False
    # --- Havayolu filtresi (boş = hepsi). Havayolu bilinmeyen bilet filtreden geçemez ---
    istenen = set(rota.get("havayollari") or [])
    if istenen and not (havayolu_kodlari(bilet) & istenen):
        return False
    if tek:
        # Tek yönde sadece gidiş günü filtresi anlamlı
        gg = rota.get("gidis_gunleri") or []
        if rota.get("tarih_modu") == "gun" and gg and gidis.weekday() not in gg:
            return False
        return _ortak_filtreler(bilet, rota, pasaport_ulkeleri, tek)
    gece = (donus - gidis).days
    mod = rota.get("tarih_modu")
    if mod in (None, "kalis"):
        if not (int(rota.get("kalis_min", 1)) <= gece <= int(rota.get("kalis_max", 30))):
            return False
    if mod in (None, "gun"):
        gg, dg = rota.get("gidis_gunleri") or [], rota.get("donus_gunleri") or []
        if gg and gidis.weekday() not in gg:
            return False
        if dg and donus.weekday() not in dg:
            return False
        if mod == "gun" and not (1 <= gece <= 7):
            return False
    return _ortak_filtreler(bilet, rota, pasaport_ulkeleri, tek)


def saat_araligi(deger):
    """Paneldeki saat aralığı [en_erken, en_gec] (saat, None = sınır yok). Sınır yoksa None döner."""
    if not deger or not isinstance(deger, (list, tuple)) or len(deger) != 2:
        return None
    bas, son = (None if d in (None, "") else int(d) for d in deger)
    if bas is None and son is None:
        return None
    return bas, son


def filtre_imza(rota):
    """Google sorgusunda kullanılan saat filtresinin kısa özeti (ayar değişince eski sonuçlar geçersiz olsun)."""
    if not rota.get("saat_filtresi"):
        return ""
    return f"{saat_araligi(rota.get('gidis_saat'))}|{saat_araligi(rota.get('donus_saat'))}"


def _kalkis_dakikasi(deger):
    """'2027-06-04T06:00:00+03:00' veya '06:00' -> 360 (gece yarısından dakika). Saat yoksa None."""
    metin = str(deger or "")
    if "T" in metin:
        metin = metin.split("T", 1)[1]
    elif len(metin) > 5:
        return None                                   # Sadece tarih ("2027-06-04"): saat bilinmiyor
    try:
        saat, dakika = metin[:5].split(":")
        return int(saat) * 60 + int(dakika)
    except ValueError:
        return None


def _aralikta_mi(dakika, aralik):
    """'17-19 arası' = 17:00 ile 18:59 arası; 'en geç 17' = 17:00'den önce (Google'ın saat kuralıyla aynı)."""
    bas, son = aralik
    if dakika is None:
        return False                                  # Saati bilinmeyen bilet filtreden geçemez
    return (bas is None or dakika >= bas * 60) and (son is None or dakika < son * 60)


def saat_filtresine_uyar_mi(bilet, rota, tek):
    """
    v8: Gidiş / dönüş kalkış saati filtresi (rota ayarında açıksa).
    - Aviasales: saat, bilet tarihinin içinde yazar (sadece tarih varsa bilet elenir).
    - Google: gidiş saati okunur; dönüş saatini Google zaten sorguda filtreler (filtre_imza ile kontrol).
    """
    if not rota.get("saat_filtresi"):
        return True
    gs, ds = saat_araligi(rota.get("gidis_saat")), saat_araligi(rota.get("donus_saat"))
    google = str(bilet.get("kaynak", "")).startswith("Google")
    if google and bilet.get("filtre_imza", "") != filtre_imza(rota):
        return False                                  # Filtre değişmeden önce taranmış eski Google sonucu
    if gs:
        dakika = _kalkis_dakikasi(bilet.get("kalkis_saati") if google else bilet.get("departure_at"))
        if not _aralikta_mi(dakika, gs):
            return False
    if ds and not tek and not google:
        if not _aralikta_mi(_kalkis_dakikasi(bilet.get("return_at")), ds):
            return False
    return True


def _ortak_filtreler(bilet, rota, pasaport_ulkeleri, tek):
    """Aktarma, uçuş süresi, pasaport ve (v8) kalkış saati filtreleri (tek yön ve gidiş-dönüş için ortak)."""
    if not saat_filtresine_uyar_mi(bilet, rota, tek):
        return False
    en_fazla = int(rota.get("max_aktarma", 9))
    if int(bilet.get("transfers") or 0) > en_fazla:
        return False
    if not tek and int(bilet.get("return_transfers") or 0) > en_fazla:
        return False
    max_saat = float(rota.get("max_ucus_saat", 0) or 0)
    if max_saat > 0:
        saat = ucus_saati(bilet)
        if saat is None or saat > max_saat:
            return False
    if rota.get("sadece_pasaport"):
        if VT.ulke(bilet.get("destination_airport"), bilet.get("destination")) not in pasaport_ulkeleri:
            return False
    return True


# ---------------------------------------------------------------------------
# 3) GOOGLE FLIGHTS - CANLI TARAMA VE DOĞRULAMA
# ---------------------------------------------------------------------------
def _saat_coz(deger):
    """Google'ın saat biçimi: [6] -> '06:00', [None, 31] -> '00:31', [20, 35] -> '20:35'."""
    dolgulu = [*(deger or []), None, None]
    return f"{dolgulu[0] or 0:02d}:{dolgulu[1] or 0:02d}"


class BosSayfa(ValueError):
    """Google'ın bazen döndürdüğü, uçuş verisi içermeyen kabuk sayfa (yeniden denenir)."""


class KesfetSayfasi(BosSayfa):
    """Arama sonucu yerine gelen 'keşfet' sayfası (başka adres biçimiyle yeniden denenir)."""


SON_TANI = {}                     # Son okunan Google sayfasının özeti (google_tara tanı kaydına ekler)
GOOGLE_ADRES = "https://www.google.com/travel/flights"
GOOGLE_TFU = "EgQIABABIgA"        # Google'ın "tüm uçuşları ve fiyatları göster" koşulu (3.1.0'da eksik)
# (adres, ek parametreler) — Google bulut sunucusuna bazen arama yerine keşfet sayfası verdiği için sırayla denenir
ADRES_BICIMLERI = [
    (GOOGLE_ADRES, {"tfu": GOOGLE_TFU}),                    # Türkiye'deki bilgisayardan doğrulanan biçim
    (GOOGLE_ADRES + "/search", {"tfu": GOOGLE_TFU}),
    (GOOGLE_ADRES, {}),
    (GOOGLE_ADRES + "/search", {"tfu": GOOGLE_TFU, "hl": "en"}),             # İngilizce arayüz
    (GOOGLE_ADRES + "/search", {"tfu": GOOGLE_TFU, "gl": "TR"}),
]
CALISAN_BICIM = 0                 # En son işe yarayan biçimin sırası
GOOGLE_ENGELLI = False            # Bu turda Google hiç sonuç vermediyse doğrulama denenmez


def google_sayfasi_al(sorgu, deneme=3):
    """
    v7: Google Flights sayfasını çeker. Google isteklerin bir kısmına (ölçümde ~4'te 1) uçuş verisi
    olmayan boş kabuk sayfa döndürüyor: bu durumda kısa bekleyip YENİ bir bağlantıyla tekrar dener.
    Dönen: (uçuş listesi, deneme sayısı)
    """
    from primp import Client
    temel = dict(sorgu.params())
    # Denenecek adres biçimleri (sırayla). Bulut sunucusu ABD'de olduğu için Google'a Türkiye bölgesi
    # (gl=TR) de bildirilir; işe yarayan biçim hatırlanır ve sonraki sorgularda önce o denenir.
    global CALISAN_BICIM
    sira = sorted(range(len(ADRES_BICIMLERI)), key=lambda i: i != CALISAN_BICIM)
    son_hata, deneme_sayisi = None, 0
    for i in sira:
        adres, ek = ADRES_BICIMLERI[i]
        params = {**temel, **ek}
        for _ in range(deneme):
            deneme_sayisi += 1
            istemci = Client(impersonate="chrome_145", impersonate_os="macos", referer=True, cookie_store=True)
            yanit = istemci.get(adres, params=params)
            try:
                ucuslar = google_ucuslari_oku(yanit.text)
                CALISAN_BICIM = i
                SON_TANI["bicim"] = i
                return ucuslar, deneme_sayisi
            except KesfetSayfasi as hata:
                son_hata = hata                            # Bu biçim işe yaramıyor: sıradaki biçime geç
                break
            except BosSayfa as hata:
                son_hata = hata                            # Geçici boş sayfa: aynı biçimi tekrar dene
                SON_TANI["durum_kodu"] = getattr(yanit, "status_code", None)
                time.sleep(random.uniform(2, 4))
    raise son_hata


def google_ucuslari_oku(html):
    """
    Google Flights sayfasındaki TÜM uçuşları okur (v5).
    Sayfadaki veride 2. bölüm = "En iyi uçuşlar", 3. bölüm = "Diğer uçuşlar".
    fast-flights 3.1.0 sadece 3. bölümü okuyor; az uçuşlu hatlarda tüm uçuşlar 2. bölümde olduğu için
    hiç sonuç dönmüyordu. Burada ikisi de okunur.
    Dönen: [{"fiyat", "havayollari", "aktarma", "sure", "kalkis_saati"}, ...]
    """
    from selectolax.lexbor import LexborHTMLParser
    tani = SON_TANI                                        # v7: bu sayfanın özeti (buluttaki sorunu görmek için)
    tani.clear()
    tani.update({"boyut": len(html), "veri": False})
    betik = LexborHTMLParser(html).css_first(r"script.ds\:1")
    if betik is None:
        # Sayfa başlığı neyin geldiğini anlatır (ör. "Before you continue", "Sorry...")
        baslik = LexborHTMLParser(html).css_first("title")
        tani["baslik"] = (baslik.text() if baslik else "")[:80]
        raise BosSayfa("Google boş/eksik sayfa döndürdü")
    tani["veri"] = True
    veri = betik.text().split("data:", 1)[1].rsplit(",", 1)[0]
    if veri.endswith("errorHasStatus: true"):
        tani["hata_durumu"] = True
        return []                                          # Google: bu tarihte uçuş yok
    yuk = json.loads(veri)
    if isinstance(yuk, list) and len(yuk) < 4:
        # v7: Bulut sunucusu (ABD) bazen aramayı yok sayıp "keşfet" sayfası gönderiyor:
        # veride uçuş bölümleri hiç yok. Bu "uçuş yok" DEĞİL, başka adres biçimiyle tekrar denenir.
        tani["bolum_sayisi"] = len(yuk)
        tani["veri_basi"] = veri[:200]
        raise KesfetSayfasi("Google aramayı yok sayıp keşfet sayfası döndürdü")
    ucuslar = []
    for bolum in (2, 3):                                   # 2 = En iyi uçuşlar, 3 = Diğer uçuşlar
        try:
            liste = yuk[bolum][0] or []
        except (IndexError, TypeError):
            liste = []
        tani[f"b{bolum}"] = len(liste)
        for kayit in liste:
            try:
                ucus = kayit[0]
                fiyat = kayit[1][0][1] if kayit[1] and kayit[1][0] else None   # Fiyatsız kayıt olabilir
                if not fiyat:
                    tani["fiyatsiz"] = tani.get("fiyatsiz", 0) + 1
                    continue
                segmentler = ucus[2] or []
                ucuslar.append({
                    "fiyat": float(fiyat),
                    "havayollari": [str(h) for h in (ucus[1] or [])],
                    "aktarma": max(0, len(segmentler) - 1),
                    "sure": sum(int(sg[11] or 0) for sg in segmentler) or None,
                    "kalkis_saati": _saat_coz(segmentler[0][8]) if segmentler else None,
                })
            except (IndexError, TypeError, ValueError):
                tani["bozuk"] = tani.get("bozuk", 0) + 1
                continue                                   # Tek bir bozuk kayıt tüm sayfayı bozmasın
    if not ucuslar:
        # Uçuş çıkmadıysa verinin başını sakla: Google ne gönderdi, sonradan bakılabilsin
        tani["veri_basi"] = veri[:400]
        try:
            tani["bolum_sayisi"] = len(yuk)
        except TypeError:
            pass
    return ucuslar


def google_sorgu(kalkis, varis, gidis, donus, rota, birim):
    """Google Flights'ta gidiş-dönüş (donus=None ise tek yön) arar. Dönen: (en ucuz uçuş veya None, link)."""
    fast_flights_hazirla()
    from fast_flights import FlightQuery, Passengers, create_query
    en_fazla = int(rota.get("max_aktarma", 9))
    aktarma = None if en_fazla >= 9 else en_fazla
    havayollari = list(rota.get("havayollari") or []) or None     # Havayolu filtresi Google'a da gider
    def saat_ayari(aralik):
        """v8: Panel aralığı -> Google parametreleri. Google 'en geç 16' = 16:59'a kadar sayar,
        bu yüzden 'en geç 17' (17:00'den önce) için 16 gönderilir."""
        if not (rota.get("saat_filtresi") and aralik):
            return {}
        bas, son = aralik
        ayar = {}
        if bas is not None:
            ayar["earliest_departure_hour"] = max(0, min(23, bas))
        if son is not None:
            ayar["latest_departure_hour"] = max(0, min(23, son - 1))
        return ayar
    bacaklar = [FlightQuery(date=gidis, from_airport=kalkis, to_airport=varis, max_stops=aktarma,
                            airlines=havayollari, **saat_ayari(saat_araligi(rota.get("gidis_saat"))))]
    if donus:
        bacaklar.append(FlightQuery(date=donus, from_airport=varis, to_airport=kalkis, max_stops=aktarma,
                                    airlines=havayollari, **saat_ayari(saat_araligi(rota.get("donus_saat")))))
    sorgu = create_query(flights=bacaklar, trip="round-trip" if donus else "one-way", seat="economy",
                         passengers=Passengers(adults=1), language="tr", currency=birim)
    tum, deneme = google_sayfasi_al(sorgu)
    SON_TANI["deneme"] = deneme
    SON_TANI["toplam_ucus"] = len(tum)
    # Aktarma sınırı sorguda da var; yine de sonuçta bir kez daha kontrol et
    ucuslar = [u for u in tum if aktarma is None or u["aktarma"] <= aktarma]
    SON_TANI["uygun_ucus"] = len(ucuslar)
    link = sorgu.url() + "&tfu=" + GOOGLE_TFU
    return (min(ucuslar, key=lambda u: u["fiyat"]) if ucuslar else None), link


def google_linki(kalkis, varis, gidis, donus=None):
    """Sorgu kurulamazsa kullanılacak basit Google Flights arama linki."""
    metin = f"Flights from {kalkis} to {varis} on {gidis}" + (f" through {donus}" if donus else " one way")
    return "https://www.google.com/travel/flights?q=" + requests.utils.quote(metin)


def google_kombinasyonlari(rota):
    """
    Rotanın Google'da denenecek tüm (kalkış, varış, gidiş, dönüş) kombinasyonları.
    Sadece belirli şehir/havalimanı kodlu rotalar (ülke ve tüm dünya Google'da taranmaz).
    """
    if rota.get("varis_modu") == "dunya":
        return []
    varislar = [k for k in kod_listesi(rota.get("varis", "")) if len(k) == 3]
    if not varislar:
        return []
    ilk = max(tarih_coz(rota["gidis_ilk"]), date.today() + timedelta(days=1))
    son = tarih_coz(rota["gidis_son"])
    kmin, kmax = kalis_araligi(rota)
    tarihler = []
    g = ilk
    while g <= son:
        if tek_yon(rota):                                        # Tek yön: sadece gidiş tarihleri
            sahte = {"departure_at": g.isoformat(), "return_at": None, "transfers": 0, "duration_to": 1,
                     "airline": next(iter(rota.get("havayollari") or []), "")}
            if bilet_uygun_mu(sahte, dict(rota, max_ucus_saat=0, sadece_pasaport=False, saat_filtresi=False), set()):
                tarihler.append((g.isoformat(), None))
            g += timedelta(days=1)
            continue
        for gece in range(kmin, kmax + 1):
            d = g + timedelta(days=gece)
            sahte = {"departure_at": g.isoformat(), "return_at": d.isoformat(), "transfers": 0,
                     "return_transfers": 0, "duration_to": 1,
                     "airline": next(iter(rota.get("havayollari") or []), "")}
            kurallar = dict(rota, max_ucus_saat=0, sadece_pasaport=False, saat_filtresi=False)   # Bunlar sonuçta uygulanır
            if bilet_uygun_mu(sahte, kurallar, set()):
                tarihler.append((g.isoformat(), d.isoformat()))
        g += timedelta(days=1)
    ciftler = [(k, v) for kk in kalkis_kodlari(rota) for k in VT.havalimanlari(kk)
               for vv in varislar for v in VT.havalimanlari(vv) if k != v]
    # Önce tarihleri dolaş: aynı tarih için tüm havalimanı çiftleri art arda
    return [(k, v, gd, dd) for gd, dd in tarihler for k, v in ciftler]


# ---------------------------------------------------------------------------
# 3b) PEGASUS FİYAT TAKVİMİ (v7) – Google bulut sunucusuna arama sonucu vermediği için
# ---------------------------------------------------------------------------
PEGASUS_ADRES = "https://www.flypgs.com/apint/cheapfare/flight-calender-prices"
PEGASUS_BASLIK = {"Content-Type": "application/json", "X-Platform": "web", "X-Version": "1.66.0",
                  "Accept": "*/*", "Origin": "https://www.flypgs.com", "Referer": "https://www.flypgs.com/",
                  "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:142.0) Gecko/20100101 Firefox/142.0"}
PEGASUS_PARA = {"TRY", "EUR", "USD"}


def _ay_ekle(gun, ay_sayisi):
    """Ayın ilk günü + n ay: date(2027,11,1) + 3 -> date(2028,2,1)"""
    toplam = gun.year * 12 + gun.month - 1 + ay_sayisi
    return date(toplam // 12, toplam % 12 + 1, 1)


def pegasus_takvim(kalkis, varis, ilk, son, birim, saglik):
    """
    Pegasus'un sitesindeki 'en ucuz fiyat takvimi': her gün için en ucuz TEK YÖN fiyat.
    Bir istek 3 ay döndürür. Dönen: {"2027-06-04": (fiyat, kampanya_mı), ...}
    """
    fiyatlar = {}
    ay = date(ilk.year, ilk.month, 1)
    while ay <= son:
        saglik["istek"] += 1
        try:
            yanit = requests.post(PEGASUS_ADRES, headers=PEGASUS_BASLIK, timeout=25,
                                  json={"depPort": kalkis, "arrPort": varis, "flightDate": ay.isoformat(),
                                        "currency": birim})
            veri = yanit.json()
        except Exception as hata:
            saglik["hata"] += 1
            saglik["son_hata"] = f"{type(hata).__name__}: {str(hata)[:120]}"
            break
        aylar = veri.get("cheapFareFlightCalenderModelList") or []
        if not aylar:
            if veri.get("message"):
                saglik["son_hata"] = str(veri.get("message"))[:120]
            break                                          # Pegasus bu hatta / bu aylarda uçmuyor
        saglik["basarili"] += 1
        for ay_verisi in aylar:
            for gun in ay_verisi.get("days") or []:
                ucret = (gun.get("cheapFare") or {}).get("amount")
                if ucret:
                    fiyatlar[gun["flightDate"]] = (float(ucret), bool(gun.get("campaignFare")))
        ay = _ay_ekle(ay, len(aylar))                      # Dönen ay sayısı kadar ileri git
        time.sleep(random.uniform(0.5, 1.2))
    return fiyatlar


def pegasus_biletleri(rotalar, birim, saglik):
    """
    Belirli varışlı rotalarda Pegasus takviminden gidiş-dönüş (gidiş + dönüş tek yön toplamı)
    veya tek yön biletler üretir. Dönen: rota id -> bilet listesi
    """
    sonuc = {}
    if birim not in PEGASUS_PARA:
        return sonuc
    takvimler = {}                                         # Aynı hat için takvim bir kez çekilir
    for rota in rotalar:
        filtre = rota.get("havayollari") or []
        if filtre and "PC" not in filtre:
            continue                                       # Rota Pegasus'u istemiyor
        kombinasyonlar = google_kombinasyonlari(rota)
        if not kombinasyonlar:
            continue
        ilk = min(tarih_coz(k[2]) for k in kombinasyonlar)
        son = max(tarih_coz(k[3] or k[2]) for k in kombinasyonlar)
        biletler = []
        for kalkis, varis, gidis, donus in kombinasyonlar:
            for a, b in ((kalkis, varis), (varis, kalkis)) if donus else ((kalkis, varis),):
                if (a, b) not in takvimler:
                    takvimler[(a, b)] = pegasus_takvim(a, b, ilk, son, birim, saglik)
            git = takvimler[(kalkis, varis)].get(gidis)
            don = takvimler[(varis, kalkis)].get(donus) if donus else (0.0, False)
            if not git or not don:
                continue
            biletler.append({
                "origin": kalkis, "destination": varis, "origin_airport": kalkis, "destination_airport": varis,
                "price": round(git[0] + don[0]), "airline": "PC",
                "departure_at": gidis, "return_at": donus, "transfers": 0, "return_transfers": 0,
                "link": "https://www.flypgs.com/", "kaynak": "Pegasus",
                "pegasus_kampanya": git[1] or don[1],
                "gorulme": datetime.now(timezone.utc).isoformat(),
            })
        saglik["bilet"] += len(biletler)
        sonuc[rota.get("id") or rota.get("ad")] = biletler
    return sonuc


YEREL_DOSYA = KOK / "yerel_google.json"   # Bilgisayardaki yerel tarayıcının depoya yazdığı sonuçlar
YEREL_GECERLILIK_SAAT = 12                # Yerelde bulunan fiyat kaç saat geçerli sayılsın
YEREL_UYARI_SAAT = 24                     # Bu kadar saat tarama gelmezse panelde uyarı


def yerel_sonuclari(rotalar, pasaport):
    """
    v7: Kullanıcının bilgisayarındaki yerel tarayıcının bulduğu fiyatlar (rota id -> bilet listesi).
    Eskimiş (12 saatten eski), tarihi geçmiş ya da rota ayarına artık uymayan fiyatlar alınmaz.
    Dönen: (sonuçlar, dosyadaki genel bilgi)
    """
    veri = {}
    try:
        veri = json.loads(YEREL_DOSYA.read_text(encoding="utf-8"))
    except Exception:
        return {}, {}
    simdi = datetime.now(timezone.utc)
    rota_idleri = {r.get("id") or r.get("ad"): r for r in rotalar}
    sonuc = {}
    for rid, liste in (veri.get("rotalar") or {}).items():
        rota = rota_idleri.get(rid)
        if not rota:
            continue
        for bilet in liste:
            try:
                yas = (simdi - datetime.fromisoformat(bilet["gorulme"])).total_seconds() / 3600
            except Exception:
                continue
            if yas <= YEREL_GECERLILIK_SAAT and bilet_uygun_mu(bilet, rota, pasaport):
                sonuc.setdefault(rid, []).append(dict(bilet))
    return sonuc, {k: v for k, v in veri.items() if k != "rotalar"}


def fast_flights_hazirla():
    """
    v6: fast-flights 3.1.0, 'typing_extensions' paketine ihtiyaç duyduğu halde bunu kurulum listesine
    yazmamış. Bulutta bu paket yoksa Google taraması HİÇ çalışmıyordu (v4 ve v5'teki asıl hata).
    requirements.txt'ye eklendi; yine de eksikse Python'un kendi 'typing' modülünden yedek oluşturulur.
    """
    try:
        import typing_extensions  # noqa: F401
    except ImportError:
        import types
        import typing
        yedek = types.ModuleType("typing_extensions")
        yedek.override = getattr(typing, "override", lambda fonksiyon: fonksiyon)
        yedek.Final = typing.Final
        sys.modules["typing_extensions"] = yedek


def google_tara(rotalar, birim, durum, ayarlar, pasaport):
    """
    Belirli rotalarda Google Flights'ı canlı tarar. Her turda sınırlı sorgu yapar ve
    kaldığı yeri durum.json'a yazar; böylece tüm tarih kombinasyonları sırayla taranır.
    v5: Bulunan fiyatlar durum["_google_bulunan"] içinde 2 gün hatırlanır (google_hafizasi okur),
    turun sağlık bilgisi durum["_google_saglik"] içine yazılır.
    """
    if not ayarlar.get("google_tarama", True):
        return
    aralik = float(ayarlar.get("google_aralik_dk", 30))     # (kampanya modunda main kısaltır)
    simdi = datetime.now(timezone.utc)
    son = durum.get("_google_son")
    if son and (simdi - datetime.fromisoformat(son)).total_seconds() < aralik * 60 - 60:
        return                                     # Henüz zamanı gelmedi
    uygun = [(r, google_kombinasyonlari(r)) for r in rotalar]
    uygun = [(r, k) for r, k in uygun if k]
    if not uygun:
        return
    try:
        fast_flights_hazirla()
        import fast_flights  # noqa: F401
    except Exception as hata:
        print(f"  fast-flights açılamadı, Google taraması atlandı: {hata}", file=sys.stderr)
        durum["_google_saglik"] = {"zaman": simdi.isoformat(), "sorgu": 0, "basarili": 0, "bulunan": 0,
                                   "hata": 1, "son_hata": f"Google kütüphanesi açılamadı: {type(hata).__name__}: {hata}"}
        durum["_google_son"] = simdi.isoformat()
        return

    butce = int(ayarlar.get("google_tur_sorgu", 15))
    pay = max(1, butce // len(uygun))
    isaretci = durum.setdefault("_google_isaret", {})
    hafiza = durum.setdefault("_google_bulunan", {})
    saglik = {"zaman": simdi.isoformat(), "sorgu": 0, "basarili": 0, "bulunan": 0, "hata": 0, "son_hata": ""}
    ust_uste_hata = 0
    for rota, kombinasyonlar in uygun:
        rid = rota.get("id") or rota.get("ad")
        rota_hafiza = hafiza.setdefault(rid, {})
        bas = isaretci.get(rid, 0) % len(kombinasyonlar)
        secilen = [kombinasyonlar[(bas + i) % len(kombinasyonlar)] for i in range(min(pay, len(kombinasyonlar)))]
        isaretci[rid] = (bas + len(secilen)) % len(kombinasyonlar)
        for kalkis, varis, gidis, donus in secilen:
            if ust_uste_hata >= 3:                 # Muhtemelen geçici engel: bu turu bırak
                print("  Google üst üste hata verdi, bu tur durduruldu.", file=sys.stderr)
                break
            saglik["sorgu"] += 1
            anahtar = f"{kalkis}|{varis}|{gidis}|{donus or ''}"
            SON_TANI.clear()
            try:
                ucus, link = google_sorgu(kalkis, varis, gidis, donus, rota, birim)
                ust_uste_hata = 0
                saglik["basarili"] += 1
            except Exception as hata:
                ust_uste_hata += 1
                saglik["hata"] += 1
                saglik["son_hata"] = f"{type(hata).__name__}: {str(hata)[:150]}"
                SON_TANI["hata"] = saglik["son_hata"]
                print(f"  Google {kalkis}-{varis} {gidis}: {hata}", file=sys.stderr)
                continue
            finally:
                # v7: her sorgunun özeti (son 12 tanesi son_sonuclar.json'a yazılır)
                saglik.setdefault("tani", []).append({"rota": rid, "tarih": f"{gidis}>{donus or ''}", **SON_TANI})
                time.sleep(random.uniform(1.5, 3.5))   # İnsan gibi, aralıklı sorgu
            if not ucus:
                rota_hafiza.pop(anahtar, None)     # Bu tarihte artık uygun uçuş yok
                continue
            saglik["bulunan"] += 1
            rota_hafiza[anahtar] = {
                "origin": kalkis, "destination": varis, "origin_airport": kalkis, "destination_airport": varis,
                "price": ucus["fiyat"], "airline": ", ".join(ucus["havayollari"][:2]) or "?",
                "departure_at": gidis, "return_at": donus,
                "transfers": ucus["aktarma"], "return_transfers": ucus["aktarma"] if donus else 0,
                "duration_to": ucus["sure"], "kalkis_saati": ucus["kalkis_saati"],
                "link": link, "kaynak": "Google Flights", "gorulme": simdi.isoformat(),
                "filtre_imza": filtre_imza(rota),          # v8: hangi saat filtresiyle tarandı
            }
        if ust_uste_hata >= 3:
            break
    global GOOGLE_ENGELLI
    GOOGLE_ENGELLI = saglik["hata"] > 0 and saglik["basarili"] == 0
    saglik["tani"] = saglik.get("tani", [])[-12:]
    for t in saglik["tani"]:                       # v7: tanı bilgisi çalışma kaydında da görünsün
        print("  TANI " + json.dumps(t, ensure_ascii=False)[:900])
    print(f"  Google: {saglik['sorgu']} sorgu, {saglik['basarili']} yanıt, {saglik['bulunan']} fiyat bulundu"
          + (f", {saglik['hata']} hata" if saglik["hata"] else ""))
    durum["_google_saglik"] = saglik
    durum["_google_son"] = simdi.isoformat()


def google_hafizasi(rotalar, durum, pasaport):
    """
    Google'da son 2 günde bulunan fiyatlar (rota id -> bilet listesi). Eskiyenleri, tarihi geçenleri
    ve artık olmayan rotaları hafızadan siler; rota başına en ucuz GOOGLE_HAFIZA_ROTA_BASI kayıt kalır.
    """
    simdi = datetime.now(timezone.utc)
    hafiza = durum.get("_google_bulunan", {})
    rota_idleri = {r.get("id") or r.get("ad"): r for r in rotalar}
    sonuc = {}
    for rid in list(hafiza):
        if rid not in rota_idleri:
            hafiza.pop(rid)                        # Silinen / kapatılan rota
            continue
        rota = rota_idleri[rid]
        temiz = {}
        for anahtar, bilet in hafiza[rid].items():
            try:
                yas_saat = (simdi - datetime.fromisoformat(bilet["gorulme"])).total_seconds() / 3600
            except Exception:
                continue
            if yas_saat > GOOGLE_HAFIZA_SAAT or not bilet_uygun_mu(bilet, rota, pasaport):
                continue                           # Eskimiş, tarihi geçmiş ya da rota ayarı değişmiş
            temiz[anahtar] = bilet
        en_ucuzlar = sorted(temiz.items(), key=lambda kv: kv[1]["price"])[:GOOGLE_HAFIZA_ROTA_BASI]
        hafiza[rid] = dict(en_ucuzlar)
        sonuc[rid] = [dict(b) for _, b in en_ucuzlar]
    return sonuc


def google_dogrula(bilet, rota, birim, canli=True):
    """Aviasales'in bulduğu bileti Google'da kontrol eder: (fiyat veya None, link)."""
    gidis = str(bilet["departure_at"])[:10]
    donus = str(bilet["return_at"])[:10] if bilet.get("return_at") else None
    kalkis = bilet.get("origin_airport") or bilet["origin"]
    varis = bilet.get("destination_airport") or bilet["destination"]
    link = google_linki(kalkis, varis, gidis, donus)
    if not canli or GOOGLE_ENGELLI:
        return None, link
    try:
        ucus, link = google_sorgu(kalkis, varis, gidis, donus, rota, birim)
        return (ucus["fiyat"] if ucus else None), link
    except Exception as hata:
        print(f"  Google doğrulaması yapılamadı: {hata}", file=sys.stderr)
        return None, link


# ---------------------------------------------------------------------------
# 4) ROTA TARAMA (tüm kaynakları birleştirir)
# ---------------------------------------------------------------------------
def rota_tara(rota, birim, pasaport, pazarlar, bitis_zamani, google_biletleri):
    """
    Rotayı tüm kaynaklarda tarar; her varış ŞEHRİ için en ucuz SEHIR_BASI_TARIH farklı tarihi döndürür.
    Dönen: (şehir anahtarı -> fiyata göre sıralı bilet listesi, istatistik sözlüğü)
    """
    son = tarih_coz(rota["gidis_son"])
    if son < date.today():
        return {}, {"sorgu": 0, "incelenen": 0, "atlanan": 0}
    dunya = rota.get("varis_modu") == "dunya"
    varislar = [] if dunya else kod_listesi(rota.get("varis", ""))
    sehir_kodlari = [k for k in varislar if len(k) == 3]
    ulke_kodlari = {k for k in varislar if len(k) == 2}
    gorevler = aviasales_gorevleri(rota, birim, pazarlar, sehir_kodlari, dunya or bool(ulke_kodlari))
    # Sırayı karıştır: süre yetmezse her turda FARKLI sorgular atlansın, zamanla hepsi taransın
    random.shuffle(gorevler)

    en_iyi, ist = {}, {"sorgu": 0, "incelenen": 0, "atlanan": 0, "hata": 0}
    kilit = threading.Lock()

    def degerlendir(bilet):
        """Bileti kurallardan geçir; geçerse o şehrin en ucuzu mu diye bak."""
        if bilet is None:
            return
        ist["incelenen"] += 1
        if bilet.get("origin") and bilet.get("origin") == bilet.get("destination"):
            return
        varis_ulke = VT.ulke(bilet.get("destination_airport"), bilet.get("destination"))
        if not dunya:
            # Belirli modda: ya istenen şehir kodlarından biri ya da istenen ülkelerden biri olmalı
            sehir_eslesti = VT.anahtar(bilet.get("destination")) in {VT.anahtar(k) for k in sehir_kodlari} or \
                bilet.get("destination") in sehir_kodlari or bilet.get("destination_airport") in sehir_kodlari
            if not (sehir_eslesti or varis_ulke in ulke_kodlari):
                return
        if not bilet_uygun_mu(bilet, rota, pasaport):
            return
        # Aynı şehir + aynı gidiş/dönüş tarihi için sadece en ucuzu tutulur
        anahtar = (VT.anahtar(bilet.get("destination"), bilet.get("destination_airport")),
                   str(bilet["departure_at"])[:10], str(bilet.get("return_at") or "")[:10])
        if anahtar not in en_iyi or bilet["price"] < en_iyi[anahtar]["price"]:
            en_iyi[anahtar] = bilet

    def calistir(gorev):
        aciklama, yol, parametre, cevirici = gorev
        if time.monotonic() > bitis_zamani:
            return aciklama, None, "atlandi"
        try:
            return aciklama, (tp_istek(yol, parametre), cevirici, parametre.get("market")), None
        except Exception as hata:
            return aciklama, None, str(hata)

    with ThreadPoolExecutor(max_workers=AVIASALES_PARALEL) as havuz:
        for gelecek in as_completed([havuz.submit(calistir, g) for g in gorevler]):
            aciklama, sonuc, hata = gelecek.result()
            if hata == "atlandi":
                ist["atlanan"] += 1
                continue
            ist["sorgu"] += 1
            if hata:
                ist["hata"] += 1
                print(f"  {aciklama}: {hata}", file=sys.stderr)
                continue
            veri, cevirici, pazar = sonuc
            kayitlar = list(veri.values()) if isinstance(veri, dict) else (veri or [])
            with kilit:
                for k in kayitlar:
                    degerlendir(cevirici(k, f"Aviasales ({pazar})"))

    # Google'ın canlı bulduğu (ve son 2 günde hatırlanan) biletleri de aynı havuza kat
    for bilet in google_biletleri:
        degerlendir(bilet)
    # Şehir başına en ucuz birkaç farklı tarih
    sehirler = {}
    for (sehir, _g, _d), bilet in en_iyi.items():
        sehirler.setdefault(sehir, []).append(bilet)
    for sehir in sehirler:
        sehirler[sehir] = sorted(sehirler[sehir], key=lambda b: b["price"])[:SEHIR_BASI_TARIH]
    return sehirler, ist


# ---------------------------------------------------------------------------
# 5) BİLDİRİM
# ---------------------------------------------------------------------------
def telegram_gonder(metin):
    if not (TELEGRAM_TOKEN and TELEGRAM_CHAT_ID):
        print("  Telegram bilgileri eksik, atlandı.", file=sys.stderr)
        return False
    parcalar, parca = [], ""
    for blok in metin.split("\n\n"):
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
    rehber = {}
    for parca in MAIL_ALICILAR.replace("\n", ";").split(";"):
        if "=" in parca:
            etiket, adres = parca.split("=", 1)
            if adres.strip():
                rehber[etiket.strip()] = adres.strip()
        elif "@" in parca:
            rehber[parca.strip()] = parca.strip()
    if not rehber:
        tek = MAIL_ALICI or MAIL_ADRES
        if tek:
            rehber["Varsayılan"] = tek
    return rehber


def eposta_gonder(konu, metin_html, etiketler):
    if not (MAIL_ADRES and MAIL_SIFRE):
        print("  E-posta bilgileri eksik, atlandı.", file=sys.stderr)
        return False
    rehber = eposta_rehberi()
    alicilar = [rehber[e] for e in etiketler if e in rehber] if etiketler else list(rehber.values())
    alicilar = list(dict.fromkeys(alicilar))
    if not alicilar:
        # v7: Rotada seçili kişi (örn. "Ben") buluttaki alıcı listesinde yok (liste buluta hiç kaydedilmemiş).
        # Eskiden mail hiç gitmiyordu; artık en azından kendi adresine (MAIL_ALICI / MAIL_ADRES) gider.
        yedek = MAIL_ALICI or MAIL_ADRES
        print(f"  Seçili alıcı ({', '.join(etiketler)}) bulutta kayıtlı değil; kendi adresine gönderiliyor.",
              file=sys.stderr)
        alicilar = [yedek] if yedek else []
    if not alicilar:
        print("  E-posta alıcısı bulunamadı.", file=sys.stderr)
        return False
    mesaj = MIMEText(metin_html.replace("\n", "<br>"), "html", "utf-8")
    mesaj["Subject"], mesaj["From"], mesaj["To"] = konu, MAIL_ADRES, ", ".join(alicilar)
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context()) as sunucu:
            sunucu.login(MAIL_ADRES, MAIL_SIFRE)
            sunucu.send_message(mesaj, to_addrs=alicilar)
        return True
    except Exception as hata:
        print(f"  E-posta hatası: {hata}", file=sys.stderr)
        return False


def bildir(ayarlar, konu, metin, etiketler=None):
    kanallar = ayarlar.get("bildirim", {})
    basarili = False
    if kanallar.get("telegram", True):
        basarili |= telegram_gonder(f"<b>{konu}</b>\n\n{metin}")
    if kanallar.get("eposta", False):
        basarili |= eposta_gonder(konu, metin, etiketler or [])
    return basarili


def secenek_metni(sira, bilet, birim, esik, google_fiyat, google_link, denendi=True):
    """Tek bir uçuş seçeneğinin bildirim metni."""
    gidis = tarih_coz(bilet["departure_at"])
    donus = tarih_coz(bilet["return_at"]) if bilet.get("return_at") else None
    aktarma = lambda n: "direkt" if int(n or 0) == 0 else f"{n} aktarma"
    varis_kodu = bilet.get("destination_airport") or bilet["destination"]
    ulke = VT.ulke(bilet.get("destination_airport"), bilet.get("destination"))
    sehir = VT.sehir(bilet.get("destination"), bilet.get("destination_airport"), VT.anahtar(varis_kodu))
    saat = ucus_saati(bilet)
    google_kaynakli = bilet.get("kaynak") == "Google Flights"
    ok = "⇄" if donus else "→"
    # Havayolu kodu biliniyorsa adıyla göster: VF -> AJet (VF)
    havayolu = str(bilet.get("airline") or "?")
    if havayolu in HAVAYOLU_GORUNEN:
        havayolu = f"{HAVAYOLU_GORUNEN[havayolu]} ({havayolu})"
    satirlar = []
    if bilet.get("kampanya"):
        satirlar.append(f"🔥 <b>KAMPANYA: {bilet['kampanya']}</b>")
    satirlar += [
        f"<b>{sira}) {bilet['origin']} {ok} {sehir} ({varis_kodu}) – {VT.ulke_adi(ulke)}</b>",
        f"💰 <b>{para(bilet['price'], birim)}</b>  (eşik: {para(esik, birim)})" + ("" if donus else "  · tek yön"),
        f"🛫 {gidis:%d.%m.%Y} {GUN_ADLARI[gidis.weekday()]}"
        + (f" {bilet['kalkis_saati']}" if bilet.get("kalkis_saati") else "")
        + f" – {aktarma(bilet.get('transfers'))}" + (f", ~{saat:.1f} sa" if saat else ""),
    ]
    if donus:
        satirlar += [f"🛬 {donus:%d.%m.%Y} {GUN_ADLARI[donus.weekday()]} – {aktarma(bilet.get('return_transfers'))}",
                     f"🌙 {(donus - gidis).days} gece   🏷️ {havayolu}"]
    else:
        satirlar.append(f"🏷️ {havayolu}")
    yas = ""
    if google_kaynakli and bilet.get("gorulme"):
        dakika = (datetime.now(timezone.utc) - datetime.fromisoformat(bilet["gorulme"])).total_seconds() / 60
        yas = " (canlı fiyat, az önce)" if dakika < 45 else f" (canlı fiyat, {dakika / 60:.0f} saat önce görüldü)"
    elif google_kaynakli:
        yas = " (canlı fiyat)"
    if bilet.get("kaynak") == "Pegasus":
        yas = " fiyat takvimi (gidiş + dönüş tek yön fiyatlarının toplamı)"
    satirlar.append(f"📡 Kaynak: {bilet.get('kaynak', 'Aviasales')}{yas}")
    if not google_kaynakli:
        if google_fiyat:
            satirlar.append(f"{'✅' if google_fiyat <= esik else '⚠️'} Google Flights şu an: {para(google_fiyat, birim)}")
        elif denendi and not GOOGLE_ENGELLI:
            satirlar.append("ℹ️ Google'da doğrulanamadı, linkten kontrol et.")
        site = "Pegasus" if bilet.get("kaynak") == "Pegasus" else "Aviasales"
        satirlar.append(f'🔗 <a href="{bilet.get("link")}">{site}</a>  |  <a href="{google_link}">Google Flights</a>')
    else:
        satirlar.append(f'🔗 <a href="{bilet.get("link")}">Google Flights</a>  |  '
                        f'<a href="{aviasales_linki(bilet["origin"], bilet["departure_at"], varis_kodu, bilet.get("return_at"))}">Aviasales</a>')
    # v5: Aynı şehir için diğer ucuz tarihler (en ucuz 5 tarihten geri kalanlar)
    diger = [d for d in bilet.get("diger_tarihler") or [] if d["price"] <= esik]
    if diger:
        satirlar.append("📅 Diğer uygun tarihler:")
        for d in diger:
            g = tarih_coz(d["departure_at"])
            tarih = f"{g:%d.%m.%Y} {GUN_ADLARI[g.weekday()]}"
            if d.get("return_at"):
                dn = tarih_coz(d["return_at"])
                tarih += f" → {dn:%d.%m.%Y} {GUN_ADLARI[dn.weekday()]}"
            satirlar.append(f'   • {tarih} – <b>{para(d["price"], birim)}</b> '
                            f'(<a href="{d.get("link")}">{str(d.get("kaynak", "")).split(" (")[0]}</a>)')
    return "\n".join(satirlar)


# ---------------------------------------------------------------------------
# 6) ANA AKIŞ
# ---------------------------------------------------------------------------
def main():
    baslangic = time.monotonic()
    ayarlar = json_oku(AYAR_DOSYASI, {})
    durum = json_oku(DURUM_DOSYASI, {})
    eski_sonuc = json_oku(SONUC_DOSYASI, {})
    birim = ayarlar.get("para_birimi", "TRY")
    tekrar_saat = float(ayarlar.get("tekrar_bildirim_saat", 24))
    pasaport = set(ayarlar.get("pasaport_ulkeler", []))
    pazarlar = ayarlar.get("pazarlar") or VARSAYILAN_PAZARLAR
    simdi = datetime.now(timezone.utc)

    if TEST_MODU:
        ok = bildir(ayarlar, "Test bildirimi ✅",
                    "Uçak bileti botun çalışıyor (v8). Ucuz bilet bulunca buraya mesaj gelecek. 🎉")
        print("Test bildirimi gönderildi." if ok else "Test bildirimi gönderilemedi!")
        return
    if not TP_TOKEN:
        print("HATA: TP_TOKEN (Travelpayouts anahtarı) tanımlı değil.", file=sys.stderr)

    rotalar = [r for r in ayarlar.get("rotalar", []) if r.get("aktif", True)]

    # 0) Kampanya radarı (zamanı geldiyse): yeni kampanyaları haber ver, kampanya modunu aç
    radar_listesi = []
    try:
        radar_listesi, _ = radar.radar_calistir(ayarlar, durum, simdi)
    except Exception as hata:
        print(f"Radar hatası: {hata}", file=sys.stderr)
    if radar_listesi:
        print(f"Radar: {len(radar_listesi)} yeni kampanya.")
        bildir(ayarlar, f"📣 Kampanya radarı: {len(radar_listesi)} yeni kampanya", radar.radar_mesaji(radar_listesi),
               ayarlar.get("radar_eposta_alicilari"))
    aktif_kampanya = {k for k, bitis in durum.get("_kampanya", {}).items()
                      if datetime.fromisoformat(bitis) > simdi} if ayarlar.get("kampanya_modu", True) else set()
    google_ayar = ayarlar
    if aktif_kampanya:
        # Kampanya modu: Google daha sık ve daha çok tarasın
        google_ayar = dict(ayarlar,
                           google_aralik_dk=min(float(ayarlar.get("google_aralik_dk", 30)),
                                                float(ayarlar.get("kampanya_google_aralik_dk", 10))),
                           google_tur_sorgu=max(int(ayarlar.get("google_tur_sorgu", 15)),
                                                int(ayarlar.get("kampanya_google_sorgu", 30))))
        print("Kampanya modu açık:", ", ".join(HAVAYOLU_GORUNEN.get(k, k) for k in sorted(aktif_kampanya)))

    # 1) Google canlı taraması (zamanı geldiyse) - önce yapılır ki sonuçlar havuza katılsın
    google_turu = False
    google_sonuclari = {}
    yerel_acik = bool(ayarlar.get("yerel_google", False))
    yerel_bilgi = {}
    if rotalar:
        # Bulutta Google denenir: GitHub sunucularının bir kısmına Google sonuç veriyor, bir kısmına vermiyor
        onceki = durum.get("_google_son")
        google_tara(rotalar, birim, durum, google_ayar, pasaport)
        # Son Google turunda hiç sonuç alınamadıysa bu turda Google doğrulaması denenmez (zaman kaybı)
        son_g = durum.get("_google_saglik") or {}
        globals()["GOOGLE_ENGELLI"] = bool(son_g.get("hata")) and not son_g.get("basarili")
        google_turu = durum.get("_google_son") != onceki
        # Bu turda ve son 2 günde bulutta Google'da bulunan tüm fiyatlar
        google_sonuclari = google_hafizasi(rotalar, durum, pasaport)
        print(f"Google hafızası: {sum(len(v) for v in google_sonuclari.values())} uygun canlı fiyat.")
        if yerel_acik:
            # v7: Bilgisayardaki yerel tarayıcının bulduğu fiyatlar da eklenir (aynı tarih iki kaynakta
            # varsa rota taramasında ucuz olan seçilir)
            yerel_liste, yerel_bilgi = yerel_sonuclari(rotalar, pasaport)
            for rid, liste in yerel_liste.items():
                google_sonuclari.setdefault(rid, []).extend(liste)
            print(f"Yerel Google taraması: {sum(len(v) for v in yerel_liste.values())} uygun fiyat "
                  f"(son tarama: {yerel_bilgi.get('zaman', 'yok')}, bilgisayar: {yerel_bilgi.get('bilgisayar', '?')})")

    # 2) Aviasales: tüm rotalar için ortak süre bütçesi
    bitis = baslangic + AVIASALES_SURE_BUTCESI
    sonuclar, hatalar, ozet = [], [], {}
    # v5: Google taraması hiç yanıt alamıyorsa panelde görünsün (eskiden sessizce atlanıyordu)
    saglik = durum.get("_google_saglik") or {}
    if yerel_acik:
        # v7: Yerel tarama uzun süredir yapılmadıysa haber ver (bilgisayar kapalı olabilir)
        if not yerel_bilgi.get("zaman"):
            hatalar.append("Yerel Google taraması henüz hiç sonuç göndermedi. Bilgisayarda panelden "
                           "'Google'ı bu bilgisayardan tara' açık mı?")
        else:
            gecen = (datetime.now(timezone.utc) - datetime.fromisoformat(yerel_bilgi["zaman"])).total_seconds() / 3600
            if gecen > YEREL_UYARI_SAAT:
                hatalar.append(f"Yerel Google taraması {gecen:.0f} saattir yapılmadı (bilgisayar kapalı olabilir). "
                               "Bu sürede sadece Aviasales'e bakılıyor.")
            g = yerel_bilgi.get("google") or {}
            if g.get("hata") and not g.get("bulunan") and g.get("sorgu", 0) >= 3:
                hatalar.append(f"Yerel Google taraması fiyat bulamadı. Hata: {g.get('son_hata') or 'bilinmiyor'}")
    # v6: kütüphane hiç açılamadığında (sorgu = 0) da uyarı ver (yerel tarama açıkken gerek yok)
    if yerel_acik:
        pass
    elif saglik.get("hata") and not saglik.get("basarili"):
        hatalar.append(f"Google Flights taraması çalışmıyor ({saglik.get('sorgu', 0)} sorgu). "
                       f"Hata: {saglik.get('son_hata') or 'bilinmiyor'}")
    elif saglik.get("basarili", 0) >= 5 and not saglik.get("bulunan"):
        # v7: sayfalar geliyor ama içinden hiç fiyat çıkmıyor (v6'da sessiz kalan durum)
        hatalar.append(f"Google Flights {saglik['basarili']} sayfa döndürdü ama hiç fiyat okunamadı.")
    google_hakki = GOOGLE_DOGRULAMA_HAKKI if ayarlar.get("google_dogrulama", True) else 0
    istatistik = durum.setdefault("_istatistik", {"tur": 0, "kaynak": {}})

    for sira_no, rota in enumerate(rotalar):
        rid = rota.get("id") or rota.get("ad")
        esik = float(rota["esik"])
        print(f"▶ {rota.get('ad')} taranıyor...")
        # Kalan süreyi kalan rotalar arasında eşit paylaştır (ilk rota tüm süreyi yemesin)
        kalan_sure = max(0.0, bitis - time.monotonic())
        rota_bitis = time.monotonic() + kalan_sure / (len(rotalar) - sira_no)
        try:
            sehirler, ist = rota_tara(rota, birim, pasaport, pazarlar, rota_bitis, google_sonuclari.get(rid, []))
        except Exception as hata:
            hatalar.append(f"{rota.get('ad')}: {hata}")
            print(f"  HATA: {hata}", file=sys.stderr)
            continue
        print(f"  {ist['sorgu']} sorgu, {ist['incelenen']} kayıt, {len(sehirler)} uygun yer"
              + (f", {ist['atlanan']} sorgu süre yetmediği için sonraki tura kaldı" if ist["atlanan"] else ""))
        if ist["atlanan"]:
            hatalar.append(f"{rota.get('ad')}: süre yetmedi, {ist['atlanan']} sorgu atlandı (pazar/ay sayısını azaltabilirsin)")

        # Şehirler en ucuz fiyatına göre; her şehrin en ucuz bileti + diğer ucuz tarihleri
        sehir_listeleri = sorted(sehirler.values(), key=lambda liste: liste[0]["price"])
        sirali = []
        for liste in sehir_listeleri:
            liste[0]["diger_tarihler"] = liste[1:]
            sirali.append(liste[0])
        tum_tarihler = sorted((b for liste in sehir_listeleri for b in liste), key=lambda b: b["price"])
        # Kampanyadaki havayolunun biletini etiketle (mesajda "🔥 KAMPANYA: AJet" yazar)
        for b in tum_tarihler:
            ortak = havayolu_kodlari(b) & aktif_kampanya
            if ortak:
                b["kampanya"] = ", ".join(HAVAYOLU_GORUNEN.get(k, k) for k in sorted(ortak))
        ozet[rid] = {"sorgu": ist["sorgu"], "incelenen": ist["incelenen"]}   # Panelde bilgi için

        # Kaynak istatistiği: sadece Google'ın da çalıştığı turlarda say (adil karşılaştırma)
        if google_turu and sirali and google_kombinasyonlari(rota):
            kaynak = sirali[0].get("kaynak", "?").split(" (")[0]
            istatistik["kaynak"][kaynak] = istatistik["kaynak"].get(kaynak, 0) + 1
            istatistik["tur"] += 1

        sonuclar.append({
            "id": rid, "ad": rota.get("ad"), "bulundu": bool(sirali), "esik": esik,
            "secenekler": [{
                "fiyat": b["price"], "esik_altinda": b["price"] <= esik,
                "kalkis": b.get("origin_airport") or b["origin"],
                "varis": b.get("destination_airport") or b["destination"],
                "sehir": VT.sehir(b.get("destination"), b.get("destination_airport"),
                                  VT.anahtar(b.get("destination_airport") or b.get("destination"))),
                "ulke": VT.ulke_adi(VT.ulke(b.get("destination_airport"), b.get("destination"))),
                "gidis": str(b["departure_at"])[:10],
                "donus": str(b["return_at"])[:10] if b.get("return_at") else "tek yön",
                "havayolu": b.get("airline"), "aktarma": b.get("transfers", 0),
                "kaynak": b.get("kaynak"), "link": b.get("link"), "kampanya": b.get("kampanya"),
            } for b in tum_tarihler[:10]],                  # v5: tek şehirli rotada en ucuz 5 tarih görünür
        })

        # --- Bildirim: eşik altındaki her şehir için ayrı (tekrarları engelleyerek) ---
        max_secenek = int(rota.get("max_secenek", 10))
        yeni = []
        for b in [b for b in sirali if b["price"] <= esik][:max_secenek]:
            anahtar = f"{rid}:{VT.anahtar(b.get('destination'), b.get('destination_airport'))}"
            onceki = durum.get(anahtar)
            if onceki:
                gecen = (simdi - datetime.fromisoformat(onceki["zaman"])).total_seconds() / 3600
                if not (b["price"] < onceki["fiyat"] * 0.98 or gecen >= tekrar_saat):
                    continue
            yeni.append((anahtar, b))
        hala_ucuz = {f"{rid}:{VT.anahtar(b.get('destination'), b.get('destination_airport'))}"
                     for b in sirali if b["price"] <= esik}
        for anahtar in [k for k in durum if k.startswith(f"{rid}:") and k not in hala_ucuz]:
            durum.pop(anahtar)
        durum.pop(rid, None)
        if not yeni:
            continue

        bloklar = []
        for sira, (anahtar, b) in enumerate(yeni, 1):
            canli = google_hakki > 0 and b.get("kaynak") != "Google Flights"
            google_fiyat, google_link = google_dogrula(b, rota, birim, canli=canli)
            if canli:
                google_hakki -= 1
            if ayarlar.get("sadece_dogrulananlar") and google_fiyat and google_fiyat > esik:
                print(f"  {b['destination']}: Google fiyatı eşik üstünde, atlandı.")
                continue
            bloklar.append((anahtar, b, secenek_metni(sira, b, birim, esik, google_fiyat, google_link, canli)))
        if not bloklar:
            continue
        kampanyali = any(b.get("kampanya") for _, b, _ in bloklar)
        baslik = (f"🔥 {rota.get('ad')}: {len(bloklar)} ucuz seçenek" if len(bloklar) > 1
                  else f"🔥 Ucuz bilet: {para(bloklar[0][1]['price'], birim)} ({rota.get('ad')})")
        if kampanyali:
            baslik = "📣 Kampanya fiyatı! " + baslik
        if bildir(ayarlar, baslik, "\n\n".join(m for _, _, m in bloklar), rota.get("eposta_alicilari")):
            for anahtar, b, _ in bloklar:
                durum[anahtar] = {"fiyat": b["price"], "zaman": simdi.isoformat()}
            print(f"  {len(bloklar)} seçenek bildirildi.")

    durum["_canli_tut"] = simdi.strftime("%Y-%m")
    json_yaz(DURUM_DOSYASI, durum)
    # Radar sonuçları: son 15 kampanyayı panelde göstermek için sakla
    radar_gecmis = (radar_listesi + (eski_sonuc.get("radar") or []))[:15]
    yeni_sonuc = {"rotalar": sonuclar, "hatalar": hatalar, "surum": SURUM, "radar": radar_gecmis,
                  "kampanya": sorted(aktif_kampanya), "google": saglik,
                  "yerel": {k: yerel_bilgi.get(k) for k in ("zaman", "bilgisayar", "google", "pegasus")} if yerel_acik else {}}
    if {k: eski_sonuc.get(k) for k in ("rotalar", "hatalar", "surum", "radar", "kampanya", "google", "yerel")} != yeni_sonuc:
        # Sorgu sayıları her turda değişir; dosyayı sadece fiyatlar değişince yazıyoruz
        yeni_sonuc.update(guncelleme=simdi.isoformat(), ozet=ozet)
        json_yaz(SONUC_DOSYASI, yeni_sonuc)
    print(f"Bitti ({time.monotonic() - baslangic:.0f} sn).")


if __name__ == "__main__":
    main()
