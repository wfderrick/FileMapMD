"""Phase 13 checks use disposable catalogs and fictional county features."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ajera
import matching
import maryland as md
import parcel_map
from indexer import Indexer
from library import AppError, Library
from tests.test_map import _make_county_rows


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'Projects'
        self.db = Library(Path(temp.name) / 'library')
        self.worker = Indexer(self.db)
        self.addCleanup(self.worker.stop)
        self.hub = md.CountyHub(self.db)
        self.addCleanup(self.hub.close)
        self.calvert = self.hub.get('calvert')
        md.sync(self.calvert.path, sample=_make_county_rows())

    def index(self, *paths):
        for name in paths:
            file = self.root / name
            file.parent.mkdir(exist_ok=True, parents=True)
            file.write_bytes(b'fixture')
        existing = self.worker.status()['items']
        if existing:
            self.worker.command(existing[0]['id'], 'scan')
        else:
            self.worker.register(self.root, {'name':'Projects','extensions':['dxf']})
        self.assertTrue(self.worker.run_once())

    def jobs(self, *rows):
        headers = ['Project Number', 'Project Address', 'County', 'Tax Account', 'Project State']
        return ajera.import_rows(self.db, headers, [list(r)+['MD'] for r in rows], ajera.detect_mapping(headers))

    def document(self, name):
        return next(d for d in self.db.search_documents({'q':name})['items'] if d['filename']==name+'.dxf')

    def test_incomplete_account_is_review_only(self):
        self.index("26-0182 Lot/site.dxf")
        self.jobs(("26-0182","1 Main Road","Calvert","3456"))
        self.assertIsNone(self.document("site")["property_id"])
        self.assertEqual(ajera.folder_queue(self.db)["total"],1)

    def test_cross_county(self):
        self.db.create_property(dict(address='10 Example Road', county='Calvert', state='MD', parcel_id='01-123456'))
        self.index('26-0182 Lot/site.dxf')
        self.jobs(('26-0182','220 Different Lane','Charles','01-123456'))
        self.assertIsNone(self.document('site')['property_id'])
        self.assertEqual(ajera.folder_queue(self.db)['total'], 1)

    def test_corrected_job_suspends_inheritance(self):
        self.index('26-0182 Lot/original.dxf')
        self.jobs(('26-0182','10 Example Road','Calvert','01-123456'))
        original = self.document('original')['property_id']
        self.assertTrue(original)
        self.jobs(('26-0182','220 Different Lane','Calvert','01-123457'))
        ajera.match_folders(self.db)
        self.index('26-0182 Lot/later.dxf')
        self.assertIsNone(self.document('later')['property_id'])
        self.assertEqual(self.document('original')['property_id'], original)
        self.assertEqual(ajera.folder_queue(self.db)['total'], 1)

    def test_nested_jobs_one_pass(self):
        self.index('26-0182 Lot/parent.dxf', '26-0182 Lot/26-0183 New/child.dxf')
        with patch.object(ajera,'_linked_files',wraps=ajera._linked_files) as files:
            self.jobs(('26-0182','10 Example Road','Calvert','01-123456'),
                      ('26-0183','220 Different Lane','Calvert','01-123457'))
            self.assertEqual(files.call_count,1)
        self.assertEqual(self.document('parent')['parcel_id'],'01-123456')
        self.assertEqual(self.document('child')['parcel_id'],'01-123457')

    def test_preview_scope_and_stale_membership(self):
        self.index('Share/site.dxf','Share/other.dxf')
        pid = self.db.create_property(dict(address='10 Example Road'))['id']
        filters = {'mode':'folder','q':'site.dxf'}
        group, = matching.unassigned_groups(self.db, filters)['items']
        self.assertEqual((group['count'],group['total_count']),(1,2))
        opts = dict(mode='folder',group_key=group['group_key'],property_id=pid,params=filters)
        with self.assertRaises(AppError):
            matching.assign_group(self.db,self.hub,**opts,preview=group['all_preview'])
        result = matching.assign_group(self.db,self.hub,**opts,preview=group['preview'])
        self.assertEqual(result['count'],1)
        self.assertIsNone(self.document('other')['property_id'])
        matching.undo_batch(self.db,result['batch'])
        self.assertIsNone(self.document('site')['property_id'])
        self.index('Share/later.dxf')
        with self.assertRaises(AppError):
            matching.assign_group(self.db,self.hub,**opts,scope='all',preview=group['all_preview'])

    def test_scan_resumes_and_checks_lot_conflicts(self):
        self.index('Old/05-01-100001.dxf')
        self.index('New/blank.dxf')
        with self.db.connection(write=True) as conn:
            conn.execute("UPDATE document_facts SET subdivision='EXAMPLE ESTATES',lot='2',block='A',section='1' WHERE document_id=1")
        matching.save_settings(self.db,{'auto_assign_exact':True})
        first=matching.suggest_from_counties(self.db,self.hub,limit=1)
        self.assertEqual(first['remaining'],1)
        # The worker normally advances a page after a scan. Simulate a concurrent arrival only.
        with patch.object(matching,'suggest_from_counties'):
            self.index('Later/third.dxf')
        # The scanner refreshes path facts on every walk. Supply the conflicting site again.
        with self.db.connection(write=True) as conn:
            conn.execute("UPDATE document_facts SET subdivision='EXAMPLE ESTATES',lot='2',block='A',section='1' WHERE document_id=1")
        result=matching.suggest_from_counties(self.db,self.hub,limit=1)
        self.assertEqual(result['remaining'],0)
        self.assertEqual(result['auto_assigned'],0)
        self.assertGreater(result['found'],0)
        self.assertTrue(all(r['confidence']=='Review' for r in matching.county_queue(self.db,{})['items']))

    def refresh(self, features, count):
        with patch.object(md,'_read_url',side_effect=[{'count':count},{'features':features}]):
            return md.sync_polygons(self.calvert.path,'calvert')

    def test_truncated_refresh_preserves_holes(self):
        def square(x,w):
            y=38.55
            return [[x-w,y-w],[x-w,y+w],[x+w,y+w],[x+w,y-w],[x-w,y-w]]
        f={'properties':{'ACCTID':'0501100001','OBJECTID':1},'geometry':{'type':'MultiPolygon',
           'coordinates':[[square(-76.61,.01),square(-76.61,.005)],[square(-76.64,.01)]]}}
        self.refresh([f],1)
        with self.assertRaises(AppError):
            self.refresh([dict(f,geometry={'type':'Polygon','coordinates':[square(-76.5,.01)]})],2)
        service=parcel_map.MapService(self.db,self.calvert)
        self.addCleanup(service.close)
        self.assertIsNone(service._local_polygon_at(['calvert'],-76.61,38.55))
        self.assertEqual(service._local_polygon_at(['calvert'],-76.64,38.55),('calvert','01-100001'))
        self.assertEqual(service._local_polygon_at(['calvert'],-76.602,38.55),('calvert','01-100001'))

    def test_filtered_high_and_report(self):
        self.index("Shared/one_05-01-100001.dxf","Shared/two_05-01-100002.dxf")
        filters = {"q":"one_"}
        preview = matching.high_preview(self.db,filters)
        self.assertEqual(preview["count"],1)
        with self.assertRaises(AppError):
            matching.accept_high_county(self.db,self.hub,{},preview=preview["preview"])
        matching.accept_high_county(self.db,self.hub,filters,preview=preview["preview"])
        self.assertEqual(matching.high_preview(self.db,{})["count"],1)
        doc = self.document("one_05-01-100001")
        with self.db.connection(write=True) as conn:
            conn.execute("""INSERT INTO link_reports(report_id,document_id,property_id,reporter,note,reported_at)
                VALUES('report',?,?,'staff','Check lot','2026-12-01')""",(doc["id"],doc["property_id"]))
        self.assertEqual(matching.link_review(self.db)["reports"][0]["note"],"Check lot")
        matching.resolve_report(self.db,"report")
        self.assertEqual(matching.link_review(self.db)["reports"],[])

    def test_undo_survives_rescan(self):
        self.index("26-0182 Lot/site.dxf")
        self.jobs(("26-0182","10 Example Road","Calvert","01-123456"))
        batch = matching.link_review(self.db)["history"][0]["batch"]
        matching.undo_batch(self.db,batch)
        self.index("26-0182 Lot/later.dxf")
        self.assertIsNone(self.document("site")["property_id"])
        self.assertTrue(self.document("later")["property_id"])

    def test_repeated_page_keeps_boundary_index(self):
        feature = {"properties":{"OBJECTID":42,"ACCTID":"0501100001"},
                   "geometry":{"type":"Polygon","coordinates":[[[0,0],[0,1],[1,0],[0,0]]]}}
        with patch.object(md,"POLYGON_BATCH",1), patch.object(md,"_read_url",
                side_effect=[{"count":2},{"features":[feature]},{"features":[feature]}]):
            with self.assertRaisesRegex(AppError,"Repeated"):
                md.sync_polygons(self.calvert.path,"calvert")

    def test_staff_jurisdictions(self):
        meta=json.loads((Path(__file__).resolve().parents[1]/'staff'/'jurisdictions.json').read_text())
        self.assertEqual(meta,{s:sorted(names) for s,names in md._COUNTY_MATCHERS.items()})
        self.assertEqual(len(meta),24)
