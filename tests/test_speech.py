import os
from pathlib import Path
import tempfile
import unittest

from cutora.engine import analyze, probe, render


@unittest.skipUnless(os.environ.get("CUTORA_E2E_FIXTURES"), "Нужны синтетические видео, см. README")
class SpeechTests(unittest.TestCase):
    def test_bilingual_pipeline_and_silence(self):
        folder = Path(os.environ["CUTORA_E2E_FIXTURES"])
        model = os.environ.get("CUTORA_MODEL", "base")
        with tempfile.TemporaryDirectory() as directory:
            for language, expected in (("en", "pause"), ("ru", "видео")):
                with self.subTest(language=language):
                    source = folder / (language + ".mp4")
                    project = analyze(source, model_name=model)
                    self.assertEqual(project["language"], language)
                    self.assertTrue(any(expected in word["text"].lower() for word in project["words"]), project)
                    self.assertTrue(any(cut["reason"] == "pause" for cut in project["cuts"]), project)
                    self.assertTrue(all(0 <= word["start"] < word["end"] <= project["duration"]
                                        for word in project["words"]))
                    output = Path(directory) / (language + "-edited.mp4")
                    render(source, output, project, style="karaoke")
                    self.assertLess(probe(output)[2], project["duration"] - 1)
            silent = analyze(folder / "silent.mp4", model_name=model)
            self.assertEqual(silent["words"], [])
            self.assertEqual(silent["cuts"], [])
