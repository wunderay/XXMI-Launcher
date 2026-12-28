# Prepared loading development build

XXMI Launcher manages model importers for Windows games. This experimental library prepares mod resources ahead of use. The ZIP contains a native library and its source, separate from the launcher application.

Synthetic Windows fixtures do not establish game compatibility, visual correctness or first-frame performance. See `native/docs/mod-loading/prepared-loading.md` inside `corresponding-source.zip` for implementation limits and `tools/PreparedLoading/COMPLETION-STATUS.md` in the launcher repository for qualification status.

`BUILD-INFO.json` identifies the pinned upstream base, exact source patch, DLL,
compiler and Windows SDK. `corresponding-source.zip` contains the native source
used by this build, including its third-party notices. The source patch is also
included separately. `SHA256SUMS` is published alongside the development zip.
The record includes the native tree and the launcher source commit. Test-only
parser/runtime exports are built in a separate fixture DLL and checked absent
from the packaged production DLL.

## Selection and rollback

The build script disables deployment events. The archive has no installer. **Fork XXMI DLL → Install from ZIP...** in the importer settings accepts only a matching pair of `d3d11.dll` and `PreparationCapabilities.json` digests built into this launcher version. Normal publisher package verification remains in force. A local rebuild may have different bytes.

Selecting a build pauses XXMI library updates and launches of other importers. Deployment happens on the next launch. With the game stopped, choose **Status and rollback** in the same importer. Before deployment this clears the selection. After deployment it restores the prior libraries and the **whole `d3dx.ini` saved at selection**, discarding subsequent edits to that file. Turning preparation off alone leaves the selection in place.

## Build from the launcher checkout

Use an x64 Visual Studio 2022 developer shell with a Windows SDK, Git and Python. From `tools/PreparedLoading` in the launcher checkout, point `$native` at an isolated copy of XXMI Libs v1.4.6 with its submodules and original line endings. Set `$out` to a fresh build directory. The required base commit is `eee4e2afae0c3b1fd2950572a59e23d6309f7c1d`.

```powershell
$patch = (Resolve-Path .\native-1.4.6.patch).Path
git -C "$native" apply --check "$patch"
if ($LASTEXITCODE) { throw 'Check the base revision and line endings.' }
git -C "$native" apply "$patch"
if ($LASTEXITCODE) { throw 'Patch application failed.' }
.\build-native.ps1 -NativeSource "$native" -OutputDirectory "$out"
```

The script restores pinned dependencies, runs synthetic tests and packages the build. Use the Python version in the launcher’s Windows checks (3.12). The archived `native.patch` and separate background reload design target v1.2.2. Never run `CopyToGames.bat` as part of a build.

## Rebuild from archived source

To rebuild directly from the corresponding-source archive without Git history,
extract it, install the packages in `native/vcpkg.json` for `x64-windows-static`
into `native/vcpkg-installed`, and use its bundled exact `version.generated.h` in a
VS2022 x64 shell:

```powershell
msbuild native/StereovisionHacks.sln /m /t:Build '/p:Configuration=Zip Release' /p:Platform=x64 /p:SkipVersionHeaderGeneration=true /p:SkipVcpkgRestore=true /p:PostBuildEventUseInBuild=false /p:PreBuildEventUseInBuild=false
```

The source-only rebuild switch preserves the archived version header. Normal
repository builds keep generating that header from their own Git identity.
