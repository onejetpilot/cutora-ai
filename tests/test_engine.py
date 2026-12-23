import os
from pathlib import Path
import shutil
import tempfile
import unittest

from cutora.engine import EditError, ffmpeg, probe, render, run, silence_scan
from cutora.subtitles import STYLES, safe, stamp, write_ass
from cutora.timeline import Interval, Word, keep_ranges, plan, remap


class TimelineTests(unittest.TestCase):
    def test_pause_guards_and_retime(self):
        words = [Word("Начало", .2, .6), Word("конец", 4.9, 5.3)]
        silences = [Interval(.55, 4.95)]
        for mode in ("light", "smart"):
            cuts = plan(6, words, silences, mode)
            self.assertEqual(len(cuts), 1)
            self.assertGreater(cuts[0].start, words[0].end)
            self.assertLess(cuts[0].end, words[1].start)
            edited = list(remap(words, keep_ranges(6, cuts)))
            self.assertAlmostEqual(edited[1].start, 4.9 - cuts[0].end + cuts[0].start)
        self.assertEqual(plan(6, words, silences, "none"), [])
        self.assertEqual(plan(6, [], [Interval(0, 6)], "smart"), [])

    def test_filler_and_restart_require_confidence_and_isolation(self):
        words = [Word("У нас", .1, .4), Word("эээ", .6, .9), Word("инте-", 1.2, 1.5),
                 Word("интересный", 1.7, 2.2), Word("um", 2.5, 2.7, .7),
                 Word("и", 2.9, 3), Word("ум", 3.2, 3.4)]
        cuts = plan(4, words, [], "smart")
        self.assertEqual([cut.reason for cut in cuts], ["filler", "restart"])
        self.assertEqual([word.text for word in remap(words, keep_ranges(4, cuts))],
                         ["У нас", "интересный", "um", "и", "ум"])
        self.assertEqual(plan(4, words, [], "light"), [])

    def test_subtitle_escaping_and_all_presets(self):
        self.assertEqual(stamp(59.999), "0:01:00.00")
        self.assertNotIn(chr(92), safe(r"x\N{bad}"))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "captions.ass"
            for preset in STYLES:
                with self.subTest(preset=preset):
                    write_ass(path, [Word("Привет", .3, .7), Word("мир", .72, 1)], 320, 240, preset)
                    text = path.read_text(encoding="utf-8")
                    self.assertIn("Dialogue: 0,0:00:00.30", text)
                    self.assertIn("привет", text.lower())
                    self.assertIn("мир", text.lower())


def has_tool(tool):
    return bool(os.environ.get(tool.upper()) or shutil.which(tool))


@unittest.skipUnless(has_tool("ffmpeg") and has_tool("ffprobe"), "Требуются FFmpeg и FFprobe")
class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="Cutora fixtures ")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.folder = Path(cls.tmp.name)
        cls.source = cls.folder / "источник с пробелом.mp4"
        run("ffmpeg", ["-hide_banner", "-loglevel", "error", "-f", "lavfi",
                       "-i", "color=c=0x274537:size=320x240:rate=30:duration=6",
                       "-f", "lavfi", "-i",
                       "aevalsrc=if(between(t\\,1\\,4)\\,0\\,0.15*sin(880*PI*t)):s=48000:d=6",
                       "-c:v", "libx264", "-c:a", "aac", cls.source])
        cls.words = [Word("Начало", .25, .75), Word("конец", 4.3, 5.05)]
        cls.quiet = staticmethod(lambda _: None)
        cls.wav = cls.folder / "sound.wav"
        run("ffmpeg", ["-hide_banner", "-loglevel", "error", "-i", cls.source, "-vn", cls.wav])

    def test_pause_detection_cut_and_restore(self):
        source_duration = probe(self.source)[2]
        silences = silence_scan(self.wav, source_duration)
        self.assertAlmostEqual(silences[0].start, 1, delta=.03)
        self.assertAlmostEqual(silences[0].end, 4, delta=.03)
        cuts = plan(source_duration, self.words, silences, "smart")
        self.assertEqual(len(cuts), 1)
        draft = {"duration": source_duration, "words": [vars(word) for word in self.words],
                 "cuts": [vars(cut).copy() for cut in cuts]}
        output = self.folder / "result.mp4"
        render(self.source, output, draft, ratio="9:16", progress=self.quiet)
        video, audio, actual = probe(output)
        self.assertEqual((video["width"], video["height"], audio["codec_name"]), (1080, 1920, "aac"))
        self.assertAlmostEqual(actual, source_duration - cuts[0].end + cuts[0].start, delta=.08)
        ffmpeg(output, ["-f", "null", "-"])
        draft["cuts"][0]["restored"] = True
        render(self.source, output, draft, progress=self.quiet)
        self.assertAlmostEqual(probe(output)[2], source_duration, delta=.06)

    def test_six_styles_change_frames_and_invalid_input_is_rejected(self):
        source_duration = probe(self.source)[2]
        draft = {"duration": source_duration, "words": [vars(word) for word in self.words], "cuts": []}
        output = self.folder / "styles.mp4"
        hashes = set()
        for style in STYLES:
            with self.subTest(style=style):
                render(self.source, output, draft, style=style, progress=self.quiet)
                frame = ffmpeg(output, ["-ss", "0.4", "-frames:v", 1, "-an", "-f", "md5", "-"])
                hashes.add(frame.stdout.strip())
        self.assertEqual(len(hashes), len(STYLES))
        broken = self.folder / "broken.mp4"
        broken.write_bytes(b"invalid MP4")
        with self.assertRaises(EditError):
            probe(broken)

    def test_audio_enhancement_changes_audio_and_preserves_duration(self):
        duration = probe(self.source)[2]
        draft = {"duration": duration, "words": [], "cuts": []}
        output = self.folder / "audio.mp4"
        hashes = []
        for enhanced in (False, True):
            render(self.source, output, draft, enhance_audio=enhanced, progress=self.quiet)
            hashes.append(ffmpeg(output, ["-vn", "-f", "md5", "-"]).stdout)
            self.assertAlmostEqual(probe(output)[2], duration, delta=.08)
        self.assertNotEqual(*hashes)

