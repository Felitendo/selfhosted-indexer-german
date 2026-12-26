"""Deobfuskation: yEnc, PAR2-Parser, NFO, Auflösung über Fake-NNTP (BODY)."""
import struct
import unittest
import zlib

from indexer import deobfuskate as D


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
    Typ(16) ab Offset 48, FileDesc-Body: FileMD5(16) Hash16k(16) Size(8) Name."""
    data = bytearray()
    for fn in filenames:
        name = fn.encode() + b"\x00"
        body = b"\x00" * 16 + b"\x00" * 16 + struct.pack("<Q", 1000) + name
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
