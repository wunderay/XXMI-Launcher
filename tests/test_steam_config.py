import copy
import sys
import types
import unittest
from unittest import mock

# The vdf package is only needed for file I/O, which these tests replace
with mock.patch.dict(sys.modules, {'vdf': sys.modules.get('vdf') or types.ModuleType('vdf')}):
    from core.platforms.steam.steam_config import SteamConfig


class MemoryVdf:
    def __init__(self, data):
        self.data = data
        self.saves = 0

    def load(self):
        return copy.deepcopy(self.data)

    def save(self, data):
        self.data = copy.deepcopy(data)
        self.saves += 1


def local_config(app):
    return {'UserLocalConfigStore': {'Software': {'Valve': {'Steam': {'apps': {'4162040': app}}}}}}


class SteamConfigTests(unittest.TestCase):
    def test_set_updates_existing_key_whatever_its_capitalization(self):
        store = MemoryVdf(local_config({'launchoptions': '-old', 'LastPlayed': '1'}))
        config = SteamConfig(store)

        self.assertEqual(config.set_launch_options('4162040', '-new'), '-old')

        app = store.data['UserLocalConfigStore']['Software']['Valve']['Steam']['apps']['4162040']
        self.assertEqual(app, {'launchoptions': '-new', 'LastPlayed': '1'})
        self.assertEqual(config.get_launch_options('4162040'), '-new')

    def test_set_adds_key_when_missing(self):
        store = MemoryVdf(local_config({'LastPlayed': '1'}))
        config = SteamConfig(store)

        self.assertIsNone(config.set_launch_options('4162040', '-new'))
        self.assertEqual(config.get_launch_options('4162040'), '-new')
        app = store.data['UserLocalConfigStore']['Software']['Valve']['Steam']['apps']['4162040']
        self.assertEqual(app, {'LastPlayed': '1', 'LaunchOptions': '-new'})


if __name__ == '__main__':
    unittest.main()
