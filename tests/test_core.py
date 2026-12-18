import base64
import json
import unittest
from pathlib import Path

from draft_stills import (DEFAULT_MODEL, DEFAULT_SIZE, build_edit_body, build_request_body,
                          cost_from_usage, image_prompts, load_shot_list, parse_image_response,
                          safe_filename)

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
        b = build_request_body("porch at dusk", DEFAULT_SIZE)
        self.assertEqual(b["model"], DEFAULT_MODEL)  # gpt-image-1 retired 2026-10-23
        self.assertNotEqual(DEFAULT_MODEL, "gpt-image-1")
        self.assertEqual(b["size"], "1536x1024")  # 1792x1024 is not a current-model size
        self.assertEqual(b["n"], 1)

    def test_edit_body_posts_to_edits_endpoint(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            ref = Path(d) / "ref.png"
            ref.write_bytes(b"\x89PNG")
            url, ctype, body = build_edit_body("prompt", [ref])
        self.assertEqual(url, "https://api.openai.com/v1/images/edits")
        self.assertIn(b'name="image[]"', body)

    def test_parse_b64_response(self):
        raw = b"\x89PNG fake"
        payload = {"data": [{"b64_json": base64.b64encode(raw).decode()}],
                   "usage": {"input_tokens": 10, "output_tokens": 2000, "total_tokens": 2010}}
        png, usage = parse_image_response(payload)
        self.assertEqual(png, raw)
        self.assertEqual(usage["output_tokens"], 2000)

    def test_cost_from_usage_known_vs_unknown_model(self):
        usage = {"input_tokens": 1_000_000, "output_tokens": 1_000_000}
        self.assertAlmostEqual(cost_from_usage("gpt-image-1", usage), 8.0 + 32.0)
        self.assertIsNone(cost_from_usage("gpt-image-2", usage))  # price DO NOT KNOW -> None, not 0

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
