"""Deobfuskation: yEnc, PAR2-Parser, NFO, Auflösung über Fake-NNTP (BODY)."""
import struct
import unittest
import zlib

from indexer import deobfuskate as D
from indexer import normalize as N


def yenc_encode(data, name=b"test.bin", total=1):
    """Minimaler yEnc-Encoder für Test-Bodies (eine Zeile, kein Wrapping)."""
    out = bytearray()
    for b in data:
        v = (b + 42) & 0xFF
        if v in (0x00, 0x0A, 0x0D, 0x3D):
            out.append(0x3D)
            v = (v + 64) & 0xFF
        out.append(v)
    head = f"=ybegin part=1 total={total} name={name.decode()}".encode() + b"\r\n"
    tail = b"\r\n=yend size=%d\r\n" % len(data)
    return head + bytes(out) + tail


def make_par2(filenames):
    """PAR2 nach echter Spec: Magic(8) Length(8) PacketMD5(16) RecoverySetID(16)
    Typ(16) ab Offset 48, FileDesc-Body: FileID(16) FileMD5(16) Hash16k(16) Size(8) Name.
    Hashes mit Nicht-Null-Bytes, damit ein falscher Offset Müll statt "" liefert."""
    data = bytearray()
    for fn in filenames:
        name = fn.encode() + b"\x00"
        body = (b"\xa1" * 16 + b"\xb2" * 16 + b"\xc3\x84S\xfe\x85@\xe5\x14\x1c\xdf=\x84S\xfe\x85@"
                + struct.pack("<Q", 1000) + name)
        ln = 64 + len(body)
        pkt = bytearray(b"PAR2\0PKT" + struct.pack("<Q", ln))
        pkt += b"\x00" * 16  # PacketMD5
        pkt += b"\x00" * 16  # RecoverySetID
        pkt += b"PAR 2.0\0FileDesc"  # Typ ab Offset 48
        pkt += body
        data += pkt
    return bytes(data)


class Par2Test(unittest.TestCase):
    def test_roundtrip(self):
        names = ["Film.German.2020.1080p.mkv", "film.nfo", "film.srt"]
        data = make_par2(names)
        self.assertEqual(D.par2_filenames(data), names)

    def test_name_offset_120_and_no_garbage(self):
        data = make_par2(["Film.German.2020.1080p.mkv"])
        self.assertEqual(data[120:146], b"Film.German.2020.1080p.mkv", "Name ab Paket-Offset 120 (Spec)")
        for junk in ("\xdf=\x84S\xfe\x85@\xe5\x14\x1c", "e|\x95\xe7\xe7\x8db\xe5", "myn:\xd5}g"):
            self.assertEqual(D.clean_release_name(junk), "", repr(junk))
        self.assertEqual(D.clean_release_name("aoe-scharf_720.r00"), "aoe-scharf_720")
        self.assertFalse(N.is_foreign("aoe-scharf_720"), "Szene-Archivname: keine Sprache -> nicht löschen")
        self.assertTrue(N.is_foreign("Film.2020.FRENCH.1080p.WEB"))
        self.assertFalse(N.is_foreign("Film.2020.German.DL.ITA.1080p"), "deutsch + ita bleibt")

    def test_ydecode(self):
        payload = b"Hello, yEnc! \x00\x01\x02"
        enc = yenc_encode(payload)
        # genau wie NNTP _multiline: Zeilen ohne \r\n
        raw = enc.split(b"\r\n")
        body = [l for l in raw if not l.startswith(b"=y")]
        self.assertEqual(D.ydecode(body), payload)

    def test_clean_name(self):
        self.assertEqual(D.clean_release_name("Mein.Film.2023.German.mkv"), "Mein.Film.2023.German")
        self.assertEqual(D.clean_release_name("a"), "")
        self.assertEqual(D.clean_release_name(""), "")


if __name__ == "__main__":
    unittest.main()
