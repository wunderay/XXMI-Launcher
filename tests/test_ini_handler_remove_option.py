import unittest

from core.utils.ini_handler import IniHandler, IniHandlerSettings

ENGINE_SETTINGS = IniHandlerSettings(option_value_spacing=False, inline_comments=True,
                                     add_section_spacing=True, right_split=True)


class IniHandlerRemoveOptionTests(unittest.TestCase):
    def test_remove_option_matches_names_case_insensitively(self):
        # Option lookup and assignment ignore case (as Unreal and 3DMigoto do), so removal must too:
        # otherwise a differently cased UserEngine.ini override survives the cleanup
        ini = IniHandler(ENGINE_SETTINGS, '[ConsoleVariables]\nr.kuro.skeletalmesh.distancelodbasefov=30\nr.Other=1\n')
        ini.remove_option('r.Kuro.SkeletalMesh.DistanceLODBaseFOV')
        self.assertTrue(ini.is_modified())
        self.assertEqual(ini.get_option_values('r.Kuro.SkeletalMesh.DistanceLODBaseFOV'), {})
        self.assertEqual(ini.get_option_values('r.Other'), {'ConsoleVariables': {0: '1'}})

    def test_duplicate_cleanup_keeps_only_the_wanted_value(self):
        ini = IniHandler(ENGINE_SETTINGS, '[ConsoleVariables]\nR.Foo=30\nr.foo=45\nr.Foo=60\n')
        self.assertEqual(len(ini.get_option_values('r.Foo', section_name='ConsoleVariables')['ConsoleVariables']), 3)
        ini.remove_option('r.Foo', section_name='ConsoleVariables', option_value=60, not_equal=True)
        ini.set_option('ConsoleVariables', 'r.Foo', 60)
        self.assertEqual(list(ini.get_option_values('r.Foo')['ConsoleVariables'].values()), ['60'])

    def test_remove_option_with_value_ignores_name_case(self):
        ini = IniHandler(ENGINE_SETTINGS, '[Input]\nToggle_Input=1\ntoggle_input=2\n')
        ini.remove_option('toggle_input', section_name='Input', option_value=1)
        self.assertEqual(list(ini.get_option_values('toggle_input')['Input'].values()), ['2'])

    def test_exact_case_removal_still_works(self):
        ini = IniHandler(ENGINE_SETTINGS, '[ConsoleVariables]\nr.Foo=1\n')
        ini.remove_option('r.Foo')
        self.assertEqual(ini.to_string().strip(), '[ConsoleVariables]')


if __name__ == '__main__':
    unittest.main()
