from scada.auth import Sessions, hash_password, verify_password


def test_hash_is_salted_and_verifies():
    a, b = hash_password("secret"), hash_password("secret")
    assert a != b and a.startswith("scrypt$")
    assert verify_password("secret", a) and not verify_password("Secret", a)


def test_garbage_hash_is_rejected_not_crashing():
    assert not verify_password("x", "nonsense")
    assert not verify_password("x", "md5$1$2$3$4$5")


def test_session_roundtrip_expiry_and_tamper():
    s = Sessions(secret=b"k" * 32, ttl=60)
    tok = s.issue("bob", "operator", now=1000)
    assert s.read(tok, now=1010) == {"user": "bob", "role": "operator"}
    assert s.read(tok, now=1100) is None  # expired
    assert Sessions(secret=b"z" * 32).read(tok, now=1010) is None  # other key
    assert s.read(tok[:-4] + "AAAA", now=1010) is None
    assert s.read(None) is None
