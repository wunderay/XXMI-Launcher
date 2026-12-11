"""Export a bound color target after replaying a D3D11 event in an existing local .rdc.

Requires matching RenderDoc Python bindings. Exports the first slice and sample
of the selected color view at its bound mip level.
"""
# Reference: https://github.com/baldurk/renderdoc/blob/v1.40/docs/python_api/examples/renderdoc/save_texture.py
import argparse
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
from uuid import uuid4


def inspect_actions(rd, controller, eid):
    pending = list(reversed(controller.GetRootActions()))
    selected = None
    last_draw = None
    actions = draws = 0
    while pending:
        action = pending.pop()
        pending.extend(reversed(action.children))
        actions += 1
        if action.flags & rd.ActionFlags.Drawcall:
            draws += 1
            if last_draw is None or action.eventId > last_draw.eventId:
                last_draw = action
        if action.eventId == eid or any(ev.eventId == eid for ev in action.events):
            selected = action
    if eid == 'last-draw':
        selected = last_draw
    if selected is None:
        raise ValueError(f'Event {eid} was not found in the captured frame.')
    return selected, {'actions': actions, 'draw_actions': draws}


def check_status(result, rd, operation):
    if result != rd.ResultCode.Succeeded:
        raise RuntimeError(f'{operation} failed: {result.Message()}')


@contextmanager
def export_directory(output):
    # Inherit destination access rights. A private temporary directory can leave
    # a successfully published PNG unreadable by other local tools on Windows.
    stage = output.parent / ('.rdc-export-' + uuid4().hex)
    stage.mkdir()
    try:
        yield stage
        stage.rename(output)
    finally:
        if stage.exists():
            for name in ('event.json', 'target.png'):
                artifact = stage / name
                if artifact.exists():
                    artifact.unlink()
            stage.rmdir()


def export_target(rd, controller, eid, slot, png_path):
    if controller.GetAPIProperties().pipelineType != rd.GraphicsAPI.D3D11:
        raise ValueError('The selected capture must contain a D3D11 frame.')
    action, counts = inspect_actions(rd, controller, eid)
    if eid == 'last-draw':
        eid = action.eventId
    controller.SetFrameEvent(eid, True)
    check_status(controller.GetFatalErrorStatus(), rd, 'Replay to selected event')
    targets = controller.GetPipelineState().GetOutputTargets()
    if not 0 <= slot < len(targets) or targets[slot].resource == rd.ResourceId.Null():
        raise ValueError(f'Color target {slot} is unbound at event {eid}.')
    target = targets[slot]
    texture = next((tex for tex in controller.GetTextures() if tex.resourceId == target.resource), None)
    if texture is None:
        raise ValueError(f'Color target {slot} has no texture description.')
    save = rd.TextureSave()
    save.resourceId = target.resource
    save.destType = rd.FileType.PNG
    save.typeCast = target.format.compType
    save.alpha = rd.AlphaMapping.Preserve
    save.mip = target.firstMip
    save.slice.sliceIndex = target.firstSlice
    save.sample.sampleIndex = 0
    check_status(controller.SaveTexture(save, str(png_path)), rd, 'PNG export')
    check_status(controller.GetFatalErrorStatus(), rd, 'Reading replayed target')
    with png_path.open('rb') as stream:
        header = stream.read(24)
    if len(header) != 24 or header[:16] != b'\x89PNG\r\n\x1a\n\0\0\0\rIHDR':
        raise ValueError('RenderDoc did not export a PNG with a valid header.')
    width, height = struct.unpack('>II', header[16:])
    if (width, height) != (max(1, texture.width >> save.mip), max(1, texture.height >> save.mip)):
        raise ValueError('Exported dimensions differ from the bound target mip.')
    frame = controller.GetFrameInfo().frameNumber
    is_draw = bool(action.flags & rd.ActionFlags.Drawcall)
    instanced = bool(action.flags & rd.ActionFlags.Instanced)
    return {
        'source': 'RenderDoc local GPU replay', 'renderdoc_version': rd.GetVersionString(),
        'graphics_api': 'D3D11',
        'frame_number': None if frame == 0xffffffff else frame, 'frame_counts': counts,
        'selected_event': eid,
        'owning_action': {
            'event': action.eventId, 'name': action.GetName(controller.GetStructuredFile()),
            'is_draw': is_draw, 'instanced': instanced,
            'indexed': bool(action.flags & rd.ActionFlags.Indexed),
            'vertices_or_indices_per_instance': action.numIndices if is_draw else None,
            'instances': (action.numInstances if instanced else 1) if is_draw else None,
        },
        'target': {
            'color_slot': slot, 'resource': str(target.resource), 'view_format': target.format.Name(),
            'resource_format': texture.format.Name(), 'mip': save.mip, 'slice': save.slice.sliceIndex,
            'sample': save.sample.sampleIndex, 'sample_count': texture.msSamp,
            'png': png_path.name, 'png_width': width, 'png_height': height,
        },
    }


def replay(rd, capture_path, event, target, output, *, runtime_initialized=False):
    capture_path, output = Path(capture_path), Path(output)
    if capture_path.suffix.lower() != '.rdc' or not capture_path.is_file():
        raise ValueError('Supply an existing local .rdc capture.')
    if (event != 'last-draw' and (type(event) is not int or event < 1)) or not 0 <= target < 8:
        raise ValueError('Use a positive event ID and a D3D11 color slot from 0 through 7.')
    if output.exists():
        raise FileExistsError(f'Choose a new export directory: {output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    with export_directory(output) as stage:
        with ExitStack() as resources:
            if not runtime_initialized:
                rd.InitialiseReplay(rd.GlobalEnvironment(), [])
                resources.callback(rd.ShutdownReplay)
            capture = rd.OpenCaptureFile()
            resources.callback(capture.Shutdown)
            check_status(capture.OpenFile(str(capture_path), '', None), rd, 'Opening capture')
            if capture.LocalReplaySupport() == rd.ReplaySupport.Unsupported:
                raise RuntimeError('The installed RenderDoc driver cannot replay this capture locally.')
            result, controller = capture.OpenCapture(rd.ReplayOptions(), None)
            check_status(result, rd, 'Opening local replay')
            resources.callback(controller.Shutdown)
            report = export_target(rd, controller, event, target, stage / 'target.png')
        report['capture'] = str(capture_path)
        (stage / 'event.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    return report


def portable_replay(executable, capture, event, target, output):
    # qrenderdoc consumes SystemExit before showing its UI and returns 0 even when
    # the script reports failure. Read the per-invocation result after it exits.
    with tempfile.TemporaryDirectory() as temp:
        job = Path(temp) / 'job.json'
        status = Path(temp) / 'status.json'
        job.write_text(json.dumps({'capture_path': str(capture.resolve()), 'event': event,
                                   'target': target, 'output': str(output.resolve())}), encoding='utf-8')
        env = dict(os.environ, ZZMI_RDC_REPLAY_JOB=str(job))
        subprocess.run([str(executable.resolve()), '--python', str(Path(__file__).resolve())],
                       env=env, check=True, timeout=300)
        if not status.is_file():
            raise RuntimeError('qrenderdoc exited before reporting replay status.')
        error = json.loads(status.read_text(encoding='utf-8'))['error']
        if error:
            raise RuntimeError(error)


def embedded_main(job):
    try:
        import renderdoc as rd
        replay(rd, **json.loads(job.read_text(encoding='utf-8')), runtime_initialized=True)
        error = None
    except Exception as exc:
        error = f'{type(exc).__name__}: {exc}'
    try:
        job.with_name('status.json').write_text(json.dumps({'error': error}), encoding='utf-8')
    finally:
        raise SystemExit()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture', type=Path)
    parser.add_argument('--event', required=True, help='Captured event ID or last-draw.')
    parser.add_argument('--target', type=int, default=0, help='Bound color slot, 0-7 (default 0).')
    parser.add_argument('--output', type=Path, required=True, help='New directory for target.png and event.json.')
    parser.add_argument('--qrenderdoc', type=Path, help='Use the installed or portable qrenderdoc executable.')
    args = parser.parse_args()
    if args.event != 'last-draw':
        try:
            args.event = int(args.event)
        except ValueError:
            parser.error('--event must be a positive event ID or last-draw')
    try:
        if args.qrenderdoc:
            portable_replay(args.qrenderdoc, args.capture, args.event, args.target, args.output)
        else:
            try:
                import renderdoc as rd
            except (ImportError, OSError) as error:
                parser.exit(2, f'RenderDoc bindings unavailable. Supply --qrenderdoc or use a matching Python runtime: {error}\n')
            replay(rd, args.capture, args.event, args.target, args.output)
    except (OSError, ValueError, RuntimeError, AttributeError, subprocess.SubprocessError) as error:
        parser.exit(1, f'{error}\n')
    print(args.output / 'event.json')


if os.environ.get('ZZMI_RDC_REPLAY_JOB'):
    embedded_main(Path(os.environ['ZZMI_RDC_REPLAY_JOB']))
elif __name__ == '__main__':
    main()
