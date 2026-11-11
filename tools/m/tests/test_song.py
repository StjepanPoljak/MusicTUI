import math
import os
import sys
import tempfile
import textwrap
import unittest
from fractions import Fraction as F

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from song import SongError, compile_song, load, parse_text  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))


def comp(text):
    return compile_song(parse_text(textwrap.dedent(text)))


class Base(unittest.TestCase):
    def err(self, text, *needles):
        with self.assertRaises(SongError) as cm:
            comp(text)
        msg = str(cm.exception)
        for n in needles:
            self.assertIn(n, msg)
        return msg

    @staticmethod
    def lane(c, name, section=None):
        return [e for e in c.events if e.lane == name and (section is None or e.section == section)]


class Basics(Base):
    def test_times_and_length(self):
        c = comp("""
            tempo 120
            pattern p
              kick x... x... x... x...
            section a 2 bars p
        """)
        kicks = self.lane(c, "kick")
        self.assertEqual([e.beat for e in kicks], list(range(8)))
        self.assertAlmostEqual(kicks[1].time, 0.5)
        self.assertAlmostEqual(c.length_time, 4.0)
        self.assertEqual(len(c.markers), 8)
        self.assertEqual(sum(m.downbeat for m in c.markers), 2)

    def test_step_symbols(self):
        c = comp("""
            tempo 120
            pattern p grid 8
              s xXg9fr..
            section a 1 bars p
        """)
        ev = self.lane(c, "s")
        self.assertEqual([(e.kind, e.velocity) for e in ev],
                         [("hit", 0.8), ("hit", 1.0), ("hit", 0.35), ("hit", 1.0),
                          ("flam", 0.8), ("roll", 0.7), ("roll", 0.7)])
        self.assertEqual(ev[5].beat, F(5, 2))
        self.assertEqual(ev[6].beat, F(11, 4))

    def test_comments_and_sharp_notes(self):
        c = comp("""
            tempo 120   # default
            pattern p grid 4
              bass: E1 F#1 - .   # F#1 is not a comment
            section a 1 bars p
        """)
        ev = self.lane(c, "bass")
        self.assertEqual([e.pitch for e in ev], [28, 30])
        self.assertEqual([e.duration for e in ev], [F(1), F(2)])

    def test_example_song(self):
        s = load(os.path.join(REPO, "songs", "example", "song.txt"))
        c = compile_song(s)
        self.assertEqual([x.label for x in c.sections],
                         ["intro", "verse", "blast", "verse#2", "breakdown", "outro"])
        bd = c.sections[4]
        self.assertEqual(bd.length_beats, 28)
        self.assertEqual(bd.bars, 8)
        self.assertEqual(c.warnings, [])


class PatternErrors(Base):
    def test_steps_per_bar_not_whole(self):
        self.err("""
            tempo 120
            pattern p meter 7/8 grid 12
              k x
            section a 1 bars p
        """, "7/8 with grid 12 gives 10.5 steps per bar", "grid 8")

    def test_wrong_step_count(self):
        msg = self.err("""
            tempo 120
            pattern p
              kick x..x..x.x..x..x
            section a 1 bars p
        """, "lane 'kick' has 15 steps", "needs a multiple of 16")
        self.assertIn(":4:", msg)

    def test_lane_repeat(self):
        c = comp("""
            tempo 120
            pattern p
              kick x... .... .... .... x... .... .... ....
              hat  x... x... x... x...
            section a 2 bars p
        """)
        self.assertEqual(len(self.lane(c, "hat")), 8)
        self.assertEqual(len(self.lane(c, "kick")), 2)

    def test_lane_not_dividing(self):
        self.err("""
            tempo 120
            pattern p grid 4
              kick x... x... x...
              hat  x... x...
            section a 3 bars p
        """, "lane 'hat' is 2 bars", "pattern's 3 bars")

    def test_bar_mark(self):
        comp("""
            tempo 120
            pattern p grid 4
              kick x...|x...
            section a 2 bars p
        """)
        self.err("""
            tempo 120
            pattern p grid 4
              kick x..|.x...
            section a 2 bars p
        """, "not on a bar line")

    def test_hold_without_note(self):
        self.err("""
            tempo 120
            pattern p grid 4
              bass: E1 . - .
            section a 1 bars p
        """, "no note to hold")

    def test_notes_in_drum_lane_hint(self):
        self.err("""
            tempo 120
            pattern p grid 4
              bass E1 . . .
            section a 1 bars p
        """, "for notes write 'bass:'")

    def test_indentation(self):
        self.err("""
            tempo 120
              kick x...
        """, "'tempo' does not take an indented block")
        with self.assertRaises(SongError) as cm:
            parse_text("  kick x...\n")
        self.assertIn("outside a pattern or section", str(cm.exception))
        self.err("""
            tempo 120
            pattern p grid 4
              kick x...
               hat x...
            section a 1 bars p
        """, "inconsistent indentation")


class Arrangement(Base):
    SONG = """
        tempo 100
        pattern p grid 4
          k x...
        section verse 1 bars p tempo 200
        section b 1 bars p
        {arrange}
    """

    def test_labels_and_repeat(self):
        c = comp(self.SONG.format(arrange="arrange verse b verse*2"))
        self.assertEqual([s.label for s in c.sections], ["verse", "b", "verse#2", "verse#3"])
        self.assertEqual(c.sections[3].start_beat, 12)

    def test_unknown_section(self):
        self.err(self.SONG.format(arrange="arrange verze b"), "unknown section 'verze'",
                 "did you mean 'verse'")

    def test_unused_section_warns(self):
        c = comp(self.SONG.format(arrange="arrange verse"))
        self.assertTrue(any("'b' is defined but not in 'arrange'" in w for w in c.warnings))

    def test_no_arrange_plays_in_order(self):
        c = comp(self.SONG.format(arrange=""))
        self.assertEqual([s.label for s in c.sections], ["verse", "b"])


class Tempo(Base):
    def test_section_uses_song_default_not_previous(self):
        c = comp("""
            tempo 100
            pattern p grid 4
              k x...
            section a 1 bars p tempo 200
            section b 1 bars p
            arrange a b
        """)
        self.assertEqual(c.tempo_map[1].bpm_start, 100)
        self.assertAlmostEqual(c.sections[1].end_time - c.sections[1].start_time, 2.4)

    def test_ramp(self):
        c = comp("""
            pattern p grid 4
              k x...
            section a 2 bars p tempo 100->200
        """)
        expected = 60 * 8 / 100 * math.log(2)
        self.assertAlmostEqual(c.length_time, expected)
        # numeric check: integrate 60/bpm over 8 beats
        n = 100000
        numeric = sum(60 / (100 + 100 * (i + 0.5) / n) * (8 / n) for i in range(n))
        self.assertAlmostEqual(c.length_time, numeric, places=6)
        self.assertEqual(comp("""
            pattern p grid 4
              k x...
            section a 2 bars p tempo 100 -> 200
        """).tempo_map[0].bpm_end, 200)

    def test_missing_tempo(self):
        self.err("""
            pattern p grid 4
              k x...
            section a 1 bars p
        """, "section 'a' has no tempo")


class Layers(Base):
    POLY = """
        tempo 90
        pattern d meter 7/8 grid 8
          kick  x.xx.x.
        pattern s
          synth x... x... x... x...
        section bd {length}
          layer drums d
          layer synth s
          count drums
    """

    def test_realign(self):
        c = comp(self.POLY.format(length="length realign"))
        self.assertEqual(c.length_beats, 28)
        self.assertEqual(len(self.lane(c, "kick")), 8 * 4)
        self.assertEqual(len(self.lane(c, "synth")), 7 * 4)
        self.assertEqual(sum(m.downbeat for m in c.markers), 8)
        self.assertEqual(len(c.markers), 56)   # eighth-note beats of 7/8

    def test_bars_of_layer(self):
        c = comp(self.POLY.format(length="7 bars of synth"))
        self.assertEqual(c.length_beats, 28)
        c = comp(self.POLY.format(length="7 bars"))
        self.assertEqual(c.length_beats, F(49, 2))

    def test_partial_bar_warns(self):
        c = comp(self.POLY.format(length="5 beats"))
        self.assertTrue(any("1.43 bars of 7/8" in w for w in c.warnings))

    def test_count_unknown(self):
        self.err(self.POLY.replace("count drums", "count drum").format(length="realign"),
                 "no layer 'drum'", "did you mean 'drums'")


class Fills(Base):
    SONG = """
        tempo 120
        pattern groove
          snare .... X... .... X...
          hat   x.x. x.x. x.x. x.x.
        pattern pad
          synth x... .... .... ....
        pattern fill1
          tom   x.x. x.x. x.x. x.x.
        pattern half meter 2/4
          tom   xxxx xxxx
        pattern long grid 4
          tom   x... x...
        section s 8 bars {fill}
          layer drums groove
          layer synth pad
    """

    def test_every_replaces_counting_layer_only(self):
        c = comp(self.SONG.format(fill="fill fill1 every 4"))
        snare_bars = {int(e.beat // 4) + 1 for e in self.lane(c, "snare")}
        self.assertEqual(snare_bars, {1, 2, 3, 5, 6, 7})
        self.assertEqual({int(e.beat // 4) + 1 for e in self.lane(c, "tom")}, {4, 8})
        self.assertEqual(len(self.lane(c, "synth")), 8)   # other layer keeps playing
        self.assertTrue(all(e.layer == "drums" for e in self.lane(c, "tom")))

    def test_half_bar_fill(self):
        c = comp(self.SONG.format(fill="fill half last"))
        last_bar = [e for e in c.events if e.beat >= 28 and e.layer == "drums"]
        self.assertTrue(all(e.beat >= 30 for e in last_bar if e.lane == "tom"))
        self.assertEqual([e.beat for e in last_bar if e.lane == "snare"], [29])
        self.assertFalse([e for e in last_bar if e.lane == "hat" and e.beat >= 30])

    def test_fill_does_not_fit(self):
        self.err(self.SONG.format(fill="fill long every 1"), "doesn't fit before the end of bar 1")

    def test_two_fills_same_bar(self):
        self.err(self.SONG.format(fill="fill fill1 every 4 fill half last"), "both target bar 8")


class Mutes(Base):
    SONG = """
        tempo 120
        pattern p
          kick x... .... x... ....
          hat  x.x. x.x. x.x. x.x.
        section a 1 bars p mute {lane}
    """

    def test_mute(self):
        c = comp(self.SONG.format(lane="hat"))
        self.assertEqual(self.lane(c, "hat"), [])
        self.assertEqual(len(self.lane(c, "kick")), 2)

    def test_mute_typo(self):
        self.err(self.SONG.format(lane="hta"), "no lane 'hta'", "did you mean 'hat'")


class Silent(Base):
    def test_silent_default_and_meter(self):
        c = comp("""
            tempo 120
            section s 2 bars -
        """)
        self.assertEqual((c.events, len(c.markers)), ([], 8))
        c = comp("""
            tempo 120
            section s 2 bars - meter 7/8
        """)
        self.assertEqual(len(c.markers), 14)

    def test_meter_on_pattern_section(self):
        self.err("""
            tempo 120
            pattern p grid 4
              k x...
            section a 1 bars p meter 3/4
        """, "'meter' only applies to silent sections")


class Use(Base):
    def write(self, d, name, text):
        path = os.path.join(d, name)
        with open(path, "w") as f:
            f.write(textwrap.dedent(text))
        return path

    def test_use(self):
        with tempfile.TemporaryDirectory() as d:
            self.write(d, "lib.txt", """
                pattern p grid 4
                  k x...
            """)
            song = self.write(d, "song.txt", """
                tempo 120
                use "lib.txt"
                section a 2 bars p
            """)
            self.assertEqual(len(compile_song(load(song)).events), 2)

    def test_use_duplicate_and_non_pattern(self):
        with tempfile.TemporaryDirectory() as d:
            self.write(d, "lib.txt", """
                pattern p grid 4
                  k x...
            """)
            song = self.write(d, "song.txt", """
                tempo 120
                use "lib.txt"
                pattern p grid 4
                  k x...
                section a 2 bars p
            """)
            with self.assertRaises(SongError) as cm:
                load(song)
            self.assertIn("already defined at", str(cm.exception))
            self.assertIn("lib.txt:2", str(cm.exception))
            self.write(d, "bad.txt", "tempo 100\n")
            song2 = self.write(d, "song2.txt", 'use "bad.txt"\n')
            with self.assertRaises(SongError) as cm:
                load(song2)
            self.assertIn("may only contain patterns", str(cm.exception))

    def test_used_pattern_ignores_song_grid(self):
        with tempfile.TemporaryDirectory() as d:
            self.write(d, "lib.txt", """
                pattern fill_a
                  s .... .... XXxx ggrr
            """)
            beats = {}
            for grid in (16, 32):
                song = self.write(d, f"song{grid}.txt", f"""
                    tempo 120 grid {grid}
                    use "lib.txt"
                    section a 1 bars fill_a
                """)
                beats[grid] = [(e.beat, e.kind) for e in compile_song(load(song)).events]
            self.assertEqual(beats[16], beats[32])
            self.assertEqual(len(beats[16]), 10)   # 6 hits + 2 rolls of 2


if __name__ == "__main__":
    unittest.main()
