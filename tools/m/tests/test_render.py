import json
import os
import shutil
import struct
import sys
import tempfile
import textwrap
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from render import build_synthdefs, load_kit, osc, render_drums, wavio  # noqa: E402
from render.click import SOUNDS, beat_kind, click_audio, markers_doc, render_click  # noqa: E402
from render.drums import FLAM_GAP, lane_score  # noqa: E402
from render.kit import Voice  # noqa: E402
from song import SongError, compile_song, parse_text  # noqa: E402

HAVE_SC = bool(shutil.which("scsynth") and shutil.which("sclang"))


def comp(text):
    return compile_song(parse_text(textwrap.dedent(text)))


def decode_score(data: bytes):
    """[(time, address, args)] — just enough OSC decoding for the tests."""
    out, pos = [], 0
    while pos < len(data):
        (size,) = struct.unpack(">i", data[pos:pos + 4])
        b = data[pos + 4:pos + 4 + size]
        pos += 4 + size
        assert b[:8] == b"#bundle\0"
        t = struct.unpack(">Q", b[8:16])[0] / (1 << 32)
        p = 16
        while p < len(b):
            (ms,) = struct.unpack(">i", b[p:p + 4])
            out.append((t,) + _decode_msg(b[p + 4:p + 4 + ms]))
            p += 4 + ms
    return out


def _str(b, p):
    end = b.index(b"\0", p)
    return b[p:end].decode(), (end // 4 + 1) * 4


def _decode_msg(m):
    addr, p = _str(m, 0)
    tags, p = _str(m, p)
    args = []
    for t in tags[1:]:
        if t == "i":
            args.append(struct.unpack(">i", m[p:p + 4])[0]); p += 4
        elif t == "f":
            args.append(struct.unpack(">f", m[p:p + 4])[0]); p += 4
        elif t == "s":
            s, p = _str(m, p); args.append(s)
    return addr, args


class Osc(unittest.TestCase):
    def test_message_layout(self):
        m = osc.message("/s_new", "ab", -1, 0.5)
        self.assertEqual(m, b"/s_new\0\0" + b",sif\0\0\0\0" + b"ab\0\0"
                         + struct.pack(">i", -1) + struct.pack(">f", 0.5))
        self.assertEqual(len(osc.message("/abc")) % 4, 0)

    def test_score_sorted_and_timed(self):
        data = osc.score([(1.5, [osc.message("/b")]), (0.25, [osc.message("/a", 1)])])
        self.assertEqual(decode_score(data), [(0.25, "/a", [1]), (1.5, "/b", [])])


class KitFile(unittest.TestCase):
    def kit(self, text):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        with open(os.path.join(d, "k.kit"), "w") as f:
            f.write(textwrap.dedent(text))
        return load_kit("k", d)

    def test_parse(self):
        k = self.kit("""
            synths k.scd      # comment
            kick  ind_kick  gain -3 pan 0.5
            tom1  ind_tom   freq 150
        """)
        self.assertEqual(k.voices["kick"].gain_db, -3)
        self.assertEqual(k.voices["kick"].pan, 0.5)
        self.assertEqual(k.voices["tom1"].params, {"freq": 150.0})
        self.assertTrue(k.synths.endswith("k.scd"))

    def test_errors(self):
        for text, needle in [("kick ind_kick\n", "synths"),
                             ("synths k.scd\nkick ind_kick gain\n", "LANE SYNTHDEF"),
                             ("synths k.scd\nkick ind_kick gain loud\n", "needs a number"),
                             ("synths k.scd\nkick ind_kick vel 1\n", "set by the renderer"),
                             ("synths k.scd\nkick a\nkick b\n", "defined twice")]:
            with self.assertRaises(SongError) as cm:
                self.kit(text)
            self.assertIn(needle, str(cm.exception))

    def test_missing_kit(self):
        with self.assertRaises(SongError):
            load_kit("nope", tempfile.gettempdir())


class Score(unittest.TestCase):
    def test_flam_adds_grace_note(self):
        c = comp("""
            tempo 120  meter 1/4  grid 4
            pattern p
              snare  f
            section a 1 bars p
            arrange a a
        """)
        evs = [e for e in c.events if e.lane == "snare"]
        msgs = decode_score(lane_score(evs, Voice("snare", "s"), "/x", c.length_time, "seed"))
        hits = [(t, args[args.index("vel") + 1]) for t, addr, args in msgs if addr == "/s_new"]
        self.assertEqual(len(hits), 4)
        # sorted by time: grace (clamped to 0), hit 0, grace before beat 2, hit 0.5
        self.assertEqual([h[0] for h in hits[:2]], [0.0, 0.0])
        self.assertAlmostEqual(hits[2][0], 0.5 - FLAM_GAP, places=6)
        self.assertAlmostEqual(hits[3][0], 0.5, places=6)
        self.assertAlmostEqual(hits[2][1], hits[3][1] * 0.45, places=5)
        self.assertEqual(msgs[-1][:2], (c.length_time, "/c_set"))

    def test_deterministic(self):
        c = comp("""
            tempo 120
            pattern p
              kick x.x.x.x.x.x.x.x.
            section a 1 bars p
            arrange a
        """)
        v = Voice("kick", "k", params={"freq": 40})
        a = lane_score(c.events, v, "/x", 3.0, "s")
        self.assertEqual(a, lane_score(c.events, v, "/x", 3.0, "s"))
        self.assertNotEqual(a, lane_score(c.events, v, "/x", 3.0, "other"))


class Click(unittest.TestCase):
    SONG = """
        song "c"
        tempo 120  meter 4/4
        pattern p
          kick x...............
        pattern odd  meter 7/8  grid 8
          kick x......
        section a  2 bars p    cue "chug"
        section b  1 bars odd  tempo 90
        section c  2 bars p    tempo 120->60
        arrange a b c
    """

    def test_kinds_and_counts(self):
        c = comp(self.SONG)
        kinds = [beat_kind(m) for m in c.markers]
        self.assertEqual(len(kinds), 8 + 7 + 8)           # b clicks eighths
        self.assertEqual(kinds[:5], ["section", "beat", "beat", "beat", "downbeat"])
        self.assertEqual(kinds[8], "section")
        self.assertEqual(kinds.count("section"), 3)

    def test_click_onsets_on_marker_samples(self):
        c = comp(self.SONG)
        rate = 48000
        a = click_audio(c, rate, c.length_time + 1)
        on = np.nonzero(np.abs(a) > 1e-4)[0]
        starts = [int(on[0])] + [int(on[i]) for i in range(1, len(on)) if on[i] - on[i - 1] > 100]
        # sin starts at 0, so the first audible sample is 1 after the marker
        want = [round(m.time * rate) for m in c.markers]
        self.assertEqual(len(starts), len(want))
        for got, w in zip(starts, want):
            self.assertLessEqual(got - w, 2)
            self.assertGreaterEqual(got - w, 0)
        self.assertAlmostEqual(float(np.abs(a).max()), SOUNDS["section"][1], delta=0.05)

    def test_markers_doc(self):
        c = comp(self.SONG)
        d = markers_doc(c, 44100, c.length_time + 2)
        self.assertEqual([s["label"] for s in d["sections"]], ["a", "b", "c"])
        self.assertEqual(d["sections"][0]["cue"], "chug")
        self.assertEqual(d["sections"][1]["meter"], "7/8")
        self.assertEqual(d["sections"][2]["tempo"], [120, 60])
        self.assertEqual(len(d["bars"]), 5)
        self.assertEqual(d["bars"][2], {"section": "b", "bar": 1, "time": 4.0, "sample": 176400})
        for b in d["beats"]:
            self.assertEqual(b["sample"], round(b["time"] * 44100))
        self.assertEqual(d["length_samples"], round((c.length_time + 2) * 44100))
        # ramp: later beats in c get further apart
        c_beats = [b["time"] for b in d["beats"] if b["section"] == "c"]
        gaps = np.diff(c_beats)
        self.assertTrue(all(g2 > g1 for g1, g2 in zip(gaps, gaps[1:])))

    def test_render_files(self):
        c = comp(self.SONG)
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        r = render_click(c, d, 48000, 3.0)
        a, sr = wavio.read(r.click_path)
        self.assertEqual((a.shape, sr), ((144000, 2), 48000))
        with open(r.markers_path) as f:
            self.assertEqual(json.load(f)["rate"], 48000)


@unittest.skipUnless(HAVE_SC, "SuperCollider not installed")
class RenderSC(unittest.TestCase):
    def test_hits_land_on_exact_samples(self):
        c = comp("""
            song "t"
            tempo 97  meter 4/4  grid 4
            pattern p
              kick  x...
              snare ..X.
              bass: E1 . . .
              cowbell x...
            section a 2 bars p
            arrange a
        """)
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out)
        kit = load_kit("industrial")
        build_synthdefs(kit)
        r = render_drums(c, kit, out, rate=48000, tail=0.5)
        self.assertEqual({s.lane for s in r.stems}, {"kick", "snare"})
        self.assertIn("bass", r.skipped)
        self.assertIn("cowbell", r.skipped)
        mix, sr = wavio.read(r.mix_path)
        self.assertEqual(len(mix), round((c.length_time + 0.5) * 48000))
        total = 0
        for s in r.stems:
            a, _ = wavio.read(s.path)
            total = total + a
            x = np.abs(a).max(1)
            for e in (e for e in c.events if e.lane == s.lane):
                n = round(e.time * sr)
                lo = max(n - 100, 0)
                first = lo + int(np.nonzero(x[lo:n + 100] > 1e-6)[0][0])
                self.assertLessEqual(abs(first - n), 1, f"{s.lane} at {e.time}")
        np.testing.assert_allclose(mix, total, atol=1e-6)

    def test_render_is_reproducible(self):
        c = comp("""
            song "t"
            tempo 140
            pattern p
              snare x.x.g.X.x.x.g.X.
              hat   xxxxxxxxxxxxxxxx
            section a 1 bars p
            arrange a
        """)
        kit = load_kit("industrial")
        build_synthdefs(kit)
        outs = []
        for _ in range(2):
            d = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, d)
            outs.append(wavio.read(render_drums(c, kit, d, tail=0.3).mix_path)[0])
        np.testing.assert_array_equal(outs[0], outs[1])

    def test_wav_roundtrip(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        a = np.random.default_rng(1).uniform(-1, 1, (1000, 2)).astype(np.float32)
        wavio.write(os.path.join(d, "a.wav"), a, 44100)
        b, sr = wavio.read(os.path.join(d, "a.wav"))
        self.assertEqual(sr, 44100)
        np.testing.assert_array_equal(a, b)


if __name__ == "__main__":
    unittest.main()
