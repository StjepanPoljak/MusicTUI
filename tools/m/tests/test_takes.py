"""Tests for take management and take-aware playback mixing."""

import json
import os
import shutil
import sys
import tempfile
import textwrap
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import takes  # noqa: E402
from rec import plan  # noqa: E402
from render import wavio  # noqa: E402
from song import compile_song, load  # noqa: E402

SONG = """
    song "t"
    tempo 120  meter 4/4  grid 4
    pattern p
      kick x...
    section verse 2 bars p
    section chorus 2 bars p
    arrange verse chorus
"""
RATE = 48000


def make_song_dir():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "song.txt")
    with open(path, "w") as f:
        f.write(textwrap.dedent(SONG))
    return d, path


def write_fake_take(take_dir, frames=1000, rate=RATE, file_start=0, latency=0,
                    section=None):
    os.makedirs(take_dir, exist_ok=True)
    audio = np.ones((frames, 1), np.float32) * 0.5
    wavio.write(os.path.join(take_dir, "di.wav"), audio, rate)
    meta = {
        "take": int(os.path.basename(take_dir)),
        "file_start_sample": file_start,
        "latency_frames": latency,
        "rate": rate,
        "frames": frames,
        "section": section,
    }
    with open(os.path.join(take_dir, "take.json"), "w") as f:
        json.dump(meta, f)


class TakeState(unittest.TestCase):
    def setUp(self):
        self.dir, self.path = make_song_dir()
        self.addCleanup(shutil.rmtree, self.dir)
        self.td = takes.takes_dir(self.path)

    def test_empty_state(self):
        st = takes.TakeState.load(self.td)
        self.assertIsNone(st.song_take)
        self.assertEqual(st.section_takes, {})

    def test_save_load_roundtrip(self):
        st = takes.TakeState(song_take=3, section_takes={"verse": 1, "chorus": 2})
        st.save(self.td)
        st2 = takes.TakeState.load(self.td)
        self.assertEqual(st2.song_take, 3)
        self.assertEqual(st2.section_takes, {"verse": 1, "chorus": 2})

    def test_corrupt_state_file(self):
        os.makedirs(self.td, exist_ok=True)
        with open(os.path.join(self.td, "state.json"), "w") as f:
            f.write("not json{{{")
        st = takes.TakeState.load(self.td)
        self.assertIsNone(st.song_take)


class TakeListing(unittest.TestCase):
    def setUp(self):
        self.dir, self.path = make_song_dir()
        self.addCleanup(shutil.rmtree, self.dir)
        self.td = takes.takes_dir(self.path)

    def test_list_song_takes(self):
        write_fake_take(os.path.join(self.td, "001"))
        write_fake_take(os.path.join(self.td, "002"))
        os.makedirs(os.path.join(self.td, "sections", "verse", "001"))
        result = takes.list_song_takes(self.path)
        self.assertEqual([t.num for t in result], [1, 2])
        self.assertTrue(all(t.section is None for t in result))

    def test_list_section_takes(self):
        write_fake_take(os.path.join(self.td, "sections", "verse", "001"), section="verse")
        write_fake_take(os.path.join(self.td, "sections", "verse", "002"), section="verse")
        write_fake_take(os.path.join(self.td, "sections", "chorus", "001"), section="chorus")
        vt = takes.list_section_takes(self.path, "verse")
        self.assertEqual([t.num for t in vt], [1, 2])
        self.assertTrue(all(t.section == "verse" for t in vt))
        ct = takes.list_section_takes(self.path, "chorus")
        self.assertEqual([t.num for t in ct], [1])

    def test_next_take_number(self):
        n, d = takes.next_take_number(self.path)
        self.assertEqual(n, 1)
        n, d = takes.next_take_number(self.path)
        self.assertEqual(n, 2)
        n, d = takes.next_take_number(self.path, "verse")
        self.assertEqual(n, 1)
        self.assertIn("sections", d)

    def test_delete_take(self):
        write_fake_take(os.path.join(self.td, "001"))
        ts = takes.list_song_takes(self.path)
        self.assertEqual(len(ts), 1)
        takes.delete_take(self.path, ts[0])
        self.assertEqual(takes.list_song_takes(self.path), [])

    def test_delete_take_cleans_empty_section_dir(self):
        write_fake_take(os.path.join(self.td, "sections", "verse", "001"), section="verse")
        ts = takes.list_section_takes(self.path, "verse")
        takes.delete_take(self.path, ts[0])
        sd = os.path.join(self.td, "sections", "verse")
        self.assertFalse(os.path.exists(sd))


class TakeActivation(unittest.TestCase):
    def setUp(self):
        self.dir, self.path = make_song_dir()
        self.addCleanup(shutil.rmtree, self.dir)
        self.td = takes.takes_dir(self.path)
        write_fake_take(os.path.join(self.td, "001"))
        write_fake_take(os.path.join(self.td, "002"))
        write_fake_take(os.path.join(self.td, "sections", "verse", "001"), section="verse")
        write_fake_take(os.path.join(self.td, "sections", "verse", "002"), section="verse")

    def test_no_active_song_take_by_default(self):
        self.assertIsNone(takes.active_song_take(self.path))

    def test_set_active_song_take(self):
        takes.set_active_song_take(self.path, 2)
        t = takes.active_song_take(self.path)
        self.assertIsNotNone(t)
        self.assertEqual(t.num, 2)

    def test_clear_active_song_take(self):
        takes.set_active_song_take(self.path, 1)
        takes.set_active_song_take(self.path, None)
        self.assertIsNone(takes.active_song_take(self.path))

    def test_section_take_falls_back_to_latest(self):
        # no explicit activation -> latest take
        t = takes.active_section_take(self.path, "verse")
        self.assertIsNotNone(t)
        self.assertEqual(t.num, 2)

    def test_section_take_explicit_activation(self):
        takes.set_active_section_take(self.path, "verse", 1)
        t = takes.active_section_take(self.path, "verse")
        self.assertEqual(t.num, 1)

    def test_section_take_none_when_no_takes(self):
        self.assertIsNone(takes.active_section_take(self.path, "chorus"))


class MixTake(unittest.TestCase):
    """Test that take audio lands at the right sample offset in the buffer."""

    def test_basic_alignment(self):
        # buffer represents song samples 0..999 (play_from=0, countin=0)
        buf = np.zeros((1000, 2), np.float32)
        # take: 100 frames, file_start=200, latency=0
        # -> take sample 0 is at song sample 200, so buf index 200
        take = np.ones((100, 1), np.float32) * 0.5
        result = plan.mix_take(buf, take, RATE, file_start=200, latency=0,
                               play_from=0, countin=0, rate=RATE)
        self.assertAlmostEqual(float(result[200, 0]), 0.5)
        self.assertAlmostEqual(float(result[299, 0]), 0.5)
        self.assertAlmostEqual(float(result[199, 0]), 0.0)
        self.assertAlmostEqual(float(result[300, 0]), 0.0)

    def test_latency_shifts_earlier(self):
        buf = np.zeros((1000, 2), np.float32)
        # file_start=200, latency=64 -> take sample 0 at song sample 136
        take = np.ones((100, 1), np.float32) * 0.5
        result = plan.mix_take(buf, take, RATE, file_start=200, latency=64,
                               play_from=0, countin=0, rate=RATE)
        self.assertAlmostEqual(float(result[136, 0]), 0.5)
        self.assertAlmostEqual(float(result[135, 0]), 0.0)

    def test_countin_offset(self):
        # buffer has 100 frames of count-in, then song starts at play_from=0
        # buf index 0 = song sample -100, buf index 100 = song sample 0
        buf = np.zeros((1100, 2), np.float32)
        take = np.ones((100, 1), np.float32) * 0.5
        # take at song sample 0 -> buf index 100
        result = plan.mix_take(buf, take, RATE, file_start=0, latency=0,
                               play_from=0, countin=100, rate=RATE)
        self.assertAlmostEqual(float(result[100, 0]), 0.5)
        self.assertAlmostEqual(float(result[99, 0]), 0.0)

    def test_play_from_offset(self):
        # playback starts at song sample 500 (play_from=500, no countin)
        # buf index 0 = song sample 500
        buf = np.zeros((500, 2), np.float32)
        take = np.ones((100, 1), np.float32) * 0.5
        # take at song sample 600 -> buf index 100
        result = plan.mix_take(buf, take, RATE, file_start=600, latency=0,
                               play_from=500, countin=0, rate=RATE)
        self.assertAlmostEqual(float(result[100, 0]), 0.5)
        self.assertAlmostEqual(float(result[99, 0]), 0.0)

    def test_clipping_at_buffer_start(self):
        buf = np.zeros((100, 2), np.float32)
        # take starts before the buffer
        take = np.ones((200, 1), np.float32) * 0.5
        result = plan.mix_take(buf, take, RATE, file_start=-100, latency=0,
                               play_from=0, countin=0, rate=RATE)
        # take sample 100 lands at buf index 0
        self.assertAlmostEqual(float(result[0, 0]), 0.5)
        self.assertAlmostEqual(float(result[99, 0]), 0.5)

    def test_clipping_at_buffer_end(self):
        buf = np.zeros((100, 2), np.float32)
        take = np.ones((200, 1), np.float32) * 0.5
        result = plan.mix_take(buf, take, RATE, file_start=50, latency=0,
                               play_from=0, countin=0, rate=RATE)
        self.assertAlmostEqual(float(result[50, 0]), 0.5)
        self.assertAlmostEqual(float(result[99, 0]), 0.5)

    def test_stereo_take(self):
        buf = np.zeros((1000, 2), np.float32)
        take = np.stack([np.ones(100) * 0.5, np.ones(100) * 0.25], axis=1).astype(np.float32)
        result = plan.mix_take(buf, take, RATE, file_start=0, latency=0,
                               play_from=0, countin=0, rate=RATE)
        self.assertAlmostEqual(float(result[0, 0]), 0.5)
        self.assertAlmostEqual(float(result[0, 1]), 0.25)

    def test_gain(self):
        buf = np.zeros((1000, 2), np.float32)
        take = np.ones((100, 1), np.float32) * 0.5
        result = plan.mix_take(buf, take, RATE, file_start=0, latency=0,
                               play_from=0, countin=0, rate=RATE, gain_db=-6.0)
        expected = 0.5 * (10 ** (-6 / 20))
        self.assertAlmostEqual(float(result[0, 0]), expected, places=5)

    def test_wrong_rate_skipped(self):
        buf = np.zeros((1000, 2), np.float32)
        take = np.ones((100, 1), np.float32) * 0.5
        result = plan.mix_take(buf, take, 44100, file_start=0, latency=0,
                               play_from=0, countin=0, rate=RATE)
        self.assertAlmostEqual(float(np.abs(result).max()), 0.0)

    def test_completely_outside_buffer(self):
        buf = np.zeros((100, 2), np.float32)
        take = np.ones((100, 1), np.float32) * 0.5
        # take is entirely after the buffer ends
        result = plan.mix_take(buf, take, RATE, file_start=5000, latency=0,
                               play_from=0, countin=0, rate=RATE)
        self.assertAlmostEqual(float(np.abs(result).max()), 0.0)


class BuildPlaybackWithTakes(unittest.TestCase):
    def setUp(self):
        self.dir, self.path = make_song_dir()
        self.addCleanup(shutil.rmtree, self.dir)
        # create a minimal render
        from render.click import render_click
        comp = compile_song(load(self.path))
        rdir = os.path.join(self.dir, "render")
        length = comp.length_time + 1
        render_click(comp, rdir, RATE, length)
        n = round(length * RATE)
        wavio.write(os.path.join(rdir, "drums.wav"),
                    np.zeros((n, 2), np.float32), RATE)
        self.comp = comp
        self.render = plan.load_render(comp, self.path)
        self.td = takes.takes_dir(self.path)

    def test_no_takes_gives_plain_backing(self):
        start = plan.plan_start(self.render.markers, None, 1, 0)
        buf = plan.build_playback_with_takes(self.render, start, self.path, 0.0, None)
        expected = plan.backing(self.render, start, 0.0, None)
        np.testing.assert_array_equal(buf, expected)

    def test_song_take_overrides_sections(self):
        # section take on verse
        write_fake_take(os.path.join(self.td, "sections", "verse", "001"),
                        frames=1000, file_start=0, section="verse")
        takes.set_active_section_take(self.path, "verse", 1)
        # song take
        write_fake_take(os.path.join(self.td, "001"), frames=2000, file_start=0)
        takes.set_active_song_take(self.path, 1)

        start = plan.plan_start(self.render.markers, None, 1, 0)
        buf = plan.build_playback_with_takes(self.render, start, self.path, 0.0, None)
        # song take has 2000 frames of 0.5, section take has 1000 frames of 0.5
        # if song take overrides, samples 1000-1999 should be 0.5 (from song take)
        # if both played, samples 0-999 would be 1.0
        self.assertAlmostEqual(float(buf[500, 0]), 0.5)  # not 1.0

    def test_per_section_takes_when_no_song_take(self):
        write_fake_take(os.path.join(self.td, "sections", "verse", "001"),
                        frames=500, file_start=0, section="verse")
        takes.set_active_section_take(self.path, "verse", 1)

        start = plan.plan_start(self.render.markers, None, 1, 0)
        buf = plan.build_playback_with_takes(self.render, start, self.path, 0.0, None)
        self.assertAlmostEqual(float(buf[0, 0]), 0.5)
        self.assertAlmostEqual(float(buf[499, 0]), 0.5)
        self.assertAlmostEqual(float(buf[500, 0]), 0.0)

    def test_only_section_filters(self):
        write_fake_take(os.path.join(self.td, "sections", "verse", "001"),
                        frames=500, file_start=0, section="verse")
        write_fake_take(os.path.join(self.td, "sections", "chorus", "001"),
                        frames=500, file_start=48000, section="chorus")
        takes.set_active_section_take(self.path, "verse", 1)
        takes.set_active_section_take(self.path, "chorus", 1)

        start = plan.plan_start(self.render.markers, None, 1, 0)
        # only verse
        buf = plan.build_playback_with_takes(self.render, start, self.path, 0.0, None,
                                              only_section="verse")
        self.assertAlmostEqual(float(buf[0, 0]), 0.5)
        # chorus take at sample 48000 should NOT be present
        self.assertAlmostEqual(float(buf[48000, 0]), 0.0)


if __name__ == "__main__":
    unittest.main()
