"""Pure-Python hit testing for the Live2D desktop pet."""

from __future__ import annotations

import base64
import binascii
import json
import math
from dataclasses import dataclass


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_number(value: object) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


def _valid_dimension(value: object) -> bool:
    return _is_int(value) and 8 <= value <= 256


def _valid_size(value: object) -> bool:
    return _is_int(value) and value >= 0


def _pack_cells(cols: int, rows: int, cells: set[tuple[int, int]]) -> bytes:
    total = cols * rows
    packed = bytearray((total + 7) // 8)
    for col, row in cells:
        index = row * cols + col
        packed[index >> 3] |= 1 << (index & 7)
    return bytes(packed)


@dataclass(frozen=True)
class HitMask:
    """An LSB-first row-major mask used for desktop-pet hit testing."""

    cols: int
    rows: int
    bits: bytes
    opaque_count: int
    opaque_ratio: float
    stage_width: int = 0
    stage_height: int = 0
    version: int = 1

    @classmethod
    def from_payload(
        cls,
        payload: dict | str | None,
        *,
        min_opaque_ratio: float = 0.015,
        min_opaque_cells: int = 8,
        dilate_radius: int = 1,
        close_holes: bool = True,
    ) -> HitMask | None:
        """Decode and sanitize a renderer hit-mask payload."""
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except (json.JSONDecodeError, TypeError, ValueError):
                return None
        if not isinstance(payload, dict):
            return None

        cols = payload.get("cols")
        rows = payload.get("rows")
        encoded_bits = payload.get("bits")
        if not _valid_dimension(cols) or not _valid_dimension(rows):
            return None
        if not isinstance(encoded_bits, str):
            return None
        if not _is_finite_number(min_opaque_ratio) or not _is_int(min_opaque_cells):
            return None
        if isinstance(dilate_radius, bool) or not _is_int(dilate_radius):
            return None

        stage_width = payload.get("stageWidth", 0)
        stage_height = payload.get("stageHeight", 0)
        version = payload.get("version", 1)
        client_ratio = payload.get("opaqueRatio")
        if not _valid_size(stage_width) or not _valid_size(stage_height):
            return None
        if not _is_int(version):
            return None
        if "opaqueRatio" in payload and not _is_finite_number(client_ratio):
            return None

        total = cols * rows
        expected_bytes = (total + 7) // 8
        try:
            decoded = base64.b64decode(encoded_bits, validate=True)
        except (binascii.Error, TypeError, ValueError):
            return None
        if len(decoded) < expected_bytes:
            return None

        raw_bits = bytearray(decoded[:expected_bytes])
        remainder = total & 7
        if remainder:
            raw_bits[-1] &= (1 << remainder) - 1
        raw_opaque_count = sum(byte.bit_count() for byte in raw_bits)
        raw_ratio = raw_opaque_count / total
        if raw_opaque_count < min_opaque_cells or raw_ratio < float(min_opaque_ratio):
            return None

        cells = {
            (index % cols, index // cols)
            for index in range(total)
            if raw_bits[index >> 3] & (1 << (index & 7))
        }

        if close_holes and cells:
            filled = set(cells)
            for row in range(rows):
                for col in range(cols):
                    if (col, row) in cells:
                        continue
                    cardinal = all(
                        (col + dc, row + dr) in cells
                        for dc, dr in ((-1, 0), (1, 0), (0, -1), (0, 1))
                    )
                    neighbors = sum(
                        (col + dc, row + dr) in cells
                        for dr in (-1, 0, 1)
                        for dc in (-1, 0, 1)
                        if (dc, dr) != (0, 0)
                    )
                    if cardinal or neighbors >= 6:
                        filled.add((col, row))
            cells = filled

        if dilate_radius > 0:
            cells = _dilate_cells(cols, rows, cells, dilate_radius)

        final_bits = _pack_cells(cols, rows, cells)
        final_count = len(cells)
        return cls(
            cols=cols,
            rows=rows,
            bits=final_bits,
            opaque_count=final_count,
            opaque_ratio=final_count / total,
            stage_width=stage_width,
            stage_height=stage_height,
            version=version,
        )

    def bit_at(self, col: int, row: int) -> bool:
        """Return one cell's bit, returning ``False`` outside the grid."""
        if not _is_int(col) or not _is_int(row):
            return False
        if col < 0 or row < 0 or col >= self.cols or row >= self.rows:
            return False
        index = row * self.cols + col
        byte_index = index >> 3
        return byte_index < len(self.bits) and bool(
            self.bits[byte_index] & (1 << (index & 7))
        )

    def dilate(self, radius: int = 1) -> HitMask:
        """Return a copy expanded by a Chebyshev radius up to four cells."""
        if isinstance(radius, bool) or not isinstance(radius, int):
            radius = 0
        radius = max(0, min(4, radius))
        cells = {
            (col, row)
            for row in range(self.rows)
            for col in range(self.cols)
            if self.bit_at(col, row)
        }
        if radius:
            cells = _dilate_cells(self.cols, self.rows, cells, radius)
        bits = _pack_cells(self.cols, self.rows, cells)
        count = len(cells)
        return HitMask(
            cols=self.cols,
            rows=self.rows,
            bits=bits,
            opaque_count=count,
            opaque_ratio=count / (self.cols * self.rows),
            stage_width=self.stage_width,
            stage_height=self.stage_height,
            version=self.version,
        )

    def contains(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        *,
        mirrored: bool = False,
    ) -> bool:
        """Test whether a widget coordinate falls in an opaque cell."""
        if not all(_is_finite_number(value) for value in (x, y, width, height)):
            return False
        if width <= 0 or height <= 0 or x < 0 or y < 0 or x >= width or y >= height:
            return False
        if mirrored:
            x = width - x
        col = min(self.cols - 1, max(0, int((x / width) * self.cols)))
        row = min(self.rows - 1, max(0, int((y / height) * self.rows)))
        return self.bit_at(col, row)

    def opaque_bounds(
        self,
        width: float,
        height: float,
        *,
        mirrored: bool = False,
    ) -> tuple[float, float, float, float] | None:
        """Return the widget-space rectangle covering all opaque cells."""
        if not all(_is_finite_number(value) for value in (width, height)):
            return None
        if width <= 0 or height <= 0:
            return None
        opaque_cells = [
            (col, row)
            for row in range(self.rows)
            for col in range(self.cols)
            if self.bit_at(col, row)
        ]
        if not opaque_cells:
            return None

        min_col = min(col for col, _ in opaque_cells)
        max_col = max(col for col, _ in opaque_cells)
        min_row = min(row for _, row in opaque_cells)
        max_row = max(row for _, row in opaque_cells)
        cell_width = width / self.cols
        cell_height = height / self.rows
        top = min_row * cell_height
        bottom = (max_row + 1) * cell_height
        if mirrored:
            left = (self.cols - max_col - 1) * cell_width
            right = (self.cols - min_col) * cell_width
        else:
            left = min_col * cell_width
            right = (max_col + 1) * cell_width
        return (left, top, right, bottom)


def _dilate_cells(
    cols: int,
    rows: int,
    cells: set[tuple[int, int]],
    radius: int,
) -> set[tuple[int, int]]:
    radius = max(0, min(4, radius))
    if radius == 0 or not cells:
        return set(cells)
    dilated: set[tuple[int, int]] = set()
    for col, row in cells:
        for delta_row in range(-radius, radius + 1):
            target_row = row + delta_row
            if target_row < 0 or target_row >= rows:
                continue
            for delta_col in range(-radius, radius + 1):
                target_col = col + delta_col
                if 0 <= target_col < cols:
                    dilated.add((target_col, target_row))
    return dilated


def encode_mask_bits(
    cols: int,
    rows: int,
    cells: set[tuple[int, int]] | list[tuple[int, int]],
) -> str:
    """Encode opaque cells as row-major, LSB-first base64 bits."""
    if not _valid_dimension(cols) or not _valid_dimension(rows):
        raise ValueError("cols and rows must be between 8 and 256")
    valid_cells = {
        (col, row)
        for col, row in cells
        if _is_int(col) and _is_int(row) and 0 <= col < cols and 0 <= row < rows
    }
    return base64.b64encode(_pack_cells(cols, rows, valid_cells)).decode("ascii")


def should_window_click_through(
    *,
    mask: HitMask | None,
    cursor_inside: bool,
    local_x: float,
    local_y: float,
    width: float,
    height: float,
    mirrored: bool = False,
    ready: bool = True,
    dragging: bool = False,
    menu_open: bool = False,
    check_mode: bool = False,
    enabled: bool = True,
) -> bool:
    """Decide whether the desktop-pet window should pass mouse events through."""
    if check_mode or not enabled or not ready or mask is None or dragging or menu_open:
        return False
    if not cursor_inside:
        return True
    return not mask.contains(local_x, local_y, width, height, mirrored=mirrored)
