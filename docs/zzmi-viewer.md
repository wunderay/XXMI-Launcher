# View Zenless Zone Zero captures with an agent

The ZZMI capture viewer lets an image-capable MCP client inspect screenshots you take in Zenless Zone Zero. Use it to compare a skin at different distances or against a vanilla screenshot. It runs as a separate local stdio process. It can read saved captures in the chosen directory or take a frame from the foreground game window on Windows.

1. Create a dedicated capture directory such as `C:\ZZMI Captures`. Save in-game screenshots there as PNG or JPEG files up to 12 MiB each. Include the character, distance, and mod state in the filenames.
2. Add the viewer to your MCP client. For Codex, enter this in PowerShell, replacing the example checkout path with yours.

   ```powershell
   codex mcp add zzmi-viewer -- python 'C:\XXMI-Launcher\tools\ZZMIViewer\server.py' --captures-dir 'C:\ZZMI Captures'
   ```

3. To enable the viewer, create the empty marker file.

   ```powershell
   New-Item -Path 'C:\ZZMI Captures\.zzmi-viewer-enabled' -ItemType File
   ```

4. Ask the agent to use `list_captures` and `view_captures`. For example, ask it to compare `Anby-mod-near.png` and `Anby-mod-far.png` for missing textures or a reversion to vanilla. For a useful comparison, take the captures at similar angles and lighting.

For live viewing, run the MCP server from a Python environment with the launcher’s `Pillow`, `psutil`, and `pywin32` dependencies. Ask the agent to call `capture_game` while Zenless Zone Zero is the foreground window. Borderless window mode can help if the game returns a blank frame. Frames are captured on request and returned to the client without writing a file.

The viewer starts disabled unless the marker exists. Delete the marker to stop further access without restarting the MCP client. Images already returned to the client can remain in its session history. Remove the MCP server from your client to stop launching it.
