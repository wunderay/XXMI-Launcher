import sys
import types
import unittest
from unittest import mock

from core.utils import system_info


def fake_wmi(cpu_name='CPU', error=None):
    def connect():
        if error is not None:
            raise error
        os_info = types.SimpleNamespace(Name='Windows 11|C:\\WINDOWS|\\Device\\Harddisk0', Version='10.0',
                                        FreePhysicalMemory='1048576', TotalVisibleMemorySize='2097152')
        return types.SimpleNamespace(
            Win32_OperatingSystem=lambda: [os_info],
            Win32_Processor=lambda: [types.SimpleNamespace(Name=cpu_name)],
            Win32_VideoController=lambda: [types.SimpleNamespace(Name='GPU')],
            Win32_ComputerSystem=lambda: [types.SimpleNamespace(model='Board')],
        )
    return types.SimpleNamespace(WMI=connect)


class SystemInfoLogTests(unittest.TestCase):
    def logged(self, wmi_module):
        # Run the collector in this process instead of a child process
        with mock.patch.dict(sys.modules, {'wmi': wmi_module}), \
                mock.patch.object(system_info.SystemInfoProcess, 'start', lambda self: self.run()), \
                mock.patch.object(system_info.SystemInfoProcess, 'join', lambda self: None), \
                self.assertLogs(level='INFO') as logs:
            system_info.log_system_info()
        return logs

    def test_non_ascii_report_is_logged_without_padding(self):
        logs = self.logged(fake_wmi(cpu_name='Intel® Core™ i7 Prozessor ①'))
        self.assertEqual(len(logs.records), 1)
        message = logs.records[0].getMessage()
        self.assertIn('Intel® Core™ i7 Prozessor ①', message)
        self.assertNotIn('\0', message)
        self.assertTrue(message.endswith("'MB': 'Board'}"))

    def test_long_wmi_error_is_logged_truncated(self):
        logs = self.logged(fake_wmi(error=RuntimeError('COM error ' + 'é' * 400)))
        self.assertEqual([record.levelname for record in logs.records], ['INFO'])
        message = logs.records[0].getMessage()
        self.assertTrue(message.startswith('System: WMI initialization failed'))
        self.assertNotIn('\0', message)
        self.assertLessEqual(len(message.encode('utf-8')), len('System: ') + 512)


if __name__ == '__main__':
    unittest.main()
