"""Address and transaction-ID checks (public, well-known values)."""

from app.core.chains import keccak256, normal_tx, valid_address
from app.models.enums import CryptoNetwork as N

TRON = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
EVM = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"  # the example in EIP-55


def test_keccak256_known_values():
    assert keccak256(b"").hex() == "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"
    assert keccak256(b"abc").hex() == "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45"
    assert len(keccak256(b"x" * 500)) == 32


def test_tron_address_checksum():
    assert valid_address(N.TRC20, TRON)
    for bad in (TRON[:-1] + "u", TRON[:-1], "T" + "1" * 33, EVM, TRON.lower()):
        assert not valid_address(N.TRC20, bad), bad


def test_bsc_address_checksum():
    assert valid_address(N.BEP20, EVM)
    assert valid_address(N.BEP20, EVM.lower()) and valid_address(N.BEP20, "0x" + EVM[2:].upper())
    wrong_case = EVM[:3] + EVM[3].swapcase() + EVM[4:]
    for bad in (wrong_case, EVM[:-1], "0x" + "0" * 40, TRON, EVM[2:]):
        assert not valid_address(N.BEP20, bad), bad


def test_transaction_ids_have_one_form():
    h = "ab" * 32
    assert normal_tx(N.TRC20, f"  {h.upper()} ") == h
    assert normal_tx(N.BEP20, h) == normal_tx(N.BEP20, "0X" + h.upper()) == "0x" + h
    assert normal_tx(N.TRC20, "0x" + h) is None
    assert normal_tx(N.BEP20, h[:-1]) is None and normal_tx(N.TRC20, "g" * 64) is None
