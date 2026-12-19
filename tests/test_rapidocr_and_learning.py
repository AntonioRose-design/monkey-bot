import unittest
from unittest import mock
from PIL import Image
from app.screen_inspector import normalize_rapidocr_result, frame_hash64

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
        from app import screen_inspector
        with mock.patch.dict("sys.modules",{"rapidocr_onnxruntime":None}):
            screen_inspector._engine=None
            screen_inspector._engine_error=None
            self.assertIsNone(screen_inspector._get_rapid_ocr())
            screen_inspector._engine_error=None

if __name__=="__main__": unittest.main()
