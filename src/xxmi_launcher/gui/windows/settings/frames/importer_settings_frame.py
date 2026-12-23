import subprocess
import webbrowser
import re
import psutil

from dataclasses import dataclass
from pathlib import Path
from customtkinter import filedialog
from urllib.parse import urlparse
from tkinter import TclError

import core.event_manager as Events
import core.config_manager as Config
import core.path_manager as Paths
import gui.vars as Vars
from core.game_launcher import Launcher

from core.locale_manager import L, Locale

from core.config.enums import InjectMode, InputDisableMode, LogLevel
from core.packages.migoto_package import MigotoFork
from core.prepared_loading import MODES, REFRESH_KEYS, LIMITS, STATUS_FILE, BACKGROUND_RELOAD, PreparationCapability, validate_limit, read_preparation_status

from gui.windows.settings.settings_content_frame import SettingsContentFrame, SettingsSection, SettingsOption, OptionWidget, Condition


class ModelImporterSettingsFrame(SettingsContentFrame):
    def __init__(self, master):
        self._preparation_capability = self.get_preparation_capability()
        self._preparation_status = self.get_preparation_status(self._preparation_capability)
        if Vars.Active.Migoto.preparation_mode.get() not in MODES:
            Vars.Active.Migoto.preparation_mode.set('off')
        if Vars.Active.Migoto.preparation_refresh_key.get() not in REFRESH_KEYS:
            Vars.Active.Migoto.preparation_refresh_key.set('')
        super().__init__(
            master,
            sections=(

                SettingsSection(
                    label_text=L("importer_settings_startup_section_label", "Startup"),
                    options=(

                        SettingsOption(
                            label_text=L("importer_settings_importer_folder_label_dynamic", "{importer} Folder").format(importer=Config.Launcher.active_importer),
                            widget=OptionWidget.INPUT_STR,
                            value_variable="Vars.Active.Importer.importer_folder",
                            input_button_text=L("settings_browse_path_button", "Browse..."),
                            input_button_command=self.change_importer_folder,
                            tooltip=L("importer_settings_importer_folder_entry_tooltip", """
                                Path to folder containing **Mods** folder, **d3dx.ini** and other **{importer}** resources.
                    
                                * **Absolute**: Set any arbitrary folder, e.g. `C:/Games/{importer}/`.
                                * **Relative**: Set any folder **inside** the Launcher folder, i.e. `{importer}/` (default).
                            """).format(importer=Config.Launcher.active_importer),
                        ),

                        SettingsOption(
                            label_text=L("importer_settings_inject_mode_label", "XXMI DLL Injection Mode"),
                            widget=OptionWidget.DROPDOWN,
                            value_variable="Vars.Active.Importer.xxmi_dll_inject_mode",
                            dropdown_values={
                                mode: mode.value.relocalize() for mode in Config.Active.Importer.supported_inject_modes
                            },
                            tooltip=L("advanced_settings_custom_launch_inject_mode_option_menu_tooltip", """
                                Defines the way of **XXMI DLL** injection into the game process.
                                
                                * **{general_settings_inject_mode_direct}:** Use `WriteProcessMemory`, more reliable but requires direct memory access.
                                * **{general_settings_inject_mode_hook}:** Use `SetWindowsHookEx`, less reliable, but potentially less prominent for anti-cheats.
                                * **{general_settings_inject_mode_skip}:** Skip **XXMI DLL** injection.
                            """) if InjectMode.HOOK in Config.Active.Importer.supported_inject_modes else L(
                                "importer_settings_zzmi_inject_mode_tooltip", """
                                **{general_settings_inject_mode_direct}** loads the XXMI DLL into the selected game process.
                                It needs permission to access that process.

                                **{general_settings_inject_mode_skip}** leaves the DLL out unless you list it in Extra Libraries.

                                ZZMI converts older **{general_settings_inject_mode_hook}** settings to **{general_settings_inject_mode_direct}**
                                because a desktop-wide hook can crash Windows Explorer and other applications.
                            """),
                        ),

                        SettingsOption(
                            label_text=L("importer_settings_manage_config_label", "Manage XXMI DLL Config"),
                            widget=OptionWidget.CHECKBOX,
                            value_variable="Vars.Active.Migoto.manage_xxmi_dll_config",
                            tooltip=L("importer_settings_manage_config_checkbox_tooltip", """
                                * **Enabled:** Write settings configured in this tab to `d3dx.ini` on game launch.
                                * **Disabled:** Do not modify `d3dx.ini` on game launch.
                            """),
                        ),

                        SettingsOption(
                            label_text=L("importer_settings_ini_protection_label", "Configure XXMI DLL for {importer}").format(
                                importer=Config.Launcher.active_importer,
                            ),
                            widget=OptionWidget.CHECKBOX,
                            value_variable="Vars.Active.Migoto.enforce_rendering",
                            tooltip=L("importer_settings_enforce_rendering_checkbox_tooltip", """
                                * **Enabled:** Ensure **{importer}**-compatible `d3dx.ini` settings.
                                * **Disabled:** Required settings will not be applied to `d3dx.ini`.
                            """).format(
                                importer=Config.Launcher.active_importer,
                                texture_hash=0 if Config.Launcher.active_importer != "WWMI" else 1,
                                track_texture_updates=0 if Config.Launcher.active_importer != "WWMI" else 1
                            ),
                            visible_if=Condition(
                                variables=("Vars.Active.Migoto.manage_xxmi_dll_config",),
                                predicate=self.manage_xxmi_dll_config,
                            ),
                        ),

                        SettingsOption(
                            label_text=L("general_settings_xxmi_delay_label", "XXMI DLL Initialization Delay"),
                            widget=OptionWidget.INPUT_INT,
                            value_variable="Vars.Active.Importer.xxmi_dll_init_delay",
                            tooltip=self.get_option_availability_warning(MigotoFork.XXMI, None)+L("general_settings_xxmi_delay_entry_tooltip_base", """
                                Delay in milliseconds for how long injected XXMI DLL (3dmigoto) must wait before initialization.
                                {tooltip_footer}
                            """).format(
                                tooltip_footer=({
                                    "WWMI": L("general_settings_xxmi_delay_entry_tooltip_footer_wwmi", """
                                        <font color="red">⚠ Wuthering Waves crashes on launch with wrong delay! ⚠</font>
                                        <font color="#8B8000">⚠ If default value fails, try to increase or decrease it until WuWa stops crashing. ⚠</font>
                                        ## Known values for Wuthering Waves 2.4:
                                        - **500**: Default, works for most users.
                                        - **150**: Minimal known value to work along with ReShade.
                                        - **50**: Minimal known value to work.
                                        - **1000+**: Some users need really huge delays.
                                    """),
                                }.get(
                                    Config.Launcher.active_importer,
                                    L("general_settings_xxmi_delay_entry_tooltip_footer_general", """
                                        If game crashes with no mods, try to increase it. Start with steps of 50 and increase them as you go.
                                    """),
                                ) + '\n\n<font color="#666666">d3dx.ini › [System] › dll_initialization_delay</font>'),
                            ),
                            visible_if=Condition(
                                variables=("Vars.Active.Migoto.manage_xxmi_dll_config",),
                                predicate=self.manage_xxmi_dll_config,
                            ),
                        ),

                    ),
                ),

                SettingsSection(
                    label_text=L('importer_settings_preparation_section', 'Experimental mod preparation'),
                    options=(
                        SettingsOption(
                            label_text=L('importer_settings_preparation_mode', 'Preparation mode'),
                            widget=OptionWidget.DROPDOWN,
                            value_variable='Vars.Active.Migoto.preparation_mode',
                            dropdown_values=MODES,
                            tooltip=lambda: self._preparation_capability.format_diagnostics(self._preparation_status) + '\n\n'
                                'Off disables preparation. Adaptive prepares observed assets. Prepared profile uses '
                                'the native prepared working set. Options require an authenticated compatible package. '
                                'Use the independent protocol v2 switches to opt into each rollout stage.',
                            value_validate_command=self.validate_preparation_mode,
                            enabled_if=Condition(variables=('Vars.Active.Migoto.manage_xxmi_dll_config',), predicate=self.can_prepare),
                        ),
                        *tuple(SettingsOption(
                            label_text=label,
                            widget=OptionWidget.CHECKBOX,
                            value_variable=f'Vars.Active.Migoto.preparation_{key}',
                            tooltip='Requires authenticated preparation protocol v2. Disabled by default; each rollout stage can be disabled independently.',
                            enabled_if=Condition(variables=('Vars.Active.Migoto.manage_xxmi_dll_config',),
                                predicate=lambda key=key: self.can_prepare_feature(key)),
                        ) for key, label in (
                            ('cpu_cache_enabled', 'Enable CPU cache'),
                            ('gpu_cache_enabled', 'Enable GPU prewarming'),
                            ('adaptive_learning', 'Learn observed asset usage'),
                            ('transactional_activation', 'Enable transactional refresh'),
                            ('general_fast_refresh', 'Enable general configuration refresh'),
                        )),
                        SettingsOption(
                            label_text='Full preparation rescan shortcut',
                            widget=OptionWidget.DROPDOWN,
                            value_variable='Vars.Active.Migoto.preparation_full_rescan_key',
                            dropdown_values=REFRESH_KEYS,
                            tooltip='Rebuilds the preparation plan from all declared assets. Must differ from the activation shortcut; F10 remains available.',
                            enabled_if=Condition(variables=('Vars.Active.Migoto.manage_xxmi_dll_config',),
                                predicate=lambda: self.can_prepare_feature('full_rescan_key')),
                        ),
                        *tuple(SettingsOption(
                            label_text=label,
                            widget=OptionWidget.INPUT_STR,
                            value_variable=f'Vars.Active.Migoto.preparation_{key}',
                            tooltip=tooltip,
                            enabled_if=Condition(variables=('Vars.Active.Migoto.manage_xxmi_dll_config',),
                                predicate=lambda key=key: self.can_prepare_feature(key)),
                        ) for key, label, tooltip in (
                            ('profile_name', 'Preparation profile name', 'Optional display label. Up to 128 plain characters.'),
                            ('profile_members', 'Preparation profile members', 'Exact Resource/CustomShader IDs separated by |. Empty selects all declared assets. Dependencies are validated by the native compiler.'),
                        )),
                        *tuple(SettingsOption(
                            label_text=label,
                            widget=OptionWidget.INPUT_INT,
                            value_variable=f'Vars.Active.Migoto.preparation_{key}',
                            tooltip=f'Allowed range: {LIMITS[key][0]}–{LIMITS[key][1]}. '
                                + ('Enabled caches require at least 16 MiB. ' if key in ('cpu_cache_mb', 'gpu_cache_mb') else '')
                                + ('Must not exceed the enabled CPU cache limit. ' if key == 'max_asset_mb' else '')
                                + ('Zero disables CPU and dependent GPU preparation.' if key == 'cpu_cache_mb'
                                   else 'Zero disables GPU preparation while keeping the CPU cache.' if key == 'gpu_cache_mb' else ''),
                            value_validate_command=lambda key=key: self.validate_preparation_limit(key),
                            enabled_if=Condition(variables=('Vars.Active.Migoto.manage_xxmi_dll_config',), predicate=self.can_prepare),
                        ) for key, label in (
                            ('cpu_cache_mb', 'CPU cache limit (MiB)'),
                            ('gpu_cache_mb', 'GPU cache limit (MiB)'),
                            ('disk_cache_mb', 'Derived disk cache limit (MiB; 0 disables)'),
                            ('max_asset_mb', 'Maximum asset size (MiB)'),
                            ('worker_threads', 'Preparation workers'),
                            ('max_pending_jobs', 'Maximum pending jobs'),
                            ('create_budget_ms', 'Creation budget (ms)'),
                            ('upload_budget_mb', 'Upload budget (MiB)'),
                        )),
                        SettingsOption(
                            label_text='Apply prepared filename refresh',
                            widget=OptionWidget.DROPDOWN,
                            value_variable='Vars.Active.Migoto.preparation_refresh_key',
                            dropdown_values=REFRESH_KEYS,
                            tooltip='Applies only a replacement already prepared when the shortcut is pressed. '
                                'Supports verified static vertex/index buffer filename edits. Unsupported edits keep '
                                'using F10. A pending preparation is not activated later by an earlier key press.',
                            enabled_if=Condition(variables=('Vars.Active.Migoto.manage_xxmi_dll_config',), predicate=self.can_prepare),
                        ),
                        SettingsOption(
                            label_text='Allow GPU creation during a loading window',
                            widget=OptionWidget.CHECKBOX,
                            value_variable='Vars.Active.Migoto.preparation_loading_window',
                            tooltip='Enable only during a known loading window. Disabled by default. '
                                'GPU cache memory and creation/upload budgets still apply.',
                            enabled_if=Condition(variables=('Vars.Active.Migoto.manage_xxmi_dll_config',), predicate=self.can_prepare),
                        ),
                        SettingsOption(
                            label_text=L('importer_settings_preparation_background_reload', 'Background F10 reload'),
                            widget=OptionWidget.CHECKBOX,
                            value_variable='Vars.Active.Migoto.preparation_background_reload',
                            tooltip=L('importer_settings_preparation_background_reload_tooltip',
                                'Experimental. F10 prepares the new configuration in the background and switches at a '
                                'frame boundary while the current mods stay active. Requires transactional and general '
                                'configuration refresh. Unsupported changes fall back to the normal F10 reload. '
                                'Disabled by default and only available when the authenticated library declares support.'),
                            enabled_if=Condition(variables=('Vars.Active.Migoto.manage_xxmi_dll_config',),
                                predicate=lambda: self.can_prepare_feature(BACKGROUND_RELOAD)),
                        ),
                        SettingsOption(
                            label_text='Fork XXMI DLL',
                            widget=OptionWidget.BUTTON,
                            value_variable='',
                            button_text='Install from ZIP...',
                            button_command=self.install_fork_build,
                            tooltip='Uses a prepared-loading DLL built by this fork. Only builds listed in this launcher version are accepted. It is deployed at the next game launch. Until you roll back, XXMI library updates pause and other games cannot launch through this launcher.',
                        ),
                        SettingsOption(
                            label_text='XXMI libraries recovery',
                            widget=OptionWidget.BUTTON,
                            value_variable='',
                            button_text='Status and rollback',
                            button_command=self.development_package_status,
                            tooltip='Installation and updates use the normal launcher package flow. Rollback restores the previous authenticated libraries and managed configuration after verifying the game is stopped.',
                        ),
                        SettingsOption(
                            label_text=f'Preparation snapshot: {self._preparation_status.label}',
                            widget=OptionWidget.BUTTON,
                            value_variable='',
                            button_text='Diagnostics',
                            button_command=self.show_preparation_diagnostics,
                            tooltip='Status is sampled when settings open. Diagnostics refreshes the native report. '
                                'Preparing and Ready are separate from mod enabled status.',
                        ),
                    ),
                ),

                SettingsSection(
                    label_text=L('zzmi_mod_download_section', 'Mod downloads'),
                    options=(SettingsOption(
                        label_text=L('zzmi_mod_download_label', 'Download folder'),
                        widget=OptionWidget.INPUT_STR,
                        value_variable='Vars.Importers.ZZMI.Importer.mod_download_folder',
                        input_button_text=L('settings_browse_path_button', 'Browse...'),
                        input_button_command=self.choose_mod_download_folder,
                        load_if=Condition(predicate=lambda: Config.Launcher.active_importer == 'ZZMI'),
                        tooltip=L('zzmi_mod_download_tooltip',
                            'Choose a folder for trusted ZZMI mod ZIPs. The launcher installs completed ZIPs '
                            'while open. Clear the field to stop watching.'),
                    ),),
                ),

                SettingsSection(
                    label_text=L('zzmi_performance_section', 'Performance recording'),
                    options=(SettingsOption(
                        label_text=L('zzmi_capture_frames_label', 'Record game frame times'),
                        widget=OptionWidget.CHECKBOX,
                        value_variable='Vars.Importers.ZZMI.Importer.capture_frame_times',
                        load_if=Condition(predicate=lambda: Config.Launcher.active_importer == 'ZZMI'),
                        tooltip=L('zzmi_capture_frames_tooltip',
                            'If a supported PresentMon is installed, automatically record frame times '
                            'for each ZZMI game session under the launcher’s Performance folder.'),
                    ),),
                ),

                SettingsSection(
                    label_text=L('zzmi_mod_hash_section', 'Mod hash updates'),
                    options=(SettingsOption(
                        label_text=L('zzmi_mod_hash_label', 'Update mod hashes after game patches'),
                        widget=OptionWidget.CHECKBOX,
                        value_variable='Vars.Importers.ZZMI.Importer.update_mod_hashes',
                        load_if=Condition(predicate=lambda: Config.Launcher.active_importer == 'ZZMI'),
                        tooltip=L('zzmi_mod_hash_tooltip',
                            'When the game is patched, rewrite changed hash values in installed mods from a reviewed '
                            'hash catalog. Runs in the background at launch, checks at most once a day and stops '
                            'checking once mods are up to date for the installed game version. Only hash lines change.'),
                    ),),
                ),

                SettingsSection(
                    label_text=L('mod_backup_section', 'Mod backups'),
                    options=(
                        SettingsOption(
                            label_text=L('mod_backup_label', 'Mods and saved settings'),
                            widget=OptionWidget.BUTTON,
                            value_variable='',
                            button_text=L('mod_backup_button', 'Back up...'),
                            button_command=lambda: Events.Fire(Events.Application.BackupModState()),
                            load_if=Condition(predicate=lambda: Config.Launcher.active_importer == 'ZZMI'),
                            tooltip=L('mod_backup_tooltip',
                                'Back up the entire launcher folder, including Mods, saved mod choices and '
                                'all contained games and settings. Save choices with F10 and close games first. '
                                'The launcher closes while the backup runs.'),
                        ),
                        SettingsOption(
                            label_text=L('mod_restore_label', 'Restore a saved setup'),
                            widget=OptionWidget.BUTTON,
                            value_variable='',
                            button_text=L('mod_restore_button', 'Restore...'),
                            button_command=lambda: Events.Fire(Events.Application.RestoreModState()),
                            load_if=Condition(predicate=lambda: Config.Launcher.active_importer == 'ZZMI'),
                            tooltip=L('mod_restore_tooltip',
                                'Restore a verified backup to its original launcher location. This replaces '
                                'the entire launcher folder and keeps the current folder for rollback. '
                                'Close all games first; the launcher closes while restoration runs.'),
                        ),
                    ),
                ),

                SettingsSection(
                    label_text=L("importer_settings_usability_section_label", "Usability"),
                    options=(

                        SettingsOption(
                            label_text=L("importer_settings_mute_warnings_checkbox", "Mute Warnings"),
                            widget=OptionWidget.CHECKBOX,
                            value_variable="Vars.Active.Migoto.mute_warnings",
                            tooltip=self.get_option_availability_warning(MigotoFork.XXMI, None)+L("importer_settings_mute_warnings_checkbox_tooltip", """
                                Enable display of mod error warnings and beeping sound.
                    
                                * **Enabled:** No error warnings or beeps whatsoever. Ignorance is bliss.
                                * **Disabled:** Mod error warnings and beeps on **F10** will haunt poor souls.
                            """) + '\n\n<font color="#666666">d3dx.ini › [Logging] › show_warnings</font>',
                            visible_if=Condition(
                                variables=("Vars.Active.Migoto.manage_xxmi_dll_config",),
                                predicate=self.manage_xxmi_dll_config,
                            ),
                        ),

                        SettingsOption(
                            label_text=L("importer_settings_clear_unknown_settings_checkbox", "Clear Unknown Mod Settings"),
                            widget=OptionWidget.CHECKBOX,
                            value_variable="Vars.Active.Migoto.clear_unknown_settings",
                            tooltip=self.get_option_availability_warning(MigotoFork.XXMI, "1.2.0")+L("importer_settings_clear_unknown_settings_tooltip", """
                                Controls clean-up of mod settings when the mods that defined them are no longer present.
                    
                                * **Enabled:** Clear unknown settings after **second** reload since mods removal.
                                * **Disabled:** Do not clear unknown settings, keep them in **d3dx_user.ini** forever.
                            """) + '\n\n<font color="#666666">d3dx.ini › [System] › clear_unknown_settings</font>',
                            enabled_if=Condition(
                                predicate=self.is_xxmi_dll,
                            ),
                            visible_if=Condition(
                                variables=("Vars.Active.Migoto.manage_xxmi_dll_config",),
                                predicate=self.manage_xxmi_dll_config,
                            ),
                        ),

                    ),
                ),

                SettingsSection(
                    label_text=L("launcher_settings_input_section_label", "Input"),
                    options=(

                        SettingsOption(
                            label_text=L("importer_settings_input_checkbox", "Enable By Default"),
                            widget=OptionWidget.CHECKBOX,
                            value_variable="Vars.Active.Migoto.input",
                            tooltip=self.get_option_availability_warning(MigotoFork.XXMI, "1.2.0")+L("importer_settings_input_checkbox_tooltip", """
                                Initial input state when game starts.
                    
                                * **Enabled:** All input is enabled.
                                * **Disabled:** Input is disabled according to **{importer_settings_input_disable_mode_label}**.
                            """) + '\n\n<font color="#666666">d3dx.ini › [Input] › input</font>',
                            enabled_if=Condition(
                                predicate=self.is_xxmi_dll,
                            ),
                            visible_if=Condition(
                                variables=("Vars.Active.Migoto.manage_xxmi_dll_config",),
                                predicate=self.manage_xxmi_dll_config,
                            ),
                        ),

                        SettingsOption(
                            label_text=L("importer_settings_input_disable_mode_label", "Input Disabling Mode"),
                            widget=OptionWidget.DROPDOWN,
                            value_variable="Vars.Active.Migoto.input_disable_mode",
                            dropdown_values=InputDisableMode,
                            tooltip=self.get_option_availability_warning(MigotoFork.XXMI, "1.2.0")+L("importer_settings_input_disable_mode_option_menu_tooltip", """
                                Determines which input is disabled when **{launcher_settings_input_section_label}** is **Disabled**.
                    
                                * **{importer_settings_input_disable_mode_mods}**: Disable input defined by mods.
                                * **{importer_settings_input_disable_mode_all}**: Disable all input except the **Toggle Input** hotkey (**CTRL+ALT+SHIFT+END**).
                            """) + '\n\n<font color="#666666">d3dx.ini › [Input] › input_disable_mode</font>',
                            enabled_if=Condition(
                                predicate=self.is_xxmi_dll,
                            ),
                            visible_if=Condition(
                                variables=("Vars.Active.Migoto.manage_xxmi_dll_config",),
                                predicate=self.manage_xxmi_dll_config,
                            ),
                        ),

                    ),
                ),

                SettingsSection(
                    label_text=L("launcher_settings_hunting_section_label", "Shader Hunting"),
                    options=(

                        SettingsOption(
                            label_text=L("importer_settings_enable_hunting_checkbox", "Enable Hunting"),
                            widget=OptionWidget.CHECKBOX,
                            value_variable="Vars.Active.Migoto.enable_hunting",
                            tooltip=L("importer_settings_enable_hunting_checkbox_tooltip", """
                                * **Enabled:** Allows to toggle **Hunting Mode** via Numpad [0] hotkey.
                                * **Disabled:** **Hunting Mode** is hard disabled.
                            """) + '\n\n<font color="#666666">d3dx.ini › [Hunting] › hunting</font>',
                            visible_if=Condition(
                                variables=("Vars.Active.Migoto.manage_xxmi_dll_config",),
                                predicate=self.manage_xxmi_dll_config,
                            ),
                        ),

                        SettingsOption(
                            label_text=L("importer_settings_dump_shaders_checkbox", "Dump Shaders"),
                            widget=OptionWidget.CHECKBOX,
                            value_variable="Vars.Active.Migoto.dump_shaders",
                            tooltip=L("importer_settings_dump_shaders_checkbox_tooltip", """
                                * **Enabled:** Hunting Mode [Copy Hash] key also saves selected shader as file in **ShaderFixes**.
                                * **Disabled:** Hunting Mode [Copy Hash] only copies hash of selected shader to clipboard.
                            """) + '\n\n<font color="#666666">d3dx.ini › [Hunting] › marking_actions</font>',
                            visible_if=Condition(
                                variables=("Vars.Active.Migoto.manage_xxmi_dll_config",),
                                predicate=self.manage_xxmi_dll_config,
                            ),
                        ),

                    ),
                ),

                SettingsSection(
                    label_text=L("launcher_settings_logging_section_label", "Logging"),
                    options=(

                        SettingsOption(
                            label_text=L("launcher_settings_log_verbosity_label", "Log File Output Verbosity"),
                            widget=OptionWidget.DROPDOWN,
                            value_variable="Vars.Active.Migoto.log_level",
                            dropdown_values=LogLevel,
                            tooltip=L("importer_settings_log_level_option_menu_tooltip", """
                                Controls how verbose **d3d11_log.txt** file is.
                                
                                * **{importer_settings_log_level_disabled}**: Log nothing.
                                * **{importer_settings_log_level_warning}**: Log warnings and overlay messages.
                                * **{importer_settings_log_level_info}**: Also log API usage calls.
                                * **{importer_settings_log_level_debug}**: Also log super verbose massive debug output.
                            """) + '\n\n<font color="#666666">d3dx.ini › [Logging] › log_level</font>',
                            visible_if=Condition(
                                variables=("Vars.Active.Migoto.manage_xxmi_dll_config",),
                                predicate=self.manage_xxmi_dll_config,
                            ),
                        ),

                    ),
                ),

            ),
        )

    @staticmethod
    def get_preparation_capability():
        if Launcher.xxmi_injector:
            return Launcher.xxmi_injector.preparation_capability()
        return PreparationCapability(False, 'XXMI package is unavailable.')

    def can_prepare(self):
        return self._preparation_capability.supported and self.manage_xxmi_dll_config()

    def can_prepare_feature(self, key):
        return (self.can_prepare() and self._preparation_capability.protocol_version >= 2
                and key in self._preparation_capability.features)

    @staticmethod
    def get_preparation_status(capability):
        return read_preparation_status(Config.Active.Importer.importer_path / STATUS_FILE,
                                       capability, process_is_alive=psutil.pid_exists)

    def validate_preparation_mode(self):
        if Vars.Active.Migoto.preparation_mode.get() not in self._preparation_capability.modes:
            return 'This package does not support the selected mode; preparation will remain off.'
        return ''

    @staticmethod
    def validate_preparation_limit(key):
        try:
            error = validate_limit(key, getattr(Vars.Active.Migoto, f'preparation_{key}').get())
            if error:
                return error
            if key in ('max_asset_mb', 'cpu_cache_mb'):
                cpu_limit = Vars.Active.Migoto.preparation_cpu_cache_mb.get()
                if cpu_limit > 0 and Vars.Active.Migoto.preparation_max_asset_mb.get() > cpu_limit:
                    return 'Maximum asset size must not exceed the CPU cache limit.'
            return ''
        except (ValueError, TypeError, TclError):
            return 'Enter an integer.'

    @staticmethod
    def _development_error(error):
        Events.Call(Events.Application.ShowError(
            title='XXMI libraries operation refused', message=str(error),
            confirm_text='Close', modal=True,
        ))

    def install_fork_build(self):
        archive = filedialog.askopenfilename(filetypes=[('Fork DLL package', '*.zip')])
        if not archive:
            return
        package = Launcher.xxmi_injector
        try:
            package.select_fork_build(Path(archive))
            version = package.development_release.selection()['version']
            Events.Call(Events.Application.ShowInfo(title='Fork XXMI DLL selected',
                message=f'Version {version} is deployed at the next game launch. Use Status and rollback to return to the original DLL.',
                confirm_text='Close', modal=True))
        except Exception as error:
            self._development_error(error)

    def development_package_status(self):
        package = Launcher.xxmi_injector
        try:
            if not package.development_release.selected:
                importer = Config.Active.Importer.importer_path
                if not package.installed_release.available(importer):
                    if (importer / '.xxmi-recovery-required.json').exists():
                        requested = Events.Call(Events.Application.ShowInfo(title='XXMI installation interrupted',
                            message='The first installation did not finish. Stop the game, then repair XXMI libraries through the launcher. Your mods and configuration are preserved.',
                            confirm_text='Repair', cancel_text='Close', modal=True))
                        if requested:
                            Events.Fire(Events.Application.Update(packages=['XXMI'], force=True, reinstall=True))
                        return
                    Events.Call(Events.Application.ShowInfo(title='XXMI libraries recovery',
                        message='XXMI libraries install and update through the launcher. No previous authenticated installation is available for rollback yet.',
                        confirm_text='Close', modal=True))
                    return
                value = package.installed_release.inspect(package.upstream_package_path, importer)
                requested = Events.Call(Events.Application.ShowInfo(title='XXMI libraries recovery',
                    message=f"Previous version: {value['version']}\n\nRestore the previous authenticated libraries and managed configuration. Stop the game before rollback. Your mods are preserved.",
                    confirm_text='Roll back', cancel_text='Close', modal=True))
                if requested:
                    restored = package.rollback_installed_package()
                    self._preparation_capability = self.get_preparation_capability()
                    self._preparation_status = self.get_preparation_status(self._preparation_capability)
                    for name in restored['settings']:
                        variable = getattr(Vars.Active.Migoto, name, None)
                        if variable is not None:
                            variable.set(getattr(Config.Active.Migoto, name))
                    Vars.Active.Migoto.manage_xxmi_dll_config.set(Vars.Active.Migoto.manage_xxmi_dll_config.get())
                    Config.Manager.save()
                    Events.Call(Events.Application.ShowInfo(title='XXMI libraries restored',
                        message='The previous authenticated installation and managed configuration were restored. Ordinary launcher updates remain available.',
                        confirm_text='Close', modal=True))
                return
            selection = package.development_release.selection()
            deployed = package.development_release.deployed
            effect = ('Rollback restores the prior libraries and the d3dx.ini saved when this build was selected; later edits to that file are lost.' if deployed else
                      'It has not been deployed yet, so rollback only clears the selection and changes no game files.')
            requested = Events.Call(Events.Application.ShowInfo(
                title='Development package pin',
                message=f"Version: {selection['version']}\nStage: {selection['stage']}\nArchive SHA256: {selection['archive_sha256']}\nImporter: {selection['importer']}\n\n{effect} Mods remain untouched. Stop the game before rollback.",
                confirm_text='Roll back', cancel_text='Close', modal=True,
            ))
            if requested:
                package.rollback_development_package()
                Events.Call(Events.Application.ShowInfo(title='Development package rolled back',
                    message=('Prior libraries and managed configuration were restored and verified.' if deployed else
                             'The selection was cleared. No game files were changed.')
                             + ' Ordinary authenticated XXMI updates are enabled.',
                    confirm_text='Close', modal=True))
        except Exception as error:
            self._development_error(error)

    def show_preparation_diagnostics(self):
        capability = self.get_preparation_capability()
        status = self.get_preparation_status(capability)
        Events.Call(Events.Application.ShowInfo(
            title='Experimental mod preparation',
            message=capability.format_diagnostics(status),
            confirm_text='Close',
            modal=True,
        ))

    @staticmethod
    def is_xxmi_dll(fork: MigotoFork = MigotoFork.XXMI, min_version: str | None = None) -> bool:
        if not Launcher.xxmi_dll_identity:
            return False

        if Launcher.xxmi_dll_identity.fork != fork:
            return False

        if min_version and min_version > Launcher.xxmi_dll_identity.version:
            return False

        return True

    @staticmethod
    def manage_xxmi_dll_config() -> bool:
        return Vars.Active.Migoto.manage_xxmi_dll_config.get()

    @staticmethod
    def choose_mod_download_folder():
        folder = filedialog.askdirectory(initialdir=Vars.Importers.ZZMI.Importer.mod_download_folder.get())
        if folder:
            Vars.Importers.ZZMI.Importer.mod_download_folder.set(folder)

    @staticmethod
    def change_importer_folder():
        importer_folder = filedialog.askdirectory(initialdir=Vars.Active.Importer.importer_folder.get())
        if importer_folder == "":
            return
        Vars.Active.Importer.importer_folder.set(importer_folder)

    @staticmethod
    def get_option_availability_warning(fork: MigotoFork, min_version: str | None) -> str:
        if ModelImporterSettingsFrame.is_xxmi_dll(fork, min_version):
            return ""
        else:
            version_text = "" if not min_version else f" v{min_version}+"
            return L("importer_settings_option_unavailable_warning", """
                > This option is only available for {requirements_text}.            
            """).format(
                requirements_text=f"**{fork.value}{version_text}**"
            ) + '\n\n'
