"""Label PDF and saved-image QR verification tests.

QR verification renders the generated label PDF to a 300 DPI PNG on disk and decodes that
saved image with the system zbar library. This substitutes for physical label printing and
camera scanning while still exercising the vector PDF output end to end.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

from django.test import SimpleTestCase, TestCase

from apps.accounts.models import Account
from apps.inventory import codec, labels, services
from apps.inventory.constants import IDENTIFIER_ASSET_CODE, IDENTIFIER_QR
from apps.inventory.models import EquipmentIdentifier

PASSWORD = "valid-password-123"
ZBAR_QRCODE = 64
ZBAR_CFG_ENABLE = 0
_REQUIRED_TOOLS_PRESENT = bool(shutil.which("pdftoppm")) and bool(
    ctypes.util.find_library("zbar")
)


def _load_png_gray(path):
    """Decode a non-interlaced 8-bit gray/RGB/RGBA PNG to 8-bit grayscale."""
    raw_png = Path(path).read_bytes()
    if raw_png[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Not a PNG file.")
    position = 8
    idat = b""
    width = height = color_type = 0
    while position < len(raw_png):
        length = struct.unpack(">I", raw_png[position:position + 4])[0]
        chunk_type = raw_png[position + 4:position + 8]
        data = raw_png[position + 8:position + 8 + length]
        position += 12 + length
        if chunk_type == b"IHDR":
            width, height, bit_depth, color_type, _, _, interlace = struct.unpack(
                ">IIBBBBB", data)
            if bit_depth != 8 or interlace != 0 or color_type not in (0, 2, 6):
                raise ValueError("Unsupported PNG format.")
        elif chunk_type == b"IDAT":
            idat += data
        elif chunk_type == b"IEND":
            break
    channels = {0: 1, 2: 3, 6: 4}[color_type]
    stride = width * channels
    raw = zlib.decompress(idat)
    pixels = bytearray(height * stride)
    previous = bytearray(stride)
    offset = 0
    for row_index in range(height):
        filter_type = raw[offset]
        offset += 1
        row = bytearray(raw[offset:offset + stride])
        offset += stride
        if filter_type == 1:
            for i in range(channels, stride):
                row[i] = (row[i] + row[i - channels]) & 0xFF
        elif filter_type == 2:
            for i in range(stride):
                row[i] = (row[i] + previous[i]) & 0xFF
        elif filter_type == 3:
            for i in range(stride):
                left = row[i - channels] if i >= channels else 0
                row[i] = (row[i] + ((left + previous[i]) >> 1)) & 0xFF
        elif filter_type == 4:
            for i in range(stride):
                left = row[i - channels] if i >= channels else 0
                up = previous[i]
                upper_left = previous[i - channels] if i >= channels else 0
                pa = abs(up - upper_left)
                pb = abs(left - upper_left)
                pc = abs(left + up - 2 * upper_left)
                if pa <= pb and pa <= pc:
                    predictor = left
                elif pb <= pc:
                    predictor = up
                else:
                    predictor = upper_left
                row[i] = (row[i] + predictor) & 0xFF
        pixels[row_index * stride:(row_index + 1) * stride] = row
        previous = row
    if channels == 1:
        return width, height, bytes(pixels)
    gray = bytearray(width * height)
    for index in range(width * height):
        red, green, blue = pixels[index * 3:index * 3 + 3] if channels == 3 else (
            pixels[index * 4], pixels[index * 4 + 1], pixels[index * 4 + 2])
        gray[index] = (299 * red + 587 * green + 114 * blue + 500) // 1000
    return width, height, bytes(gray)


def _load_pgm_gray(path):
    """Load a binary P5 grayscale PGM image."""
    data = Path(path).read_bytes()
    tokens = []
    position = 0
    while len(tokens) < 4:
        while position < len(data) and data[position] in b" \t\r\n":
            position += 1
        if data[position:position + 1] == b"#":
            position = data.index(b"\n", position) + 1
            continue
        start = position
        while position < len(data) and data[position] not in b" \t\r\n":
            position += 1
        tokens.append(data[start:position])
    if tokens[0] != b"P5" or int(tokens[3]) != 255:
        raise ValueError("Unsupported PGM format.")
    width = int(tokens[1])
    height = int(tokens[2])
    while data[position:position + 1] in b" \t\r\n":
        position += 1
    pixels = data[position:position + width * height]
    if len(pixels) != width * height:
        raise ValueError("Truncated PGM image.")
    return width, height, pixels


def _decode_qr_from_gray(width, height, gray):
    library_path = ctypes.util.find_library("zbar")
    if library_path is None:
        raise RuntimeError("zbar shared library is not available.")
    zbar = ctypes.CDLL(library_path)
    zbar.zbar_image_scanner_create.restype = ctypes.c_void_p
    zbar.zbar_image_scanner_destroy.argtypes = [ctypes.c_void_p]
    zbar.zbar_image_scanner_set_config.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    zbar.zbar_image_scanner_get_results.argtypes = [ctypes.c_void_p]
    zbar.zbar_image_scanner_get_results.restype = ctypes.c_void_p
    zbar.zbar_scan_image.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    zbar.zbar_scan_image.restype = ctypes.c_int
    zbar.zbar_image_create.restype = ctypes.c_void_p
    zbar.zbar_image_destroy.argtypes = [ctypes.c_void_p]
    zbar.zbar_image_set_format.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    zbar.zbar_image_set_size.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
    zbar.zbar_image_set_data.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p]
    zbar.zbar_symbol_set_first_symbol.argtypes = [ctypes.c_void_p]
    zbar.zbar_symbol_set_first_symbol.restype = ctypes.c_void_p
    zbar.zbar_symbol_get_data.argtypes = [ctypes.c_void_p]
    zbar.zbar_symbol_get_data.restype = ctypes.c_char_p
    zbar.zbar_symbol_get_data_length.argtypes = [ctypes.c_void_p]
    zbar.zbar_symbol_get_data_length.restype = ctypes.c_uint
    zbar.zbar_symbol_get_type.argtypes = [ctypes.c_void_p]
    zbar.zbar_symbol_get_type.restype = ctypes.c_int

    scanner = zbar.zbar_image_scanner_create()
    image = None
    try:
        if not scanner:
            raise RuntimeError("Could not create zbar scanner.")
        zbar.zbar_image_scanner_set_config(scanner, ZBAR_QRCODE, ZBAR_CFG_ENABLE, 1)
        image = zbar.zbar_image_create()
        if not image:
            raise RuntimeError("Could not create zbar image.")
        y800_format = (
            ord("Y") | (ord("8") << 8) | (ord("0") << 16) | (ord("0") << 24))
        zbar.zbar_image_set_format(image, y800_format)
        zbar.zbar_image_set_size(image, width, height)
        buffer = ctypes.create_string_buffer(gray, len(gray))
        zbar.zbar_image_set_data(image, buffer, len(gray), None)
        count = zbar.zbar_scan_image(scanner, image)
        if count <= 0:
            return None
        results = zbar.zbar_image_scanner_get_results(scanner)
        symbol = zbar.zbar_symbol_set_first_symbol(results)
        if not symbol or zbar.zbar_symbol_get_type(symbol) != ZBAR_QRCODE:
            return None
        length = zbar.zbar_symbol_get_data_length(symbol)
        return ctypes.string_at(zbar.zbar_symbol_get_data(symbol), length).decode("ascii")
    finally:
        if image:
            zbar.zbar_image_destroy(image)
        if scanner:
            zbar.zbar_image_scanner_destroy(scanner)


def _render_saved_png(pdf_path, image_prefix, *, page=1):
    command = [
        "pdftoppm", "-png", "-r", "300", "-f", str(page), "-l", str(page),
        "-singlefile", str(pdf_path), str(image_prefix),
    ]
    subprocess.run(command, check=True, capture_output=True)
    image_path = Path(f"{image_prefix}.png")
    if not image_path.is_file() or image_path.stat().st_size == 0:
        raise RuntimeError("pdftoppm did not produce a saved image.")
    return image_path


@unittest.skipUnless(
    _REQUIRED_TOOLS_PRESENT, "pdftoppm and libzbar are required for saved-image QR tests.")
class SavedLabelImageTests(TestCase):
    def setUp(self):
        self.admin = Account.objects.create_superuser(
            username="admin", full_name="Admin One", password=PASSWORD)
        self.category = services.create_category(self.admin, name="Cameras")
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)

    def register(self, name="Canon EOS 700D"):
        return services.register_equipment(
            self.admin,
            name=name,
            category_id=self.category.id,
            initial_condition_code="GOOD",
            description="DSLR body",
        )

    def active_identifiers(self, equipment):
        return {
            identifier.identifier_type: identifier
            for identifier in EquipmentIdentifier.objects.filter(
                equipment=equipment, status="ACTIVE")
        }

    def test_single_label_saved_image_decodes_to_exact_payload_and_resolves(self):
        equipment = self.register()
        active = self.active_identifiers(equipment)
        label = labels.generate_label_pdf(self.admin, equipment.id)
        expected_payload = codec.format_qr_payload(active[IDENTIFIER_QR].value)

        pdf_path = Path(self.tempdir.name) / f"{label['asset_code']}.pdf"
        pdf_path.write_bytes(label["pdf"])
        image_path = _render_saved_png(pdf_path, pdf_path.with_suffix(""))
        width, height, gray = _load_png_gray(image_path)
        decoded = _decode_qr_from_gray(width, height, gray)

        self.assertEqual(decoded, expected_payload)
        self.assertEqual(label["payload"], expected_payload)
        self.assertEqual(len(decoded.encode("ascii")), 44)
        self.assertAlmostEqual(width / 300 * 25.4, 50.0, places=0)
        self.assertAlmostEqual(height / 300 * 25.4, 40.0, places=0)

        qr_result = services.resolve_code(decoded, IDENTIFIER_QR)
        manual_result = services.resolve_code(label["asset_code"], IDENTIFIER_ASSET_CODE)
        self.assertEqual(qr_result["classification"], "VALID")
        self.assertEqual(manual_result["classification"], "VALID")
        self.assertEqual(qr_result["equipment"].id, equipment.id)
        self.assertEqual(manual_result["equipment"].id, equipment.id)

    def test_batch_label_pages_each_decode_from_saved_images(self):
        first = self.register("Canon EOS 700D")
        second = self.register("Nikon D5600")
        batch = labels.generate_labels_batch_pdf(self.admin, [first.id, second.id])
        self.assertEqual(batch["count"], 2)
        pdf_path = Path(self.tempdir.name) / "batch.pdf"
        pdf_path.write_bytes(batch["pdf"])

        decoded_payloads = []
        for page in (1, 2):
            image_path = _render_saved_png(
                pdf_path, Path(self.tempdir.name) / f"label-page-{page}", page=page)
            width, height, gray = _load_png_gray(image_path)
            decoded = _decode_qr_from_gray(width, height, gray)
            self.assertIsNotNone(decoded)
            self.assertEqual(
                services.resolve_code(decoded, IDENTIFIER_QR)["classification"], "VALID")
            decoded_payloads.append(decoded)

        expected_payloads = [
            codec.format_qr_payload(self.active_identifiers(item)[IDENTIFIER_QR].value)
            for item in (first, second)
        ]
        self.assertEqual(decoded_payloads, expected_payloads)
        self.assertNotEqual(decoded_payloads[0], decoded_payloads[1])

    def test_damaged_saved_image_fails_qr_but_asset_code_fallback_resolves(self):
        equipment = self.register()
        label = labels.generate_label_pdf(self.admin, equipment.id)
        pdf_path = Path(self.tempdir.name) / "damaged-source.pdf"
        pdf_path.write_bytes(label["pdf"])
        image_path = _render_saved_png(pdf_path, pdf_path.with_suffix(""))
        width, height, gray = _load_png_gray(image_path)

        # Blank out the upper QR symbol region while leaving the printed asset code visible.
        damaged = bytearray(gray)
        symbol_bottom = int(height * 0.75)
        for index in range(symbol_bottom * width):
            damaged[index] = 255
        damaged_path = Path(self.tempdir.name) / "damaged-label.pgm"
        damaged_path.write_bytes(
            f"P5\n{width} {height}\n255\n".encode("ascii") + bytes(damaged))

        damaged_width, damaged_height, damaged_gray = _load_pgm_gray(damaged_path)
        self.assertIsNone(
            _decode_qr_from_gray(damaged_width, damaged_height, damaged_gray))
        manual_result = services.resolve_code(label["asset_code"], IDENTIFIER_ASSET_CODE)
        self.assertEqual(manual_result["classification"], "VALID")
        self.assertEqual(manual_result["equipment"].id, equipment.id)


class LabelPdfProfileTests(SimpleTestCase):
    QR_VALUE = "9F1C2A7B4E8D4A6F9B3C1D2E5F7A8B9C"

    def test_label_pdf_page_size_font_and_asset_code(self):
        pdf = labels.build_label_pdf(self.QR_VALUE, "ITEM-0001")
        self.assertTrue(pdf.startswith(b"%PDF-1.4"))
        self.assertIn(b"/MediaBox [0 0 141.7323 113.3858]", pdf)
        self.assertEqual(pdf.count(b"/Type /Page "), 1)
        self.assertIn(b"/BaseFont /Helvetica", pdf)
        self.assertIn(b"/F1 9.0 Tf", pdf)
        self.assertIn(b"(ITEM-0001) Tj", pdf)
        self.assertNotIn(b"department", pdf.lower())

    def test_label_pdf_rejects_invalid_inputs(self):
        with self.assertRaises(ValueError):
            labels.build_labels_pdf([])
        with self.assertRaises(ValueError):
            labels.build_label_pdf(self.QR_VALUE, "ITEM-ABC")
        with self.assertRaises(ValueError):
            labels.build_label_pdf("not-a-qr-value", "ITEM-0001")
