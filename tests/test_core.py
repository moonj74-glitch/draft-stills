import base64
import copy
import json
import unittest
from pathlib import Path
from unittest import mock

from draft_stills import core
from draft_stills import (DEFAULT_MODEL, DEFAULT_SIZE, build_edit_body, build_request_body,
                          cost_from_usage, estimated_image_cost, image_prompts, load_shot_list,
                          parse_image_response, require_priced_model, safe_filename)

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

    def test_invalid_or_partial_usage_is_never_free(self):
        for usage in ({}, {"input_tokens": 1}, {"output_tokens": 1},
                      {"input_tokens": 0, "output_tokens": 0},
                      {"input_tokens": -1, "output_tokens": 2},
                      {"input_tokens": True, "output_tokens": 2},
                      {"input_tokens": float("nan"), "output_tokens": 2}):
            with self.subTest(usage=usage):
                self.assertIsNone(cost_from_usage("gpt-image-1", usage))

    def test_parse_rejects_url_and_empty(self):
        with self.assertRaises(ValueError):
            parse_image_response({"data": [{"url": "https://x/y.png"}]})
        with self.assertRaises(ValueError):
            parse_image_response({"data": []})

    def test_safe_filename(self):
        self.assertEqual(safe_filename("Shot 3a", 7), "007_Shot_3a.png")
        self.assertEqual(safe_filename("", 1), "001_shot.png")

    def test_end_frame_prompt_is_not_silently_sent_as_start_prompt(self):
        prompts = image_prompts(SAMPLE["shot_list"])
        hero = next(row for row in prompts if row["shot"] == 2)
        self.assertNotIn("Car gone", hero["prompt"])
        self.assertTrue(hero["prompt"].startswith("Start frame for a motion shot."))

    def test_animation_handoff_inventory_includes_skipped_lipsync(self):
        sample = copy.deepcopy(SAMPLE)
        sample["shot_list"]["sections"][0]["shots"][2]["end_frame_prompt"] = "Singer smiles"
        sample["shot_list"]["sections"][0]["shots"][2]["motion_prompt"] = "Hold"
        rows = core.animation_handoff(sample["shot_list"])
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[2]["shot"], 3)
        self.assertEqual(rows[2]["end_frame_prompt"], "Singer smiles")
        self.assertEqual(rows[2]["motion_prompt"], "Hold")
        self.assertEqual(rows[2]["end_frame_status"], "NOT_GENERATED__ANIMATION_HANDOFF_REQUIRED")
        self.assertNotIn(3, [row["shot"] for row in core.image_prompts(sample["shot_list"])])

    def test_unknown_and_retired_models_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "DO NOT KNOW"):
            require_priced_model("gpt-image-2")
        with self.assertRaisesRegex(ValueError, "retired"):
            require_priced_model("gpt-image-1")

    def test_default_model_is_priced_and_input_is_never_undercounted(self):
        self.assertEqual(require_priced_model(core.DEFAULT_MODEL), (8.0, 30.0))
        # One high 1536x1024 picture: OpenAI lists 1,372 output tokens, $0.04116, before input.
        cost = cost_from_usage(core.DEFAULT_MODEL, {"input_tokens": 0, "output_tokens": 1372})
        self.assertAlmostEqual(cost, 0.04116)
        with_text = cost_from_usage(core.DEFAULT_MODEL, {"input_tokens": 1000, "output_tokens": 1372})
        self.assertGreaterEqual(with_text, 0.04116 + 1000 * 5 / 1_000_000)

    def test_zero_price_is_rejected_before_a_call(self):
        with mock.patch.dict(core.PRICE_PER_MTOK, {"zero-price": (0.0, 1.0)}):
            with self.assertRaisesRegex(ValueError, "invalid"):
                require_priced_model("zero-price")

    def test_estimate_is_explicit_numeric_reserve_not_invented_price(self):
        self.assertIsNone(estimated_image_cost("gpt-image-2"))
        self.assertEqual(estimated_image_cost("gpt-image-2", 0.25), 0.25)
        for bad in (0, -1, 1e-10, float("inf"), float("nan")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                estimated_image_cost("gpt-image-2", bad)


if __name__ == "__main__":
    unittest.main()
