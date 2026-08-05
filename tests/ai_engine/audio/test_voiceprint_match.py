import unittest

import numpy as np

from ai_engine.audio.voiceprint import (
    cosine_similarity,
    l2_normalize,
    match_speakers,
)


class VoiceprintMatchTests(unittest.TestCase):
    def test_l2_normalize_unit_length(self):
        v = l2_normalize(np.array([3.0, 4.0]))
        self.assertAlmostEqual(float(np.linalg.norm(v)), 1.0, places=5)

    def test_cosine_identical_is_one(self):
        a = np.array([0.1, 0.2, 0.3])
        self.assertAlmostEqual(cosine_similarity(a, a), 1.0, places=5)

    def test_match_returns_best_role_above_threshold(self):
        doc = l2_normalize(np.array([1.0, 0.0, 0.0]))
        nur = l2_normalize(np.array([0.0, 1.0, 0.0]))
        library = [
            {"role": "doctor", "embedding": doc.tolist()},
            {"role": "nurse", "embedding": nur.tolist()},
        ]
        embeddings = {"SPEAKER_00": doc}  # 与 doctor 完全一致
        out = match_speakers(embeddings, library, threshold=0.5)
        self.assertEqual(out["SPEAKER_00"][0], "doctor")
        self.assertAlmostEqual(out["SPEAKER_00"][1], 1.0, places=4)

    def test_match_below_threshold_excluded(self):
        a = l2_normalize(np.array([1.0, 0.0]))
        b = l2_normalize(np.array([0.0, 1.0]))  # 正交, cos=0
        library = [{"role": "doctor", "embedding": a.tolist()}]
        out = match_speakers({"SPEAKER_00": b}, library, threshold=0.5)
        self.assertNotIn("SPEAKER_00", out)

    def test_empty_library_returns_empty(self):
        a = l2_normalize(np.array([1.0, 0.0]))
        self.assertEqual(match_speakers({"S0": a}, [], threshold=0.5), {})


if __name__ == "__main__":
    unittest.main()
