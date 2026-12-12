import pytest

from app.services.zcash.address import BECH32_CONST, BECH32M_CONST, bech32_decode, bech32_encode, inspect_address
from app.services.zcash.zip321 import build_payment_uri, encode_memo, format_zec


def test_bip350_reference_vectors():
    # Valid vectors from BIP-173 / BIP-350
    assert bech32_decode("A12UEL5L")[2] == BECH32_CONST
    assert bech32_decode("a1lqfn3a")[2] == BECH32M_CONST
    assert bech32_decode("a12uel5m") is None  # corrupted checksum


def test_inspect_testnet_unified_and_sapling():
    ua = bech32_encode("utest", [1] * 100, BECH32M_CONST)
    zs = bech32_encode("ztestsapling", [2] * 69, BECH32_CONST)
    assert inspect_address(ua).valid and inspect_address(ua).network == "testnet"
    assert inspect_address(zs).kind == "sapling"
    main = bech32_encode("u", [3] * 100, BECH32M_CONST)
    assert inspect_address(main).network == "mainnet"


def test_rejects_wrong_encoding_transparent_and_typos():
    wrong = bech32_encode("utest", [1] * 100, BECH32_CONST)  # UA must be Bech32m
    assert not inspect_address(wrong).valid
    assert not inspect_address("tmXYZabc").valid
    ua = bech32_encode("utest", [1] * 100, BECH32M_CONST)
    typo = ua[:-3] + ("q" if ua[-3] != "q" else "p") + ua[-2:]
    assert not inspect_address(typo).valid


def test_zip321_uri():
    assert format_zec(150_000_000) == "1.5"
    assert format_zec(1) == "0.00000001"
    with pytest.raises(ValueError):
        format_zec(0)
    uri = build_payment_uri("utest1abc", 25_000_000, memo="ref A1", message="Hi there")
    assert uri == f"zcash:utest1abc?amount=0.25&memo={encode_memo('ref A1')}&message=Hi%20there"
    assert "=" not in encode_memo("ref A1")
    with pytest.raises(ValueError):
        encode_memo("x" * 513)
