import gzip
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from public_data import public_pack, write_pack
from refresh_public import refresh_public, REVIEWED_REPLACEMENTS
from build_static import build
from catalog import compile_catalog
from adapters import arena


def pack(provider, observations=None):
    return {'provider':provider,'retrieved_at':'2026-10-28T00:00:00Z',
            'sources':[{'id':provider,'name':provider,'url':'https://example.org','license':'CC BY 4.0'}],
            'benchmarks':[{'id':'test','name':'Test','source_url':'https://example.org','unit':'%'}],
            'observations':observations or [{'benchmark_id':'test','model':'Example model','score':50,'source_url':'https://example.org','evaluator':'Epoch AI','provenance':'internal'}]}


class PublicationTests(unittest.TestCase):
    def test_unapproved_provider_rejected(self):
        for provider in ('aa','swebench','vals','terminalbench','unknown'):
            with self.assertRaises(ValueError):public_pack(pack(provider))
        changed=pack('arena');changed['sources'][0]['license']='CC BY-NC 4.0'
        with self.assertRaises(ValueError):public_pack(changed)

    def test_epoch_external_data_cannot_escape_through_auxiliary_fields(self):
        source=pack('epoch')
        source['observations'].extend([{**source['observations'][0],'provenance':'external-via-epoch','score':99},
                                       {**source['observations'][0],'evaluator':'Other evaluator','score':98}])
        source['eci_inputs']=[{'performance':99}]
        source['visualization_data']=[{'id':'epoch-eci-adjusted-inputs','data':[{'performance':99}]},
                                      {'id':'epoch-edi-fit-parameters','data':[{'difficulty':120}]}]
        approved=public_pack(source)
        self.assertEqual(len(approved['observations']),1)
        self.assertNotIn('eci_inputs',approved)
        self.assertEqual([v['id'] for v in approved['visualization_data']],['epoch-edi-fit-parameters'])
        self.assertEqual(public_pack(approved),approved)

    def test_failed_or_partial_update_preserves_previous(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            for name in ('arena','epoch'):write_pack(pack(name),root/'data/public')
            before=(root/'data/public/arena.json').read_bytes()
            def broken(fetch):raise ValueError('source unavailable')
            status=refresh_public(root,{'arena':broken,'epoch':lambda f:pack('epoch')},lambda:None)
            self.assertEqual((root/'data/public/arena.json').read_bytes(),before)
            self.assertTrue(status['sources'][0]['retained_previous'])
            changed=pack('epoch');changed['observations'][0]['benchmark_id']='new'
            status=refresh_public(root,{'arena':lambda f:pack('arena'),'epoch':lambda f:changed},lambda:None)
            self.assertEqual(status['sources'][1]['status'],'error')

    def test_agent_index_units_survive_public_filter_catalog_and_static_build(self):
        source=pack('arena')
        source['benchmarks'], source['observations'] = [], []
        for config in ('agent_capability', 'agent_task_outcome', 'agent_tool_efficiency', 'agent'):
            benchmarks, observations=arena.parse_rows(config, [{'model_name':'Model', 'index_score':1241.12,
                'index_score_ci_lower':1235.91, 'index_score_ci_upper':1246.32,
                'raw_score':0.983, 'score':-0.12, 'score_ci_lower':-0.2, 'score_ci_upper':-0.04}])
            if config == 'agent':
                benchmarks[0]['unit']='%'  # Legacy seed label still needs migration.
            source['benchmarks'].extend(benchmarks)
            source['observations'].extend(observations)
        approved=public_pack(source)
        expected={'arena-agent-capability-overall':'score', 'arena-agent-task-outcome-overall':'score',
                  'arena-agent-tool-efficiency-overall':'score', 'arena-agent-overall':'pp'}
        self.assertEqual({b['id']:b['unit'] for b in approved['benchmarks']},expected)
        self.assertEqual(public_pack(approved),approved)
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'data/sources').mkdir(parents=True)
            (root/'data/sources/arena.json').write_text(json.dumps(source))
            catalog=compile_catalog(root)
            self.assertEqual({b['id']:b['unit'] for b in catalog['benchmarks']},expected)
            (root/'app').mkdir();(root/'app/index.html').write_text('<div id="app"></div>')
            (root/'icon.svg').write_text('<svg/>');(root/'THIRD_PARTY_NOTICES.md').write_text('Attribution')
            write_pack(source,root/'data/public');write_pack(pack('epoch'),root/'data/public')
            build(root)
            catalog=json.loads(gzip.decompress((root/'dist/data/catalog.json.gz').read_bytes()))
            self.assertEqual({b['id']:b['unit'] for b in catalog['benchmarks'] if b['provider']=='arena'},expected)
            scores={o['benchmark_id']:o['score'] for o in catalog['observations'] if o['provider']=='arena'}
            self.assertEqual(scores['arena-agent-overall'],-12)
            self.assertEqual(scores['arena-agent-capability-overall'],1241.12)

    def test_static_build_ignores_private_sources_and_uses_relative_urls(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'app').mkdir();(root/'app/index.html').write_text('<div id="app"></div>')
            (root/'icon.svg').write_text('<svg/>');(root/'THIRD_PARTY_NOTICES.md').write_text('Attribution')
            (root/'data/sources').mkdir(parents=True)
            (root/'data/sources/aa.json').write_text(json.dumps(pack('aa')))
            for name in ('arena','epoch'):write_pack(pack(name),root/'data/public')
            result=build(root)
            catalog=json.loads(gzip.decompress((root/'dist/data/catalog.json.gz').read_bytes()))
            self.assertEqual(set(o['provider'] for o in catalog['observations']),{'arena','epoch'})
            self.assertEqual(result['observations'],2)
            self.assertNotIn('/api/',(root/'dist/config.js').read_text())
            self.assertTrue(catalog['publication']['commercial_reuse_only'])
            self.assertEqual(set(p.name for p in (root/'dist/data/snapshots').iterdir()),{'arena.json.gz','epoch.json.gz'})

    def test_reviewed_task_replacement_requires_published_successor(self):
        old, new = next(iter(REVIEWED_REPLACEMENTS['epoch'].items()))
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            previous=pack('epoch')
            previous['observations'][0]['benchmark_id']=old
            previous['benchmarks'][0]['id']=old
            write_pack(previous,root/'data/public')
            for bid, expected in [('unreviewed-task','error'), (new,'ok')]:
                current=pack('epoch')
                current['observations'][0]['benchmark_id']=bid
                current['benchmarks'][0]['id']=bid
                status=refresh_public(root,{'arena':lambda f:pack('arena'),'epoch':lambda f:current},lambda:None)
                self.assertEqual(status['sources'][1]['status'],expected)
                saved=json.loads((root/'data/public/epoch.json').read_text())
                self.assertEqual(saved['observations'][0]['benchmark_id'],old if expected=='error' else new)

    def test_only_the_reviewed_mirrorcode_run_can_disappear(self):
        bid = 'epoch-mirrorcode-0-1-196'
        withdrawn = 'beEmcaWF8wxsWTLD5bMYxi'
        for runs, remaining, expected in [
            ([withdrawn], 4, 'ok'),
            (['different-run'], 4, 'error'),
            ([None], 4, 'error'),
            ([withdrawn, 'different-run'], 8, 'error'),
            ([withdrawn], 3, 'error'),
        ]:
            with self.subTest(runs=runs, remaining=remaining), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                current = pack('epoch')
                row = current['observations'][0]
                current['observations'] = [dict(row, model=str(i)) for i in range(remaining)]
                previous = pack('epoch')
                previous['benchmarks'].append(dict(previous['benchmarks'][0], id=bid))
                previous['observations'] = current['observations'] + [
                    dict(row, benchmark_id=bid, source_record_id=run) for run in runs
                ]
                write_pack(previous, root/'data/public')
                status = refresh_public(root, {'arena': lambda f: pack('arena'), 'epoch': lambda f: current}, lambda: None)
                self.assertEqual(status['sources'][1]['status'], expected)
                saved = json.loads((root/'data/public/epoch.json').read_text())
                self.assertEqual(saved, public_pack(current if expected == 'ok' else previous))

    def test_reviewed_replacement_keeps_other_loss_guards(self):
        old, new = next(iter(REVIEWED_REPLACEMENTS['epoch'].items()))
        for other_loss in [False, True]:
            with self.subTest(other_loss=other_loss), tempfile.TemporaryDirectory() as directory:
                root=Path(directory)
                previous=pack('epoch')
                previous['benchmarks']=[{**previous['benchmarks'][0],'id':bid} for bid in [old,'other-task']]
                previous['observations']=[{**previous['observations'][0],'benchmark_id':old,'model':str(i)} for i in range(10)]
                if other_loss:
                    previous['observations'].append({**previous['observations'][0],'benchmark_id':'other-task'})
                write_pack(previous,root/'data/public')
                before=(root/'data/public/epoch.json').read_bytes()
                current=pack('epoch')
                current['benchmarks'][0]['id']=new
                current['observations']=[{**current['observations'][0],'benchmark_id':new,'model':str(i)}
                                         for i in range(10 if other_loss else 1)]
                status=refresh_public(root,{'arena':lambda f:pack('arena'),'epoch':lambda f:current},lambda:None)
                self.assertEqual(status['sources'][1]['status'],'error')
                self.assertEqual((root/'data/public/epoch.json').read_bytes(),before)
