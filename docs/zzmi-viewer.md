# Preview ZZMI meshes offline

The ZZMI viewer lets an image-capable MCP client inspect and render local mod buffers without launching Zenless Zone Zero. It uses an offscreen OpenGL 3.3 context. It can display a mesh with a base-color texture or show it in solid color for geometry inspection.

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
- **Base color.** Pass a root-relative DDS or PNG filename as `texture`. Choose the mesh part's diffuse or base-color texture. The viewer samples color under neutral lighting and uses an opaque material. Files are limited to 64 MiB per buffer or texture and 16 megapixels per texture.

The result is a static preview of the supplied geometry and base color. Game lighting, material effects, transparency, animation, skinning, and distance selection require the game renderer. To examine a different LOD offline, supply that LOD's exported mesh or select the corresponding position and index resource pair.

For local tooling, `tools/ZZMIViewer/geometry.py` exposes `probe_geometry(root, source, **resources)` for validating bounds and triangle counts without starting the renderer.
