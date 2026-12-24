from django.test import SimpleTestCase

from apps.inventory import codec
from apps.inventory.constants import IDENTIFIER_ASSET_CODE, IDENTIFIER_QR


class QrCodecTests(SimpleTestCase):
    QR_VALUE = "9F1C2A7B4E8D4A6F9B3C1D2E5F7A8B9C"

    def test_exact_payload_format_and_length(self):
        payload = codec.format_qr_payload(self.QR_VALUE)
        self.assertEqual(payload, f"BORROW:ITEM:{self.QR_VALUE}")
        self.assertEqual(len(payload), 44)
        self.assertTrue(payload.isascii())
        self.assertEqual(codec.parse_qr_payload(payload), self.QR_VALUE)

    def test_invalid_qr_payloads_are_rejected_without_repair(self):
        bad_payloads = [
            "",
            f"BORROW:ITEM:{self.QR_VALUE.lower()}",
            f"borrow:item:{self.QR_VALUE}",
            f"BORROW:ITEM:{self.QR_VALUE[:31]}",
            f"BORROW:ITEM:{self.QR_VALUE}0",
            f"BORROW:ITEM:{self.QR_VALUE[:8]}-{self.QR_VALUE[8:]}",
            f"BORROW:ITEM:{self.QR_VALUE}\n",
            f" BORROW:ITEM:{self.QR_VALUE}",
            f"https://example.edu/items/{self.QR_VALUE}",
            '{"qr": "' + self.QR_VALUE + '"}',
            f"BORROW:ITEM:{self.QR_VALUE[:-1]}G",
            None,
            123,
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(codec.CodeFormatError):
                    codec.parse_qr_payload(payload)

    def test_qr_value_must_be_32_uppercase_hex_characters(self):
        for value in [
            self.QR_VALUE.lower(),
            self.QR_VALUE + "0",
            self.QR_VALUE[:-1],
            self.QR_VALUE[:8] + "-" + self.QR_VALUE[8:],
            "G" * 32,
            "",
            None,
        ]:
            with self.subTest(value=value):
                with self.assertRaises(codec.CodeFormatError):
                    codec.format_qr_payload(value)

    def test_asset_code_format_normalization_and_sequence(self):
        self.assertEqual(codec.format_asset_code(1), "ITEM-0001")
        self.assertEqual(codec.format_asset_code(17), "ITEM-0017")
        self.assertEqual(codec.format_asset_code(12345), "ITEM-12345")
        self.assertEqual(codec.normalize_asset_code("  item-0001 "), "ITEM-0001")
        for raw in ["ITEM-001", "ITEM-ABC1", "ITEM-0000x", "ITM-0001", "", None, "item-0001\n"]:
            with self.subTest(raw=raw):
                with self.assertRaises(codec.CodeFormatError):
                    codec.normalize_asset_code(raw)
        for sequence in [0, -1, None, "1", True]:
            with self.subTest(sequence=sequence):
                with self.assertRaises(codec.CodeFormatError):
                    codec.format_asset_code(sequence)

    def test_auto_detection_rules(self):
        self.assertEqual(
            codec.detect_code_type(f"BORROW:ITEM:{self.QR_VALUE}"),
            (IDENTIFIER_QR, f"BORROW:ITEM:{self.QR_VALUE}"),
        )
        self.assertEqual(
            codec.detect_code_type("  item-0001 "), (IDENTIFIER_ASSET_CODE, "ITEM-0001"))
        self.assertEqual(codec.detect_code_type("ITEM-12"), (IDENTIFIER_ASSET_CODE, "ITEM-12"))
        self.assertEqual(codec.detect_code_type("not-a-code"), ("UNKNOWN", None))
        self.assertEqual(codec.detect_code_type(f"borrow:item:{self.QR_VALUE}"), ("UNKNOWN", None))
        self.assertEqual(codec.detect_code_type(None), ("UNKNOWN", None))
