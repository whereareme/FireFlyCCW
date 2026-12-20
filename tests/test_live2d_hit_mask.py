import base64
import json
import math

import pytest

from fireflyccw.live2d.hit_mask import (
    HitMask,
    encode_mask_bits,
    should_window_click_through,
)


def make_payload(cols=8, rows=8, cells=(), **extra):
    payload = {
        "cols": cols,
        "rows": rows,
        "stageWidth": 430,
        "stageHeight": 301,
        "bits": encode_mask_bits(cols, rows, set(cells)),
        "opaqueRatio": 0.5,
        "version": 1,
    }
    payload.update(extra)
    return payload


def test_lsb_round_trip_for_dict_and_json_payloads():
    cells = {(0, 0), (1, 0), (7, 0), (0, 1), (8, 2), (15, 7)}
    payload = make_payload(16, 8, cells, opaqueRatio=0.01)

    mask = HitMask.from_payload(
        payload, min_opaque_cells=1, min_opaque_ratio=0, dilate_radius=0
    )
    from_json = HitMask.from_payload(
        json.dumps(payload), min_opaque_cells=1, min_opaque_ratio=0, dilate_radius=0
    )

    assert mask is not None
    assert from_json is not None
    assert mask.bits == from_json.bits
    assert mask.opaque_count == len(cells)
    assert mask.opaque_ratio == pytest.approx(len(cells) / 128)
    for row in range(8):
        for col in range(16):
            assert mask.bit_at(col, row) == ((col, row) in cells)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        "not-json",
        json.dumps([1, 2, 3]),
        {"rows": 8, "bits": "AA=="},
        {"cols": 8, "rows": 8, "bits": "%%%"},
        {"cols": 8, "rows": 8, "bits": base64.b64encode(b"\x00").decode()},
        {"cols": 7, "rows": 8, "bits": "AA=="},
        {"cols": 257, "rows": 8, "bits": "AA=="},
        {"cols": True, "rows": 8, "bits": "AA=="},
        {"cols": 8, "rows": False, "bits": "AA=="},
        {"cols": 8, "rows": 8, "bits": 123},
        {"cols": 8, "rows": 8, "bits": "AA==", "stageWidth": True},
        {"cols": 8, "rows": 8, "bits": "AA==", "version": False},
    ],
)
def test_malformed_payloads_are_rejected(payload):
    assert HitMask.from_payload(payload) is None


def test_trailing_bits_are_masked_and_extra_bytes_are_trimmed():
    cols, rows = 9, 9
    expected = (cols * rows + 7) // 8
    raw = bytearray(expected + 2)
    raw[0] = 1
    raw[expected - 1] = 0xFE
    raw[expected] = 0xFF
    raw[expected + 1] = 0xFF
    payload = make_payload(cols, rows, (), bits=base64.b64encode(raw).decode())
    mask = HitMask.from_payload(
        payload,
        min_opaque_cells=1,
        min_opaque_ratio=0,
        close_holes=False,
        dilate_radius=0,
    )

    assert mask is not None
    assert len(mask.bits) == expected
    assert mask.bit_at(0, 0)
    assert mask.opaque_count == 1


def test_empty_and_sparse_masks_obey_safety_thresholds():
    empty = make_payload(cells=())
    sparse = make_payload(cells={(2, 2)})

    assert HitMask.from_payload(empty, min_opaque_cells=0, min_opaque_ratio=0) is not None
    assert HitMask.from_payload(sparse, min_opaque_cells=2, min_opaque_ratio=0) is None
    assert HitMask.from_payload(sparse, min_opaque_cells=1, min_opaque_ratio=0.02) is None
    assert HitMask.from_payload(sparse, min_opaque_cells=1, min_opaque_ratio=0) is not None


def test_close_holes_fills_interior_pinhole_without_filling_exterior_corner():
    cells = {
        (2, 2), (3, 2), (4, 2),
        (2, 3),             (4, 3),
        (2, 4), (3, 4), (4, 4),
    }
    payload = make_payload(cells=cells)
    closed = HitMask.from_payload(
        payload, min_opaque_cells=1, min_opaque_ratio=0, dilate_radius=0
    )
    open_mask = HitMask.from_payload(
        payload,
        min_opaque_cells=1,
        min_opaque_ratio=0,
        dilate_radius=0,
        close_holes=False,
    )

    assert closed is not None and open_mask is not None
    assert not open_mask.bit_at(3, 3)
    assert closed.bit_at(3, 3)
    assert not closed.bit_at(0, 0)
    assert closed.opaque_count == len(cells) + 1


def test_dilation_expands_and_radius_zero_preserves_mask():
    payload = make_payload(cells={(3, 3)})
    original = HitMask.from_payload(
        payload, min_opaque_cells=1, min_opaque_ratio=0, dilate_radius=0
    )
    expanded = original.dilate(1) if original else None
    unchanged = original.dilate(0) if original else None

    assert original is not None and expanded is not None and unchanged is not None
    assert original.opaque_count == 1
    assert expanded.opaque_count == 9
    assert unchanged.bits == original.bits
    assert expanded.bit_at(2, 2)
    assert expanded.bit_at(4, 4)
    assert not expanded.bit_at(1, 1)


def test_contains_boundaries_invalid_coordinates_and_mirroring():
    mask = HitMask.from_payload(
        make_payload(cells={(0, 0), (7, 0), (0, 7), (7, 7)}),
        min_opaque_cells=1,
        min_opaque_ratio=0,
        dilate_radius=0,
    )
    assert mask is not None
    assert mask.contains(0, 0, 80, 80)
    assert mask.contains(79.99, 0, 80, 80)
    assert mask.contains(0, 79.99, 80, 80)
    assert mask.contains(79.99, 79.99, 80, 80)
    assert mask.contains(0, 0, 80, 80, mirrored=True)
    assert mask.contains(79.99, 0, 80, 80, mirrored=True)
    assert not mask.contains(-0.1, 0, 80, 80)
    assert not mask.contains(80, 0, 80, 80)
    assert not mask.contains(0, 80, 80, 80)
    assert not mask.contains(0, 0, 0, 80)
    assert not mask.contains(0, 0, math.nan, 80)
    assert not mask.contains(0, 0, 80, math.inf)

    middle = HitMask.from_payload(
        make_payload(cells={(1, 3)}),
        min_opaque_cells=1,
        min_opaque_ratio=0,
        dilate_radius=0,
    )
    assert middle is not None
    assert middle.contains(15, 35, 80, 80)
    assert middle.contains(65, 35, 80, 80, mirrored=True)
    assert not middle.contains(65, 35, 80, 80)


def test_opaque_bounds_normal_and_mirrored():
    mask = HitMask.from_payload(
        make_payload(16, 8, {(2, 1), (4, 3), (6, 2)}),
        min_opaque_cells=1,
        min_opaque_ratio=0,
        dilate_radius=0,
    )
    assert mask is not None
    assert mask.opaque_bounds(160, 80) == pytest.approx((20, 10, 70, 40))
    assert mask.opaque_bounds(160, 80, mirrored=True) == pytest.approx((90, 10, 140, 40))
    assert mask.opaque_bounds(0, 80) is None
    assert mask.opaque_bounds(math.nan, 80) is None


def test_should_window_click_through_decision_table():
    mask = HitMask.from_payload(
        make_payload(cells={(0, 0), (7, 7)}),
        min_opaque_cells=1,
        min_opaque_ratio=0,
        dilate_radius=0,
    )
    assert mask is not None
    common = dict(
        mask=mask,
        cursor_inside=True,
        local_x=4,
        local_y=4,
        width=80,
        height=80,
    )
    assert should_window_click_through(**common, check_mode=True) is False
    assert should_window_click_through(**common, enabled=False) is False
    assert should_window_click_through(**common, ready=False) is False
    assert should_window_click_through(**{**common, "mask": None}) is False
    assert should_window_click_through(**common, dragging=True) is False
    assert should_window_click_through(**common, menu_open=True) is False
    assert should_window_click_through(**{**common, "cursor_inside": False}) is True
    assert should_window_click_through(**{**common, "local_x": 0, "local_y": 0}) is False
    assert should_window_click_through(**{**common, "local_x": 40, "local_y": 40}) is True
    assert should_window_click_through(
        **{**common, "local_x": 0.1, "local_y": 79.9, "mirrored": True}
    ) is False
