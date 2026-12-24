"""Pure-Python QR (version 4-M) encoder and label PDF renderer.

The label profile is fixed by QR_SPECIFICATION.md §8: 50 x 40 mm page, 25 mm QR symbol
including a four-module quiet zone, Helvetica 9 pt uppercase asset code 2 mm below the symbol,
no other marks. Version 4-M carries the exact 44-byte payload BORROW:ITEM:<32 hex>.
"""

from __future__ import annotations

import struct

from apps.inventory import codec
from apps.inventory.constants import IDENTIFIER_ASSET_CODE, IDENTIFIER_QR
from apps.inventory.models import EquipmentIdentifier
from config.api_errors import ApiError

VERSION = 4
SIZE = 17 + 4 * VERSION  # 33 modules
EC_LEVEL_M_BITS = 0
DATA_CODEWORDS = 64
BLOCKS = 2
BLOCK_DATA_CODEWORDS = 32
EC_CODEWORDS_PER_BLOCK = 18
ALIGNMENT_CENTER = 26
MAX_PAYLOAD_BYTES = 62

MM_TO_PT = 72.0 / 25.4
LABEL_WIDTH_PT = 50.0 * MM_TO_PT
LABEL_HEIGHT_PT = 40.0 * MM_TO_PT
SYMBOL_SIZE_MM = 25.0
SYMBOL_SIZE_PT = SYMBOL_SIZE_MM * MM_TO_PT
ASSET_GAP_PT = 2.0 * MM_TO_PT
ASSET_FONT_SIZE_PT = 9.0
_QUIET_MODULES = 4
_TOTAL_MODULES = SIZE + 2 * _QUIET_MODULES

# Helvetica advance widths (1/1000 em) for the characters used in asset codes.
_HELVETICA_WIDTHS = {
    "I": 278, "T": 611, "E": 667, "M": 833, "-": 333,
    "0": 556, "1": 556, "2": 556, "3": 556, "4": 556,
    "5": 556, "6": 556, "7": 556, "8": 556, "9": 556,
}

# --- GF(256) and Reed-Solomon -------------------------------------------------

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a, b):
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree):
    gen = [1]
    for i in range(degree):
        alpha = _GF_EXP[i]
        new = [0] * (len(gen) + 1)
        for j, coef in enumerate(gen):
            new[j] ^= coef
            new[j + 1] ^= _gf_mul(coef, alpha)
        gen = new
    return gen


_GENERATOR = _rs_generator(EC_CODEWORDS_PER_BLOCK)


def _rs_remainder(data, degree):
    gen = _GENERATOR
    rem = [0] * degree
    for byte in data:
        factor = byte ^ rem[0]
        rem = rem[1:] + [0]
        if factor:
            for j in range(degree):
                rem[j] ^= _gf_mul(gen[j + 1], factor)
    return rem


def _build_codewords(data_bytes):
    if len(data_bytes) > MAX_PAYLOAD_BYTES:
        raise ValueError("Payload exceeds QR version 4-M byte capacity.")
    bits = []

    def append_bits(value, length):
        for shift in range(length - 1, -1, -1):
            bits.append((value >> shift) & 1)

    append_bits(0b0100, 4)  # byte mode
    append_bits(len(data_bytes), 8)  # byte-mode character count (versions 1-9)
    for byte in data_bytes:
        append_bits(byte, 8)
    for _ in range(4):
        bits.append(0)
    while len(bits) % 8:
        bits.append(0)
    codewords = []
    for i in range(0, len(bits), 8):
        value = 0
        for bit in bits[i:i + 8]:
            value = (value << 1) | bit
        codewords.append(value)
    pad = (0xEC, 0x11)
    index = 0
    while len(codewords) < DATA_CODEWORDS:
        codewords.append(pad[index % 2])
        index += 1
    blocks = []
    for b in range(BLOCKS):
        start = b * BLOCK_DATA_CODEWORDS
        block = codewords[start:start + BLOCK_DATA_CODEWORDS]
        ec = _rs_remainder(block, EC_CODEWORDS_PER_BLOCK)
        blocks.append((block, ec))
    interleaved = []
    for i in range(BLOCK_DATA_CODEWORDS):
        for block, _ in blocks:
            interleaved.append(block[i])
    for i in range(EC_CODEWORDS_PER_BLOCK):
        for _, ec in blocks:
            interleaved.append(ec[i])
    return interleaved


# --- Matrix construction ------------------------------------------------------

def _mask_condition(mask, row, col):
    if mask == 0:
        return (row + col) % 2 == 0
    if mask == 1:
        return row % 2 == 0
    if mask == 2:
        return col % 3 == 0
    if mask == 3:
        return (row + col) % 3 == 0
    if mask == 4:
        return (row // 2 + col // 3) % 2 == 0
    if mask == 5:
        return (row * col) % 2 + (row * col) % 3 == 0
    if mask == 6:
        return ((row * col) % 2 + (row * col) % 3) % 2 == 0
    if mask == 7:
        return ((row + col) % 2 + (row * col) % 3) % 2 == 0
    raise ValueError("Invalid mask pattern")


def _format_bits(mask):
    data = (EC_LEVEL_M_BITS << 3) | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((data << 10) | rem) ^ 0x5412


def _format_positions(size):
    first = []
    second = []
    for i in range(6):
        first.append((i, 8))
    first.append((7, 8))
    first.append((8, 8))
    first.append((8, 7))
    for i in range(9, 15):
        first.append((8, 14 - i))
    for i in range(8):
        second.append((8, size - 1 - i))
    for i in range(8, 15):
        second.append((size - 15 + i, 8))
    return first, second


def _base_matrix():
    modules = [[False] * SIZE for _ in range(SIZE)]
    function = [[False] * SIZE for _ in range(SIZE)]

    def set_function(row, col, dark):
        if 0 <= row < SIZE and 0 <= col < SIZE:
            modules[row][col] = bool(dark)
            function[row][col] = True

    def draw_finder(top, left):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                row = top + dr
                col = left + dc
                if not (0 <= row < SIZE and 0 <= col < SIZE):
                    continue
                inside = 0 <= dr <= 6 and 0 <= dc <= 6
                dark = inside and (
                    dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4))
                set_function(row, col, dark)

    draw_finder(0, 0)
    draw_finder(0, SIZE - 7)
    draw_finder(SIZE - 7, 0)

    for i in range(8, SIZE - 8):
        set_function(6, i, i % 2 == 0)
        set_function(i, 6, i % 2 == 0)

    center = ALIGNMENT_CENTER
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            set_function(center + dr, center + dc, max(abs(dr), abs(dc)) != 1)

    first, second = _format_positions(SIZE)
    for row, col in first + second:
        set_function(row, col, False)
    set_function(SIZE - 8, 8, True)  # fixed dark module

    return modules, function


def _draw_format_bits(modules, mask):
    bits = _format_bits(mask)
    first, second = _format_positions(SIZE)
    for index, (row, col) in enumerate(first):
        modules[row][col] = bool((bits >> index) & 1)
    for index, (row, col) in enumerate(second):
        modules[row][col] = bool((bits >> index) & 1)
    modules[SIZE - 8][8] = True


def _place_data(modules, function, interleaved, mask):
    bits = []
    for byte in interleaved:
        for shift in range(7, -1, -1):
            bits.append((byte >> shift) & 1)
    bits.extend([0] * 7)  # version 4 remainder bits
    bit_index = 0
    col = SIZE - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(SIZE - 1, -1, -1) if upward else range(SIZE)
        for row in rows:
            for c in (col, col - 1):
                if function[row][c]:
                    continue
                bit = bits[bit_index] if bit_index < len(bits) else 0
                bit_index += 1
                if _mask_condition(mask, row, c):
                    bit ^= 1
                modules[row][c] = bool(bit)
        upward = not upward
        col -= 2
    if bit_index != len(bits):
        raise AssertionError(f"Data placement mismatch: placed {bit_index}, expected {len(bits)}")


def _penalty(modules):
    score = 0
    # Rule 1: consecutive runs of five or more same-colour modules.
    for row in range(SIZE):
        run_color = modules[row][0]
        run_length = 1
        for col in range(1, SIZE):
            if modules[row][col] == run_color:
                run_length += 1
            else:
                if run_length >= 5:
                    score += 3 + (run_length - 5)
                run_color = modules[row][col]
                run_length = 1
        if run_length >= 5:
            score += 3 + (run_length - 5)
    for col in range(SIZE):
        run_color = modules[0][col]
        run_length = 1
        for row in range(1, SIZE):
            if modules[row][col] == run_color:
                run_length += 1
            else:
                if run_length >= 5:
                    score += 3 + (run_length - 5)
                run_color = modules[row][col]
                run_length = 1
        if run_length >= 5:
            score += 3 + (run_length - 5)
    # Rule 2: 2x2 blocks of the same colour.
    for row in range(SIZE - 1):
        for col in range(SIZE - 1):
            color = modules[row][col]
            if (
                modules[row][col + 1] == color
                and modules[row + 1][col] == color
                and modules[row + 1][col + 1] == color
            ):
                score += 3
    # Rule 3: finder-like 1:1:3:1:1 patterns with four light modules on either side.
    patterns = (
        (True, False, True, True, True, False, True, False, False, False, False),
        (False, False, False, False, True, False, True, True, True, False, True),
    )
    for row in range(SIZE):
        line = tuple(modules[row])
        for p in patterns:
            for start in range(SIZE - len(p) + 1):
                if line[start:start + len(p)] == p:
                    score += 40
    for col in range(SIZE):
        line = tuple(modules[row][col] for row in range(SIZE))
        for p in patterns:
            for start in range(SIZE - len(p) + 1):
                if line[start:start + len(p)] == p:
                    score += 40
    # Rule 4: balance of dark and light modules.
    dark = sum(1 for row in modules for cell in row if cell)
    percent = dark * 100.0 / (SIZE * SIZE)
    score += int(abs(percent - 50.0) // 5) * 10
    return score


def encode_qr_matrix(payload):
    """Return a 33 x 33 boolean matrix (True = dark) for the payload at EC level M."""
    if isinstance(payload, str):
        data = payload.encode("ascii")
    elif isinstance(payload, (bytes, bytearray)):
        data = bytes(payload)
    else:
        raise ValueError("Payload must be text or bytes.")
    interleaved = _build_codewords(data)
    base_modules, function = _base_matrix()
    best_modules = None
    best_score = None
    for mask in range(8):
        modules = [row[:] for row in base_modules]
        _place_data(modules, function, interleaved, mask)
        _draw_format_bits(modules, mask)
        score = _penalty(modules)
        if best_score is None or score < best_score:
            best_score = score
            best_modules = modules
    return best_modules


# --- PDF rendering ------------------------------------------------------------

def _pdf_escape(text):
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _asset_code_width(asset_code, font_size):
    units = sum(_HELVETICA_WIDTHS.get(ch, 556) for ch in asset_code)
    return units * font_size / 1000.0


def _label_page_content(asset_code, matrix):
    width = LABEL_WIDTH_PT
    height = LABEL_HEIGHT_PT
    module = SYMBOL_SIZE_PT / _TOTAL_MODULES
    symbol_left = (width - SYMBOL_SIZE_PT) / 2.0
    group_height = SYMBOL_SIZE_PT + ASSET_GAP_PT + ASSET_FONT_SIZE_PT
    symbol_top = (height - group_height) / 2.0
    modules_left = symbol_left + _QUIET_MODULES * module
    modules_top = symbol_top + _QUIET_MODULES * module

    parts = ["1 1 1 rg 0 0 %.4f %.4f re f" % (width, height)]
    parts.append("0 0 0 rg")
    for row, matrix_row in enumerate(matrix):
        col = 0
        while col < SIZE:
            if not matrix_row[col]:
                col += 1
                continue
            start = col
            while col < SIZE and matrix_row[col]:
                col += 1
            run = col - start
            x = modules_left + start * module
            y = height - modules_top - (row + 1) * module
            parts.append("%.4f %.4f %.4f %.4f re" % (x, y, run * module, module))
    parts.append("f")

    text_width = _asset_code_width(asset_code, ASSET_FONT_SIZE_PT)
    text_x = (width - text_width) / 2.0
    cap_height = ASSET_FONT_SIZE_PT * 0.718
    text_top = symbol_top + SYMBOL_SIZE_PT + ASSET_GAP_PT
    baseline_y = height - (text_top + cap_height)
    parts.append(
        "BT /F1 %.1f Tf 1 0 0 1 %.4f %.4f Tm (%s) Tj ET"
        % (ASSET_FONT_SIZE_PT, text_x, baseline_y, _pdf_escape(asset_code))
    )
    return "\n".join(parts).encode("ascii")


def build_labels_pdf(labels):
    """Build a multi-page vector PDF from ``(qr_value, asset_code)`` pairs."""
    if not labels:
        raise ValueError("At least one label is required.")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        None,  # pages object placed after kids are known
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    page_numbers = []
    for qr_value, asset_code in labels:
        payload = codec.format_qr_payload(qr_value)
        if not codec.ASSET_CODE_RE.fullmatch(asset_code or ""):
            raise ValueError("Invalid asset code.")
        matrix = encode_qr_matrix(payload)
        content = _label_page_content(asset_code, matrix)
        content_num = len(objects) + 1
        objects.append(
            b"<< /Length " + str(len(content)).encode("ascii") + b" >>\nstream\n"
            + content + b"\nendstream"
        )
        page_num = len(objects) + 1
        objects.append(
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.4f %.4f] "
                "/Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>"
                % (LABEL_WIDTH_PT, LABEL_HEIGHT_PT, content_num)
            ).encode("ascii")
        )
        page_numbers.append(page_num)
    kids = " ".join(f"{number} 0 R" for number in page_numbers)
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_numbers)} >>".encode("ascii")

    stream = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(len(stream))
        stream.extend(f"{number} 0 obj\n".encode("ascii"))
        stream.extend(body)
        stream.extend(b"\nendobj\n")
    xref_offset = len(stream)
    stream.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    stream.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        stream.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    stream.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(stream)


def build_label_pdf(qr_value, asset_code):
    return build_labels_pdf([(qr_value, asset_code)])


def generate_label_pdf(actor, equipment_id):
    from apps.inventory import services
    services._require_capability(actor, "GENERATE_LABEL")
    from apps.inventory.models import Equipment
    equipment = Equipment.objects.select_related("category").filter(pk=equipment_id).first()
    if equipment is None:
        raise ApiError(code="NOT_FOUND", message="Resource was not found.", status_code=404)
    if equipment.state == "ARCHIVED":
        raise ApiError(code="ITEM_ARCHIVED", message="Item is archived.", status_code=409)
    active = list(EquipmentIdentifier.objects.filter(
        equipment=equipment, status="ACTIVE"))
    by_type = {identifier.identifier_type: identifier for identifier in active}
    qr = by_type.get(IDENTIFIER_QR)
    asset = by_type.get(IDENTIFIER_ASSET_CODE)
    if qr is None or asset is None:
        raise ApiError(
            code="IDENTIFIER_STATE_INVALID",
            message="Label generation requires an active QR identifier and asset code.",
            status_code=409,
        )
    pdf = build_label_pdf(qr.value, asset.value)
    return {
        "pdf": pdf,
        "filename": f"{asset.value}.pdf",
        "equipment": equipment,
        "qr_value": qr.value,
        "asset_code": asset.value,
        "payload": codec.format_qr_payload(qr.value),
    }


def generate_labels_batch_pdf(actor, equipment_ids):
    from apps.inventory import services
    services._require_capability(actor, "GENERATE_LABEL")
    from apps.inventory.models import Equipment
    ids = list(dict.fromkeys(int(item) for item in equipment_ids))
    if not ids:
        raise ApiError(
            code="VALIDATION_ERROR", message="Request validation failed.",
            details=[{"field": "equipment_ids", "code": "REQUIRED",
                      "message": "Select at least one item."}],
            status_code=400,
        )
    labels = []
    for equipment_id in ids:
        label = generate_label_pdf(actor, equipment_id)
        labels.append((label["qr_value"], label["asset_code"]))
    return {"pdf": build_labels_pdf(labels), "count": len(labels),
            "filename": "equipment-labels.pdf"}
