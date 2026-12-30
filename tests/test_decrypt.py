"""HLS AES-128 복호화 테스트."""

from __future__ import annotations

import pytest
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

from vdl.download.decrypt import decrypt_segment, derive_iv
from vdl.errors import DecryptionError
from vdl.models import EncryptionKey, Segment

KEY = bytes(range(16))
EXPLICIT_IV = bytes.fromhex("0123456789ABCDEF0123456789ABCDEF")


def _encrypt(plaintext: bytes, key: bytes = KEY, iv: bytes = EXPLICIT_IV) -> bytes:
    return AES.new(key, AES.MODE_CBC, iv).encrypt(pad(plaintext, AES.block_size))


class TestDeriveIv:
    def test_explicit_iv_wins(self):
        key = EncryptionKey(method="AES-128", uri="k", iv=EXPLICIT_IV)
        segment = Segment(index=7, url="s.ts", key=key, media_sequence=42)
        assert derive_iv(segment) == EXPLICIT_IV

    def test_media_sequence_used_when_no_iv(self):
        key = EncryptionKey(method="AES-128", uri="k", iv=None)
        segment = Segment(index=7, url="s.ts", key=key, media_sequence=42)
        assert derive_iv(segment) == (42).to_bytes(16, "big")

    def test_index_used_when_no_media_sequence(self):
        key = EncryptionKey(method="AES-128", uri="k", iv=None)
        segment = Segment(index=7, url="s.ts", key=key)
        assert derive_iv(segment) == (7).to_bytes(16, "big")

    def test_derived_iv_is_16_bytes(self):
        key = EncryptionKey(method="AES-128", uri="k", iv=None)
        segment = Segment(index=0, url="s.ts", key=key, media_sequence=1_000_000)
        assert len(derive_iv(segment)) == 16

    def test_unencrypted_segment_raises(self):
        with pytest.raises(DecryptionError):
            derive_iv(Segment(index=0, url="s.ts"))


class TestDecryptSegment:
    def test_round_trip(self):
        plain = b"HLS segment payload " * 40
        assert decrypt_segment(_encrypt(plain), KEY, EXPLICIT_IV) == plain

    def test_round_trip_exact_block_multiple(self):
        plain = b"A" * 32
        assert decrypt_segment(_encrypt(plain), KEY, EXPLICIT_IV) == plain

    def test_round_trip_single_byte(self):
        plain = b"Z"
        assert decrypt_segment(_encrypt(plain), KEY, EXPLICIT_IV) == plain

    def test_wrong_key_length_raises(self):
        with pytest.raises(DecryptionError):
            decrypt_segment(_encrypt(b"x"), b"tooshort", EXPLICIT_IV)

    def test_wrong_iv_length_raises(self):
        with pytest.raises(DecryptionError):
            decrypt_segment(_encrypt(b"x"), KEY, b"\x00" * 8)

    def test_unaligned_data_raises(self):
        with pytest.raises(DecryptionError):
            decrypt_segment(b"\x00" * 17, KEY, EXPLICIT_IV)

    def test_empty_data_raises(self):
        with pytest.raises(DecryptionError):
            decrypt_segment(b"", KEY, EXPLICIT_IV)

    def test_wrong_key_produces_padding_error(self):
        wrong = bytes(range(16, 32))
        with pytest.raises(DecryptionError):
            decrypt_segment(_encrypt(b"payload" * 10), wrong, EXPLICIT_IV)
