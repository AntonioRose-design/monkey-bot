import unittest
import tempfile
import os
from pathlib import Path
from io import BytesIO
from unittest import mock
from PIL import Image
from app.screen_inspector import normalize_rapidocr_result, frame_hash64
from app.database import initialize_database
from app.auto_harvester import AutoHarvester
from app import template_matcher

class RapidOCRLearningTests(unittest.TestCase):
    def test_polygon_normalization_and_sort(self):
        rows=[
            ([[30,30],[50,30],[50,42],[30,42]]," Claim ",0.91),
            ([[5,5],[20,5],[20,16],[5,16]],"Gift",0.875),
        ]
        got=normalize_rapidocr_result(rows,(100,100))
        self.assertEqual([x["text"] for x in got],["Gift","Claim"])
        self.assertEqual(got[0],{"text":"Gift","left":5,"top":5,"width":15,"height":11,"confidence":87.5})
    def test_frame_hash_changes_when_pixels_change(self):
        a=Image.new("RGB",(320,480),"black")
        b=a.copy()
        b.paste("white",(100,100,220,300))
        self.assertEqual(frame_hash64(a),frame_hash64(a.copy()))
        self.assertNotEqual(frame_hash64(a),frame_hash64(b))
    def test_rapidocr_import_missing_returns_none(self):
        # screen_inspector delegates to ocr_second_pass (rapidocr 3.x
        # first, legacy package only if present): with both absent the
        # engine is None and rapidocr_words reports unavailable (None),
        # never a fabricated empty success.
        from app import ocr_second_pass, screen_inspector
        with mock.patch.dict("sys.modules",{"rapidocr":None,"rapidocr_onnxruntime":None}):
            ocr_second_pass.reset_engine_cache()
            try:
                self.assertIsNone(screen_inspector._get_rapid_ocr())
                self.assertIsNone(screen_inspector.rapidocr_words(Image.new("RGB",(64,64),"white")))
            finally:
                ocr_second_pass.reset_engine_cache()

    def test_frame_cache_reuses_ocr_and_invalidates_changed_pixels(self):
        with tempfile.TemporaryDirectory() as tmp:
            harvester=AutoHarvester(Path(tmp))
            calls=[]
            def fake_ocr(image,include_words=False):
                calls.append(1)
                words=[{"text":"Gift","left":2,"top":3,"width":20,"height":10,"confidence":90}]
                return [],"Gift","fake",words
            harvester._ocr_scan=fake_ocr
            def png(image):
                out=BytesIO(); image.save(out,format="PNG"); return out.getvalue()
            first=Image.new("RGB",(80,120),"black")
            harvester.inspect_live_frame("slot-1",png(first))
            harvester.inspect_live_frame("slot-1",png(first.copy()))
            changed=first.copy(); changed.paste("white",(20,20,60,80))
            harvester.inspect_live_frame("slot-1",png(changed))
            self.assertEqual(len(calls),2)

    def test_verified_anchor_crop_and_reinforcement_persist(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path=str(Path(tmp)/"anchors.sqlite")
            old=os.environ.get("MONKEY_BOT_DB")
            os.environ["MONKEY_BOT_DB"]=db_path
            original_dir=template_matcher.TEMPLATE_DIR
            try:
                template_matcher.TEMPLATE_DIR=Path(tmp)/"templates"
                initialize_database(db_path)
                image=Image.new("RGB",(100,100),"black")
                image.paste("white",(20,20,60,60))
                path=template_matcher.save_template_crop(image,"nest_claim",(0.2,0.2,0.6,0.6))
                self.assertTrue(path.is_file())
                template_matcher.reinforce_learned_anchor("nest_hud","claim",0.4,0.4,verified=True)
                template_matcher.reinforce_learned_anchor("nest_hud","claim",0.42,0.41,verified=True)
                anchor=template_matcher.get_learned_anchor("nest_hud","claim")
                self.assertEqual(anchor["success_count"],2)
                self.assertEqual(anchor["fail_count"],0)
                self.assertAlmostEqual(anchor["x_norm"],0.41)
            finally:
                template_matcher.TEMPLATE_DIR=original_dir
                if old is None: os.environ.pop("MONKEY_BOT_DB",None)
                else: os.environ["MONKEY_BOT_DB"]=old

    def test_tesseract_path_is_used_when_rapidocr_is_unavailable(self):
        from types import SimpleNamespace
        from app import ocr_second_pass
        fake_module=SimpleNamespace(
            Output=SimpleNamespace(DICT="dict"),
            pytesseract=SimpleNamespace(tesseract_cmd=""),
            image_to_data=lambda *a,**k: {
                "text":["Claim"],"conf":["91"],"left":[20],"top":[30],
                "width":[80],"height":[24],"block_num":[1],"par_num":[1],"line_num":[1]
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            harvester=AutoHarvester(Path(tmp))
            with mock.patch.object(ocr_second_pass,"rapidocr_words_compat",return_value=None), \
                 mock.patch.object(ocr_second_pass,"second_pass_rapidocr",return_value=[]), \
                 mock.patch.dict("sys.modules",{"pytesseract":fake_module}), \
                 mock.patch.object(harvester,"_tesseract_command",return_value="fake-tesseract"):
                regions,text,status,words=harvester._ocr_scan(Image.new("RGB",(100,100),"white"),include_words=True)
        self.assertEqual(status,"available")
        self.assertEqual(text,"Claim")
        self.assertEqual(words[0]["text"],"Claim")

if __name__=="__main__": unittest.main()
