"""Pure-stdlib ISO/IEC 18004 QR code (Byte mode, Versions 1-10, ECC-L) SVG encoder."""

from __future__ import annotations

from typing import Final

# (version, total_data_bytes, ec_bytes_per_block, block_groups: ((count, data_bytes), ...), align_centers)
_VERSION_SPECS: Final[tuple[tuple[int, int, int, tuple[tuple[int, int], ...], tuple[int, ...]], ...]] = (
    (1, 19, 7, ((1, 19),), ()),
    (2, 34, 10, ((1, 34),), (6, 18)),
    (3, 55, 15, ((1, 55),), (6, 22)),
    (4, 80, 20, ((1, 80),), (6, 26)),
    (5, 108, 26, ((1, 108),), (6, 30)),
    (6, 136, 18, ((2, 68),), (6, 34)),
    (7, 156, 20, ((2, 78),), (6, 22, 38)),
    (8, 194, 24, ((2, 97),), (6, 24, 42)),
    (9, 232, 30, ((2, 116),), (6, 26, 46)),
    (10, 274, 18, ((2, 68), (2, 69)), (6, 28, 50)),
)


def _gf_mul(x: int, y: int) -> int:
    z = 0
    for i in range(7, -1, -1):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        if (y >> i) & 1:
            z ^= x
    return z


def _rs_divisor(degree: int) -> list[int]:
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _gf_mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _gf_mul(root, 0x02)
    return result


def _rs_compute_remainder(data: bytes, divisor: list[int]) -> bytes:
    degree = len(divisor)
    result = [0] * degree
    for byte in data:
        factor = byte ^ result[0]
        result = result[1:] + [0]
        for j, coef in enumerate(divisor):
            result[j] ^= _gf_mul(coef, factor)
    return bytes(result)


def _choose_version(payload_len: int) -> tuple[int, int, int, tuple[tuple[int, int], ...], tuple[int, ...]]:
    for spec in _VERSION_SPECS:
        version, total_data, _, _, _ = spec
        count_bits = 8 if version <= 9 else 16
        header_bits = 4 + count_bits
        capacity_bytes = (total_data * 8 - header_bits) // 8
        if payload_len <= capacity_bytes:
            return spec
    raise ValueError(f"QR payload too long ({payload_len} bytes; max 271 bytes for V10-L)")


def _encode_data_codewords(payload: bytes, version: int, total_data: int) -> bytes:
    bits: list[int] = []

    def append_bits(val: int, length: int) -> None:
        for i in range(length - 1, -1, -1):
            bits.append((val >> i) & 1)

    append_bits(0b0100, 4)  # Byte mode
    append_bits(len(payload), 8 if version <= 9 else 16)
    for byte in payload:
        append_bits(byte, 8)

    data_capacity_bits = total_data * 8
    terminator_len = min(4, data_capacity_bits - len(bits))
    append_bits(0, terminator_len)
    while len(bits) % 8 != 0:
        bits.append(0)

    out = bytearray()
    for i in range(0, len(bits), 8):
        b = 0
        for j in range(8):
            b = (b << 1) | bits[i + j]
        out.append(b)

    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(out) < total_data:
        out.append(pad_bytes[pad_idx & 1])
        pad_idx += 1
    return bytes(out)


def _interleave_blocks(
    data: bytes,
    ec_len: int,
    block_groups: tuple[tuple[int, int], ...],
) -> bytes:
    divisor = _rs_divisor(ec_len)
    data_blocks: list[bytes] = []
    ec_blocks: list[bytes] = []
    offset = 0
    for count, block_data_len in block_groups:
        for _ in range(count):
            chunk = data[offset : offset + block_data_len]
            offset += block_data_len
            data_blocks.append(chunk)
            ec_blocks.append(_rs_compute_remainder(chunk, divisor))

    result = bytearray()
    max_data_len = max(len(blk) for blk in data_blocks)
    for i in range(max_data_len):
        for blk in data_blocks:
            if i < len(blk):
                result.append(blk[i])
    for i in range(ec_len):
        for ec in ec_blocks:
            result.append(ec[i])
    return bytes(result)


def _draw_function_patterns(
    size: int,
    version: int,
    align_centers: tuple[int, ...],
) -> tuple[list[list[bool]], list[list[bool]]]:
    modules = [[False] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def set_func(x: int, y: int, val: bool) -> None:
        modules[y][x] = val
        is_func[y][x] = True

    def draw_finder(cx: int, cy: int) -> None:
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < size and 0 <= y < size:
                    dist = max(abs(dx), abs(dy))
                    set_func(x, y, dist != 2 and dist != 4)

    def draw_alignment(cx: int, cy: int) -> None:
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                set_func(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)

    # Timing patterns (drawn first; finder & alignment overlap consistently)
    for i in range(size):
        set_func(6, i, i % 2 == 0)
        set_func(i, 6, i % 2 == 0)

    # Three finder patterns
    draw_finder(3, 3)
    draw_finder(size - 4, 3)
    draw_finder(3, size - 4)

    # Alignment patterns
    n_align = len(align_centers)
    for iy, cy in enumerate(align_centers):
        for ix, cx in enumerate(align_centers):
            if (ix == 0 and iy == 0) or (ix == n_align - 1 and iy == 0) or (ix == 0 and iy == n_align - 1):
                continue
            draw_alignment(cx, cy)

    # Reserve format info areas and dark module (mask applied later)
    for i in range(9):
        if i != 6:
            set_func(8, i, False)
            set_func(i, 8, False)
    for i in range(size - 8, size):
        set_func(8, i, False)
        set_func(i, 8, False)
    set_func(8, size - 8, True)  # Dark module

    # Version info for Version >= 7
    if version >= 7:
        rem = version
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        bits = (version << 12) | rem
        for i in range(18):
            bit = bool((bits >> i) & 1)
            a = size - 11 + i % 3
            b = i // 3
            set_func(a, b, bit)
            set_func(b, a, bit)

    return modules, is_func


def _draw_codewords(
    modules: list[list[bool]],
    is_func: list[list[bool]],
    codewords: bytes,
) -> None:
    size = len(modules)
    bit_idx = 0
    total_bits = len(codewords) * 8
    upward = True
    right = size - 1
    while right >= 1:
        if right == 6:
            right = 5
        rows = range(size - 1, -1, -1) if upward else range(size)
        for y in rows:
            for j in range(2):
                x = right - j
                if not is_func[y][x] and bit_idx < total_bits:
                    byte_val = codewords[bit_idx >> 3]
                    modules[y][x] = bool((byte_val >> (7 - (bit_idx & 7))) & 1)
                    bit_idx += 1
        upward = not upward
        right -= 2


def _apply_mask(
    modules: list[list[bool]],
    is_func: list[list[bool]],
    mask: int,
) -> list[list[bool]]:
    size = len(modules)
    out = [row[:] for row in modules]
    for y in range(size):
        for x in range(size):
            if is_func[y][x]:
                continue
            if mask == 0:
                invert = (x + y) % 2 == 0
            elif mask == 1:
                invert = y % 2 == 0
            elif mask == 2:
                invert = x % 3 == 0
            elif mask == 3:
                invert = (x + y) % 3 == 0
            elif mask == 4:
                invert = (x // 3 + y // 2) % 2 == 0
            elif mask == 5:
                invert = (x * y) % 2 + (x * y) % 3 == 0
            elif mask == 6:
                invert = ((x * y) % 2 + (x * y) % 3) % 2 == 0
            else:
                invert = ((x + y) % 2 + (x * y) % 3) % 2 == 0
            if invert:
                out[y][x] = not out[y][x]
    return out


def _draw_format_bits(modules: list[list[bool]], mask: int) -> None:
    size = len(modules)
    # EC Level L == 0b01
    data = (0b01 << 3) | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    bits = ((data << 10) | rem) ^ 0x5412

    # First copy around top-left finder: bit 0 at (x=8, y=0) .. bit 14 at (x=0, y=8)
    for i in range(6):
        modules[i][8] = bool((bits >> i) & 1)
    modules[7][8] = bool((bits >> 6) & 1)
    modules[8][8] = bool((bits >> 7) & 1)
    modules[8][7] = bool((bits >> 8) & 1)
    for i in range(9, 15):
        modules[8][14 - i] = bool((bits >> i) & 1)

    # Second copy: bits 0..7 along row 8 from right edge, bits 8..14 along col 8 to bottom edge
    for i in range(8):
        modules[8][size - 1 - i] = bool((bits >> i) & 1)
    for i in range(8, 15):
        modules[size - 15 + i][8] = bool((bits >> i) & 1)
    modules[size - 8][8] = True


def _penalty_score(modules: list[list[bool]]) -> int:
    size = len(modules)
    score = 0

    # N1 + N3 on rows and columns
    for is_row in (True, False):
        for a in range(size):
            run_color = False
            run_len = 0
            hist = [0] * 7
            dark_total = 0
            for b in range(size + 1):
                val = (modules[a][b] if is_row else modules[b][a]) if b < size else (not run_color)
                if val == run_color and b < size:
                    run_len += 1
                else:
                    if run_len >= 5:
                        score += 3 + (run_len - 5)
                    if b < size or run_len > 0:
                        hist = hist[1:] + [run_len]
                        # Check 1:1:3:1:1 dark-light-dark-light-dark or with leading/trailing 4 lights
                        if (
                            run_len > 0
                            and not val
                            and hist[2] > 0
                            and hist[2] == hist[3]
                            and hist[3] * 3 == hist[4]
                            and hist[4] == hist[5] * 3
                            and hist[5] == hist[6]
                        ):
                            if hist[1] >= 4 * hist[2]:
                                score += 40
                    if b < size:
                        run_color = val
                        run_len = 1
                if is_row and b < size and modules[a][b]:
                    dark_total += 1

    # N2: 2x2 blocks
    for y in range(size - 1):
        for x in range(size - 1):
            c = modules[y][x]
            if c == modules[y][x + 1] == modules[y + 1][x] == modules[y + 1][x + 1]:
                score += 3

    # N4: dark ratio balance
    dark = sum(1 for row in modules for cell in row if cell)
    pct = dark * 100 // (size * size)
    k = abs(pct - 50) // 5
    score += k * 10
    return score


def encode_qr_matrix(text: str) -> list[list[bool]]:
    """Encode UTF-8 text into a deterministic QR boolean matrix (True == dark module)."""
    payload = text.encode("utf-8")
    version, total_data, ec_len, block_groups, align_centers = _choose_version(len(payload))
    size = version * 4 + 17
    data_cw = _encode_data_codewords(payload, version, total_data)
    all_cw = _interleave_blocks(data_cw, ec_len, block_groups)
    base, is_func = _draw_function_patterns(size, version, align_centers)
    _draw_codewords(base, is_func, all_cw)

    best_grid: list[list[bool]] | None = None
    best_score = 1 << 30
    for mask in range(8):
        candidate = _apply_mask(base, is_func, mask)
        _draw_format_bits(candidate, mask)
        score = _penalty_score(candidate)
        if score < best_score:
            best_score = score
            best_grid = candidate
    assert best_grid is not None
    return best_grid


def encode_qr_svg(text: str, *, border: int = 4) -> str:
    """Render UTF-8 text as a crisp self-contained SVG QR code."""
    if border < 0:
        raise ValueError("border must be non-negative")
    matrix = encode_qr_matrix(text)
    size = len(matrix)
    vb = size + border * 2
    parts: list[str] = []
    for y, row in enumerate(matrix):
        for x, cell in enumerate(row):
            if cell:
                parts.append(f"M{x + border},{y + border}h1v1h-1z")
    path_d = "".join(parts)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {vb} {vb}" '
        f'shape-rendering="crispEdges" role="img" aria-label="QR Code">'
        f'<rect width="100%" height="100%" fill="#ffffff"/>'
        f'<path d="{path_d}" fill="#000000"/>'
        f"</svg>"
    )
