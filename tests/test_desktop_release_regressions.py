from pathlib import Path
import json
import unittest
ROOT = Path(__file__).resolve().parents[1]
class DesktopReleaseRegressionTests(unittest.TestCase):
 def test_windows_installer_creates_only_three_shortcuts_and_removes_legacy(self):
  source=(ROOT/'install_windows.ps1').read_text(encoding='utf-8')
  for name in ('Ant Legion Universe','MonkeyBot Desktop','Monkey MultiPlayer'): self.assertIn("Name = '"+name+"'",source)
  self.assertNotIn("Name = 'Monkey Emulator'",source);self.assertIn('Monkey Emulator.lnk',source)
 def test_linux_installer_creates_only_three_launchers_and_removes_legacy(self):
  source=(ROOT/'install_linux.sh').read_text(encoding='utf-8')
  for name in ('ant-legion-universe.desktop','monkeybot-desktop.desktop','monkey-multiplayer.desktop'): self.assertIn('"'+name+'"',source)
  self.assertNotIn('write_desktop_entry "monkey-emulator.desktop"',source);self.assertIn('"$APP_DIR/monkey-emulator.desktop"',source)
 def test_desktop_pages_replace_native_dialogs_with_glass_modals(self):
  for relative in ('app/static/index.html','app/static/multiplayer.html'):
   source=(ROOT/relative).read_text(encoding='utf-8')
   self.assertNotRegex(source,r"\b(?:window\.)?(?:prompt|alert|confirm)\s*\(")
   self.assertIn('glass-dialog-backdrop',source);self.assertIn('glassPrompt',source);self.assertIn('glassConfirm',source)
 def test_both_pages_surface_ghost_relay_and_self_healing_controls(self):
  for relative in ('app/static/index.html','app/static/multiplayer.html'):
   source=(ROOT/relative).read_text(encoding='utf-8')
   for value in ('GHOST RUNTIME','1-Click Auto-Setup','Launch Nest','REMOTE RELAY','SELF-HEALING','/api/self-healing/audit','/api/self-healing/adb'): self.assertIn(value,source)
 def test_requested_merged_prs_are_shipped_in_whats_new(self):
  feed=json.loads((ROOT/'data/release_notes.json').read_text(encoding='utf-8'));by_pr={number:card for card in feed.get('cards',[]) for number in card.get('pull_requests',[])}
  for number in (20,25,105,122,144,145):
   self.assertIn(number,by_pr,'PR #'+str(number)+' needs a release card');self.assertEqual(by_pr[number].get('status'),'shipped');self.assertTrue(by_pr[number].get('date'))
 def test_release_sync_is_bounded_and_called_by_release_api(self):
  script=(ROOT/'scripts/sync_release_history.mjs').read_text(encoding='utf-8');api=(ROOT/'app/main.py').read_text(encoding='utf-8')
  self.assertIn('AbortSignal.timeout(1800)',script);self.assertIn('_sync_release_history_metadata()',api);self.assertIn('release_notes.generated.json',api)
if __name__=='__main__': unittest.main()
