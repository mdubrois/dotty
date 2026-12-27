# third-party imports
import pytest

# local imports
from dotty import AesGcmCipher, EncryptionError
from dotty.adapters.outbound.vault import Vault

KEY = AesGcmCipher.new_key()


def test_encryption():
    cipher = AesGcmCipher(KEY)
    sealed = cipher.encrypt(b"diagnosis", "a")
    assert b"diagnosis" not in sealed
    assert sealed != cipher.encrypt(b"diagnosis", "a"), "the nonce is new each time"
    assert AesGcmCipher(KEY).decrypt(sealed, "a") == b"diagnosis"


@pytest.mark.parametrize("change", ["key", "context", "data", "short"])
def test_anything_wrong_is_refused(change):
    sealed = AesGcmCipher(KEY).encrypt(b"diagnosis", "a")
    key = AesGcmCipher.new_key() if change == "key" else KEY
    if change == "data":
        sealed = sealed[:-1] + bytes([sealed[-1] ^ 1])
    if change == "short":
        sealed = sealed[:5]
    with pytest.raises(EncryptionError):
        AesGcmCipher(key).decrypt(sealed, "b" if change == "context" else "a")


def test_key_length():
    with pytest.raises(EncryptionError, match="32 bytes"):
        AesGcmCipher(b"short")


def test_fingerprints_need_the_key():
    cipher = AesGcmCipher(KEY)
    assert cipher.fingerprint("a") == AesGcmCipher(KEY).fingerprint("a")
    assert cipher.fingerprint("a") != cipher.fingerprint("b")
    assert cipher.fingerprint("a") != AesGcmCipher(b"x" * 32).fingerprint("a")


def test_vault_does_not_mix_readable_and_encrypted():
    sealed = Vault(AesGcmCipher(KEY))
    line = sealed.seal_line("x", "a")
    with pytest.raises(EncryptionError, match="not trusted"):
        sealed.open(b"{}", "a")
    with pytest.raises(EncryptionError, match="not trusted"):
        sealed.open_line("{}", "a")
    with pytest.raises(EncryptionError, match="Give the cipher"):
        Vault().open(sealed.seal(b"{}", "a"), "a")
    with pytest.raises(EncryptionError, match="Give the cipher"):
        Vault().open_line(line, "a")
