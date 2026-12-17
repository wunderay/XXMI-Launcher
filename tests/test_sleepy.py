import io
import unittest

from core.utils.sleepy import BinaryWriter, Sleepy

# Same key as the ZZMI GENERAL_DATA.bin settings manager
MAGIC = bytes([85, 110, 209, 150, 116, 209, 131, 206, 149, 110, 103, 105, 110, 208, 181, 46, 71, 208, 176,
               109, 101, 206, 159, 98, 106, 101, 209, 129, 116])


class SleepyTests(unittest.TestCase):
    def round_trip(self, content):
        stream = io.BytesIO()
        Sleepy().write_string(stream, content, MAGIC)
        stream.seek(0)
        return Sleepy().read_string(stream, MAGIC)

    def test_ascii_content_round_trips(self):
        content = '{"SystemSettingDataMap":{"3":{"Data":3}}}'
        self.assertEqual(self.round_trip(content), content)

    def test_non_ascii_content_is_written_in_full(self):
        content = '{"name":"Zhu Yuan 朱鸢","note":"café"}'
        self.assertEqual(self.round_trip(content), content)

    def test_non_ascii_content_reads_back_unchanged(self):
        content = '{"name":"Zhu Yuan 朱鸢","note":"café ✓"}'
        self.assertEqual(self.round_trip(content), content)

    def test_bytes_that_are_not_utf8_keep_the_per_byte_reading(self):
        # A file holding Latin-1 bytes (not valid UTF-8) reads exactly as before: one character per byte
        raw = 'café {"x":"ÿ"}'.encode('latin-1')
        stream = io.BytesIO()
        writer = BinaryWriter(stream)
        writer.emulate_sleepy_binary_formatter_header_write()
        encoded = bytearray(len(raw) * 2)
        evil, _ = Sleepy.create_evil(MAGIC)
        length = Sleepy.internal_write(MAGIC, len(raw), bytearray(raw), encoded, evil)
        writer.write_7_bit_encoded_int(length)
        writer.write(encoded[:length])
        writer.emulate_sleepy_binary_formatter_footer_write()
        stream.seek(0)
        self.assertEqual(Sleepy().read_string(stream, MAGIC), raw.decode('latin-1'))


if __name__ == '__main__':
    unittest.main()
