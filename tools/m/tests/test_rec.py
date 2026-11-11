import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from rec import plan  # noqa: E402
from render import render_click, wavio  # noqa: E402
from song import SongError, compile_song, load  # noqa: E402

try:
    import jack  # noqa: F401
    HAVE_JACK = bool(shutil.which("jackd"))
except ImportError:
    HAVE_JACK = False

SONG = """
    song "t"
    tempo 120  meter 4/4  grid 4
    pattern p
      kick x...
    pattern odd  meter 7/8  grid 8
      kick x......
    section a 2 bars p  cue "chug"
    section b 1 bars odd
    section c 2 bars p  tempo 120->60
    arrange a b c
"""
RATE = 48000
ECHO = """
import jack, signal, threading
c = jack.Client("echo_t", no_start_server=True)
i, o = c.inports.register("in"), c.outports.register("out")
c.set_process_callback(lambda n: o.get_array().__setitem__(slice(None), i.get_array()))
ev = threading.Event()
signal.signal(signal.SIGTERM, lambda *a: ev.set())
with c:
    print("up", flush=True)
    ev.wait()
"""


def make_song(text=SONG):
    """Song dir with a fake render (silent drums, real click + markers)."""
    d = tempfile.mkdtemp()
    path = os.path.join(d, "song.txt")
    with open(path, "w") as f:
        f.write(textwrap.dedent(text))
    comp = compile_song(load(path))
    length = comp.length_time + 1
    rdir = os.path.join(d, "render")
    render_click(comp, rdir, RATE, length)
    n = round(length * RATE)
    ramp = np.stack([np.arange(n), -np.arange(n)], 1).astype(np.float32) / n   # recognisable
    wavio.write(os.path.join(rdir, "drums.wav"), ramp, RATE)
    return d, path, comp


class Plan(unittest.TestCase):
    def setUp(self):
        self.dir, self.path, self.comp = make_song()
        self.addCleanup(shutil.rmtree, self.dir)
        self.r = plan.load_render(self.comp, self.path)

    def test_start_inside_song(self):
        s = plan.plan_start(self.r.markers, "c", 2, 2)
        bars = self.r.markers["bars"]
        self.assertEqual(s.punch, bars[4]["sample"])       # a1 a2 b1 c1 [c2]
        self.assertEqual(s.play_from, bars[2]["sample"])   # 2 bars back: b1
        self.assertEqual((s.countin, s.file_start), (0, bars[2]["sample"]))

    def test_countin_before_song(self):
        s = plan.plan_start(self.r.markers, None, 1, 2)
        self.assertEqual(s.play_from, 0)
        self.assertEqual(len(s.countin_beats), 8)           # 2 bars of 4/4
        self.assertEqual(s.countin, 8 * RATE // 2)          # 120 bpm: 0.5 s a beat
        self.assertEqual(s.file_start, -s.countin)
        self.assertEqual([d for _, d in s.countin_beats], [True, False, False, False] * 2)

    def test_bad_positions(self):
        for args, needle in [(("zzz", 1, 0), "no section"), (("b", 2, 0), "has 1 bars"),
                             ((None, 9, 0), "has 5 bars")]:
            with self.assertRaises(SongError) as cm:
                plan.plan_start(self.r.markers, *args)
            self.assertIn(needle, str(cm.exception))

    def test_backing(self):
        s = plan.plan_start(self.r.markers, None, 2, 2)    # 1 bar count-in, then song
        b = plan.backing(self.r, s, 0.0, None)
        self.assertEqual(len(b), s.countin + len(self.r.drums))
        np.testing.assert_array_equal(b[s.countin:], self.r.drums)
        self.assertGreater(np.abs(b[:s.countin]).max(), 0.1)  # count-in clicks
        with_click = plan.backing(self.r, s, -6.0, 0.0)
        np.testing.assert_allclose(with_click[s.countin:],
                                   self.r.drums * plan.db(-6) + self.r.click, atol=1e-6)

    def test_positions(self):
        p = plan.Positions(self.r.markers)
        self.assertEqual(p.at(-1)[0], "count-in")
        self.assertEqual(p.at(0), ("a", "1.1", "chug"))
        self.assertEqual(p.at(RATE // 2), ("a", "1.2", "chug"))
        b1 = self.r.markers["bars"][2]["sample"]
        self.assertEqual(p.at(b1 + 1)[:2], ("b", "1.1"))
        self.assertEqual(p.at(self.r.markers["length_samples"] - 1)[0], "end")
        c = self.r.markers["sections"][2]
        self.assertAlmostEqual(p.bpm("c", c["start_sample"]), 120)
        self.assertAlmostEqual(p.bpm("c", c["end_sample"]), 60)

    def test_stale_render(self):
        with open(self.path, "a") as f:
            f.write("section d 1 bars p\narrange a b c d\n")
        with self.assertRaises(SongError) as cm:
            plan.load_render(compile_song(load(self.path)), self.path)
        self.assertIn("changed since the last render", str(cm.exception))

    def test_latency_file(self):
        f = os.path.join(self.dir, "latency.conf")
        with open(f, "w") as fh:
            fh.write("# rate period nperiods frames\n48000 64 3 391  # x\n48000 128 3 600\n")
        self.assertEqual(plan.latency(f, 48000, 64, 3), (391, True))
        self.assertEqual(plan.latency(f, 48000, 64, 2), (192, False))
        self.assertEqual(plan.latency(f + "x", 48000, 64, None), (256, False))

    def test_session_settings(self):
        with open(os.path.join(self.dir, "settings"), "w") as f:
            f.write("RATE=48000\nNPERIODS=3\nLOG='/x y'\n")
        self.assertEqual(plan.session_settings(self.dir),
                         {"RATE": "48000", "NPERIODS": "3", "LOG": "/x y"})

    def test_take_numbering(self):
        self.assertEqual(plan.next_take_dir(self.path)[0], 1)
        n, d = plan.next_take_dir(self.path)
        self.assertEqual((n, os.path.basename(d)), (2, "002"))


@unittest.skipUnless(HAVE_JACK, "jackd / python3-jack-client not installed")
class XrunCount(unittest.TestCase):
    def test_one_event_per_cycle(self):
        from rec import engine
        e = engine.Engine.__new__(engine.Engine)   # no JACK needed for the callback
        e.st, e.blocksize = engine._State(), 128
        e.st.pos = 1280
        for _ in range(3):                          # gx_head_amp, gx_head_fx, m_rec
            e._xrun(0.0)
        e.st.pos += 128                             # notification landing a cycle late
        e._xrun(0.0)
        e.st.pos = 48000
        e._xrun(0.0)
        self.assertEqual(e.st.xruns, 2)
        self.assertEqual(e.st.xrun_frames, [1280, 48000])


class DummyJack(unittest.TestCase):
    """Real JACK (dummy driver, private server name): play + record, sample-locked."""

    SERVER = f"mtest{os.getpid()}"

    @classmethod
    def setUpClass(cls):
        os.environ["JACK_DEFAULT_SERVER"] = cls.SERVER
        cls.jackd = subprocess.Popen(
            ["jackd", "-n", cls.SERVER, "-d", "dummy", "-r", str(RATE), "-p", "64", "-C", "2", "-P", "2"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # jack_wait -c exits 0 either way; it prints "running" once the server is up
        deadline = time.time() + 5
        while time.time() < deadline:
            r = subprocess.run(["jack_wait", "-c"], capture_output=True, text=True)
            if r.stdout.strip() == "running":
                break
            time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.jackd.terminate()
        cls.jackd.wait(5)
        del os.environ["JACK_DEFAULT_SERVER"]

    def test_record_is_sample_locked(self):
        import jack
        from rec.engine import Engine, Ports, open_client

        d, path, comp = make_song("""
            tempo 240  meter 4/4  grid 4
            pattern p
              kick x...
            section a 2 bars p
            arrange a
        """)
        self.addCleanup(shutil.rmtree, d)
        r = plan.load_render(comp, path)
        start = plan.plan_start(r.markers, "a", 2, 1)
        play = plan.backing(r, start, 0.0, None)

        # echo client: a stand-in for guitarix, in its own process like guitarix
        echo = subprocess.Popen([sys.executable, "-c", ECHO], stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (echo.terminate(), echo.wait(5)))
        self.assertEqual(echo.stdout.readline().strip(), "up")

        client = open_client("m_rec_t")
        pb = [p.name for p in client.get_ports(is_physical=True, is_input=True, is_audio=True)]
        cap = [p.name for p in client.get_ports(is_physical=True, is_output=True, is_audio=True)]
        tdir = os.path.join(d, "take")
        os.makedirs(tdir)
        eng = Engine(client, play, Ports(pb[:2], cap[0], ["echo_t:out"]), tdir)
        # connected before rolling, so the whole take is echoed
        res = eng.run(lambda *a: "", on_active=lambda: client.connect("m_rec_t:out_L", "echo_t:in"))
        self.assertEqual(res.stopped_by, "end")
        self.assertEqual(res.frames, len(play) + (-len(play)) % 64)
        wet, sr = wavio.read(os.path.join(tdir, "wet.wav"))
        # out -> echo -> in is a feedback loop, which JACK delays by exactly one period
        got, want = wet[64:len(play), 0], play[:len(play) - 64, 0]
        if res.xruns == 0:
            np.testing.assert_array_equal(got, want)
        else:
            # an xrun can make the echo client miss a cycle (its port keeps the old block);
            # everything else must still line up exactly
            bad = np.nonzero(got != want)[0]
            self.assertLessEqual(len(bad), 64 * res.xruns)
        di, _ = wavio.read(os.path.join(tdir, "di.wav"))
        self.assertEqual(len(di), res.frames)


if __name__ == "__main__":
    unittest.main()
