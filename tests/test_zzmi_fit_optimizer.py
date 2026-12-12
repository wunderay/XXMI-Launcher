"""Synthetic CPU-only coverage of the ZZMI fit optimizer."""
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/perf"))
import optimize_zzmi_fit as tool


def fixture():
    ns = "$\\CharacterBodySliders\\"
    rows = ["namespace = Demo", "; Café", "[ResourceVertices]", "type = Buffer",
            "stride = 40", r"filename = Files\Mesh.buf", "[ResourceAFResize0Input]",
            "type = Buffer", "stride = 40", "format = R32_FLOAT", r"filename = Files\Mesh.buf"]
    rows.append("[Constants]")
    for n in (0, 1):
        rows.extend([f"global $afr_used{n} = 0", f"global $afr_done{n} = -1"])
    rows.append("[Present]")
    for n in (0, 1):
        rows.extend([f"if $afr_used{n} && $afr_done{n} != {ns}rev1",
                     f"run = CommandListAFResize{n}", f"$afr_done{n} = {ns}rev1",
                     "endif", f"post $afr_used{n} = 0"])
    for n in (0, 1):
        output = f"ResourceAFResize{n}Output"
        rows.extend([f"[TextureOverrideExample{n}]", f"$afr_used{n} = 1",
                     f"if {ns}changed1 && $afr_done{n} >= 0",
                     f"vb0 = {output}", "else", "vb0 = ResourceVertices", "endif",
                     f"[{output}]", "type = Buffer", "stride = 40", "format = R32_FLOAT",
                     f"[CommandListAFResize{n}]", "cs-u5 = copy ResourceAFResize0Input ; copy",
                     f"run = CustomShaderAFResize{n}", f"{output} = copy cs-u5",
                     "cs-u5 = null", "cs-t52 = null", "cs-t53 = null", "cs-t54 = null",
                     f"[CustomShaderAFResize{n}]"])
        rows.extend(f"{slot} = {ns}f1_{i}" for i, slot in enumerate(
            "x90 y90 z90 w90 x91 y91 z91 w91 x92".split()))
        rows.extend(["cs = ../CharacterBodySliders/Geometry/SmoothRegionalFit256.hlsl",
                     "cs-t52 = ref ResourceEVBodyField0", "dispatch = 1, 1, 1", "post cs-t52 = null"])
    return ("\r\n".join(rows) + "\r\n").encode("utf-8-sig")


class FitOptimizerTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.mods = self.base / "Mods"
        self.ini = self.mods / "Example" / "example.INI"
        self.buf = self.ini.parent / "Files" / "Mesh.buf"
        self.buf.parent.mkdir(parents=True)
        self.buf.write_bytes(bytes(80))
        self.ini.write_bytes(fixture())

    def test_default_is_dry_run(self):
        stream = io.StringIO()
        with redirect_stdout(stream):
            tool.main(["--mods", str(self.mods)])
        report = json.loads(stream.getvalue())
        self.assertTrue(report["dry_run"])
        self.assertEqual((report["shared_inputs"], report["shared_lods"]), (1, 1))
        self.assertEqual(list(self.base.iterdir()), [self.mods])
        self.assertEqual(self.ini.read_bytes(), fixture())

    def test_stage_and_repeat(self):
        target = self.base / "review"
        result = tool.audit(self.mods, target)
        self.assertEqual(result["changed"], 1)
        proposal = target / self.ini.relative_to(self.mods)
        data = proposal.read_bytes()
        self.assertEqual([p for p in target.rglob("*") if p.is_file()], [proposal])
        self.assertTrue(data.startswith(fixture().split(b"[ResourceVertices]")[0]))
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""))
        self.assertIn(b"cs-u5 = copy ResourceVertices ; copy", data)
        self.assertIn(b"[ResourceVertices]\r\nformat = R32_FLOAT\r\n", data)
        self.assertEqual(data.count(b"vb0 = ResourceAFResize0Output"), 2)
        self.assertEqual(data.count(b"vb0 = ResourceVertices"), 2)
        self.assertEqual(data.count(b"dispatch = "), 1)
        self.assertEqual(self.ini.read_bytes(), fixture())
        self.assertEqual(self.buf.read_bytes(), bytes(80))
        self.ini.write_bytes(data)
        self.assertEqual(tool.audit(self.mods)["changed"], 0)

    def test_unknown_use_or_unsafe_source(self):
        for data in (fixture()+b"cs-t7 = ResourceVertices\r\n",
                     fixture().replace(b"Files\\Mesh.buf", b"..\\Files\\Mesh.buf"),
                     fixture().replace(b"stride = 40", b"stride = 24")):
            self.ini.write_bytes(data)
            self.assertEqual(tool.audit(self.mods)["changed"], 0)
        self.ini.write_bytes(fixture())
        self.buf.write_bytes(b"truncated")
        self.assertEqual(tool.audit(self.mods)["changed"], 0)

    def test_namespaces_and_disabled(self):
        other = self.mods / "other.ini"
        for declaration in (b"namespace = demo", b"vb0 = Resource\\Demo\\Vertices"):
            other.write_bytes(declaration)
            self.assertEqual(tool.audit(self.mods)["changed"], 0)
        other.rename(self.mods / "DISABLED_other.ini")
        self.assertEqual(tool.audit(self.mods)["changed"], 1)

    def test_incompatible_dispatch_and_external_reference(self):
        for data in (fixture().replace(b"dispatch = 1", b"dispatch = 2", 1),
                     fixture()+b"run = CommandList\\Demo\\AFResize1\r\n"):
            self.ini.write_bytes(data)
            result = tool.audit(self.mods)
            self.assertEqual((result["shared_inputs"], result["shared_lods"]), (1, 0))

    def test_refuse_overlap_and_existing_destination(self):
        existing = self.base / "existing"
        existing.mkdir()
        for path in (self.mods, self.mods/"output", self.base, existing):
            with self.assertRaises(ValueError):
                tool.audit(self.mods, path)
        self.assertFalse((self.mods/"output").exists())
        self.assertEqual(self.ini.read_bytes(), fixture())


if __name__ == "__main__":
    unittest.main()
