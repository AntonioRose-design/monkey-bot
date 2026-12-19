from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import numpy as np
from PIL import Image

from app.routines.base import BaseRoutineStateMachine, UnsafeTapError
from app.ldconsole_supervisor import LDConsoleSupervisor, parse_list2, parse_runninglist
from app.discord_bridge import DiscordBridge
from app.yolo_detector import YoloHudDetector, CLASSES
from tools.train_hud_detector import _auto_label_sidecar, export_dataset


class RoutineBaseTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.image=Image.new("RGB",(200,400),(10,10,10))
        self.taps=[]
        self.machine=BaseRoutineStateMachine("daily_login",capture=lambda:self.image,
            tap=lambda x,y,label:self.taps.append((x,y,label)),swipe=lambda *a,**k:None,
            inspect=lambda:[{"label":"Claim All","x_norm":.5,"y_norm":.5,"confidence":95}],
            failure_dir=self.temp.name,press_back=lambda x,y:self.taps.append((x,y,"back")))

    def test_normalized_tap_and_spending_guard(self):
        self.machine.tap_normalized(.5,.5,"Claim")
        self.assertEqual(self.taps[0][:2],(100,200))
        with self.assertRaises(UnsafeTapError): self.machine.tap_normalized(.5,.5,"Claim $4.99")
        with self.assertRaises(UnsafeTapError): self.machine.tap_normalized(.5,.5,"Growth Weekly Pass")

    def test_ocr_target_and_in_game_back_arrow(self):
        self.machine.tap_ocr_target(["claim"])
        self.assertEqual(self.taps[-1][2],"claim all")
        self.assertTrue(self.machine.press_in_game_back_to(lambda:True))
        self.machine.press_in_game_back_to(lambda:False,max_presses=1)
        self.assertEqual(self.taps[-1],(.075,.042,"back"))

    def test_failure_bundle_contains_trace_and_recent_logs(self):
        self.machine.log("diagnostic marker")
        try: self.machine.run_guarded(lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        except RuntimeError: pass
        files=list(Path(self.temp.name).glob("*.json"))
        self.assertEqual(len(files),1)
        payload=json.loads(files[0].read_text())
        self.assertIn("diagnostic marker",payload["last_logs"])
        self.assertIn("RuntimeError: boom",payload["traceback"])
        self.assertTrue((Path(self.temp.name)/payload["screenshot"]).is_file())


class LDConsoleTests(unittest.TestCase):
    def test_list2_parsing(self):
        rows=parse_list2("0,LD9-0,100,200,1,321,654,0\n1,LD9-1,101,201,0,0,0,0")
        self.assertEqual(len(rows),2); self.assertEqual(rows[0].pid,321)
        self.assertTrue(rows[0].is_running); self.assertFalse(rows[1].is_running)
        self.assertEqual(parse_runninglist("LD9-0\n"),{"ld9-0"})

    def test_reboot_waits_for_android_and_hud_before_resume(self):
        runner=Mock()
        runner.side_effect=[
            Mock(returncode=0,stdout="0,LD9-0,1,2,1,3,4",stderr=""),
            Mock(returncode=0,stdout="LD9-0",stderr=""),
            Mock(returncode=0,stdout="",stderr=""),
            Mock(returncode=0,stdout="",stderr=""),
            Mock(returncode=0,stdout="0,LD9-0,1,2,1,3,4",stderr=""),
            Mock(returncode=0,stdout="LD9-0",stderr=""),
        ]
        supervisor=LDConsoleSupervisor("ldconsole.exe",runner=runner,
            adb_shell=lambda row,cmd:"1",hud_ready=lambda row:True,sleep=lambda _:None)
        resumed=[]
        result=supervisor.recover_after_failures(0,consecutive_failures=3,resume_queue=resumed.append)
        self.assertEqual(result.name,"LD9-0"); self.assertEqual(len(resumed),1)


class DiscordTests(unittest.TestCase):
    def test_payload_and_rate_limit(self):
        bridge=DiscordBridge(webhook_url="https://discord.com/api/webhooks/123/token",min_interval_s=999)
        payload=bridge.embed("Alert","Routine failed",fields=[{"name":"Routine","value":"daily_login"}])
        self.assertEqual(payload["embeds"][0]["fields"][0]["value"],"daily_login")
        bridge._allowed("test")
        self.assertFalse(bridge._allowed("test"))

    def test_inert_when_unconfigured(self):
        bridge=DiscordBridge(webhook_url="",bot_token="")
        self.assertFalse(bridge.configured)
        self.assertEqual(asyncio.run(bridge.send_alert("x","y")),{"sent":False,"reason":"not_configured"})


class YoloAutoCaptureExportTests(unittest.TestCase):
    def test_auto_capture_sidecar_generates_yolo_labels_and_dataset(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "screens"
            output = Path(temp) / "dataset"
            root.mkdir()
            image = root / "capture.png"
            Image.new("RGB", (200, 400)).save(image)
            metadata = {
                "width": 200, "height": 400,
                "buttons": [{
                    "label": "Claim All", "confidence": 95,
                    "bounds": {"left": 50, "top": 100, "width": 40, "height": 20},
                }],
            }
            image.with_suffix(".json").write_text(json.dumps(metadata), encoding="utf-8")
            label = _auto_label_sidecar(image)
            self.assertTrue(label.startswith("2 "))
            train_count, val_count = export_dataset(
                root, output, auto_label_sidecars=True,
            )
            self.assertEqual((train_count, val_count), (1, 1))
            exported = list((output / "labels").rglob("*.txt"))
            self.assertEqual(len(exported), 2)
            self.assertTrue(exported[0].read_text().startswith("2 "))


class YoloTests(unittest.TestCase):
    def test_missing_model_is_graceful(self):
        with tempfile.TemporaryDirectory() as temp:
            detector=YoloHudDetector(Path(temp)/"missing.onnx")
            self.assertFalse(detector.available); self.assertEqual(detector.detect(Image.new("RGB",(64,64))),[])

    def test_yolo_output_parsing(self):
        output=np.zeros((1,4+len(CLASSES),2),dtype=np.float32)
        output[0,:4,0]=[320,320,100,100]; output[0,4,0]=.91
        output[0,:4,1]=[321,321,100,100]; output[0,4,1]=.80
        detections=YoloHudDetector.parse_output(output)
        self.assertEqual(len(detections),1)
        self.assertEqual(detections[0].label,"ladybug_gift")
        self.assertGreater(detections[0].confidence,.9)


if __name__=="__main__": unittest.main()
