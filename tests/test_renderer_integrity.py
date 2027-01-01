#!/usr/bin/env python3
"""Offline CLI regressions: synthetic transcript fixtures only."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RENDER = Path(__file__).resolve().parents[1] / "scripts" / "render_transcript.py"


class RendererIntegrity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.out = self.root / "out"

    def write(self, name, content):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        return p

    def render(self, path, *options):
        original = path.read_bytes()
        result = subprocess.run(
            [sys.executable, str(RENDER), str(path), "--output-dir", str(self.out), *options],
            capture_output=True, text=True,
        )
        self.assertEqual(path.read_bytes(), original, "raw input changed")
        return result

    def success(self, path, *options):
        result = self.render(path, *options)
        self.assertEqual(result.returncode, 0, result.stderr)
        md, txt = self.out / "transcript.md", self.out / "transcript.txt"
        self.assertEqual(result.stdout.splitlines(), [str(md), str(txt)])
        return md.read_text(encoding="utf-8"), txt.read_text(encoding="utf-8")

    def reject(self, path, *options):
        before = {p.name: p.read_bytes() for p in self.out.glob("*") if p.is_file()}
        result = self.render(path, *options)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("error:", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        after = {p.name: p.read_bytes() for p in self.out.glob("*") if p.is_file()}
        self.assertEqual(after, before, "rejected request altered outputs")

    def test_raw_exact_output_name(self):
        self.reject(self.write("out/transcript.txt", "untouched raw"))

    def test_raw_hardlink_to_markdown(self):
        source = self.write("raw.txt", "untouched raw")
        self.out.mkdir()
        try:
            os.link(source, self.out / "transcript.md")
        except OSError as exc:
            self.skipTest(f"hardlink not supported: {exc}")
        self.reject(source)

    def test_raw_symlink_to_plain_output(self):
        source = self.write("raw.txt", "untouched raw")
        self.out.mkdir()
        try:
            (self.out / "transcript.txt").symlink_to(source)
        except OSError as exc:
            self.skipTest(f"symlink not supported: {exc}")
        self.reject(source)

    def test_outputs_alias_each_other(self):
        source = self.write("raw.txt", "untouched raw")
        existing = self.write("out/transcript.md", "previous result")
        try:
            os.link(existing, self.out / "transcript.txt")
        except OSError as exc:
            self.skipTest(f"hardlink not supported: {exc}")
        self.reject(source)

    def test_source_file_metadata_cannot_be_overwritten(self):
        media = self.write("out/transcript.md", b"synthetic media bytes")
        source = self.write("raw.txt", "untouched raw")
        self.reject(source, "--source-file", str(media))
        self.assertEqual(media.read_bytes(), b"synthetic media bytes")

    def test_one_blocked_destination_preserves_existing_pair(self):
        self.write("out/transcript.md", "prior Markdown")
        (self.out / "transcript.txt").mkdir()
        source = self.write("raw.txt", "new body")
        self.reject(source)
        self.assertTrue((self.out / "transcript.txt").is_dir())

    def test_regular_previous_outputs_may_be_replaced(self):
        self.write("out/transcript.md", "prior markdown")
        self.write("out/transcript.txt", "prior text")
        md, txt = self.success(self.write("raw.txt", "new result"))
        self.assertEqual(txt, "new result\n")
        self.assertIn("## 連續全文\n\nnew result", md)

    def test_srt_numeric_first_line_and_note_payload(self):
        md, txt = self.success(self.write("raw.srt",
            "1\n00:00:00,000 --> 00:00:01,200\n123\nNOTE is spoken here\n\n"
            "2\n00:00:01,200 --> 00:00:02,400\n456\n"))
        self.assertEqual(txt, "[00:00:00,000–00:00:01,200] 123 NOTE is spoken here\n"
                              "[00:00:01,200–00:00:02,400] 456\n")
        self.assertIn("## 連續全文\n\n123 NOTE is spoken here 456", md)

    def test_vtt_short_timestamps_and_comment_cue_boundaries(self):
        source = (
            "\ufeffWEBVTT - synthetic\nKind: captions\n\n"
            "NOTE private metadata\nignored line\n\n"
            "STYLE\n::cue { color: lime; }\n\n"
            "REGION\nid:fred\n\n"
            "first-cue\n00:00.000 --> 00:01.250 align:start\n100\nNOTE is spoken\n\n"
            "second-cue\n00:01.250 --> 00:02.500\nFinish\n"
        )
        md, txt = self.success(self.write("raw.vtt", source))
        self.assertEqual(txt, "[00:00.000–00:01.250] 100 NOTE is spoken\n"
                              "[00:01.250–00:02.500] Finish\n")
        self.assertIn("## 連續全文\n\n100 NOTE is spoken Finish", md)
        for excluded in ("private metadata", "ignored line", "first-cue", "Region", "::cue"):
            self.assertNotIn(excluded, txt)

    def test_unparsed_caption_block_rejected(self):
        self.reject(self.write("raw.srt", "1\n00:00:00,000 --> 00:00:01,200\nvalid\n\n"
                                             "2\nbad timing\nwould be lost\n"))

    def test_vtt_cue_without_header_separator_rejected(self):
        self.reject(self.write("raw.vtt", "WEBVTT\n00:00.000 --> 00:01.000\nfirst\n\n"
                                             "00:01.000 --> 00:02.000\nsecond\n"))

    def test_vtt_cue_without_comment_separator_rejected(self):
        self.reject(self.write("raw.vtt", "WEBVTT\n\nNOTE comment\n00:00.000 --> 00:01.000\nfirst\n\n"
                                             "00:01.000 --> 00:02.000\nsecond\n"))

    def test_plain_timestamped_words_remain_separate(self):
        md, txt = self.success(self.write("raw.txt", "[00:00.0–00:01.0] ship\n"
                                                      "[00:01.0–00:02.0] now\n"))
        self.assertEqual(txt, "[00:00.0–00:01.0] ship\n[00:01.0–00:02.0] now\n")
        self.assertIn("## 連續全文\n\nship now", md)

    def test_plain_mixed_lines_do_not_disappear(self):
        md, txt = self.success(self.write("raw.txt", "before\n[00:00.0–00:01.0] cue\nafter\n"))
        self.assertEqual(txt, "before\n[00:00.0–00:01.0] cue\nafter\n")
        self.assertIn("## 連續全文\n\nbefore cue after", md)

    def test_untimed_bracket_not_treated_as_timestamp(self):
        md, txt = self.success(self.write("raw.txt", "[聽不清楚] 接下來"))
        self.assertEqual(txt, "[聽不清楚] 接下來\n")
        self.assertNotIn("**[聽不清楚]**", md)
        self.assertIn("時間碼：來源未提供", md)

    def test_invalid_json_not_fallback_plain_text(self):
        self.reject(self.write("raw.json", '{"segments": ['))

    def test_json_without_transcript_rejected(self):
        self.reject(self.write("raw.json", '{"metadata":"not speech"}'))

    def test_json_invalid_timing_rejected(self):
        for start, end in [(True, 2), (-1, 2), (5, 2), ("not-time", 2), (0, None), ("00:60", "01:01")]:
            with self.subTest(start=start, end=end):
                self.reject(self.write("raw.json", json.dumps({"segments": [{"start": start, "end": end, "text": "word"}]})))

    def test_nonfinite_json_time_rejected(self):
        self.reject(self.write("raw.json", '{"segments":[{"start":NaN,"end":2,"text":"word"}]}'))

    def test_json_rounding_carries_minutes_and_hours(self):
        md, txt = self.success(self.write("raw.json", json.dumps({"segments":[
            {"start":59.96,"end":60.3,"text":"first"},
            {"start":3599.96,"end":3600.3,"text":"second","speaker":"A"},
        ]})))
        self.assertEqual(txt, "[01:00.0–01:00.3] first\n[01:00:00.0–01:00:00.3] A: second\n")
        self.assertIn("## 連續全文\n\nfirst second", md)

    def test_valid_nested_json_and_speaker_labels(self):
        md, txt = self.success(self.write("raw.json", json.dumps({"results":[
            {"utterances":[{"startTime":"00:00:01.000","endTime":"00:00:02.125","speaker_label":"B","transcript":"alpha"}]}
        ]})))
        self.assertEqual(txt, "[00:00:01.000–00:00:02.125] B: alpha\n")
        self.assertIn("## 連續全文\n\nalpha", md)

    def test_invalid_utf8_does_not_invent_replacement_character(self):
        self.reject(self.write("raw.txt", b"some\xffraw"))

    def test_bom_and_crlf_are_supported(self):
        md, txt = self.success(self.write("raw.txt", "\ufeffone\r\ntwo\r\n"))
        self.assertEqual(txt, "one two\n")
        self.assertIn("## 連續全文\n\none two", md)

    def test_plain_text_keeps_numbers_and_note_word(self):
        md, txt = self.success(self.write("raw.txt", "123\nNOTE spoken\n"))
        self.assertEqual(txt, "123 NOTE spoken\n")
        self.assertIn("時間碼：來源未提供", md)

if __name__ == "__main__":
    unittest.main(verbosity=2)
