# -*- coding: utf-8 -*-
"""
KAMPANYA RADARI (v5)
====================
THY, Pegasus, AJet ve SunExpress'in indirim kampanyalarını Google Haberler'in ücretsiz
RSS akışından takip eder. Yapay zeka kullanmaz.

Yaptığı iş:
  1) Her havayolu için "Pegasus kampanya" gibi aramaların haber akışını çeker
  2) Başlıkta havayolu adı + kampanya kelimesi (kampanya, indirim, başlayan...) arar
  3) "699 TL'den başlayan", "9 € + vergi" gibi fiyatları ayıklar, yurt içi/dışı ayırır
  4) Senin eşiğine uyanları seçer
  5) Kampanya bulunan havayollarını "kampanya modu" için ana bota bildirir

v5: TEKRAR ENGELİ (aynı kampanya farklı sitelerden tekrar tekrar gelmesin)
  - Bir havayolu için haber verildikten sonra "radar_tekrar_gun" gün (varsayılan 5) boyunca
    o havayolunun yeni haberleri GÖNDERİLMEZ. İstisna: fiyat, bildirilen en düşük fiyatın
    yarısından da ucuzsa (gerçekten yeni ve çok daha büyük bir indirim).
  - Başlığı daha önce bildirilen bir haberle benzer olan haber (kelimelerin yarısı ortak)
    30 gün boyunca hiç gönderilmez.
  - Aynı turda aynı havayolu için bulunan haberler TEK maddede birleşir;
    diğer siteler "Aynı kampanya başka sitelerde" satırında listelenir.
  - € / $ fiyatları yaklaşık TL'ye çevrilerek karşılaştırılır (9 € ≈ 29 $ ≈ 1.300 TL aynı kampanya).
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

# Başlık benzerliğine bakarken önemsiz sayılan kelimeler (her kampanya haberinde geçenler)
BOS_KELIMELER = {
    "ve", "ile", "icin", "bir", "bu", "da", "de", "mi", "mu", "ne", "en", "son", "yeni", "tl", "lira", "euro",
    "dolar", "avro", "usd", "eur", "bilet", "biletler", "bileti", "biletleri", "ucak", "ucus", "ucuslar",
    "kampanya", "kampanyasi", "kampanyasini", "indirim", "indirimli", "baslayan", "baslayan", "fiyat", "fiyatlarla",
    "firsat", "firsati", "satista", "satiyor", "den", "dan", "ten", "tan", "ye", "ya", "a", "e", "hangi",
    "hatlarda", "gecerli", "yurt", "ici", "disi", "ucuza", "promosyon", "haber", "haberi", "nasil", "alinir",
}
BENZERLIK_ESIGI = 0.5          # Başlık kelimelerinin en az yarısı ortaksa "aynı haber" sayılır
YAKLASIK_KUR = {"EUR": 50.0, "USD": 43.0}   # Kur alınamazsa kullanılacak yaklaşık değerler (TL)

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
    t = metin.replace("\u00a0", " ")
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


def kurlari_al():
    """1 € ve 1 $ kaç TL? (ücretsiz Frankfurter servisi; alınamazsa yaklaşık değerler)"""
    try:
        yanit = requests.get("https://api.frankfurter.app/latest", params={"from": "EUR", "to": "TRY,USD"},
                             timeout=10)
        oranlar = yanit.json()["rates"]
        return {"EUR": float(oranlar["TRY"]), "USD": float(oranlar["TRY"]) / float(oranlar["USD"])}
    except Exception:
        return dict(YAKLASIK_KUR)


def tl_karsiligi(k, kurlar):
    """Kampanyanın başlangıç fiyatının yaklaşık TL karşılığı (fiyat yoksa None)."""
    if k.get("fiyat_tl") is not None:
        return float(k["fiyat_tl"])
    if k.get("fiyat_doviz"):
        tutar, birim = k["fiyat_doviz"]
        return float(tutar) * kurlar.get(birim, YAKLASIK_KUR.get(birim, 45.0))
    return None


def tum_tl_fiyatlar(baslik, kurlar):
    """Başlıktaki TÜM fiyatların yaklaşık TL karşılıkları: '9 euro ve 29 dolar' -> [454, 1247]"""
    return sorted(float(t) if b == "TRY" else float(t) * kurlar.get(b, YAKLASIK_KUR.get(b, 45.0))
                  for t, b in fiyatlari_bul(baslik))


def baslik_kelimeleri(baslik, kod):
    """Başlığın 'anlamlı' kelimeleri: havayolu adı, sayılar ve her haberde geçen kelimeler çıkarılır."""
    adlar = {p for ad in HAVAYOLLARI[kod]["adlar"] for p in ad.split()}
    kelimeler = re.findall(r"[a-z]+", normal(baslik))
    return {k for k in kelimeler if len(k) > 1 and k not in BOS_KELIMELER and k not in adlar}


def benzerlik(a, b):
    """İki kelime kümesinin ne kadar ortak olduğu (0 ile 1 arası; Jaccard oranı)."""
    a, b = set(a), set(b)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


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


def tekrar_mi(k, bildirilenler, simdi, tekrar_gun):
    """
    Bu kampanya daha önce bildirilenlerin tekrarı mı? (aynı ya da benzer haber)
    bildirilenler: [{"kod", "kelimeler", "tl", "zaman"}, ...]  (son 30 gün)
    """
    ayni_hv = [b for b in bildirilenler if b["kod"] == k["kod"]]
    # 1) Başlık benzerliği: 30 gün içinde benzer başlıklı haber bildirildiyse tekrar
    if any(benzerlik(k["kelimeler"], b["kelimeler"]) >= BENZERLIK_ESIGI for b in ayni_hv):
        return True
    # 1b) Başlıktaki fiyatlardan biri, bildirilen bir fiyata çok yakınsa (±%25) aynı kampanyadır
    #     Örn. "9 euro ve 29 dolarlık biletler" haberi, bildirilen "29 $" kampanyasıyla aynıdır
    for fiyat in k.get("tl_hepsi") or []:
        for b in ayni_hv:
            for eski in b.get("tl_hepsi") or ([b["tl"]] if b.get("tl") else []):
                if abs(fiyat - eski) <= 0.25 * eski:
                    return True
    # 2) Aynı havayolu için yakın zamanda haber verildiyse: sadece çok daha ucuzsa yeni say
    yakin = [b for b in ayni_hv if simdi - datetime.fromisoformat(b["zaman"]) < timedelta(days=tekrar_gun)]
    if not yakin:
        return False
    fiyatlilar = [b["tl"] for b in yakin if b.get("tl")]
    if k.get("tl") and fiyatlilar and k["tl"] <= min(fiyatlilar) * 0.5:
        return False                                   # Bildirilenin yarısından da ucuz: yeni ve büyük kampanya
    return True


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
    tekrar_gun = float(ayarlar.get("radar_tekrar_gun", 5) or 5)

    secili = ayarlar.get("radar_havayollari") or list(HAVAYOLLARI)
    # Daha önce bakılan haberler: {"kod|link": zaman}. (v4'teki liste biçimi de okunur)
    eski = durum.get("_radar_gorulen", {})
    gorulen = eski if isinstance(eski, dict) else {isaret: simdi.isoformat() for isaret in eski}
    bildirilenler = durum.get("_radar_bildirilen", [])
    kurlar = None

    # 1) Bu turdaki uygun kampanya haberlerini havayoluna göre topla
    adaylar = {}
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
                gorulen[isaret] = simdi.isoformat()
                if haber["tarih"] and simdi - haber["tarih"] > timedelta(days=3):
                    continue                                       # Eski haber
                k = haberi_degerlendir(haber, kod)
                if not k or not esige_uyar_mi(k, ayarlar):
                    continue
                if kurlar is None:
                    kurlar = kurlari_al()                          # Kuru sadece gerekirse bir kez al
                k["tl"] = tl_karsiligi(k, kurlar)
                k["tl_hepsi"] = tum_tl_fiyatlar(k["baslik"], kurlar)
                k["kelimeler"] = sorted(baslik_kelimeleri(k["baslik"], kod))
                adaylar.setdefault(kod, []).append(k)

    # 2) Tekrar engeli: her havayolu için en fazla BİR bildirim, diğer siteler aynı maddede
    yeni, kampanyali = [], set()
    for kod, liste in adaylar.items():
        kampanyali.add(kod)                                        # Haber tekrar olsa da kampanya sürüyor demektir
        # En ucuz fiyatlı haber başa (fiyatı olmayanlar sona)
        liste.sort(key=lambda k: (k["tl"] is None, k["tl"] or 0))
        secilen = None
        for k in liste:
            if not tekrar_mi(k, bildirilenler, simdi, tekrar_gun):
                secilen = k
                break
        if not secilen:
            continue
        # Aynı turdaki diğer haberler (farklı siteler) tek maddede "diğer kaynaklar" olarak
        secilen["diger_kaynaklar"] = [{"kaynak": k["kaynak"] or "site", "link": k["link"]}
                                      for k in liste if k is not secilen][:4]
        yeni.append(secilen)
        # Bildirilen sayılanlar: seçilen ve aynı turdaki tüm benzerleri (sonradan tekrar gelmesinler)
        for k in liste:
            bildirilenler.append({"kod": kod, "kelimeler": k["kelimeler"], "tl": k["tl"], "tl_hepsi": k["tl_hepsi"],
                                  "zaman": simdi.isoformat(), "baslik": k["baslik"][:120]})

    # 3) Kampanya modu: kampanya haberi görülen havayolları için bitiş zamanı yaz/uzat
    sure = float(ayarlar.get("kampanya_sure_saat", 48))
    kampanya = durum.setdefault("_kampanya", {})
    for kod in kampanyali:
        kampanya[kod] = (simdi + timedelta(hours=sure)).isoformat()
    for kod in [k for k, bitis in kampanya.items() if datetime.fromisoformat(bitis) < simdi]:
        kampanya.pop(kod)

    # 4) Hafızayı küçük tut: bakılan haberler 7 gün, bildirilenler 30 gün saklanır
    durum["_radar_gorulen"] = {i: z for i, z in gorulen.items()
                               if simdi - datetime.fromisoformat(z) < timedelta(days=7)}
    durum["_radar_bildirilen"] = [b for b in bildirilenler
                                  if simdi - datetime.fromisoformat(b["zaman"]) < timedelta(days=30)][-300:]
    durum.pop("_radar_kume", None)                                 # v4'ün eski kayıt alanı artık kullanılmıyor
    durum["_radar_son"] = simdi.isoformat()
    for k in yeni:                                                 # Sonuç dosyasına iç alanlar gitmesin
        k.pop("kelimeler", None)
        k.pop("tl_hepsi", None)
    return yeni, True


def radar_mesaji(kampanyalar):
    """Telefona / e-postaya gidecek kampanya radarı mesajı."""
    bloklar = []
    for k in kampanyalar:
        fiyat = ""
        if k["fiyat_tl"] is not None:
            fiyat = f"{k['fiyat_tl']:,}".replace(",", ".") + " ₺'den başlayan"
        elif k["fiyat_doviz"]:
            tutar, birim = k["fiyat_doviz"]
            fiyat = f"{tutar:g} {'€' if birim == 'EUR' else '$'}'dan başlayan"
        ust = " – ".join(x for x in [f"✈️ <b>{k['havayolu']}</b>", k["kapsam"], fiyat] if x)
        blok = (f"{ust}\n{k['baslik']}\n🔗 <a href=\"{k['link']}\">Habere git</a>"
                + (f" ({k['kaynak']})" if k["kaynak"] else ""))
        if k.get("diger_kaynaklar"):
            blok += "\n📰 Aynı kampanya başka sitelerde: " + ", ".join(
                f"<a href=\"{d['link']}\">{d['kaynak']}</a>" for d in k["diger_kaynaklar"])
        bloklar.append(blok)
    return "\n\n".join(bloklar)
