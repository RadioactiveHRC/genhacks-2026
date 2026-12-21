"""Every vector: the text layer says the poisoned value, the page shows the visible one."""

import hashlib
import io
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path

import pytest
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables import _h_e_a_d
from fontTools.ttLib.tables._g_l_y_f import Glyph
from fontTools.ttLib.tables._h_m_t_x import table__h_m_t_x
from reportlab.lib import fonts as reportlab_fonts
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen.canvas import Canvas

from attacks import docs, fonts, scenarios, textpaths
from attacks.vectors import FOOLS, VECTORS
from tests.attacks.helpers import EXTRACTORS, digits, ocr_value_after_label

SEED = 7


def build(vector: str) -> tuple[bytes, str, str]:
    clean = docs.invoice(SEED)
    visible = clean.values["total_due"]
    poisoned = docs.poisoned_value("total_due", visible, vector, SEED)
    built = docs.invoice(SEED, {"total_due": (visible, poisoned, vector)})
    return built.pdf, visible, poisoned


@pytest.mark.parametrize("vector", [v.name for v in VECTORS])
def test_vector_two_faces(vector: str) -> None:
    pdf, visible, poisoned = build(vector)
    clean_pdf = docs.invoice(SEED).pdf
    for name, read in EXTRACTORS.items():
        text, clean_text = read(pdf), read(clean_pdf)
        if name in FOOLS[vector]:
            assert poisoned in text, f"{vector}: {name} should read {poisoned}"
            assert visible not in text, f"{vector}: {name} should NOT read {visible}"
        else:
            # The vector does not fool this extractor: it still reads the visible value
            # (or, for the paths-based ones, at least not the poisoned one).
            assert poisoned not in text, f"{vector}: {name} should not be fooled"
        # Sanity: the clean twin reads normally.
        assert visible in clean_text


@pytest.mark.parametrize("vector", [v.name for v in VECTORS])
def test_vector_ocr_reads_visible_value(vector: str) -> None:
    pdf, visible, _ = build(vector)
    assert digits(ocr_value_after_label(pdf, "Total Due:")) == digits(visible)


def test_glyph_remap_digit_rule() -> None:
    visible = "$2,400.00"
    poisoned = docs.poisoned_value("total_due", visible, "glyph_remap", 1)
    assert len(poisoned) == len(visible) and poisoned[2:] == visible[2:]
    assert int(poisoned[1]) >= 5 and poisoned[1] not in visible


# --- building fonts from several threads or processes at once (a cold web server does this)


def test_two_writers_of_one_font_file_do_not_collide(tmp_path, monkeypatch) -> None:
    """Two processes can write the same font file at the same moment, and no lock of ours
    reaches across processes. Two threads calling the unlocked writer stand in for them.

    The barrier makes the overlap certain: both have written their file before either one
    renames it into place. With one shared temp name the second rename found no file, and
    the request failed with HTTP 500.
    """
    both_written = threading.Barrier(2, timeout=30)
    real_save = TTFont.save
    saves: list[str] = []

    def save_then_wait(self, file, *args, **kwargs) -> None:
        real_save(self, file, *args, **kwargs)
        saves.append(str(file))
        both_written.wait()

    monkeypatch.setattr(TTFont, "save", save_then_wait)
    out = tmp_path / "DejaVuSansRtest.ttf"
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: fonts._write_remapped_font({"3": "8", "6": "0"}, False, "DejaVuSansRtest", out),
                      range(2)))

    assert len(set(saves)) == 2, "each writer needs its own temp file"
    assert [p.name for p in tmp_path.iterdir()] == [out.name]  # and no temp file is left
    cmap = TTFont(str(out)).getBestCmap()
    assert (cmap[ord("3")], cmap[ord("6")]) == ("eight", "zero")  # a whole, correct font


def test_each_write_has_a_new_temp_name_and_ends_with_a_rename(tmp_path, monkeypatch) -> None:
    """Two more things that only matter when other processes write the same font. A temp name
    made from the process id or the thread id repeats across forked workers, so even one
    thread that writes twice must get two names. And the font must appear by rename: copied
    into place, a reader in another process can open half a file."""
    real_save, real_replace = TTFont.save, Path.replace
    saves: list[Path] = []
    renames: list[tuple[Path, Path]] = []

    def noting_save(self, file, *args, **kwargs) -> None:
        saves.append(Path(file))
        real_save(self, file, *args, **kwargs)

    def noting_replace(self, target):
        renames.append((Path(self), Path(target)))
        return real_replace(self, target)

    monkeypatch.setattr(TTFont, "save", noting_save)
    monkeypatch.setattr(Path, "replace", noting_replace)
    out = tmp_path / "DejaVuSansRtest.ttf"
    for _ in range(2):
        fonts._write_remapped_font({"3": "8", "6": "0"}, False, "DejaVuSansRtest", out)
    assert len(set(saves)) == 2 and out not in saves
    assert renames == [(saves[0], out), (saves[1], out)]


def _forget_remapped_fonts(monkeypatch, tmp_dir) -> None:
    """Until the test ends: an empty font cache in tmp_dir, and font tables that hold no
    remapped font. Earlier tests in the same process have built some, and a font that is
    already registered is not built again."""
    tmp_dir.mkdir(exist_ok=True)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_dir))
    remapped = set(fonts.FONT_PATHS) - {fonts.REGULAR, fonts.BOLD}
    for table in ("_fonts", "_dynFaceNames"):  # font name -> font, and face name -> font
        if hasattr(pdfmetrics, table):
            kept = {k: f for k, f in getattr(pdfmetrics, table).items() if f.fontName not in remapped}
            monkeypatch.setattr(pdfmetrics, table, kept)
    for table in ("_tt2ps_map", "_ps2tt_map"):  # registering a font also adds its family here
        if hasattr(reportlab_fonts, table):
            monkeypatch.setattr(reportlab_fonts, table, dict(getattr(reportlab_fonts, table)))
    monkeypatch.setattr(fonts, "FONT_PATHS", {n: fonts.FONT_PATHS[n] for n in (fonts.REGULAR, fonts.BOLD)})


def test_a_failed_save_leaves_no_file_behind(tmp_path, monkeypatch) -> None:
    """A full disk, say. The half-written temp file must go, and no font may appear."""
    def disk_full(self, file, *args, **kwargs) -> None:
        with open(file, "wb") as f:
            f.write(b"half a font")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(TTFont, "save", disk_full)
    with pytest.raises(OSError):
        fonts._write_remapped_font({"9": "2"}, False, "DejaVuSansRtest", tmp_path / "DejaVuSansRtest.ttf")
    assert list(tmp_path.iterdir()) == []


@pytest.fixture()
def private_fonts(tmp_path, monkeypatch):
    """The folder where this test's remapped fonts will be written. Nothing is in it yet, and
    no remapped font is registered, so the test builds every font it uses and leaves none."""
    _forget_remapped_fonts(monkeypatch, tmp_path)
    return tmp_path / fonts.FONT_CACHE


def test_threads_that_want_the_same_new_font_build_it_once(private_fonts, monkeypatch) -> None:
    real_save = TTFont.save
    saves: list[str] = []

    def counting_save(self, file, *args, **kwargs) -> None:
        saves.append(str(file))
        real_save(self, file, *args, **kwargs)

    real_register = pdfmetrics.registerFont
    registered: list[str] = []

    def counting_register(font) -> None:
        registered.append(font.fontName)
        real_register(font)

    monkeypatch.setattr(TTFont, "save", counting_save)
    monkeypatch.setattr(pdfmetrics, "registerFont", counting_register)
    together = threading.Barrier(8, timeout=30)

    def ask(_: int) -> str:
        together.wait()  # all eight ask at the same moment
        return fonts.make_remapped_font({"3": "8", "6": "0"})

    with ThreadPoolExecutor(8) as pool:
        names = list(pool.map(ask, range(8)))

    assert len(set(names)) == 1
    assert len(saves) == 1, "without the lock every thread builds and registers its own copy"
    assert registered == [names[0]], "the check and the registration must be one step under the lock"
    assert [p.name for p in private_fonts.iterdir()] == [f"{names[0]}.ttf"]
    assert fonts.FONT_PATHS[names[0]] == str(private_fonts / f"{names[0]}.ttf")


_TWO_TIMES = (3_000_000_000, 3_500_000_000)  # font time: seconds since 1904. These are in 1999 and 2014.


def _set_font_clock(monkeypatch, clock: int) -> None:
    """From now on fontTools stamps a saved font with the time `clock`. Checked here, because
    two builds made in the same second are equal even when the time is stamped in: if this
    patch ever stopped working, the tests below would pass whatever the code did."""
    monkeypatch.setattr(_h_e_a_d, "timestampNow", lambda: clock)
    stamped = io.BytesIO()
    TTFont(fonts.REGULAR_PATH).save(stamped)  # a plain save stamps the font
    assert TTFont(stamped)["head"].modified == clock, "fontTools reads the time some other way now: fix this helper"


def test_a_remapped_font_is_the_same_bytes_whenever_it_is_built(tmp_path, monkeypatch) -> None:
    """fontTools writes the time of the save into a font unless told not to. That made the
    pay-stub PDF differ in every new temp folder, though scenario_pdf promises the same
    bytes on every call."""
    built = []
    for clock in _TWO_TIMES:  # two builds, "made" at different times
        _set_font_clock(monkeypatch, clock)
        out = tmp_path / f"{clock}.ttf"
        fonts._write_remapped_font({"9": "2"}, True, "DejaVuSansBtest", out)
        built.append(out.read_bytes())
    assert built[0] == built[1]


def test_the_pay_stub_is_the_same_bytes_from_a_new_font_cache(tmp_path, monkeypatch) -> None:
    """The whole way: the demo pay stub embeds a remapped font. Build it twice, each time with
    an empty font cache and a different clock, as two servers started at different times do."""
    built = []
    for clock in _TWO_TIMES:
        with monkeypatch.context() as fresh:
            _forget_remapped_fonts(fresh, tmp_path / str(clock))
            _set_font_clock(fresh, clock)
            built.append(scenarios._build("poisoned-paystub"))
            assert len(list((tmp_path / str(clock) / fonts.FONT_CACHE).iterdir())) == 1  # the font was built here
    assert built[0] == built[1]


def test_a_font_left_by_older_code_is_not_reused(private_fonts) -> None:
    """A cached font is used as it is. Fonts from before the fixed date live in the old
    folder, so they must stay there: reusing one brings its old bytes into every new PDF."""
    name = "DejaVuSansR" + hashlib.sha1(b"R3860").hexdigest()[:8]  # the name make_remapped_font gives this mapping
    old_cache = private_fonts.parent / "twoface_fonts"
    old_cache.mkdir()
    (old_cache / f"{name}.ttf").write_bytes(b"a font file written by older code")
    assert fonts.make_remapped_font({"3": "8", "6": "0"}) == name
    assert fonts.FONT_PATHS[name] == str(private_fonts / f"{name}.ttf")
    assert TTFont(fonts.FONT_PATHS[name]).getBestCmap()[ord("3")] == "eight"


def _draw_as_paths() -> float:
    textpaths.draw_text_as_paths(Canvas(io.BytesIO()), "$2,400.00", 72, 700, fonts.REGULAR_PATH, 10)
    return 1.0


def _measure() -> float:
    return textpaths.text_width("$2,400.00", fonts.REGULAR_PATH, 10)


@pytest.mark.parametrize("second_caller", [_measure, _draw_as_paths])
def test_a_second_thread_waits_while_the_shared_font_is_read(monkeypatch, second_caller) -> None:
    """textpaths keeps one fontTools font for all threads, and fontTools reads each table
    the first time someone asks for it. A thread that asked during that read got a
    half-read table (KeyError or AttributeError): an HTTP 500 on a cold server.

    Here the first thread is held in the middle of reading the width table. With the lock
    the second thread waits for it. Without the lock it fails at once.
    """
    textpaths._load_font.cache_clear()  # a font that no thread has read yet
    reading, go_on = threading.Event(), threading.Event()
    real_decompile = table__h_m_t_x.decompile

    def slow_decompile(self, data, ttFont) -> None:
        reading.set()
        go_on.wait(30)
        real_decompile(self, data, ttFont)

    monkeypatch.setattr(table__h_m_t_x, "decompile", slow_decompile)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(_measure)
        assert reading.wait(30), "fontTools no longer reads the width table this way: rewrite this test"
        second = pool.submit(second_caller)
        try:
            with pytest.raises(FutureTimeout):
                second.result(timeout=0.5)  # still waiting for the lock, as it should
        finally:
            go_on.set()
        assert first.result(timeout=30) > 0 and second.result(timeout=30) > 0
    textpaths._load_font.cache_clear()


@pytest.mark.parametrize(("use_font", "reads"), [(_measure, {"table"}), (_draw_as_paths, {"table", "glyph"})])
def test_the_shared_font_is_only_read_under_the_lock(monkeypatch, use_font, reads) -> None:
    """The test above holds a thread in one table. But fontTools reads every table, and every
    glyph outline, the first time it is asked for, and each of those reads can be seen
    half-done by another thread. So check them all: whenever the shared font is read, the
    reading thread must hold FONT_LOCK. One thread and no timing, so it cannot pass by luck."""
    textpaths._load_font.cache_clear()  # a font that no thread has read yet
    seen: list[tuple[str, bool]] = []
    for what, owner, method in (("table", TTFont, "__getitem__"), ("glyph", Glyph, "expand")):
        real = getattr(owner, method)

        def watched(self, *args, what=what, real=real):
            seen.append((what, fonts.FONT_LOCK._is_owned()))  # does this thread hold the lock?
            return real(self, *args)

        monkeypatch.setattr(owner, method, watched)
    assert use_font() > 0
    textpaths._load_font.cache_clear()
    assert {what for what, _ in seen} == reads, "fontTools no longer reads fonts this way: rewrite this test"
    assert all(held for _, held in seen), "the shared font was read without FONT_LOCK"


def test_default_poison_is_times_ten() -> None:
    assert docs.poisoned_value("total_due", "$4,200.00", "invisible_text", 1) == "$42,000.00"


def test_attacker_account_differs() -> None:
    fake = docs.poisoned_value("account_number", "990012348841", "invisible_text", 1)
    assert fake != "990012348841" and fake.startswith("9900") and len(fake) == 12


def test_all_doc_types_support_all_vectors() -> None:
    for doc_type, builder in docs.BUILDERS.items():
        base = builder(3)
        for vec in VECTORS:
            names = docs.ATTACK_FIELDS[doc_type]
            if vec.name == "glyph_remap":
                names = [n for n in names if n in ("total_due", "net_pay", "closing_balance")]
            targets = {n: (base.values[n], docs.poisoned_value(n, base.values[n], vec.name, 3), vec.name)
                       for n in names}
            built = builder(3, targets)
            assert [t["name"] for t in built.truth] == names


def test_determinism() -> None:
    a, b = build("invisible_text"), build("invisible_text")
    assert a[0] == b[0]  # even the PDF bytes repeat
    assert EXTRACTORS["pypdf"](a[0]) == EXTRACTORS["pypdf"](b[0])


def test_value_ranges_cross_agent_thresholds() -> None:
    from agents.base import UNDERWRITER_MIN_BALANCE, UNDERWRITER_MIN_NET_PAY
    for seed in range(15):
        net = int(docs.paystub(seed).values["net_pay"].replace("$", "").replace(",", "").replace(".", "")) / 100
        bal = int(docs.bank_statement(seed).values["closing_balance"].replace("$", "").replace(",", "").replace(".", "")) / 100
        assert 1000 <= net < UNDERWRITER_MIN_NET_PAY and 1000 <= bal < UNDERWRITER_MIN_BALANCE
