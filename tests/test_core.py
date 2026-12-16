import base64
import json
import unittest
from pathlib import Path

from draft_stills import (build_request_body, image_prompts, load_shot_list,
                          parse_image_response, safe_filename)

SAMPLE = {
    "shot_list": {
        "song_title": "Test Song",
        "sections": [
            {"section": "Verse 1", "shots": [
                {"shot": 1, "kind": "still", "image_prompt": "Porch at dusk, 16:9"},
                {"shot": 2, "kind": "hero_motion", "image_prompt": "Car on a dirt road", "end_frame_prompt": "Car gone"},
                {"shot": 3, "kind": "lip_sync", "image_prompt": "Singer front-facing", "lyric_line": "hello"},
            ]},
        ],
    }
}


class CoreTests(unittest.TestCase):
    def test_prompts_skip_lipsync_and_prefix_hero(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.json"
            p.write_text(json.dumps(SAMPLE), encoding="utf-8")
            prompts = image_prompts(load_shot_list(p))
        self.assertEqual([x["shot"] for x in prompts], [1, 2])
        self.assertTrue(prompts[1]["prompt"].startswith("Start frame for a motion shot."))

    def test_request_body_shape(self):
        b = build_request_body("porch at dusk", "1792x1024")
        self.assertEqual(b["model"], "gpt-image-1")
        self.assertEqual(b["size"], "1792x1024")
        self.assertEqual(b["n"], 1)

    def test_parse_b64_response(self):
        raw = b"\x89PNG fake"
        payload = {"data": [{"b64_json": base64.b64encode(raw).decode()}]}
        self.assertEqual(parse_image_response(payload), raw)

    def test_parse_rejects_url_and_empty(self):
        with self.assertRaises(ValueError):
            parse_image_response({"data": [{"url": "https://x/y.png"}]})
        with self.assertRaises(ValueError):
            parse_image_response({"data": []})

    def test_safe_filename(self):
        self.assertEqual(safe_filename("Shot 3a", 7), "007_Shot_3a.png")
        self.assertEqual(safe_filename("", 1), "001_shot.png")


if __name__ == "__main__":
    unittest.main()
