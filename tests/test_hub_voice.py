import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from hub_voice import PCM, RATE, ROOT, SCENES, ffmpeg, mux, segment, verify


class VoiceTests(unittest.TestCase):
    def test_all_clips_have_spoken_scripts(self):
        scripts = json.loads((ROOT / "data/hub-voice-text.json").read_text())
        self.assertEqual(set(scripts), {p.stem for p in (ROOT / "media/hubs").glob("*.mp4")})
        for slug, texts in scripts.items():
            with self.subTest(slug=slug):
                self.assertEqual(len(texts), len(SCENES))
                for line in texts:
                    self.assertTrue(line.strip())
                    self.assertNotRegex(line, r"[a-zA-Z0-9]|[А-ЯЁ]{3,}")

    def test_reject_silence(self):
        with self.assertRaises(ValueError):
            segment(bytes(2 * RATE), 5)

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires ffmpeg")
    def test_audio_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "check.mp4"
            parts = [ffmpeg(["-f", "lavfi", "-i", f"sine=frequency={freq}:duration={duration}",
                             *PCM, "-"]) for freq, duration in [(420, 3), (640, 12), (910, 9)]]
            levels = mux(ROOT / "media/hubs/coffee.mp4", out, parts)
            self.assertEqual(len(levels), 3)
            self.assertLess(max(levels) - min(levels), 4)
            self.assertEqual(verify(out), levels)
