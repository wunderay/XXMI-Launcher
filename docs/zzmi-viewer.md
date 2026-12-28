# Preview ZZMI meshes offline

The ZZMI viewer renders local mod buffers to PNG with OpenGL 3.3. Its character preview uses the mesh's authored normals and tangents, packed material textures, toon shadows and a silhouette outline. Set `shading` to `neutral` for a diagnostic view.

## Set up the viewer

Use a Python 3.12 environment and a dedicated directory such as `C:\ZZMI Viewer Assets`. Put only the assets you want the agent to inspect in that directory.

Run the source examples from the repository root. On Windows, install the optional viewer dependencies with the first command. The other two commands grant a Codex client access to the selected directory through the stdio MCP server. Skip them for local, one-shot rendering. Replace the example paths with yours.

```powershell
python -m pip install -r tools/ZZMIViewer/requirements.txt
codex mcp add zzmi-viewer -- python 'C:\XXMI-Launcher\tools\ZZMIViewer\server.py' --assets-dir 'C:\ZZMI Viewer Assets'
New-Item -Path 'C:\ZZMI Viewer Assets\.zzmi-viewer-enabled' -ItemType File
```

Windows uses the system OpenGL driver. Linux uses EGL. A driver with OpenGL 3.3 support is needed to render. Geometry inspection can run without an OpenGL context.

Delete `.zzmi-viewer-enabled` to disable further access without restarting the client. The file is absent by default. Images already returned to an agent can remain in its chat history.

## Inspect and render

Call `inspect_mesh` with a root-relative `source` to count vertices and triangles and check indexed bounds. Call `render_mesh` with the same source to get a PNG. Use `yaw`, `pitch`, and `size` to change the view. The tool reports the OpenGL renderer, whether it reused a cached mesh and texture, and elapsed milliseconds through PNG encoding. It identifies whether the frame uses base color or solid geometry shading.

The viewer keeps one mesh and texture ready for additional views. It checks the source files for changes before reusing them.

- **3DMigoto export.** Provide a triangle-list `.fmt` file with matching `.vb` and `.ib` files, such as `Anby/Body.fmt`. The layout must specify a slot-0 float32 POSITION0, its byte offset and stride, and 16-bit or 32-bit unsigned indices. Textured previews read slot-0 TEXCOORD0 in `R32G32_FLOAT` or `R16G16_FLOAT`.
- **ZZMI split buffers.** Inspect a local `.ini` to list resource candidates, then supply the exact section names as `position_resource` and `index_resource`. The position buffer must start each vertex with float32 XYZ. For a textured preview, also supply the `uv_resource`, `uv_format`, and the known byte offset `uv_offset` of TEXCOORD0. Resource filenames must be local to the asset directory.
- **Base color.** Pass the mesh part's root-relative diffuse filename as `texture`. Mesh buffers, PNGs and JPEGs are limited to 64 MiB. DDS textures can be up to 128 MiB and 8192 × 8192 pixels. The decoded fallback downsamples oversized DDS maps to a maximum of 4096 × 4096. Supported Windows drivers upload BC7 at native resolution.

## Render an outfit

Use `render_model` with a `parts` array. Each part accepts the same mesh and material fields as `render_mesh`. For a conditional outfit, select the draws belonging to the desired toggle state. A 3DMigoto `drawindexed = count, first, base` maps to `index_count`, `first_index` and `base_vertex`. All parts share a camera, lighting and depth buffer. Include exported stock geometry for parts that the mod inherits from the game, such as faces and eyes.

ZZMI split meshes default to Z-up with the camera facing the front at zero yaw. FMT files default to Y-up. Set `up_axis` to match the export. Set `light_yaw` and `light_pitch` in degrees to move the key light. Set `outline` to a silhouette width of 0–3 output pixels. For a known draw camera, supply `object_to_clip` as 16 row-major values multiplying a column position. The viewer uses Direct3D's 0–1 clip depth and the supplied perspective. For multi-part renders all parts must already share those object coordinates. Yaw and pitch still set the view direction for specular lighting.

The diffuse texture is sampled as sRGB. The separate normal, light and material maps are sampled as linear data. A base texture ending in `Diffuse` discovers sibling `NormalMap`, `LightMap` and `MaterialMap` files. Supply `normal_map`, `light_map` or `material_map` explicitly when an INI redirects a slot. Set `auto_maps` to false for draws with blanked slots. Supported files are DDS, PNG and JPEG. For alpha-tested hair or cloth, set `alpha_cutoff` to the material's threshold. Opaque is the default because many assets use alpha for other purposes. The packed channel interpretation follows the [ZZZ texture guide](https://leotorrez.github.io/modding/guides/zzz-textures).

Use `width` and `height` to match the reference viewport aspect ratio. When the supplied projection uses reversed depth, also set `reverse_z` to true.

You can also save the arguments for `render_model` as a JSON file and render one image directly:

```powershell
python tools/ZZMIViewer/server.py --assets-dir 'C:\ZZMI Viewer Assets' --render-scene outfit.json --output outfit.png
```

This command reads the specified scene and exits. The stdio MCP server still requires its enable file. Rendered images show a static pose with approximate character lighting. A scene-specific match depends on the game's animated meshes, draw order, material parameters, shadow maps, camera and final color grading. For a different LOD, select that LOD's position and index buffers.

For local tooling, `tools/ZZMIViewer/geometry.py` exposes `probe_geometry(root, source, **resources)` for validating bounds and triangle counts without starting the renderer.

## Stock characters and mod diagnostics

For the desktop browser, [set up the viewer runtime](#optional-local-data-and-playback). Open **Browse Models.cmd**, select an installed outfit, and choose **Check mod** for its findings. **Check all mods** saves a JSON report for the library. The browser looks up the mods directory in the nearby launcher's configuration or prompts for a folder. Use `--assets-dir` and `--stock-dir` to select different roots. Cache references are relative to those roots.

The MCP tool `diagnose_mods` checks every prepared profile, or one named by its `mod` argument. It validates the default outfit draws against the current files, decodes their explicit textures, checks for missing declared resources, and flags collapsed or unusually stretched triangles. Errors identify a failed check in the prepared scene. Review findings can include optional resources or deliberately long geometry. Changed source INIs trigger a rebuild notice. The checks cover static geometry and material bindings. Animation, cloth deformation, in-game switches and shader-specific effects need a runtime comparison.

Set `$mods` and `$stock` to the local Mods directory and prepared library. Set `$profile` to a profile name in that library.

```powershell
python tools/ZZMIViewer/server.py --assets-dir "$mods" --stock-dir "$stock" --diagnose --report diagnostics.json
python tools/ZZMIViewer/server.py --assets-dir "$mods" --stock-dir "$stock" --mod "$profile" --output preview.png
```

The diagnostic command returns 1 if a profile has errors and 0 after a completed check with only passed or review results.

To rebuild after a game or mod update, select a compatible AnimeStudio CLI release, a local checkout of the ZZZ model component hashes and a writable working directory. Supply the game installation containing `ZenlessZoneZero_Data`. For a DLL release also specify its .NET host. Store the output under `stock` beside the viewer or pass it with `--stock-dir`. The import reads the shipped and patched archives and may take several minutes. The disposable working directory contains reader-generated indexes and exports. The prepared library contains the relative profiles and converted assets used at render time.

```powershell
python tools/ZZMIViewer/prepare_stock.py --game-dir "$game" --mods-dir "$mods" --component-dir "$components" --cache-dir "$stock" --work-dir "$scratch" --reader "$reader" --dotnet "$dotnet"
```

Component metadata can be supplied as character-named JSON files or as the original PlayerCharacterData directory. Sources for the reader and component tables are [AnimeStudio](https://github.com/EIHRTeam/AnimeStudio) and [ZZ-Model-Importer-Assets](https://github.com/leotorrez/ZZ-Model-Importer-Assets).

## Run the standalone agent switcher

On Windows, build with Python 3.12 using the viewer requirements, PyInstaller 6.20.0 and pyinstaller-hooks-contrib 2026.5. Run `tools/ZZMIViewer/build-viewer.ps1 -Python <python.exe> -ModsDirectory <mods> -StockDirectory <prepared-library>`. The output is under `!BUILD/ZZZ Viewer/bin/ZZZ Viewer/`. The executable loads its folders from the adjacent `viewer.local.json`, the command line or a folder picker.

Search for an agent and select an outfit. Page Up and Page Down move between entries. The grave key switches between the mod and stock. Controls listed for an outfit come from supported numeric cycles in its INI. A new selection replaces pending preview work. The viewer displays completed images and checks their source files before reusing them.

When preparing a 3.4 library, `--playable-roster` adds the 65 base combat agents plus Belle and Wise. Use `--stock-model Robin` to select an individual stock entry. The generated `stock-coverage.json` lists material coverage, LODs and omitted or inferred components per model. For example, Robin's hair atlas is inferred from the available materials and UV comparisons. Nicole's stock preview uses the exported LOD3 body, trim, hair and face.

On Windows drivers with BPTC support, BC7 and floating-point BC6H DDS maps upload at their authored dimensions and mip levels. The GPU samples the BC6H material and light maps with their original signed or unsigned range. The decoded fallback limits large DDS previews to 4096 pixels on each side. The viewer uses its own lighting, camera, static pose and silhouette outline.

### Inspect a body slider

Select **Mod** in the desktop viewer. On supported outfits, choose a region in the **Body** row and move the slider. Release the mouse or an arrow key to render the new position. The viewer keeps other regions at their selected values and holds the camera at the original bounds. **Reset** restores all outfit defaults. The stock view always uses the prepared game meshes.

The selection API and route files accept normalized numbers between 0 and 1. For example, use the following contents in a route file to inspect a single channel at its minimum, midpoint and maximum.

~~~json
[
  {"step":"mod:Saint Yanagi v3.0","options":{"body|waist":0}},
  {"step":"mod:Saint Yanagi v3.0","options":{"body|waist":0.5}},
  {"step":"mod:Saint Yanagi v3.0","options":{"body|waist":1}}
]
~~~

Use the control IDs returned by the profile. Continuous controls have a minimum and maximum. Numeric cycles carry a finite list of values. The regional and stock-floor shaders use 0.5 for the authored mod shape. The skeletal and grouped shape passes use their own defaults. The zero endpoint represents the installed shader and field data. Its similarity to a stock model depends on that data. The viewer reads the selected parameters without writing game settings.

On Windows the viewer dispatches supported pre-skin shaders on an independent D3D11 device. It reads the position, normal and tangent output once per shared stream and keeps stock face geometry separate. The supported passes are SmoothRegionalFit, the standard Evelyn stock-floor buffers, Remielle's skeletal resize and the three grouped Ye shape targets. Changed shader source needs review before it can run. Shape fields, shader files and other resources participate in cache validation. Yanagi's supported hair, face and body diffuse passes use the selected layers in slot order, with the last nonzero-alpha texel winning. Select the glasses and veil combination with the clothes option.

The route report includes vertex and displacement counts in the body_fit map. The image uses the viewer's OpenGL lighting and static pose. The preview does not reproduce game-side animation, cloth simulation, live shader timing, scene post-processing or all accessory effects. Separate attachments can appear at their bind-pose origins.

The updated Saint Yanagi profile has separate arm and leg controls. For a black outfit with white stockings, choose outfit 2, stockings 1 and sleeves 3. The leg options are 0 (follow outfit), 1 (white) and 2 (dark). The arm cycle is 1 (follow outfit), 3 (white), 2 (dark) and 0 (off).

### Optional local data and playback

Run `tools/ZZMIViewer/Browse Models.cmd` with a Python environment in the viewer's `runtime` directory. To use an installed viewer runtime instead, set `XXMI_ROOT` to the absolute launcher installation directory, or put that path on one line in `xxmi-root.local.txt` next to the script. Command-line arguments take precedence over the default folders.

The Animations window can use an existing catalog. In a source checkout, put `motion-local.json` next to the viewer scripts or in `!BUILD/ZZZ Viewer`. Use absolute paths for `catalog_path`, `clips_dir`, `game_dir`, `cache_dir`, `reader` and `dotnet`. Set `reader_sha256` and `dotnet_sha256` to the lowercase SHA-256 digests of those two local tools. Clip search reads the catalog. Opening an uncached clip uses the local archives and prepares the selected rig and curves.

Generated files remain local. The build includes the following files only when present beside the scripts.

- `rig_index.json` maps actors to source rigs. Optional alternates and variants refine that mapping. Prepared clip bundles remain usable without the index.
- `motion_materials.tsv.gz` resolves unnamed material references. `motion_textures.tsv.gz` maps texture references, with an optional `index_dir` setting for the full stock index as a fallback.
- `menu_faces.npz` supplies poses for matching stock faces. `outfit_rigs.npz` enables selected-outfit playback for supported rigs. Both are optional.

The viewer evaluates local animation curves. It does not simulate all game physics, expressions, lighting or timing.

### Measure a route or compare reference frames

A route requires a Mods directory, a prepared library and `--report`. Supply the directories explicitly or configure them in `viewer.local.json`. Use names present in your library. For example, run the following from the checkout or substitute the packaged `ZZZ Viewer.exe` for the Python script.

```powershell
python tools/ZZMIViewer/viewer_app.py --assets-dir "$mods" --stock-dir "$stock" --step "stock:Robin" --step "mod:Trigger-Mecha v1.0" --step "stock:Robin" --report results.json --frames-dir frames
```

Each step records elapsed time to complete PNG pixels, mesh and texture bytes uploaded, the draw count and a pixel digest. Repeated visits report whether the rendered pixels match. Use `--fresh` to bypass the completed-image cache. OS file caches and driver caches may remain warm.

A JSON `--route-file` accepts an array of step strings or objects with a `step` and an `options` object. Each option key is the control's INI source, a vertical bar, and its variable name. The report lists available controls and values. Pass `--reference-dir` containing corresponding `001.png`, `002.png` and subsequent images at the same viewport to measure RGB differences. A pixel mismatch or missing reference produces a nonzero exit code. Exact comparisons require matching camera, pose, lighting and content.

Elapsed times cover this offline renderer. The game uses a separate streaming pipeline, animation, shader state and presentation path. A cached preview measures image reuse. Use a fresh route for comparing changes to meshes and textures.

Route reports summarize complete-image times against a 60 Hz frame budget (16.67 ms). Each group includes the sample count, median, 95th percentile, worst time and count over budget. Finished-image cache hits and misses are reported separately.

### Use the packaged switcher from an agent

Configure an MCP client to run `ZZZ Viewer Agent.exe` with `--assets-dir` and `--stock-dir` pointing to the selected mod directory and prepared library. The console executable shares its runtime folder with the desktop viewer. The selected mod root must contain the existing opt-in marker `.zzmi-viewer-enabled` for tool calls.

1. Call `list_profiles` with an empty object. Each entry gives its profile name, model identifier and available views.
2. Call `list_profiles` with a `profile` to read its supported control IDs, defaults and allowed values. For libraries with a matching coverage report, the response also includes the selected model's material and attachment coverage.
3. Call `render_selection` with the profile and a `view` of `stock` or `mod`. Optional arguments are `options` (control IDs mapped to values), `size` in pixels and `yaw` in degrees. The result contains the PNG, cache status, draw counts, per-request GPU uploads and elapsed milliseconds to complete the image.

Keep the same MCP process for repeated switches. Removing the marker disables further tool calls and clears cached preview frames on the next request.

For a newly rendered image, `frame_build_ms` separates geometry loading and framing, per-draw asset preparation (including texture decoding), and the renderer's remaining wall time (including uploads, draws, readback and PNG encoding). Profile resolution and source validation outside the frame build also contribute to `complete_image_ms`. A finished-image hit has an empty `frame_build_ms` object. The GPU byte counters measure uploads requested by this process.

### Compare against a recorded game session

Run `python tools/perf/presentmon_report.py CAPTURE_DIRECTORY` from the repository to analyze an existing PresentMon recording offline. The report summarizes intervals between game presents for the selected process and swap chain. When paired cue and completion markers are available, it reports each marked window separately. Use `--phase LABEL START_S END_S` for a known interval without markers. A long interval identifies when a hitch occurred. Identifying the responsible asset requires additional evidence from that window.

### Replay a recorded graphics event

With an existing D3D11 RenderDoc capture, run the packaged console tool from PowerShell. Choose a new export folder for each result.

```powershell
& '.\ZZZ Frame Replay.exe' "$capture" --event last-draw --target 0 --output "$export" --qrenderdoc "$qrenderdoc"
```

The replay tool executes the captured GPU commands through a selected event. It saves the bound color target as `target.png` and the event ID, draw and resource details as `event.json`. Specify a numeric event ID to inspect an intermediate pass. The last draw may target an intermediate image. Captures describe one recorded state and have no timing guarantee for live switches. The source equivalent is `tools/ZZMIViewer/replay_rdc.py` with the same arguments.

### Inspect an authored animation

Choose **Animations…** in the desktop viewer, then use **Prepared clip** or **Open file…** to select a local manifest. Play, pause or select a numbered frame. Prepare your own assets first. The example for Trigger in version 3.4 pairs her stock LOD3 mesh and skeleton with the archive's MainCity sprint loop. Its 36 source frames span 0.6 seconds at 60 Hz. The renderer uses all 190 bones. The character view frames the three body and face groups. The rifle group is positioned below the body throughout this clip and is excluded from this view.

The desktop clip selector and the agent's `list_clips` tool discover prepared manifests in `clips/<id>/manifest.json` alongside the selected library. The default is the host's `--clip-manifest` or sibling `clip-sample/manifest.json`. Use `inspect_clip` with a returned `clip` ID for its source frame count and rig coverage. For example, send `{"clip":"trigger-switch-in","frame":54,"size":384,"yaw":12}` to `render_clip_frame` to render the middle of Trigger's switch-in attack. Omitting `clip` uses the default. Source frame rate describes authored motion. The preview uses the viewer's lighting and materials.

To rebuild this particular sample from the 3.4 archive and a compatible stock index, supply your local paths and choose a new output directory.

If the animation lives in a separate block, pass its filename with `--clip-archive`. The mesh, renderer and materials still come from `--archive`. Shipped block filenames resolve inside the selected installation. An absolute block path can select a patched file. For a shared mesh, `--source-cab` selects the renderer's exported CAB. The preparer validates the bundle before it appears in the catalog.

```powershell
python tools/ZZMIViewer/prepare_clip.py --game-dir "$game" --reader "$reader" --dotnet "$dotnet" --work-dir "$cache" --index-dir "$stockIndex" --archive 97381107.blk --mesh Avatar_Female_Size03_Trigger_LOD3 --clip Avatar_Female_Size03_Trigger_Ani_MainCity_Sprint_Loop --preview-groups 0 1 2 --follow-path Bip001 --output "$newDirectory"
```

To locate other source clips, run `python tools/ZZMIViewer/inventory_animations.py lookup "$clipIndex" Evelyn MainCity_Run_Loop --limit 1` with the prepared `animation-clips.json.gz`. Each result identifies its archive layer, block and PathID. The 3.4 inventory preserves distinct occurrences of the same clip name in shipped and patched blocks. A matching record still requires a compatible mesh, skeleton and set of animation tracks for playback.

The clip window keeps completed images for loops that fit its 48 MiB image budget. Playback follows the source clock, and reopening a manifest refreshes the loop. The agent renders each requested frame and reports the mesh and texture uploads for that request. The clip sampler retains small pose sets and material textures within separate memory limits. Compare first-frame, subsequent render and cached desktop playback measurements separately.
