"""Replay known pre-skin compute passes on an independent Windows D3D11 device."""
from contextlib import ExitStack
import ctypes as c
from hashlib import sha256
import sys

P, U, ref = c.c_void_p, c.c_uint32, c.byref

# Only compile reviewed shader source. The offline viewer never loads binary
# shaders, external includes, or arbitrary code referenced by a mod.
PROGRAMS = {
    '1ec6d7e19d37b4ba20b2c9112d87df99a735f7b013d45802710a8728a6a98638': ('stock_floor', 1024),
    '52c33d886ecbd842e20e1b15d1d31b0bf3dddaffe23893a6b55e677a15d770e4': ('regional', 256),
    'b8140d67bc13df29fb2207a7a9e348fcfb5aaf2f273389b8472baffd7302cd33': ('regional', 1024),
    'de91d373ae9b547541237bbc13dc554265540ea817be786bda7237977f5d84c7': ('regional', 1024),
    'ffddf6d5c1b516b68be15ae5d72eed621acb85deb1ffb4e1daa828be0254401f': ('regional', 256),
    'a64879b319606b4b5d864bed2bdda48e9782ea2932b41554db6a2584101f09b0': ('stock_floor', 1024),
    'af7eac7574427977f0de9c533758f022d93e279196f2e3da15f5f259153a83b7': ('regional', 1024),
    '017b3a6febcd6d0d48f4ee88a857ba992484822902a80c5243c6137e687fface': ('regional', 256),
    '6b9d4b3b8ac4e958649442f359ff0826f89f4a3fa1acc3113c9d0f21df8feb42': ('stock_floor', 1024),
    '2144d60b136d244b674c81e7c8382e31cb0c6479ae49da05d1fcfb1d03cd3de8': ('skeletal', 1024),
    '68c79d1883e06020857e1a8f8b115cb1b4505bf1fec52f50618bfe1c2db2a55e': ('shapes', 64),
}


class Data(c.Structure):
    _fields_ = [('data', P), ('pitch', U), ('slice_pitch', U)]


def _method(obj, index, result, *types):
    table = c.cast(obj, c.POINTER(c.POINTER(P))).contents
    function = c.WINFUNCTYPE(result, P, *types)(table[index])
    return lambda *args: function(obj, *args)


def _check(hr):
    if hr < 0:
        raise ValueError(f'D3D11 slider preview failed (HRESULT 0x{hr & 0xffffffff:08x}).')


def _own(stack, obj):
    stack.callback(_method(obj, 2, U))
    return obj


def _create(stack, device, index, types, *args):
    result = P()
    _check(_method(device, index, c.c_long, *types, P)(*args, ref(result)))
    return _own(stack, result)


def identify(source, kind):
    digest = sha256(source).hexdigest()
    found, width = PROGRAMS.get(digest, (None, None))
    if found != kind:
        raise ValueError('Unsupported or changed body shader. Verify its source before previewing it.')
    return digest, width


class FitDevice:
    """Created and used only on the viewer's render thread."""
    def __init__(self):
        if sys.platform != 'win32':
            raise ValueError('Body shader preview requires Windows and Direct3D 11.')
        self.shaders = {}
        self.device, self.context = P(), P()
        factory = c.WinDLL('d3d11').D3D11CreateDevice
        factory.argtypes = [P, U, P, U, P, U, U, P, P, P]
        _check(factory(None, 1, None, 0, None, 0, 7, ref(self.device), None, ref(self.context)))
        self.resources = ExitStack()
        _own(self.resources, self.device)
        _own(self.resources, self.context)

    def close(self):
        self.resources.close()

    def _compile(self, source, digest):
        if digest not in self.shaders:
            compile_shader = c.WinDLL('d3dcompiler_47').D3DCompile
            compile_shader.argtypes = [P, c.c_size_t, P, P, P, P, P, U, U, P, P]
            blob, errors = P(), P()
            with ExitStack() as stack:
                status = compile_shader(source, len(source), None, None, None, b'main', b'cs_5_0',
                                        0x8000, 0, ref(blob), ref(errors))
                if errors:
                    _own(stack, errors)
                _check(status)
                _own(stack, blob)
                self.shaders[digest] = _create(
                    self.resources, self.device, 18, [P, c.c_size_t, P],
                    _method(blob, 3, P)(), _method(blob, 4, c.c_size_t)(), None)
        return self.shaders[digest]

    def run(self, kind, source, vertices, buffers, steps, groups):
        """Dispatch from pristine bytes each time, then read back all ten floats per vertex."""
        digest, width = identify(source, kind)
        if not len(vertices) or len(vertices) % 40 or not 1 <= groups <= 65535:
            raise ValueError('Invalid slider position stream or dispatch size.')
        if groups * width < len(vertices) // 40:
            raise ValueError('Slider dispatch leaves some vertices unprocessed.')
        program = self._compile(source, digest)
        device, ctx = self.device, self.context
        bind = _method(ctx, 67, None, U, U, P)
        output = _method(ctx, 68, None, U, U, P, P)
        dispatch = _method(ctx, 41, None, U, U, U)
        with ExitStack() as stack:
            def buffer(data, flags, stride=0):
                desc = (U * 6)(len(data), 0, flags, 0, 0x40 if stride else 0, stride)
                initial = Data(c.cast(c.c_char_p(data), P), 0, 0)
                return _create(stack, device, 3, [P, P], ref(desc), ref(initial))

            structured = kind == 'shapes'
            result = buffer(vertices, 128, 40 if structured else 0)
            view = _create(stack, device, 8, [P, P], result, None if structured else
                           ref((U * 5)(41, 1, 0, len(vertices)//4, 0)))  # R32_FLOAT UAV
            inputs = {key: _create(stack, device, 7, [P, P], buffer(data, 8, stride), None)
                      for key, (data, stride) in buffers.items()}
            stage = _create(stack, device, 3, [P, P], ref((U * 6)(len(vertices), 3, 0, 0x20000, 0, 0)), None)
            with ExitStack() as bindings:
                _method(ctx, 69, None, P, P, U)(program, None, 0)
                output(5, 1, ref(view), None)
                bindings.callback(output, 5, 1, ref(P()), None)
                for params, slots in steps:
                    if len(params) != 128 * 16:
                        raise ValueError('Invalid slider parameter buffer.')
                    data = Data(c.cast(c.c_char_p(params), P), len(params), len(params))
                    tex = _create(stack, device, 4, [P, P], ref((U * 8)(128, 1, 1, 2, 0, 8, 0, 0)), ref(data))
                    srv = _create(stack, device, 7, [P, P], tex, None)
                    for slot, resource in [(120, srv), *((s, inputs[k]) for s, k in slots.items())]:
                        bind(slot, 1, ref(resource))
                        bindings.callback(bind, slot, 1, ref(P()))
                    dispatch(groups, 1, 1)
            _method(ctx, 47, None, P, P)(stage, result)
            mapped = Data()
            _check(_method(ctx, 14, c.c_long, P, U, U, U, P)(stage, 0, 1, 0, ref(mapped)))
            stack.callback(_method(ctx, 15, None, P, U), stage, 0)
            return c.string_at(mapped.data, len(vertices))
