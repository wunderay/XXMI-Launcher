import gzip
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


class AnimationInventoryTests(unittest.TestCase):
    def setUp(self):
        viewer=Path(__file__).resolve().parents[1]/'tools'/'ZZMIViewer'
        scope=patch.object(sys,'path',[str(viewer),*sys.path])
        scope.start()
        self.addCleanup(scope.stop)
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)

    def test_actor_scope_and_no_partial_actor_capture(self):
        from inventory_animations import classify
        self.assertEqual(classify('Avatar_Female_Size03_Trigger_Ani_MainCity_Sprint_Loop'),('Trigger','base'))
        self.assertEqual(classify('Avatar_Female_Size03_Trigger_NPC_Ani_Idle'),('Trigger','npc:npc'))
        self.assertEqual(classify('Avatar_Female_Size03_Trigger_SkinA_Ani_Idle'),('Trigger','variant:skina'))
        self.assertEqual(classify('Avatar_Female_Size02_AriaRobot_Ani_Idle'),('Aria','form:robot'))
        self.assertEqual(classify('Avatar_Female_Size02_AliceExtra_Ani_Idle'),(None,'AliceExtra'))
        self.assertIsNone(classify('Avatar_Female_Size03_Trigger_Cam_MainCity'))
        self.assertIsNone(classify('Eff_Trigger_Ani_Fire'))

    def test_preserves_patch_and_shipped_identity_and_unresolved_sources(self):
        from inventory_animations import inventory,write_outputs,find_clips
        maps={}
        for layer,area in [('shipped','StreamingAssets'),('patched','Persistent')]:
            source=f'F:/Moved Game/Data/{area}/Blocks/12.blk' if layer=='shipped' else 'ffeeddcc'
            row={'Type':'AnimationClip','Name':'Avatar_Female_Size03_Trigger_Ani_Idle',
                 'Source':source,'PathID':9223372036854775800,'Container':'23','Offset':42}
            path=self.root/(layer+'.json')
            path.write_text(json.dumps({'AssetEntries':[row]},indent=2))
            maps[layer]=path
        scopes={layer:{'indexed_records':1} for layer in maps}
        summary,index=inventory(maps,scopes,'3.4.0')
        self.assertEqual(summary['models_with_base_clips'],1)
        self.assertEqual(summary['models']['Trigger']['base'],2)
        rows=index['models']['Trigger']
        self.assertEqual(index['sources'][rows[0][1]],('patched',None,'ffeeddcc'))
        self.assertEqual(index['sources'][rows[1][1]],('shipped','12.blk',None))
        self.assertEqual(rows[0][2],'9223372036854775800')
        self.assertEqual(summary['layers']['patched']['roster_records_without_block_path'],1)
        write_outputs(self.root,summary,index)
        with gzip.open(self.root/summary['clip_index'],'rt') as stream:
            self.assertEqual(json.load(stream)['models']['Trigger'],rows)
        self.assertNotIn('Moved Game',(self.root/'animation-roster.json').read_text())
        lookup=find_clips(self.root/summary['clip_index'],'trigger','idle',limit=1)
        self.assertEqual(lookup[0]['layer'],'patched')
        self.assertEqual(lookup[0]['path_id'],'9223372036854775800')
        self.assertFalse(find_clips(self.root/summary['clip_index'],'Trigger','Unmatched'))

    def test_incomplete_logs_and_mesh_only_map_do_not_establish_clip_coverage(self):
        from inventory_animations import verified_scan,inventory
        folder=self.root/'blocks'
        folder.mkdir()
        (folder/'123.blk').write_bytes(b'')
        log=self.root/'scan.log'
        log.write_text('[Info] [1/1] Processed 123.blk\n')
        with self.assertRaises(ValueError):
            verified_scan(log,folder)
        log.write_text(log.read_text()+'[Info] Finished building AssetMap with 1 assets.\n')
        scope=verified_scan(log,folder)
        path=self.root/'map.json'
        path.write_text(json.dumps({'AssetEntries':[{'Type':'Mesh'}]},indent=2))
        with self.assertRaisesRegex(ValueError,'no AnimationClip'):
            inventory({'shipped':path},{'shipped':scope},'3.4.0')

    def test_block_override_requires_matching_content_and_exact_object_identity(self):
        from inventory_animations import verified_block_links
        folder=self.root/'ZenlessZoneZero_Data'/'StreamingAssets'/'Blocks'
        folder.mkdir(parents=True)
        block=folder/'3.blk'
        block.write_bytes(b'block')
        proofs={'shipped':{'opaque':{'block':'3.blk','block_sha256':hashlib.sha256(b'block').hexdigest(),
                                    'verified_records':[['A','-1','200',308]]}}}
        links=verified_block_links(proofs,self.root)
        self.assertEqual(links[('shipped','opaque','A','-1','200',308)],'3.blk')
        self.assertNotIn(('shipped','opaque','A','-2','200',308),links)
        block.write_bytes(b'patched')
        with self.assertRaises(ValueError):
            verified_block_links(proofs,self.root)
