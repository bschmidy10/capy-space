"""Voice labels in meeting notes: grouping lines into voices, echo removal across tracks, and naming speakers."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import meetings  # noqa: E402
import speakers  # noqa: E402


def unit(seed, base=None, noise=0.15):
    rng = np.random.default_rng(seed)
    v = (base if base is not None else rng.standard_normal(512)) + noise * rng.standard_normal(512)
    return (v / np.linalg.norm(v)).astype(np.float32)


class FilterBankTests(unittest.TestCase):
    def test_shape_and_mean_removed(self):
        x = np.random.default_rng(0).standard_normal(16000).astype(np.float32) * 0.1
        f = speakers.fbank(x)
        self.assertEqual(f.shape, (98, 80))  # Kaldi: 25 ms frames every 10 ms, edges snipped
        self.assertLess(float(np.abs(f.mean(axis=0)).max()), 1e-4)

    def test_too_short(self):
        self.assertEqual(speakers.fbank(np.zeros(100, np.float32)).shape, (0, 80))

    def test_no_model_means_no_print(self):
        with patch.object(speakers, "_root", Path("/nonexistent")):
            self.assertIsNone(speakers.voice_print((np.ones(32000, np.int16) * 1000).tobytes()))
            self.assertFalse(speakers.available())


class ClusterTests(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(1)
        self.a, self.b, self.c = (rng.standard_normal(512) for _ in range(3))

    def test_groups_by_voice(self):
        rows = [unit(i, base) for i, base in enumerate([self.a, self.b, self.a, self.c, self.b, self.a])]
        groups = speakers.cluster(np.stack(rows))
        self.assertEqual(len(set(groups)), 3)
        self.assertEqual(groups[0], groups[2])
        self.assertEqual(groups[0], groups[5])
        self.assertEqual(groups[1], groups[4])

    def test_limit_forces_merges(self):
        rows = np.stack([unit(i) for i in range(12)])
        self.assertLessEqual(len(set(speakers.cluster(rows, limit=4))), 4)

    def test_live_assignment(self):
        voices = speakers.Voices("system")
        got = [voices.assign(v) for v in (unit(1, self.a), unit(2, self.b), unit(3, self.a), None)]
        self.assertEqual(got, [0, 1, 0, 0])  # a short line follows the voice that spoke last
        self.assertEqual(voices.label(1), "Speaker 2")

    def test_settle_relabels_and_forgets_prints(self):
        voices = speakers.Voices("system")
        segs = []
        for i, base in enumerate([self.b, self.a, self.b, None]):
            s = {"t": float(i), "who": "Speaker 9", "text": "x", "src": "system"}
            segs.append(s)
            voices.remember(s, None if base is None else unit(i, base))
        segs.append({"t": 5.0, "who": "You", "text": "y", "src": "mic"})
        self.assertEqual(voices.settle(segs, "Others"), 2)
        self.assertEqual([s["who"] for s in segs], ["Speaker 1", "Speaker 2", "Speaker 1", "Speaker 1", "You"])
        self.assertEqual(voices.prints, [])

    def test_settle_one_voice_keeps_track_label(self):
        voices = speakers.Voices("system")
        segs = [{"t": float(i), "who": "Speaker 1", "text": "x", "src": "system"} for i in range(3)]
        for i, s in enumerate(segs):
            voices.remember(s, unit(i, self.a))
        voices.settle(segs, "Others")
        self.assertEqual({s["who"] for s in segs}, {"Others"})


class RecorderTests(unittest.TestCase):
    def recorder(self):
        rec = meetings.Recorder()
        rec.current = {"id": "abcdefabcdef", "segments": [], "sources": "both"}
        rec.revision = 0
        return rec

    def test_echo_from_speakers_dropped_across_voice_labels(self):
        rec = self.recorder()
        self.assertIsNotNone(rec.add("Speaker 2", 3.0, "Let's ship the beta on Friday", src="system"))
        self.assertIsNone(rec.add("You", 3.5, "let's ship the beta on friday", src="mic"))
        self.assertEqual([s["who"] for s in rec.current["segments"]], ["Speaker 2"])

    def test_echo_arriving_first_is_replaced(self):
        rec = self.recorder()
        rec.add("You", 3.0, "Let's ship the beta on Friday", src="mic")
        seg = rec.add("Speaker 1", 3.2, "Let's ship the beta on Friday", src="system")
        self.assertEqual(rec.current["segments"], [seg])
        self.assertEqual(seg["src"], "system")

    def test_legacy_labels_still_dedupe(self):
        rec = self.recorder()
        rec.add("Others", 3.0, "hello there everyone")
        self.assertIsNone(rec.add("You", 3.0, "hello there everyone"))

    def test_audio_ring_keeps_recent_audio(self):
        rec = self.recorder()
        track = meetings.Track(rec, "system", "Others")
        second = np.full(16000, 7, np.int16).tobytes()
        for _ in range(meetings.Track.AUDIO_KEEP + 5):
            track.keep_audio(second)
        self.assertAlmostEqual(track.audio_t0, 5.0)
        self.assertEqual(len(track.audio_between(10.0, 12.0)), 2 * 16000 * 2)
        self.assertEqual(track.audio_between(0.0, 4.0), b"")


class NamingTests(unittest.TestCase):
    def setUp(self):
        self.saved = (meetings._cfg, meetings._ensure_llm)
        meetings._cfg, meetings._ensure_llm = {"llm_model": "x", "llm_url": "http://127.0.0.1:1"}, lambda cfg: None

    def tearDown(self):
        meetings._cfg, meetings._ensure_llm = self.saved

    def meeting(self, **extra):
        return {"id": "abcdefabcdef", "started": 0, "segments": [
            {"t": 0, "who": "You", "text": "Thanks for joining, Dana."},
            {"t": 2, "who": "Speaker 1", "text": "Happy to be here."},
            {"t": 4, "who": "Speaker 2", "text": "Hi all, quick update from me."}], **extra}

    def test_names_said_in_the_meeting_are_kept_invented_ones_are_not(self):
        m = self.meeting()
        reply = json.dumps({"Speaker 1": "Dana", "Speaker 2": "Bob"})
        with patch.object(meetings, "_llm", return_value=reply) as llm:
            meetings.name_speakers(m)
        self.assertEqual(m["speakers"], {"Speaker 1": {"name": "Dana", "by": "capy"}})
        self.assertIn('"Speaker 1", "Speaker 2"', llm.call_args.args[0][1]["content"])
        self.assertIn("Dana: Happy to be here.", meetings.transcript_text(m))

    def test_calendar_attendees_count_as_known(self):
        m = self.meeting(calendar={"attendees": [{"name": "Bob Lee"}]})
        with patch.object(meetings, "_llm", return_value='{"Speaker 2": "Bob Lee"}'):
            meetings.name_speakers(m)
        self.assertEqual(m["speakers"]["Speaker 2"]["name"], "Bob Lee")

    def test_user_names_are_not_asked_about_or_replaced(self):
        m = self.meeting(speakers={"Speaker 1": {"name": "Dee", "by": "user"}, "Speaker 2": {"name": "Sam", "by": "user"}})
        with patch.object(meetings, "_llm") as llm:
            meetings.name_speakers(m)
        llm.assert_not_called()
        self.assertEqual(meetings.speaker_name(m, "Speaker 1"), "Dee")

    def test_one_name_is_not_given_to_two_voices(self):
        m = self.meeting()
        with patch.object(meetings, "_llm", return_value='{"Speaker 1": "Dana", "Speaker 2": "Dana"}'):
            meetings.name_speakers(m)
        self.assertNotIn("Speaker 2", m["speakers"])


if __name__ == "__main__":
    unittest.main()
