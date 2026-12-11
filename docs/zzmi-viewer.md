# Preview ZZMI meshes offline

The ZZMI viewer renders local mod buffers to PNG with OpenGL 3.3. Its character preview uses the mesh's authored normals and tangents, packed material textures, toon shadows and a silhouette outline. Set `shading` to `neutral` for a diagnostic view.

## Set up the viewer

Use a Python 3.12 environment and a dedicated directory such as `C:\ZZMI Viewer Assets`. Put only the assets you want the agent to inspect in that directory.

From a source checkout on Windows, install the optional viewer dependencies and register the stdio MCP server. Replace the example paths with yours.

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
- **Base color.** Pass the mesh part's root-relative diffuse filename as `texture`. Mesh buffers, PNGs and JPEGs are limited to 64 MiB. DDS textures can be up to 128 MiB and 8192 × 8192 pixels. The renderer downsamples oversized DDS maps to a maximum of 4096 × 4096 for preview.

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

Open **Browse Models.cmd**, select an installed outfit, and choose **Check mod** for its findings. **Check all mods** saves a JSON report for the library. The browser looks up the mods directory in the nearby launcher's configuration or prompts for a folder. Use `--assets-dir` and `--stock-dir` to select different roots. Cache references are relative to those roots.

The MCP tool `diagnose_mods` checks every prepared profile, or one named by its `mod` argument. It validates the default outfit draws against the current files, decodes their explicit textures, checks for missing declared resources, and flags collapsed or unusually stretched triangles. Errors identify a failed check in the prepared scene. Review findings can include optional resources or deliberately long geometry. Changed source INIs trigger a rebuild notice. The checks cover static geometry and material bindings. Animation, cloth deformation, in-game switches and shader-specific effects need a runtime comparison.

```powershell
python server.py --assets-dir "$mods" --stock-dir "$stock" --diagnose --report diagnostics.json
python server.py --assets-dir "$mods" --stock-dir "$stock" --mod "$profile" --output preview.png
```

The diagnostic command returns 1 if a profile has errors and 0 after a completed check with only passed or review results.

To rebuild after a game or mod update, select a compatible AnimeStudio CLI release, a local checkout of the ZZZ model component hashes and a writable working directory. Supply the game installation containing `ZenlessZoneZero_Data`. For a DLL release also specify its .NET host. Store the output under `stock` beside the viewer or pass it with `--stock-dir`. The import reads the shipped and patched archives and may take several minutes. The disposable working directory contains reader-generated indexes and exports. The prepared library contains the relative profiles and converted assets used at render time.

```powershell
python prepare_stock.py --game-dir "$game" --mods-dir "$mods" --component-dir "$components" --cache-dir "$stock" --work-dir "$scratch" --reader "$reader" --dotnet "$dotnet"
```

Component metadata can be supplied as character-named JSON files or as the original PlayerCharacterData directory. Sources for the reader and component tables are [AnimeStudio](https://github.com/EIHRTeam/AnimeStudio) and [ZZ-Model-Importer-Assets](https://github.com/leotorrez/ZZ-Model-Importer-Assets).
