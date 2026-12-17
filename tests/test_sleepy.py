import io
import unittest

from core.utils.sleepy import Sleepy

# Same key as the ZZMI GENERAL_DATA.bin settings manager
MAGIC = bytes([85, 110, 209, 150, 116, 209, 131, 206, 149, 110, 103, 105, 110, 208, 181, 46, 71, 208, 176,
               109, 101, 206, 159, 98, 106, 101, 209, 129, 116])


class SleepyTests(unittest.TestCase):
    def round_trip(self, content):
        stream = io.BytesIO()
        Sleepy().write_string(stream, content, MAGIC)
        stream.seek(0)
        # The reader maps each stored byte to one character
        return Sleepy().read_string(stream, MAGIC).encode('latin-1')

    def test_ascii_content_round_trips(self):
        content = '{"SystemSettingDataMap":{"3":{"Data":3}}}'
        self.assertEqual(self.round_trip(content), content.encode('utf-8'))

    def test_non_ascii_content_is_written_in_full(self):
        content = '{"name":"Zhu Yuan 朱鸢","note":"café"}'
        self.assertEqual(self.round_trip(content), content.encode('utf-8'))


if __name__ == '__main__':
    unittest.main()
