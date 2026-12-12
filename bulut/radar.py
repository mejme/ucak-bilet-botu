# -*- coding: utf-8 -*-
"""
KAMPANYA RADARI (v4)
====================
THY, Pegasus, AJet ve SunExpress'in indirim kampanyalarını Google Haberler'in ücretsiz
RSS akışından takip eder. Yapay zeka kullanmaz.

Yaptığı iş:
  1) Her havayolu için "Pegasus kampanya" gibi aramaların haber akışını çeker
  2) Başlıkta havayolu adı + kampanya kelimesi (kampanya, indirim, başlayan...) arar
  3) "699 TL'den başlayan", "9 € + vergi" gibi fiyatları ayıklar, yurt içi/dışı ayırır
  4) Senin eşiğine uyanları seçer; aynı kampanyayı farklı sitelerden tekrar tekrar göndermez
  5) Kampanya bulunan havayollarını "kampanya modu" için ana bota bildirir
"""

import re
import sys
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import requests

# Takip edilebilen havayolları: IATA kodu -> ad, haber aramaları, başlıkta aranacak adlar
HAVAYOLLARI = {
    "TK": {"ad": "THY", "aramalar": ["THY kampanya", "Türk Hava Yolları indirimli bilet"],
           "adlar": ["thy", "turk hava yollari", "turkish airlines"]},
    "PC": {"ad": "Pegasus", "aramalar": ["Pegasus kampanya", "Pegasus indirimli bilet"],
           "adlar": ["pegasus"]},
    "VF": {"ad": "AJet", "aramalar": ["AJet kampanya", "AJet indirimli bilet"],
           "adlar": ["ajet", "anadolujet"]},
    "XQ": {"ad": "SunExpress", "aramalar": ["SunExpress kampanya", "SunExpress indirimli bilet"],
           "adlar": ["sunexpress"]},
}
# Başlıkta bunlardan biri yoksa haber kampanya sayılmaz (örn. sadece şirket haberi)
KAMPANYA_KELIMELERI = ["kampanya", "indirim", "baslayan", "firsat", "ucuz bilet", "promosyon", "ucuza"]

RSS_ADRESI = "https://news.google.com/rss/search?q={sorgu}&hl=tr&gl=TR&ceid=TR:tr"


def normal(metin):
    """Türkçe karakterleri sadeleştirip küçük harfe çevirir: 'Türk Hava Yolları' -> 'turk hava yollari'."""
    metin = (metin or "").replace("İ", "i").replace("I", "ı").lower()
    metin = metin.translate(str.maketrans("ışğüöçâîû", "isguocaiu"))
    metin = unicodedata.normalize("NFKD", metin)
    return "".join(h for h in metin if not unicodedata.combining(h))


def fiyatlari_bul(metin):
    """
    Metindeki fiyatları bulur. Dönen: [(tutar, birim), ...]  birim: TRY / EUR / USD
    Örnekler: "699 TL'den", "1.200 TL", "9 € + vergi", "€9", "11 Euro", "60 dolardan", "40 USD"
    """
    sonuc = []
    t = metin.replace(" ", " ")
    desenler = [
        (r"(\d{1,3}(?:[.,]\d{3})+|\d+)\s*(?:TL|₺|lira)", "TRY"),
        (r"(?:€|EUR)\s*(\d+(?:[.,]\d+)?)", "EUR"),
        (r"(\d+(?:[.,]\d+)?)\s*(?:€|euro|avro|EUR)", "EUR"),
        (r"\$\s*(\d+(?:[.,]\d+)?)", "USD"),
        (r"(\d+(?:[.,]\d+)?)\s*(?:\$|dolar|USD)", "USD"),
    ]
    for desen, birim in desenler:
        for eslesme in re.finditer(desen, t, flags=re.IGNORECASE):
            ham = eslesme.group(1)
            if birim == "TRY":
                tutar = int(ham.replace(".", "").replace(",", ""))   # 1.200 -> 1200
            else:
                tutar = float(ham.replace(",", "."))
            if tutar > 0:
                sonuc.append((tutar, birim))
    return sonuc


def kapsam_bul(metin_n):
    """Yurt içi mi yurt dışı mı? (normalleştirilmiş metinden)"""
    if re.search(r"yurt\s?ici", metin_n):
        return "yurt içi"
    if re.search(r"yurt\s?disi|uluslararasi", metin_n):
        return "yurt dışı"
    return ""


def rss_cek(sorgu):
    """Google Haberler'den son 2 günün haberlerini çeker: [{baslik, link, tarih, kaynak}]"""
    url = RSS_ADRESI.format(sorgu=quote(f"{sorgu} when:2d"))
    yanit = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
    yanit.raise_for_status()
    kok = ET.fromstring(yanit.content)
    haberler = []
    for oge in kok.iter("item"):
        baslik = (oge.findtext("title") or "").strip()
        kaynak = (oge.findtext("source") or "").strip()
        # Google başlığın sonuna " - Kaynak Adı" ekler; temizle
        if kaynak and baslik.endswith(" - " + kaynak):
            baslik = baslik[: -len(kaynak) - 3]
        try:
            tarih = parsedate_to_datetime(oge.findtext("pubDate") or "")
        except Exception:
            tarih = None
        haberler.append({"baslik": baslik, "link": (oge.findtext("link") or "").strip(),
                         "tarih": tarih, "kaynak": kaynak})
    return haberler


def haberi_degerlendir(haber, kod):
    """
    Haber gerçekten bu havayolunun kampanyası mı? Öyleyse ayrıntılarını döndürür, değilse None.
    """
    baslik_n = normal(haber["baslik"])
    bilgi = HAVAYOLLARI[kod]
    if not any(re.search(r"\b" + re.escape(ad) + r"\b", baslik_n) for ad in bilgi["adlar"]):
        return None
    if not any(k in baslik_n for k in KAMPANYA_KELIMELERI):
        return None
    fiyatlar = fiyatlari_bul(haber["baslik"])
    tl = [t for t, b in fiyatlar if b == "TRY"]
    doviz = [(t, b) for t, b in fiyatlar if b != "TRY"]
    return {
        "kod": kod, "havayolu": bilgi["ad"], "baslik": haber["baslik"], "link": haber["link"],
        "kaynak": haber["kaynak"], "kapsam": kapsam_bul(baslik_n),
        "tarih": haber["tarih"].isoformat() if haber["tarih"] else None,
        "fiyat_tl": min(tl) if tl else None,
        "fiyat_doviz": min(doviz) if doviz else None,
    }


def esige_uyar_mi(k, ayarlar):
    """Kullanıcının radar eşiklerine göre bu kampanya bildirilsin mi?"""
    esik_tl = float(ayarlar.get("radar_esik_tl", 0) or 0)          # 0 = sınır yok
    esik_doviz = float(ayarlar.get("radar_esik_doviz", 0) or 0)    # € veya $ için, 0 = sınır yok
    if k["kapsam"] == "yurt dışı" and not ayarlar.get("radar_yurtdisi", True):
        return False
    if k["kapsam"] == "yurt içi" and not ayarlar.get("radar_yurtici", True):
        return False
    if k["fiyat_tl"] is not None:
        return esik_tl <= 0 or k["fiyat_tl"] <= esik_tl
    if k["fiyat_doviz"] is not None:
        return esik_doviz <= 0 or k["fiyat_doviz"][0] <= esik_doviz
    return bool(ayarlar.get("radar_fiyatsiz", False))               # Fiyatı okunamayan haber


def kume_anahtari(k):
    """Aynı kampanyanın farklı sitelerdeki haberlerini tek anahtarda toplar."""
    fiyat = k["fiyat_tl"] if k["fiyat_tl"] is not None else (k["fiyat_doviz"] or ("", ""))[0]
    return f"{k['kod']}|{k['kapsam']}|{fiyat}"


def radar_calistir(ayarlar, durum, simdi=None):
    """
    Radarı çalıştırır (zamanı geldiyse). Dönen: (yeni kampanyalar listesi, çalıştı mı)
    Kampanya bulunan havayolları durum["_kampanya"] içine bitiş zamanıyla yazılır.
    """
    simdi = simdi or datetime.now(timezone.utc)
    if not ayarlar.get("radar_aktif", True):
        return [], False
    aralik = float(ayarlar.get("radar_aralik_dk", 30))
    son = durum.get("_radar_son")
    if son and (simdi - datetime.fromisoformat(son)).total_seconds() < aralik * 60 - 60:
        return [], False

    secili = ayarlar.get("radar_havayollari") or list(HAVAYOLLARI)
    gorulen = set(durum.get("_radar_gorulen", []))                 # Daha önce bakılan haber linkleri
    kumeler = durum.setdefault("_radar_kume", {})                  # kampanya anahtarı -> ilk görülme
    yeni, bu_tur = [], set()
    for kod in secili:
        if kod not in HAVAYOLLARI:
            continue
        for sorgu in HAVAYOLLARI[kod]["aramalar"]:
            try:
                haberler = rss_cek(sorgu)
            except Exception as hata:
                print(f"  Radar '{sorgu}': {hata}", file=sys.stderr)
                continue
            for haber in haberler:
                # Aynı haber başka havayolunun aramasında da çıkabilir: her havayolu için ayrı işaretle
                isaret = f"{kod}|{haber['link']}"
                if not haber["link"] or isaret in gorulen:
                    continue
                gorulen.add(isaret)
                if haber["tarih"] and simdi - haber["tarih"] > timedelta(days=3):
                    continue                                       # Eski haber
                k = haberi_degerlendir(haber, kod)
                if not k or not esige_uyar_mi(k, ayarlar):
                    continue
                anahtar = kume_anahtari(k)
                ilk = kumeler.get(anahtar)
                if anahtar in bu_tur or (ilk and simdi - datetime.fromisoformat(ilk) < timedelta(days=3)):
                    continue                                       # Bu kampanya zaten bildirildi
                bu_tur.add(anahtar)
                kumeler[anahtar] = simdi.isoformat()
                yeni.append(k)

    # Kampanya modu: bulunan havayolları için bitiş zamanı yaz
    sure = float(ayarlar.get("kampanya_sure_saat", 48))
    kampanya = durum.setdefault("_kampanya", {})
    for k in yeni:
        kampanya[k["kod"]] = (simdi + timedelta(hours=sure)).isoformat()
    # Süresi dolanları temizle; listeleri küçük tut
    for kod in [k for k, bitis in kampanya.items() if datetime.fromisoformat(bitis) < simdi]:
        kampanya.pop(kod)
    for anahtar in [a for a, t in kumeler.items() if simdi - datetime.fromisoformat(t) > timedelta(days=7)]:
        kumeler.pop(anahtar)
    durum["_radar_gorulen"] = list(gorulen)[-600:]
    durum["_radar_son"] = simdi.isoformat()
    return yeni, True


def radar_mesaji(kampanyalar):
    """Telefona gidecek kampanya radarı mesajı."""
    bloklar = []
    for k in kampanyalar:
        fiyat = ""
        if k["fiyat_tl"] is not None:
            fiyat = f"{k['fiyat_tl']:,}".replace(",", ".") + " ₺'den başlayan"
        elif k["fiyat_doviz"]:
            tutar, birim = k["fiyat_doviz"]
            fiyat = f"{tutar:g} {'€' if birim == 'EUR' else '$'}'dan başlayan"
        ust = " – ".join(x for x in [f"✈️ <b>{k['havayolu']}</b>", k["kapsam"], fiyat] if x)
        bloklar.append(f"{ust}\n{k['baslik']}\n🔗 <a href=\"{k['link']}\">Habere git</a>"
                       + (f" ({k['kaynak']})" if k["kaynak"] else ""))
    return "\n\n".join(bloklar)
