# Prepared loading development build

This package is experimental. The user waived the initial Phase 0 prerequisite
and later supplied a reported collector baseline; its raw local files have not
been transferred here. Synthetic Windows fixtures do not establish game
compatibility, visual correctness or first-frame performance. See
`native/docs/mod-loading/prepared-loading.md` inside `corresponding-source.zip`
for implemented paths and limitations. The launcher repository records remaining
qualification gates in `tools/PreparedLoading/COMPLETION-STATUS.md`.

`BUILD-INFO.json` identifies the pinned upstream base, exact source patch, DLL,
compiler and Windows SDK. `corresponding-source.zip` contains the native source
used by this build, including its third-party notices. The source patch is also
included separately. `SHA256SUMS` is published alongside the development zip.
The build record also binds the candidate native commit and tree. Test-only
parser/runtime exports are built in a separate fixture DLL and checked absent
from the packaged production DLL.

The build script disables deployment events. This archive has no installer and
does not modify a game, an active DLL or launcher trust settings. The launcher keeps
the upstream publisher key for upstream packages. It accepts this unsigned build
only when the SHA256 of both `d3d11.dll` and `PreparationCapabilities.json` are
listed in `src/xxmi_launcher/core/fork_builds.py`. Add an entry only after the
native fixtures passed on Windows, then install the zip with Fork XXMI DLL >
Install from ZIP in the importer settings. Status and rollback restores the
original DLL.

For developers, use a VS2022 x64 developer shell with a Windows SDK:

```powershell
git -C <clean-native-checkout> apply --check <path-to-native-1.4.6.patch>
git -C <clean-native-checkout> apply <path-to-native-1.4.6.patch>
./build-native.ps1 -NativeSource <clean-native-checkout> -OutputDirectory <isolated-build-folder>
```

The clean native checkout must be at
`eee4e2afae0c3b1fd2950572a59e23d6309f7c1d` (v1.4.6) with its submodules checked out.
The script restores the pinned vcpkg dependencies itself. `native.patch` is the
older v1.2.2 patch, kept unchanged as evidence and no longer built.
Use `git -c core.autocrlf=false clone https://github.com/SpectrumQT/XXMI-Libs-Package.git`
for that isolated checkout so patch application preserves exact source line endings.
Python 3.8 or newer is required for packaging and the Windows status fixture.
Never run `CopyToGames.bat` as part of this workflow. To roll back a supported
test installation, stop the game, select Off, and restore the previous signed
package using the launcher's supported update/backup process. Derived status
and preparation caches are expendable.

To rebuild directly from the corresponding-source archive without Git history,
extract it, install the packages in `native/vcpkg.json` for `x64-windows-static`
into `native/vcpkg-installed`, and use its bundled exact `version.generated.h` in a
VS2022 x64 shell:

```powershell
msbuild native/StereovisionHacks.sln /m /t:Build '/p:Configuration=Zip Release' /p:Platform=x64 /p:SkipVersionHeaderGeneration=true /p:SkipVcpkgRestore=true /p:PostBuildEventUseInBuild=false /p:PreBuildEventUseInBuild=false
```

The source-only rebuild switch preserves the archived version header. Normal
repository builds keep generating that header from their own Git identity.
