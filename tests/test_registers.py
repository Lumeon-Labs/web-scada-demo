import pytest

from scada.registers import (RegisterDef, decode_blocks, decode_one, encode_one, plan_reads)


def rd(**kw):
    base = dict(name="x", address=0, type="uint16")
    base.update(kw)
    return RegisterDef(**base)


def test_uint16_scaling():
    assert decode_one(rd(scale=0.01), [12345]) == 123.45


def test_int16_negative_is_two_complement():
    # chiller brine at -5.5 C stored as 0xFFC9 with scale 0.1
    assert decode_one(rd(type="int16", scale=0.1), [0xFFC9]) == -5.5


def test_offset_applied_after_scale():
    assert decode_one(rd(scale=0.1, offset=-40), [650]) == 25.0


def test_uint32_word_order():
    words = [0x0001, 0x0002]  # 65538
    assert decode_one(rd(type="uint32"), words) == 65538
    assert decode_one(rd(type="uint32", word_order="little"), words) == (2 << 16) | 1


def test_int32_negative():
    assert decode_one(rd(type="int32"), [0xFFFF, 0xFFFE]) == -2


@pytest.mark.parametrize("value", [0.0, 21.7, -12.3, 3276.7, -3276.8])
def test_int16_roundtrip(value):
    d = rd(type="int16", scale=0.1)
    assert decode_one(d, encode_one(d, value)) == value


def test_encode_clamps_to_range():
    d = rd(scale=0.1)
    assert encode_one(d, 99999) == [0xFFFF]
    assert encode_one(d, -5) == [0]


def test_wrong_word_count_rejected():
    with pytest.raises(ValueError):
        decode_one(rd(type="uint32"), [1])


def test_bad_definition_rejected():
    with pytest.raises(ValueError):
        rd(type="float99")
    with pytest.raises(ValueError):
        rd(scale=0)


def test_decimals_follow_scale():
    assert rd(scale=0.01).decimals == 2
    assert rd(scale=0.1).decimals == 1
    assert rd(scale=1).decimals == 0


def test_plan_reads_merges_and_splits():
    defs = [rd(name="a", address=0), rd(name="b", address=1), rd(name="c", address=4, type="uint32")]
    assert plan_reads(defs) == [(0, 6)]
    far = defs + [rd(name="z", address=500)]
    assert plan_reads(far) == [(0, 6), (500, 1)]


def test_decode_blocks_across_blocks():
    defs = [rd(name="a", address=0, scale=0.1), rd(name="b", address=500)]
    out = decode_blocks(defs, [(0, [15]), (500, [7])])
    assert out == {"a": 1.5, "b": 7}


def test_decode_blocks_missing_register():
    with pytest.raises(ValueError):
        decode_blocks([rd(name="a", address=10)], [(0, [1, 2])])
