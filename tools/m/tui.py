"""Terminal UI for the music pipeline. Run with: m tui"""

from __future__ import annotations

import curses
import os
import subprocess
import sys
import textwrap
from dataclasses import dataclass
from fractions import Fraction

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))

from song import SongError, compile_song, parse_text  # noqa: E402
import takes as take_mod  # noqa: E402

REPO = os.path.normpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", ".."))
SONGS_DIR = os.path.join(REPO, "songs")
M_CMD = os.path.join(REPO, "tools", "m", "m")


# --- helpers -----------------------------------------------------------------

def fmt_time(s: float) -> str:
    m, s = divmod(s, 60)
    return f"{int(m)}:{s:05.2f}"


def fmt_frac(x: Fraction) -> str:
    return str(x.numerator) if x.denominator == 1 else f"{float(x):.2f}"


def run_m(args: list[str], capture: bool = False) -> tuple[int, str]:
    """Run the m CLI. Returns (exit_code, output)."""
    try:
        r = subprocess.run([M_CMD] + args, capture_output=True, text=True, timeout=300)
        out = r.stdout + r.stderr
        return r.returncode, out
    except subprocess.TimeoutExpired:
        return 1, "timed out"
    except OSError as e:
        return 1, str(e)


def list_songs() -> list[str]:
    """All song directories under songs/."""
    if not os.path.isdir(SONGS_DIR):
        return []
    out = []
    for n in sorted(os.listdir(SONGS_DIR)):
        if os.path.exists(os.path.join(SONGS_DIR, n, "song.txt")):
            out.append(n)
    return out


# --- curses helpers ----------------------------------------------------------

class Menu:
    """A scrollable list menu. Items are (label, value) tuples."""

    def __init__(self, title: str, items: list[tuple[str, object]],
                 footer: str = "↑↓ move  Enter select  q back"):
        self.title = title
        self.items = items
        self.footer = footer
        self.pos = 0
        self.scroll = 0

    def draw(self, stdscr) -> None:
        stdscr.erase()
        h, w = stdscr.getmaxyx()
        # title
        stdscr.addnstr(0, 0, self.title, w - 1, curses.A_BOLD)
        stdscr.hline(1, 0, curses.ACS_HLINE, w)
        # items
        list_h = h - 4
        if self.pos < self.scroll:
            self.scroll = self.pos
        if self.pos >= self.scroll + list_h:
            self.scroll = self.pos - list_h + 1
        for i in range(self.scroll, min(len(self.items), self.scroll + list_h)):
            y = i - self.scroll + 2
            label = self.items[i][0]
            if i == self.pos:
                stdscr.addnstr(y, 0, "> " + label, w - 1, curses.A_REVERSE)
            else:
                stdscr.addnstr(y, 0, "  " + label, w - 1)
        # footer
        stdscr.hline(h - 2, 0, curses.ACS_HLINE, w)
        stdscr.addnstr(h - 1, 0, self.footer, w - 1, curses.A_DIM)
        stdscr.refresh()

    def run(self, stdscr) -> object | None:
        """Returns the selected value, or None if the user went back."""
        while True:
            self.draw(stdscr)
            ch = stdscr.getch()
            if ch in (curses.KEY_UP, ord("k")):
                self.pos = max(0, self.pos - 1)
            elif ch in (curses.KEY_DOWN, ord("j")):
                self.pos = min(len(self.items) - 1, self.pos + 1)
            elif ch in (curses.KEY_ENTER, ord("\n"), ord("\r")):
                if self.items:
                    return self.items[self.pos][1]
            elif ch in (ord("q"), 27, curses.KEY_BACKSPACE):
                return None


def prompt(stdscr, label: str, default: str = "") -> str | None:
    """Single-line text input. Returns the text, or None if cancelled (Esc)."""
    curses.echo()
    curses.curs_set(1)
    h, w = stdscr.getmaxyx()
    y = h - 2
    stdscr.addnstr(y, 0, " " * (w - 1), w - 1)
    stdscr.addnstr(y, 0, label + " ", w - 1, curses.A_BOLD)
    stdscr.refresh()
    x0 = len(label) + 1
    win = curses.newwin(1, max(1, w - x0 - 1), y, x0)
    win.keypad(True)
    if default:
        win.addstr(0, 0, default)
        win.move(0, len(default))
    win.refresh()

    buf = list(default)
    pos = len(default)
    while True:
        ch = win.getch()
        if ch in (10, 13, curses.KEY_ENTER):  # Enter
            break
        if ch == 27:  # Esc
            buf = None
            break
        if ch in (curses.KEY_BACKSPACE, 127, 8):
            if pos > 0:
                pos -= 1
                del buf[pos]
        elif ch == curses.KEY_DC:
            if pos < len(buf):
                del buf[pos]
        elif ch == curses.KEY_LEFT:
            pos = max(0, pos - 1)
        elif ch == curses.KEY_RIGHT:
            pos = min(len(buf), pos + 1)
        elif 32 <= ch < 127:
            buf.insert(pos, chr(ch))
            pos += 1
        # redraw
        win.erase()
        win.addstr(0, 0, "".join(buf))
        win.move(0, pos)
        win.refresh()
    curses.noecho()
    curses.curs_set(0)
    if buf is None:
        return None
    result = "".join(buf).strip()
    return result if result else (default or None)


def message(stdscr, text: str, title: str = "") -> None:
    """Show a scrollable message and wait for a key."""
    stdscr.erase()
    h, w = stdscr.getmaxyx()
    if title:
        stdscr.addnstr(0, 0, title, w - 1, curses.A_BOLD)
        stdscr.hline(1, 0, curses.ACS_HLINE, w)
    lines = []
    for raw in text.splitlines():
        lines.extend(textwrap.wrap(raw, w - 2) or [""])
    top = 0
    while True:
        stdscr.erase()
        if title:
            stdscr.addnstr(0, 0, title, w - 1, curses.A_BOLD)
            stdscr.hline(1, 0, curses.ACS_HLINE, w)
        y0 = 2 if title else 0
        visible = h - y0 - 2
        for i in range(top, min(len(lines), top + visible)):
            stdscr.addnstr(y0 + i - top, 0, lines[i], w - 1)
        stdscr.hline(h - 2, 0, curses.ACS_HLINE, w)
        more = " (more below)" if top + visible < len(lines) else ""
        stdscr.addnstr(h - 1, 0, f"any key closes{more}  ↑↓ scroll", w - 1, curses.A_DIM)
        stdscr.refresh()
        ch = stdscr.getch()
        if ch in (curses.KEY_DOWN, ord("j")):
            top = min(max(0, len(lines) - visible), top + 1)
        elif ch in (curses.KEY_UP, ord("k")):
            top = max(0, top - 1)
        else:
            break


def confirm(stdscr, text: str) -> bool:
    """Yes/no prompt."""
    h, w = stdscr.getmaxyx()
    stdscr.addnstr(h - 2, 0, " " * (w - 1), w - 1)
    stdscr.addnstr(h - 2, 0, text + " [y/N] ", w - 1, curses.A_BOLD)
    stdscr.refresh()
    ch = stdscr.getch()
    return ch in (ord("y"), ord("Y"))


# --- song document -----------------------------------------------------------

@dataclass
class SongDoc:
    """An editable song: the raw text plus the parsed/compiled forms."""
    path: str
    text: str
    dirty: bool = False

    @classmethod
    def load(cls, path: str) -> "SongDoc":
        with open(path) as f:
            text = f.read()
        return cls(path, text)

    @classmethod
    def new(cls, path: str, title: str) -> "SongDoc":
        text = textwrap.dedent(f'''\
            song "{title}"
            tempo 120   meter 4/4   grid 16   kit industrial

            pattern main
              kick   x... x... x... x...
              snare  .... X... .... X...
              hat    x.x. x.x. x.x. x.x.

            section main  8 bars  main

            arrange main
        ''')
        return cls(path, text, dirty=True)

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            f.write(self.text)
        self.dirty = False

    def compile(self):
        return compile_song(parse_text(self.text, self.path))

    def try_compile(self):
        """Returns (compiled, error). One of them is None."""
        try:
            return self.compile(), None
        except SongError as e:
            return None, str(e)


# --- screens -----------------------------------------------------------------

class App:
    def __init__(self, stdscr):
        self.stdscr = stdscr
        self.song: SongDoc | None = None
        curses.curs_set(0)
        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(1, curses.COLOR_RED, -1)
        curses.init_pair(2, curses.COLOR_GREEN, -1)
        curses.init_pair(3, curses.COLOR_YELLOW, -1)
        stdscr.keypad(True)

    def run(self) -> None:
        while True:
            choice = self.main_menu()
            if choice is None or choice == "quit":
                break
            elif choice == "new":
                self.new_song()
            elif choice == "load":
                self.load_song()

    # --- main menu ---

    def main_menu(self):
        songs = list_songs()
        items = [("new song", "new")]
        if songs:
            items.append(("load song", "load"))
        items.append(("quit", "quit"))
        m = Menu("m — terminal metal pipeline", items)
        return m.run(self.stdscr)

    def new_song(self) -> None:
        name = prompt(self.stdscr, "song name (directory):")
        if not name:
            return
        name = name.strip().lower().replace(" ", "-")
        if not name or not all(c.isalnum() or c in "-_" for c in name):
            message(self.stdscr, f"invalid name: {name!r}", "error")
            return
        path = os.path.join(SONGS_DIR, name, "song.txt")
        if os.path.exists(path):
            message(self.stdscr, f"song '{name}' already exists", "error")
            return
        title = prompt(self.stdscr, "song title:", name) or name
        self.song = SongDoc.new(path, title)
        self.song.save()
        self.song_menu()

    def load_song(self) -> None:
        songs = list_songs()
        if not songs:
            message(self.stdscr, "no songs found in songs/")
            return
        items = [(s, s) for s in songs]
        m = Menu("load song", items)
        choice = m.run(self.stdscr)
        if choice:
            path = os.path.join(SONGS_DIR, choice, "song.txt")
            self.song = SongDoc.load(path)
            self.song_menu()

    # --- song menu ---

    def song_menu(self) -> None:
        while True:
            if self.song is None:
                return
            comp, err = self.song.try_compile()
            title = self.song.path
            if comp:
                title = f"{comp.title or '(untitled)'}   {os.path.basename(os.path.dirname(self.song.path))}"
            if self.song.dirty:
                title += "  [modified]"
            if err:
                title += "  [parse error]"

            # take status
            song_take = take_mod.active_song_take(self.song.path)
            take_status = ""
            if song_take:
                take_status = f"  [song take #{song_take.num:03d}]"

            items = [
                ("sections", "sections"),
                ("structure", "structure"),
                ("rec  (record guitar over whole song)", "rec"),
                ("unrec  (delete song take, back to per-section)", "unrec"),
                ("play  (play whole song)", "play"),
                ("takes", "takes"),
                ("save", "save"),
                ("unload", "unload"),
            ]
            m = Menu(title + take_status, items)
            choice = m.run(self.stdscr)
            if choice is None or choice == "unload":
                if self.song.dirty:
                    if confirm(self.stdscr, "unsaved changes — save first?"):
                        self.do_save()
                self.song = None
                return
            elif choice == "sections":
                self.sections_menu()
            elif choice == "structure":
                self.structure_menu()
            elif choice == "rec":
                self.do_rec_song()
            elif choice == "unrec":
                self.do_unrec()
            elif choice == "play":
                self.do_play_song()
            elif choice == "takes":
                self.takes_menu()
            elif choice == "save":
                self.do_save()

    def do_save(self) -> None:
        comp, err = self.song.try_compile()
        if err:
            if not confirm(self.stdscr, f"parse error: {err}\nsave anyway?"):
                return
        self.song.save()
        message(self.stdscr, f"saved {self.song.path}")

    def do_rec_song(self) -> None:
        comp, err = self.song.try_compile()
        if err:
            message(self.stdscr, f"cannot record: {err}", "error")
            return
        self.song.save()
        # ensure render is current
        code, out = run_m(["render", self.song.path])
        if code != 0:
            message(self.stdscr, f"render failed:\n{out}", "error")
            return
        curses.def_prog_mode()
        curses.endwin()
        code, out = run_m(["rec", self.song.path, "--preroll", "2"])
        curses.reset_prog_mode()
        curses.curs_set(0)
        self.stdscr.refresh()
        if code == 0:
            # activate the new take as the song take
            takes = take_mod.list_song_takes(self.song.path)
            if takes:
                take_mod.set_active_song_take(self.song.path, takes[-1].num)
            message(self.stdscr, f"recording saved.\n{out}", "rec")
        else:
            message(self.stdscr, f"recording failed:\n{out}", "error")

    def do_unrec(self) -> None:
        song_take = take_mod.active_song_take(self.song.path)
        if song_take is None:
            message(self.stdscr, "no active song take — already in per-section mode")
            return
        if confirm(self.stdscr, f"delete song take #{song_take.num:03d}?"):
            take_mod.delete_take(self.song.path, song_take)
            take_mod.set_active_song_take(self.song.path, None)
            message(self.stdscr, "song take deleted — playback is now per-section")

    def do_play_song(self) -> None:
        comp, err = self.song.try_compile()
        if err:
            message(self.stdscr, f"cannot play: {err}", "error")
            return
        code, out = run_m(["render", self.song.path])
        if code != 0:
            message(self.stdscr, f"render failed:\n{out}", "error")
            return
        curses.def_prog_mode()
        curses.endwin()
        # Use the new take-aware playback via a Python one-liner
        code = self._play_with_takes()
        curses.reset_prog_mode()
        curses.curs_set(0)
        self.stdscr.refresh()

    def _play_with_takes(self) -> int:
        """Play the song with takes mixed in, using the rec engine."""
        import numpy as np
        from rec import plan
        from rec.engine import Engine, default_ports, open_client

        try:
            comp = self.song.compile()
        except SongError as e:
            message(self.stdscr, str(e), "error")
            return 1
        try:
            render = plan.load_render(comp, self.song.path)
        except SongError as e:
            message(self.stdscr, str(e), "error")
            return 1
        start = plan.plan_start(render.markers, None, 1, 1)
        play = plan.build_playback_with_takes(render, start, self.song.path, 0.0, -8.0)
        try:
            client = open_client("m_tui_play")
        except SongError as e:
            message(self.stdscr, str(e), "error")
            return 1
        if client.samplerate != render.rate:
            client.close()
            message(self.stdscr, f"JACK is {client.samplerate} Hz, render is {render.rate} Hz",
                    "error")
            return 1
        ports = default_ports(client, 1, "none", record=False)
        eng = Engine(client, play, ports, None)
        pos = plan.Positions(render.markers)

        def status(p, peak, st):
            song = start.file_start + p
            label, bb, cue = pos.at(song)
            where = label.upper() + (f"  bar {bb}" if bb else "")
            return f"{where}  ▶ PLAY  {p / render.rate:.1f}s"

        print("playing — q, space or Enter stops", file=sys.stderr)
        eng.run(status)
        return 0

    # --- sections ---

    def sections_menu(self) -> None:
        pos = 0
        scroll = 0
        while True:
            comp, err = self.song.try_compile()
            if err:
                message(self.stdscr, f"parse error:\n{err}", "error")
                return
            sections = comp.sections
            if not sections:
                message(self.stdscr, "no sections — press n to create one")
                return
            pos = min(pos, len(sections) - 1)

            self.stdscr.erase()
            h, w = self.stdscr.getmaxyx()
            title = f"sections — {comp.title or '(untitled)'}"
            self.stdscr.addnstr(0, 0, title, w - 1, curses.A_BOLD)
            self.stdscr.hline(1, 0, curses.ACS_HLINE, w)

            list_h = h - 4
            if pos < scroll:
                scroll = pos
            if pos >= scroll + list_h:
                scroll = pos - list_h + 1

            for i in range(scroll, min(len(sections), scroll + list_h)):
                y = i - scroll + 2
                s = sections[i]
                pat = s.layers[0][1] if len(s.layers) == 1 else "+".join(
                    p or "-" for _, p in s.layers)
                label = (f"{s.label:<14} {fmt_frac(s.bars):>5} bars  {s.meter}  "
                         f"{s.tempo[0]:g}bpm  {pat}")
                if i == pos:
                    self.stdscr.addnstr(y, 0, "> " + label, w - 1, curses.A_REVERSE)
                else:
                    self.stdscr.addnstr(y, 0, "  " + label, w - 1)

            self.stdscr.hline(h - 2, 0, curses.ACS_HLINE, w)
            footer = "Enter open  n new  d delete  q back"
            self.stdscr.addnstr(h - 1, 0, footer, w - 1, curses.A_DIM)
            self.stdscr.refresh()

            ch = self.stdscr.getch()
            if ch in (curses.KEY_UP, ord("k")):
                pos = max(0, pos - 1)
            elif ch in (curses.KEY_DOWN, ord("j")):
                pos = min(len(sections) - 1, pos + 1)
            elif ch in (curses.KEY_ENTER, ord("\n"), ord("\r")):
                self.section_detail(sections[pos].label)
            elif ch == ord("n"):
                self.new_section()
            elif ch == ord("d"):
                self.delete_section(sections[pos])
            elif ch in (ord("q"), 27):
                return

    def new_section(self) -> None:
        name = prompt(self.stdscr, "section name:")
        if not name:
            return
        comp, err = self.song.try_compile()
        if comp and name in {s.name for s in comp.sections}:
            message(self.stdscr, f"section '{name}' already exists", "error")
            return
        bars = prompt(self.stdscr, "length in bars:", "4")
        if not bars or not bars.isdigit():
            message(self.stdscr, "bars must be a number", "error")
            return
        # pick a pattern
        patterns = list(comp and {p for s in comp.sections for _, p in s.layers if p} or [])
        # also include patterns defined but not used
        try:
            sd = parse_text(self.song.text, self.song.path)
            patterns = sorted(set(patterns) | set(sd.patterns.keys()))
        except SongError:
            pass
        if patterns:
            items = [(p, p) for p in patterns] + [("(silence)", "-")]
            m = Menu("pattern:", items)
            pat = m.run(self.stdscr)
            if pat is None:
                return
        else:
            pat = "-"
        # append to song text
        line = f"section {name}  {bars} bars  {pat}\n"
        # insert before the arrange line, or append
        lines = self.song.text.splitlines(keepends=True)
        for i, l in enumerate(lines):
            if l.startswith("arrange"):
                lines.insert(i, line)
                break
        else:
            lines.append("\n" + line)
        # also add to arrange
        for i, l in enumerate(lines):
            if l.startswith("arrange"):
                lines[i] = l.rstrip("\n") + f" {name}\n"
                break
        else:
            lines.append(f"arrange {name}\n")
        self.song.text = "".join(lines)
        self.song.dirty = True
        message(self.stdscr, f"section '{name}' added — save to keep")

    def section_detail(self, label: str) -> None:
        pos = 0
        while True:
            comp, err = self.song.try_compile()
            if err:
                message(self.stdscr, f"parse error:\n{err}", "error")
                return
            inst = next((s for s in comp.sections if s.label == label), None)
            if inst is None:
                message(self.stdscr, f"section '{label}' not found", "error")
                return
            # count takes for this section
            n_takes = len(take_mod.list_section_takes(self.song.path, inst.name))
            active = take_mod.active_section_take(self.song.path, inst.name)
            take_str = f"  takes:{n_takes}" + (f" (active #{active.num:03d})" if active else "")

            title = (f"{inst.label}  —  {fmt_frac(inst.bars)} bars  {inst.meter}  "
                     f"{inst.tempo[0]:g}bpm{take_str}")
            items = [
                ("edit drums", "edit"),
                ("play section", "play"),
                ("loop section", "loop"),
                ("record section", "rec"),
                ("section takes", "takes"),
            ]
            pos = min(pos, len(items) - 1)

            self.stdscr.erase()
            h, w = self.stdscr.getmaxyx()
            self.stdscr.addnstr(0, 0, title, w - 1, curses.A_BOLD)
            self.stdscr.hline(1, 0, curses.ACS_HLINE, w)
            for i, (label_text, _) in enumerate(items):
                y = i + 2
                if i == pos:
                    self.stdscr.addnstr(y, 0, "> " + label_text, w - 1, curses.A_REVERSE)
                else:
                    self.stdscr.addnstr(y, 0, "  " + label_text, w - 1)
            self.stdscr.hline(h - 2, 0, curses.ACS_HLINE, w)
            footer = "Enter select  p play once  q back"
            self.stdscr.addnstr(h - 1, 0, footer, w - 1, curses.A_DIM)
            self.stdscr.refresh()

            ch = self.stdscr.getch()
            if ch in (curses.KEY_UP, ord("k")):
                pos = max(0, pos - 1)
            elif ch in (curses.KEY_DOWN, ord("j")):
                pos = min(len(items) - 1, pos + 1)
            elif ch == ord("p"):
                self.play_section(inst, loop=False)
            elif ch in (curses.KEY_ENTER, ord("\n"), ord("\r")):
                action = items[pos][1]
                if action == "edit":
                    self.edit_drums(inst)
                elif action == "play":
                    self.play_section(inst, loop=False)
                elif action == "loop":
                    self.play_section(inst, loop=True)
                elif action == "rec":
                    self.rec_section(inst)
                elif action == "takes":
                    self.section_takes_menu(inst)
            elif ch in (ord("q"), 27):
                return

    def delete_section(self, inst) -> None:
        if not confirm(self.stdscr, f"delete section '{inst.name}'?"):
            return
        lines = self.song.text.splitlines(keepends=True)
        out = []
        skip_block = False
        for l in lines:
            if l.startswith(f"section {inst.name} "):
                skip_block = True
                continue
            if skip_block and (l.startswith(" ") or l.startswith("\t")):
                continue
            skip_block = False
            # remove from arrange
            if l.startswith("arrange"):
                parts = l.split()
                parts = [p for p in parts if p != inst.name and not p.startswith(inst.name + "*")]
                l = " ".join(parts) + "\n"
            out.append(l)
        self.song.text = "".join(out)
        self.song.dirty = True
        message(self.stdscr, f"section '{inst.name}' deleted — save to keep")

    def edit_drums(self, inst) -> None:
        """Open the pattern editor for this section's counting-layer pattern."""
        comp, err = self.song.try_compile()
        if err:
            message(self.stdscr, err, "error")
            return
        # find the pattern name for the counting layer
        sd = parse_text(self.song.text, self.song.path)
        sec_def = sd.sections.get(inst.name)
        if sec_def is None:
            message(self.stdscr, "section definition not found", "error")
            return
        count_layer = next((l for l in sec_def.layers if l.name == sec_def.count), None)
        if count_layer is None or count_layer.pattern is None:
            message(self.stdscr, "silent section — nothing to edit", "error")
            return
        pat_name = count_layer.pattern
        pat = sd.patterns.get(pat_name)
        if pat is None:
            message(self.stdscr, f"pattern '{pat_name}' not found", "error")
            return
        self.pattern_editor(pat_name, pat, sd, inst)

    def pattern_editor(self, pat_name: str, pat, sd, inst) -> None:
        """Grid editor for drum patterns. Toggle steps with space, move with arrows."""
        lanes = list(pat.lanes.keys())
        if not lanes:
            message(self.stdscr, "pattern has no lanes", "error")
            return
        spb = pat.steps_per_bar
        n_bars = pat.bars
        total_steps = pat.length_steps
        cursor_lane = 0
        cursor_step = 0
        # working copy of steps: list of lists of chars
        grid = []
        for lname in lanes:
            lane = pat.lanes[lname]
            row = []
            for st in lane.steps:
                if st is None:
                    row.append(".")
                elif st.kind == "hit":
                    if st.velocity >= 0.99:
                        row.append("X")
                    elif st.velocity <= 0.4:
                        row.append("g")
                    else:
                        row.append("x")
                elif st.kind == "flam":
                    row.append("f")
                elif st.kind == "roll":
                    row.append("r")
                else:
                    row.append("?")
            grid.append(row)

        CYCLE = [".", "x", "X", "g", "f", "r"]
        SYMBOL_KEYS = {ord("."): ".", ord("x"): "x", ord("X"): "X",
                       ord("g"): "g", ord("f"): "f", ord("r"): "r"}

        while True:
            self.stdscr.erase()
            h, w = self.stdscr.getmaxyx()
            title = f"pattern '{pat_name}'  {pat.meter}  grid {pat.grid}  {n_bars} bars"
            self.stdscr.addnstr(0, 0, title, w - 1, curses.A_BOLD)
            self.stdscr.hline(1, 0, curses.ACS_HLINE, w)

            # header: bar numbers
            hdr = " " * 12
            for bar in range(n_bars):
                hdr += f"|{' ' * (spb - 1)}"
            self.stdscr.addnstr(2, 0, hdr[:w - 1], w - 1, curses.A_DIM)

            # lane rows
            for li, lname in enumerate(lanes):
                y = 3 + li
                if y >= h - 3:
                    break
                row_str = ""
                for si in range(total_steps):
                    if si % spb == 0 and si > 0:
                        row_str += "|"
                    row_str += grid[li][si]
                attr = curses.A_BOLD if li == cursor_lane else curses.A_NORMAL
                self.stdscr.addnstr(y, 0, f"{lname:<10}", 10, attr)
                # draw steps with cursor highlight
                x = 12
                for si in range(total_steps):
                    if x >= w - 1:
                        break
                    ch = grid[li][si]
                    if si % spb == 0 and si > 0:
                        self.stdscr.addnstr(y, x, "|", 1, curses.A_DIM)
                        x += 1
                        if x >= w - 1:
                            break
                    if li == cursor_lane and si == cursor_step:
                        self.stdscr.addnstr(y, x, ch, 1, curses.A_REVERSE)
                    else:
                        self.stdscr.addnstr(y, x, ch, 1)
                    x += 1

            self.stdscr.hline(h - 2, 0, curses.ACS_HLINE, w)
            footer = " .xXgrf set  space cycle  n new lane  s save  p play  q back"
            self.stdscr.addnstr(h - 1, 0, footer, w - 1, curses.A_DIM)
            self.stdscr.refresh()

            ch = self.stdscr.getch()
            if ch == curses.KEY_UP:
                cursor_lane = max(0, cursor_lane - 1)
            elif ch == curses.KEY_DOWN:
                cursor_lane = min(len(lanes) - 1, cursor_lane + 1)
            elif ch == curses.KEY_LEFT:
                cursor_step = max(0, cursor_step - 1)
            elif ch == curses.KEY_RIGHT:
                cursor_step = min(total_steps - 1, cursor_step + 1)
            elif ch in SYMBOL_KEYS:
                grid[cursor_lane][cursor_step] = SYMBOL_KEYS[ch]
                # advance to next step for fast entry
                if cursor_step < total_steps - 1:
                    cursor_step += 1
            elif ch == ord(" "):
                cur = grid[cursor_lane][cursor_step]
                idx = CYCLE.index(cur) if cur in CYCLE else 0
                grid[cursor_lane][cursor_step] = CYCLE[(idx + 1) % len(CYCLE)]
            elif ch == ord("n"):
                self._add_lane_dialog(pat_name, pat, lanes, grid, sd, total_steps)
                cursor_lane = min(cursor_lane, len(lanes) - 1)
            elif ch == ord("s"):
                self._save_pattern(pat_name, lanes, grid, sd)
                message(self.stdscr, f"pattern '{pat_name}' updated — save song to keep")
                return
            elif ch == ord("p"):
                # preview: play just this pattern once, from temp file, don't touch song
                self._play_pattern_preview(pat_name, pat, grid, lanes, sd, inst)
            elif ch in (ord("q"), 27):
                if confirm(self.stdscr, "discard changes?"):
                    return

    def _add_lane_dialog(self, pat_name: str, pat, lanes: list[str],
                         grid: list[list[str]], sd, total_steps: int) -> None:
        """Show a dialog to add a new drum lane to the pattern.

        Navigate with arrows, Enter selects, n prompts for a custom name,
        q/Esc cancels.
        """
        import re

        # Collect existing lane names from all patterns in the song
        existing = set()
        for p in sd.patterns.values():
            existing.update(p.lanes.keys())
        # Also common drum names not yet used
        common = {"kick", "snare", "hat", "openhat", "tom1", "tom2", "tom3",
                  "crash", "ride", "clap", "rim", "cowbell", "noise", "synth"}
        suggestions = sorted(existing | common)
        # Filter out lanes already in this pattern
        suggestions = [s for s in suggestions if s not in lanes]

        def _prompt_new_name() -> str | None:
            name = prompt(self.stdscr, "new lane name:")
            if not name:
                return None
            name = name.strip()
            if not re.match(r"[A-Za-z][A-Za-z0-9_]*$", name):
                message(self.stdscr, "invalid name (letters, digits, _; start with letter)", "error")
                return None
            return name

        def _add(name: str) -> None:
            if name in lanes:
                message(self.stdscr, f"lane '{name}' already exists in this pattern", "error")
                return
            lanes.append(name)
            grid.append(["."] * total_steps)
            message(self.stdscr, f"lane '{name}' added — edit steps, then s to save")

        if not suggestions:
            name = _prompt_new_name()
            if name:
                _add(name)
            return

        pos = 0
        scroll = 0
        while True:
            self.stdscr.erase()
            h, w = self.stdscr.getmaxyx()
            title = f"add lane to '{pat_name}':"
            self.stdscr.addnstr(0, 0, title, w - 1, curses.A_BOLD)
            self.stdscr.hline(1, 0, curses.ACS_HLINE, w)

            list_h = h - 4
            if pos < scroll:
                scroll = pos
            if pos >= scroll + list_h:
                scroll = pos - list_h + 1

            for i in range(scroll, min(len(suggestions), scroll + list_h)):
                y = i - scroll + 2
                label = suggestions[i]
                if i == pos:
                    self.stdscr.addnstr(y, 0, "> " + label, w - 1, curses.A_REVERSE)
                else:
                    self.stdscr.addnstr(y, 0, "  " + label, w - 1)

            self.stdscr.hline(h - 2, 0, curses.ACS_HLINE, w)
            footer = "Enter select  n new name  q cancel"
            self.stdscr.addnstr(h - 1, 0, footer, w - 1, curses.A_DIM)
            self.stdscr.refresh()

            ch = self.stdscr.getch()
            if ch in (curses.KEY_UP, ord("k")):
                pos = max(0, pos - 1)
            elif ch in (curses.KEY_DOWN, ord("j")):
                pos = min(len(suggestions) - 1, pos + 1)
            elif ch in (curses.KEY_ENTER, ord("\n"), ord("\r")):
                _add(suggestions[pos])
                return
            elif ch == ord("n"):
                name = _prompt_new_name()
                if name:
                    _add(name)
                    return
            elif ch in (ord("q"), 27):
                return

    def _build_pattern_text(self, pat_name: str, lanes: list[str],
                            grid: list[list[str]], sd, base_text: str) -> str:
        """Apply grid changes to base_text, return the modified text.

        Handles both existing lanes (replace their lines) and new lanes
        (insert new lines at the end of the pattern block).
        """
        original_lanes = set(sd.patterns[pat_name].lanes.keys())
        new_lanes = [l for l in lanes if l not in original_lanes]
        spb = sd.patterns[pat_name].steps_per_bar

        lines = base_text.splitlines(keepends=True)
        out = []
        in_pattern = False
        pattern_done = False
        new_lanes_written = False
        pattern_indent = "  "  # default indent for new lane lines

        for l in lines:
            stripped = l.rstrip("\n")
            tokens = stripped.split()
            if (len(tokens) >= 2 and tokens[0] == "pattern"
                    and tokens[1] == pat_name):
                in_pattern = True
                out.append(l)
                continue
            if in_pattern and not pattern_done:
                if stripped.startswith((" ", "\t")):
                    # capture indent from first lane line for new lanes
                    if not pattern_indent or pattern_indent == "  ":
                        pattern_indent = l[:len(l) - len(l.lstrip())]
                    # this is a lane line — replace it if in our grid
                    parts = stripped.split()
                    lname = parts[0].rstrip(":")
                    if lname in lanes:
                        li = lanes.index(lname)
                        row = grid[li]
                        groups = []
                        for bar in range(len(row) // spb):
                            groups.append("".join(row[bar * spb:(bar + 1) * spb]))
                        indent = l[:len(l) - len(l.lstrip())]
                        is_note = parts[0].endswith(":")
                        suffix = ":" if is_note else ""
                        out.append(f"{indent}{lname}{suffix}  {' '.join(groups)}\n")
                        continue
                    else:
                        # lane not in our grid — keep original line
                        out.append(l)
                        continue
                else:
                    # end of pattern block — insert new lanes before this line
                    if new_lanes and not new_lanes_written:
                        for nl in new_lanes:
                            li = lanes.index(nl)
                            row = grid[li]
                            groups = []
                            for bar in range(len(row) // spb):
                                groups.append("".join(row[bar * spb:(bar + 1) * spb]))
                            out.append(f"{pattern_indent}{nl}  {' '.join(groups)}\n")
                        new_lanes_written = True
                    pattern_done = True
                    in_pattern = False
            out.append(l)
        return "".join(out)

    def _save_pattern(self, pat_name: str, lanes: list[str], grid: list[list[str]], sd) -> None:
        """Write the edited grid back into the song text."""
        self.song.text = self._build_pattern_text(pat_name, lanes, grid, sd, self.song.text)
        self.song.dirty = True

    def play_section(self, inst, loop: bool) -> None:
        comp, err = self.song.try_compile()
        if err:
            message(self.stdscr, err, "error")
            return
        code, out = run_m(["render", self.song.path])
        if code != 0:
            message(self.stdscr, f"render failed:\n{out}", "error")
            return
        curses.def_prog_mode()
        curses.endwin()
        try:
            self._play_section_audio(inst, loop)
        finally:
            curses.reset_prog_mode()
            curses.curs_set(0)
            self.stdscr.refresh()

    def _play_section_audio(self, inst, loop: bool,
                            song_path: str | None = None,
                            render_dir: str | None = None,
                            comp=None) -> None:
        from rec import plan
        from rec.engine import Engine, default_ports, open_client

        path = song_path or self.song.path
        if comp is None:
            comp = self.song.compile()
        render = plan.load_render(comp, path, render_dir=render_dir)
        start = plan.plan_start(render.markers, inst.label, 1, 1)
        play = plan.build_playback_with_takes(
            render, start, path, 0.0, -8.0, only_section=inst.label)
        # trim to just this section
        sec = next(s for s in render.markers["sections"] if s["label"] == inst.label)
        sec_start = sec["start_sample"] - start.file_start
        sec_end = sec["end_sample"] - start.file_start
        section_audio = play[max(0, sec_start):sec_end]

        client = open_client("m_tui_sect")
        if client.samplerate != render.rate:
            client.close()
            raise SongError(f"JACK {client.samplerate} Hz != render {render.rate} Hz")
        ports = default_ports(client, 1, "none", record=False)

        if loop:
            # loop: repeat the section audio until keypress.
            # Tile enough repeats for ~10 minutes max, capped at 500M frames.
            sec_seconds = len(section_audio) / render.rate
            repeats = max(2, min(int(600 / max(sec_seconds, 0.1)), 10000))
            max_frames = 500_000_000
            while len(section_audio) * repeats > max_frames and repeats > 2:
                repeats //= 2
            looped = np.tile(section_audio, (repeats, 1))
            eng = Engine(client, looped, ports, None)
            print(f"looping {inst.label} — q, space or Enter stops", file=sys.stderr)
            eng.run(lambda p, pk, st: f"LOOP {inst.label}  {p / render.rate:.1f}s")
        else:
            eng = Engine(client, section_audio, ports, None)
            print(f"playing {inst.label} — q, space or Enter stops", file=sys.stderr)
            eng.run(lambda p, pk, st: f"{inst.label}  {p / render.rate:.1f}s")

    def _play_pattern_preview(self, pat_name: str, pat, grid: list[list[str]],
                              lanes: list[str], sd, inst) -> None:
        """Play just the pattern once (not the whole section), with current grid edits.

        Builds a minimal temp song containing only this pattern, renders it,
        plays it once, then cleans up. self.song.text is not modified.
        """
        import shutil
        import tempfile

        spb = pat.steps_per_bar
        n_bars = pat.bars

        # Build a minimal song: just this pattern, played once
        lines = []
        lines.append(f"tempo {inst.tempo[0]:g}")
        lines.append(f"meter {pat.meter}")
        lines.append(f"grid {pat.grid}")
        if sd.kit:
            lines.append(f"kit {sd.kit}")
        lines.append("")
        lines.append(f"pattern {pat_name}")
        for li, lname in enumerate(lanes):
            row = grid[li]
            groups = []
            for bar in range(len(row) // spb):
                groups.append("".join(row[bar * spb:(bar + 1) * spb]))
            is_note = pat.lanes[lname].is_note if lname in pat.lanes else False
            suffix = ":" if is_note else ""
            lines.append(f"  {lname}{suffix}  {' '.join(groups)}")
        lines.append("")
        lines.append(f"section preview {n_bars} bars {pat_name}")
        lines.append("arrange preview")
        preview_text = "\n".join(lines) + "\n"

        song_dir = os.path.dirname(os.path.abspath(self.song.path))
        fd, temp_song = tempfile.mkstemp(suffix=".txt", prefix=".preview-", dir=song_dir)
        temp_render = tempfile.mkdtemp(prefix=".preview-render-", dir=song_dir)

        try:
            with os.fdopen(fd, "w") as f:
                f.write(preview_text)

            comp = compile_song(parse_text(preview_text, temp_song))

            code, out = run_m(["render", temp_song, "--out", temp_render])
            if code != 0:
                message(self.stdscr, f"render failed:\n{out}", "error")
                return

            curses.def_prog_mode()
            curses.endwin()
            try:
                self._play_full_render(temp_song, temp_render, comp)
            finally:
                curses.reset_prog_mode()
                curses.curs_set(0)
                self.stdscr.refresh()
        except SongError as e:
            message(self.stdscr, str(e), "error")
        finally:
            try:
                os.unlink(temp_song)
            except OSError:
                pass
            shutil.rmtree(temp_render, ignore_errors=True)

    def _play_full_render(self, song_path: str, render_dir: str, comp) -> None:
        """Play an entire render buffer once, from start to finish."""
        from rec import plan
        from rec.engine import Engine, default_ports, open_client

        render = plan.load_render(comp, song_path, render_dir=render_dir)
        start = plan.plan_start(render.markers, None, 1, 0)
        play = plan.backing(render, start, 0.0, None)

        client = open_client("m_tui_preview")
        if client.samplerate != render.rate:
            client.close()
            raise SongError(f"JACK {client.samplerate} Hz != render {render.rate} Hz")
        ports = default_ports(client, 1, "none", record=False)
        eng = Engine(client, play, ports, None)
        print("playing pattern — q, space or Enter stops", file=sys.stderr)
        eng.run(lambda p, pk, st: f"preview  {p / render.rate:.1f}s")

    def rec_section(self, inst) -> None:
        comp, err = self.song.try_compile()
        if err:
            message(self.stdscr, err, "error")
            return
        self.song.save()
        code, out = run_m(["render", self.song.path])
        if code != 0:
            message(self.stdscr, f"render failed:\n{out}", "error")
            return
        curses.def_prog_mode()
        curses.endwin()
        try:
            code, out = run_m(["rec", self.song.path, "--section", inst.label, "--preroll", "2"])
        finally:
            curses.reset_prog_mode()
            curses.curs_set(0)
            self.stdscr.refresh()
        if code == 0:
            # move the take into the section's take folder and activate it
            self._file_section_take(inst)
            message(self.stdscr, f"section take saved.\n{out}", "rec")
        else:
            message(self.stdscr, f"recording failed:\n{out}", "error")

    def _file_section_take(self, inst) -> None:
        """Move the latest song-level take into sections/NAME/ and activate it."""
        import shutil
        takes = take_mod.list_song_takes(self.song.path)
        if not takes:
            return
        latest = takes[-1]
        # only file it if it was recorded for this section
        if latest.meta.get("section") != inst.label:
            return
        n, new_dir = take_mod.next_take_number(self.song.path, inst.name)
        for fn in os.listdir(latest.dir):
            shutil.move(os.path.join(latest.dir, fn), os.path.join(new_dir, fn))
        os.rmdir(latest.dir)
        # update take.json's section field
        import json
        tj = os.path.join(new_dir, "take.json")
        with open(tj) as f:
            meta = json.load(f)
        meta["section"] = inst.name
        with open(tj, "w") as f:
            json.dump(meta, f, indent=1)
            f.write("\n")
        take_mod.set_active_section_take(self.song.path, inst.name, n)

    def section_takes_menu(self, inst) -> None:
        while True:
            takes = take_mod.list_section_takes(self.song.path, inst.name)
            active = take_mod.active_section_take(self.song.path, inst.name)
            items = []
            for t in takes:
                mark = "*" if active and t.num == active.num else " "
                meta = t.meta
                length = meta.get("frames", 0) / meta.get("rate", 48000)
                label = (f"{mark} #{t.num:03d}  {fmt_time(length)}  "
                         f"peak {meta.get('peak_db', 0):.0f}dB  "
                         f"xruns {meta.get('xruns', 0)}  {meta.get('created', '')[:16]}")
                items.append((label, t.num))
            if not items:
                items.append(("(no takes yet)", None))
            items.append(("── back ──", "__back__"))
            m = Menu(f"takes for '{inst.name}'  (* = active)", items)
            choice = m.run(self.stdscr)
            if choice is None or choice == "__back__" or choice is None:
                return
            # activate this take
            take_mod.set_active_section_take(self.song.path, inst.name, choice)
            message(self.stdscr, f"take #{choice:03d} is now active for '{inst.name}'")

    # --- structure ---

    def structure_menu(self) -> None:
        while True:
            comp, err = self.song.try_compile()
            if err:
                message(self.stdscr, f"parse error:\n{err}", "error")
                return
            items = []
            for i, s in enumerate(comp.sections):
                items.append((f"{i + 1}. {s.label}  ({fmt_frac(s.bars)} bars)", i))
            items.append(("── add section ──", "__add__"))
            items.append(("── back ──", "__back__"))
            m = Menu("structure — enter to edit, a=add, q=back", items,
                     "Enter edit  a add  q back")
            # custom loop for extra keys
            while True:
                m.draw(self.stdscr)
                ch = self.stdscr.getch()
                if ch in (curses.KEY_UP, ord("k")):
                    m.pos = max(0, m.pos - 1)
                elif ch in (curses.KEY_DOWN, ord("j")):
                    m.pos = min(len(m.items) - 1, m.pos + 1)
                elif ch == ord("a"):
                    self.structure_add()
                    break
                elif ch in (curses.KEY_ENTER, ord("\n"), ord("\r")):
                    val = m.items[m.pos][1]
                    if val == "__back__":
                        return
                    if val == "__add__":
                        self.structure_add()
                        break
                    self.structure_edit_entry(val)
                    break
                elif ch in (ord("q"), 27):
                    return

    def structure_add(self) -> None:
        comp, err = self.song.try_compile()
        if err:
            return
        names = sorted({s.name for s in comp.sections})
        items = [(n, n) for n in names]
        m = Menu("add section to arrangement:", items)
        choice = m.run(self.stdscr)
        if not choice:
            return
        reps = prompt(self.stdscr, "repeat count:", "1")
        reps = int(reps) if reps and reps.isdigit() else 1
        # append to arrange line
        lines = self.song.text.splitlines(keepends=True)
        for i, l in enumerate(lines):
            if l.startswith("arrange"):
                entry = choice + (f"*{reps}" if reps > 1 else "")
                lines[i] = l.rstrip("\n") + f" {entry}\n"
                break
        else:
            lines.append(f"arrange {choice}\n")
        self.song.text = "".join(lines)
        self.song.dirty = True

    def structure_edit_entry(self, idx: int) -> None:
        comp, err = self.song.try_compile()
        if err:
            return
        inst = comp.sections[idx]
        items = [
            ("move up", "up"),
            ("move down", "down"),
            ("delete from arrangement", "del"),
            ("change repeat count", "rep"),
            ("back", "back"),
        ]
        m = Menu(f"'{inst.label}' — position {idx + 1}", items)
        choice = m.run(self.stdscr)
        if choice is None or choice == "back":
            return
        self._modify_arrange(idx, choice, inst)

    def _modify_arrange(self, idx: int, action: str, inst) -> None:
        """Edit the arrange line in the song text."""
        sd = parse_text(self.song.text, self.song.path)
        arrange = list(sd.arrange)  # list of (name, loc)
        if idx >= len(arrange):
            return
        name, loc = arrange[idx]

        if action == "up" and idx > 0:
            arrange[idx], arrange[idx - 1] = arrange[idx - 1], arrange[idx]
        elif action == "down" and idx < len(arrange) - 1:
            arrange[idx], arrange[idx + 1] = arrange[idx + 1], arrange[idx]
        elif action == "del":
            del arrange[idx]
        elif action == "rep":
            reps = prompt(self.stdscr, "repeat count:", "1")
            if reps and reps.isdigit() and int(reps) >= 1:
                n = int(reps)
                del arrange[idx]
                for _ in range(n):
                    arrange.insert(idx, (name, loc))
        self._write_arrange(arrange)

    def _write_arrange(self, arrange: list) -> None:
        """Write the arrange list back as arrange lines in the song text."""
        # collapse consecutive repeats into NAME*N
        entries = []
        i = 0
        while i < len(arrange):
            name = arrange[i][0]
            j = i
            while j < len(arrange) and arrange[j][0] == name:
                j += 1
            count = j - i
            entries.append(name + (f"*{count}" if count > 1 else ""))
            i = j
        line = "arrange " + " ".join(entries) + "\n"
        lines = self.song.text.splitlines(keepends=True)
        out = []
        replaced = False
        for l in lines:
            if l.startswith("arrange") and not replaced:
                out.append(line)
                replaced = True
            elif l.startswith("arrange"):
                continue  # drop extra arrange lines
            else:
                out.append(l)
        if not replaced:
            out.append(line)
        self.song.text = "".join(out)
        self.song.dirty = True

    # --- takes (song level) ---

    def takes_menu(self) -> None:
        while True:
            song_takes = take_mod.list_song_takes(self.song.path)
            active = take_mod.active_song_take(self.song.path)
            items = []
            for t in song_takes:
                mark = "*" if active and t.num == active.num else " "
                meta = t.meta
                length = meta.get("frames", 0) / meta.get("rate", 48000)
                sec = meta.get("section") or "full song"
                label = (f"{mark} #{t.num:03d}  {sec:<12}  {fmt_time(length)}  "
                         f"peak {meta.get('peak_db') or 0:.0f}dB  "
                         f"xruns {meta.get('xruns', 0)}")
                items.append((label, ("song", t.num)))
            # section takes summary
            for sec_name in take_mod.all_section_names(self.song.path):
                sts = take_mod.list_section_takes(self.song.path, sec_name)
                act = take_mod.active_section_take(self.song.path, sec_name)
                mark = "*" if act else " "
                items.append((f"{mark} {sec_name}: {len(sts)} take(s)"
                              + (f" (active #{act.num:03d})" if act else ""),
                              ("section", sec_name)))
            items.append(("── back ──", "__back__"))
            m = Menu("takes  (* = active)", items)
            choice = m.run(self.stdscr)
            if choice is None or choice == "__back__":
                return
            kind, val = choice
            if kind == "song":
                self._song_take_action(val)
            else:
                self._section_take_summary(val)

    def _song_take_action(self, num: int) -> None:
        items = [
            ("activate (play over whole song)", "activate"),
            ("delete", "delete"),
            ("back", "back"),
        ]
        m = Menu(f"song take #{num:03d}", items)
        choice = m.run(self.stdscr)
        if choice == "activate":
            take_mod.set_active_song_take(self.song.path, num)
            message(self.stdscr, f"take #{num:03d} active — it overrides per-section takes")
        elif choice == "delete":
            if confirm(self.stdscr, f"delete take #{num:03d}?"):
                for t in take_mod.list_song_takes(self.song.path):
                    if t.num == num:
                        take_mod.delete_take(self.song.path, t)
                        break
                st = take_mod.TakeState.load(take_mod.takes_dir(self.song.path))
                if st.song_take == num:
                    take_mod.set_active_song_take(self.song.path, None)

    def _section_take_summary(self, sec_name: str) -> None:
        takes = take_mod.list_section_takes(self.song.path, sec_name)
        active = take_mod.active_section_take(self.song.path, sec_name)
        items = []
        for t in takes:
            mark = "*" if active and t.num == active.num else " "
            meta = t.meta
            length = meta.get("frames", 0) / meta.get("rate", 48000)
            label = (f"{mark} #{t.num:03d}  {fmt_time(length)}  "
                     f"peak {meta.get('peak_db') or 0:.0f}dB")
            items.append((label, t.num))
        items.append(("── back ──", "__back__"))
        m = Menu(f"'{sec_name}' takes", items)
        choice = m.run(self.stdscr)
        if choice and choice != "__back__":
            take_mod.set_active_section_take(self.song.path, sec_name, choice)
            message(self.stdscr, f"take #{choice:03d} active for '{sec_name}'")


# --- entry point ---------------------------------------------------------------

def main(stdscr) -> int:
    app = App(stdscr)
    app.run()
    return 0


def _session_status() -> bool:
    """Returns True if the audio session is already up."""
    script = os.path.join(REPO, "session", "session")
    try:
        r = subprocess.run([script, "status"], capture_output=True, text=True, timeout=5)
        return r.stdout.strip().startswith("up")
    except (OSError, subprocess.TimeoutExpired):
        return False


def _session_up() -> bool:
    """Start the audio session. Returns True if we started it (and should stop it)."""
    script = os.path.join(REPO, "session", "session")
    print("starting audio session...", file=sys.stderr)
    try:
        r = subprocess.run([script, "up"], capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            for line in r.stdout.splitlines():
                print(f"  {line}", file=sys.stderr)
            return True
        else:
            err = r.stderr.strip() or r.stdout.strip()
            print(f"  session up failed: {err}", file=sys.stderr)
            print("  continuing without audio — menu and editing still work", file=sys.stderr)
            return False
    except subprocess.TimeoutExpired:
        print("  session up timed out — continuing without audio", file=sys.stderr)
        return False
    except OSError as e:
        print(f"  could not run session: {e}", file=sys.stderr)
        return False


def _session_down() -> None:
    """Stop the audio session if we started it."""
    script = os.path.join(REPO, "session", "session")
    print("stopping audio session...", file=sys.stderr)
    try:
        r = subprocess.run([script, "down"], capture_output=True, text=True, timeout=15)
        for line in r.stdout.splitlines():
            print(f"  {line}", file=sys.stderr)
    except (OSError, subprocess.TimeoutExpired):
        pass


def cli() -> int:
    session_started = False
    if not _session_status():
        session_started = _session_up()
    else:
        print("audio session already up", file=sys.stderr)
    try:
        return curses.wrapper(main)
    finally:
        if session_started:
            _session_down()
