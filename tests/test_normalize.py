"""Titel-Normalisierung mit echten Subjects (Dez. 2026)."""
import unittest

from indexer import normalize as N

CASES = [
    # (subject, erwarteter Titel, deutsch?)
    ('Der.Film.2023.German.DL.1080p.BluRay.x264-GRP [01/50] - "Der.Film.2023.German.DL.1080p.BluRay.x264-GRP.part01.rar" yEnc (1/134)',
     "Der.Film.2023.German.DL.1080p.BluRay.x264-GRP", True),
    ('[123456]-[FULL]-[#a.b.teevee@EFNet]-[ Die.Serie.S01E02.German.720p.WEB.h264-ABC ]-[03/30] - "die.serie.s01e02.r01" yEnc (12/50)',
     "Die.Serie.S01E02.German.720p.WEB.h264-ABC", True),
    ('<<www.thunder-news.org>>Mein.Film.2019.German.DTS.1080p-XY<<Sponsored by Secretusenet>> - "abc.vol00+01.par2" yEnc (1/3)',
     "Mein.Film.2019.German.DTS.1080p-XY", True),
    ('[14/23] - "Robson.Green.der.Extrem.Angler.S01E06.Borneo.GERMAN.DOKU.HDTV.x264-RTL.part12.rar" - 842,78 MB >>>Usenet-Space-Cowboys.info and Secretusenet.com<<< yEnc (1/137)',
     "Robson.Green.der.Extrem.Angler.S01E06.Borneo.GERMAN.DOKU.HDTV.x264-RTL", True),
    ('(www.department-of-usenet.com)(22/56) - "Apassionata.Im.Licht.der.Sterne.German.2010.COMPLETE.PAL.DVDR-TVP.part20.rar" - 4,61 GB - yEnc (1/261)',
     "Apassionata.Im.Licht.der.Sterne.German.2010.COMPLETE.PAL.DVDR-TVP", True),
    ('(DTC) [097/111]Usenet-Space-Cowboys powered by SecretUsenet."Xenius.-.Gold.Wer.zahlt.den.Preis.fuer.unseren.Goldrausch.GERMAN.DOKU.720p.HDTV.r00" yEnc (1/261)',
     "Xenius.-.Gold.Wer.zahlt.den.Preis.fuer.unseren.Goldrausch.GERMAN.DOKU.720p.HDTV", True),
    ('[29/47] - "Kanada.von.oben.S02E04.German.DOKU.1080p.BluRay3D.x264-TVP.part28.rar" - 4,07 GB usenet-space-cowboys.online yEnc (1/273)',
     "Kanada.von.oben.S02E04.German.DOKU.1080p.BluRay3D.x264-TVP", True),
    ('[01/10] - "www.secretusenet.com" yEnc (1/1)', "", False),
    ('"Back.to.the.Future.1985.German.DL.1080p-XY.mkv" yEnc (1/99)', "Back.to.the.Future.1985.German.DL.1080p-XY", True),
    ('aGVsbG8gd29ybGQgdGhpcyBpcyBqdW5r yEnc (1/10)', "", False),
    ('Germanicus.Doku.2020.1080p - "x.rar" yEnc (1/2)', "Germanicus.Doku.2020.1080p", False),
]


class Normalize(unittest.TestCase):
    def test_titles(self):
        for subj, title, ger in CASES:
            with self.subTest(subj=subj[:60]):
                p = N.parse_subject(subj)
                self.assertEqual(p["title"], title)
                self.assertEqual(bool(p["title"]) and N.is_german(p["title"], p["filename"]), ger)


if __name__ == "__main__":
    unittest.main()
