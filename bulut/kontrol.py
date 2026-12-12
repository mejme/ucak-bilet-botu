# -*- coding: utf-8 -*-
"""
UÇAK BİLETİ KONTROL BOTU - BULUT TARAFI (v4)
===========================================
GitHub Actions üzerinde her 10 dakikada bir çalışır (PC kapalı olsa bile).
Yapay zeka KULLANMAZ, tamamen ÜCRETSİZ kaynaklarla çalışır.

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

SURUM = 4   # Panel buna bakarak buluttaki kodun güncel olup olmadığını anlar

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
HAVAYOLU_GORUNEN = {"TK": "THY", "PC": "Pegasus", "VF": "AJet", "XQ": "SunExpress"}      # Aviasales'in bulduğu ucuz biletlerden kaç tanesi Google'da doğrulansın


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


def _ortak_filtreler(bilet, rota, pasaport_ulkeleri, tek):
    """Aktarma, uçuş süresi ve pasaport filtreleri (tek yön ve gidiş-dönüş için ortak)."""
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
def google_sorgu(kalkis, varis, gidis, donus, rota, birim):
    """Google Flights'ta gidiş-dönüş (donus=None ise tek yön) arar. Dönen: (en ucuz uçuş veya None, link)."""
    from fast_flights import FlightQuery, Passengers, create_query, get_flights
    en_fazla = int(rota.get("max_aktarma", 9))
    aktarma = None if en_fazla >= 9 else en_fazla
    havayollari = list(rota.get("havayollari") or []) or None     # Havayolu filtresi Google'a da gider
    bacaklar = [FlightQuery(date=gidis, from_airport=kalkis, to_airport=varis, max_stops=aktarma,
                            airlines=havayollari)]
    if donus:
        bacaklar.append(FlightQuery(date=donus, from_airport=varis, to_airport=kalkis, max_stops=aktarma,
                                    airlines=havayollari))
    sorgu = create_query(flights=bacaklar, trip="round-trip" if donus else "one-way", seat="economy",
                         passengers=Passengers(adults=1), language="tr", currency=birim)
    sonuclar = [s for s in get_flights(sorgu) if getattr(s, "price", 0)]
    return (min(sonuclar, key=lambda s: s.price) if sonuclar else None), sorgu.url()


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
            if bilet_uygun_mu(sahte, dict(rota, max_ucus_saat=0, sadece_pasaport=False), set()):
                tarihler.append((g.isoformat(), None))
            g += timedelta(days=1)
            continue
        for gece in range(kmin, kmax + 1):
            d = g + timedelta(days=gece)
            sahte = {"departure_at": g.isoformat(), "return_at": d.isoformat(), "transfers": 0,
                     "return_transfers": 0, "duration_to": 1,
                     "airline": next(iter(rota.get("havayollari") or []), "")}
            kurallar = dict(rota, max_ucus_saat=0, sadece_pasaport=False)   # Bu filtreler sonuçta uygulanır
            if bilet_uygun_mu(sahte, kurallar, set()):
                tarihler.append((g.isoformat(), d.isoformat()))
        g += timedelta(days=1)
    ciftler = [(k, v) for kk in kalkis_kodlari(rota) for k in VT.havalimanlari(kk)
               for vv in varislar for v in VT.havalimanlari(vv) if k != v]
    # Önce tarihleri dolaş: aynı tarih için tüm havalimanı çiftleri art arda
    return [(k, v, gd, dd) for gd, dd in tarihler for k, v in ciftler]


def google_tara(rotalar, birim, durum, ayarlar, pasaport):
    """
    Belirli rotalarda Google Flights'ı canlı tarar. Her turda sınırlı sorgu yapar ve
    kaldığı yeri durum.json'a yazar; böylece tüm tarih kombinasyonları sırayla taranır.
    Dönen: {rota id: [bilet, ...]}
    """
    sonuc = {}
    if not ayarlar.get("google_tarama", True):
        return sonuc
    aralik = float(ayarlar.get("google_aralik_dk", 30))     # (kampanya modunda main kısaltır)
    simdi = datetime.now(timezone.utc)
    son = durum.get("_google_son")
    if son and (simdi - datetime.fromisoformat(son)).total_seconds() < aralik * 60 - 60:
        return sonuc                               # Henüz zamanı gelmedi
    uygun = [(r, google_kombinasyonlari(r)) for r in rotalar]
    uygun = [(r, k) for r, k in uygun if k]
    if not uygun:
        return sonuc
    try:
        import fast_flights  # noqa: F401
    except Exception:
        print("  fast-flights kurulu değil, Google taraması atlandı.", file=sys.stderr)
        return sonuc

    butce = int(ayarlar.get("google_tur_sorgu", 15))
    pay = max(1, butce // len(uygun))
    isaretci = durum.setdefault("_google_isaret", {})
    ust_uste_hata = 0
    for rota, kombinasyonlar in uygun:
        rid = rota.get("id") or rota.get("ad")
        bas = isaretci.get(rid, 0) % len(kombinasyonlar)
        secilen = [kombinasyonlar[(bas + i) % len(kombinasyonlar)] for i in range(min(pay, len(kombinasyonlar)))]
        isaretci[rid] = (bas + len(secilen)) % len(kombinasyonlar)
        for kalkis, varis, gidis, donus in secilen:
            if ust_uste_hata >= 3:                 # Muhtemelen geçici engel: bu turu bırak
                print("  Google üst üste hata verdi, bu tur durduruldu.", file=sys.stderr)
                durum["_google_son"] = simdi.isoformat()
                return sonuc
            try:
                ucus, link = google_sorgu(kalkis, varis, gidis, donus, rota, birim)
                ust_uste_hata = 0
            except Exception as hata:
                ust_uste_hata += 1
                print(f"  Google {kalkis}-{varis} {gidis}: {hata}", file=sys.stderr)
                continue
            finally:
                time.sleep(random.uniform(1.5, 3.5))   # İnsan gibi, aralıklı sorgu
            if not ucus:
                continue
            segmentler = ucus.flights or []
            bilet = {
                "origin": kalkis, "destination": varis, "origin_airport": kalkis, "destination_airport": varis,
                "price": float(ucus.price), "airline": ", ".join(ucus.airlines[:2]) if ucus.airlines else "?",
                "departure_at": gidis, "return_at": donus,
                "transfers": max(0, len(segmentler) - 1),
                "return_transfers": max(0, len(segmentler) - 1) if donus else 0,
                "duration_to": sum(getattr(s, "duration", 0) or 0 for s in segmentler) or None,
                "link": link, "kaynak": "Google Flights",
            }
            if bilet_uygun_mu(bilet, rota, pasaport):
                sonuc.setdefault(rid, []).append(bilet)
    durum["_google_son"] = simdi.isoformat()
    return sonuc


def google_dogrula(bilet, rota, birim, canli=True):
    """Aviasales'in bulduğu bileti Google'da kontrol eder: (fiyat veya None, link)."""
    gidis = str(bilet["departure_at"])[:10]
    donus = str(bilet["return_at"])[:10] if bilet.get("return_at") else None
    kalkis = bilet.get("origin_airport") or bilet["origin"]
    varis = bilet.get("destination_airport") or bilet["destination"]
    link = google_linki(kalkis, varis, gidis, donus)
    if not canli:
        return None, link
    try:
        ucus, link = google_sorgu(kalkis, varis, gidis, donus, rota, birim)
        return (float(ucus.price) if ucus else None), link
    except Exception as hata:
        print(f"  Google doğrulaması yapılamadı: {hata}", file=sys.stderr)
        return None, link


# ---------------------------------------------------------------------------
# 4) ROTA TARAMA (tüm kaynakları birleştirir)
# ---------------------------------------------------------------------------
def rota_tara(rota, birim, pasaport, pazarlar, bitis_zamani, google_biletleri):
    """
    Rotayı tüm kaynaklarda tarar; her varış ŞEHRİ için en ucuz uygun bileti döndürür.
    Dönen: (şehir anahtarı -> bilet, istatistik sözlüğü)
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
        anahtar = VT.anahtar(bilet.get("destination"), bilet.get("destination_airport"))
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

    # Google'ın canlı bulduğu biletleri de aynı havuza kat
    for bilet in google_biletleri:
        degerlendir(bilet)
    return en_iyi, ist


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
        print("  Seçili e-posta alıcısı bulunamadı.", file=sys.stderr)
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
        f"🛫 {gidis:%d.%m.%Y} {GUN_ADLARI[gidis.weekday()]} – {aktarma(bilet.get('transfers'))}"
        + (f", ~{saat:.1f} sa" if saat else ""),
    ]
    if donus:
        satirlar += [f"🛬 {donus:%d.%m.%Y} {GUN_ADLARI[donus.weekday()]} – {aktarma(bilet.get('return_transfers'))}",
                     f"🌙 {(donus - gidis).days} gece   🏷️ {havayolu}"]
    else:
        satirlar.append(f"🏷️ {havayolu}")
    satirlar.append(f"📡 Kaynak: {bilet.get('kaynak', 'Aviasales')}" + (" (canlı fiyat)" if google_kaynakli else ""))
    if not google_kaynakli:
        if google_fiyat:
            satirlar.append(f"{'✅' if google_fiyat <= esik else '⚠️'} Google Flights şu an: {para(google_fiyat, birim)}")
        elif denendi:
            satirlar.append("ℹ️ Google'da doğrulanamadı, linkten kontrol et.")
        satirlar.append(f'🔗 <a href="{bilet.get("link")}">Aviasales</a>  |  <a href="{google_link}">Google Flights</a>')
    else:
        satirlar.append(f'🔗 <a href="{bilet.get("link")}">Google Flights</a>  |  '
                        f'<a href="{aviasales_linki(bilet["origin"], bilet["departure_at"], varis_kodu, bilet.get("return_at"))}">Aviasales</a>')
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
                    "Uçak bileti botun çalışıyor (v4). Ucuz bilet bulunca buraya mesaj gelecek. 🎉")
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
    if rotalar:
        onceki = durum.get("_google_son")
        google_sonuclari = google_tara(rotalar, birim, durum, google_ayar, pasaport)
        google_turu = durum.get("_google_son") != onceki
        if google_turu:
            print(f"Google turu: {sum(len(v) for v in google_sonuclari.values())} uygun canlı sonuç.")

    # 2) Aviasales: tüm rotalar için ortak süre bütçesi
    bitis = baslangic + AVIASALES_SURE_BUTCESI
    sonuclar, hatalar, ozet = [], [], {}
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

        sirali = sorted(sehirler.values(), key=lambda b: b["price"])
        # Kampanyadaki havayolunun biletini etiketle (mesajda "🔥 KAMPANYA: AJet" yazar)
        for b in sirali:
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
            } for b in sirali[:10]],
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
                  "kampanya": sorted(aktif_kampanya)}
    if {k: eski_sonuc.get(k) for k in ("rotalar", "hatalar", "surum", "radar", "kampanya")} != yeni_sonuc:
        # Sorgu sayıları her turda değişir; dosyayı sadece fiyatlar değişince yazıyoruz
        yeni_sonuc.update(guncelleme=simdi.isoformat(), ozet=ozet)
        json_yaz(SONUC_DOSYASI, yeni_sonuc)
    print(f"Bitti ({time.monotonic() - baslangic:.0f} sn).")


if __name__ == "__main__":
    main()
