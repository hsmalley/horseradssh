"""Console formatter plugin: palette colors, IP color cycling, right-justify."""

import os

from radssh.plugins import formatters


def test_ansi256_labels_every_line_with_and_without_hilite():
    lines = list(formatters.ansi256(("host1", False), "one\ntwo"))
    assert len(lines) == 2
    assert lines[0].startswith("\033[38;5;") and "[host1] one" in lines[0]
    assert lines[1].endswith("\033[0m\n") and "[host1] two" in lines[1]

    hilighted = list(formatters.ansi256(("host1", True), "one"))
    assert hilighted[0].startswith("\033[1;38;5;") and "one" in hilighted[0]


def test_ansi256_palette_stays_in_range():
    # hash() is randomized per process for str, but the modulo must stay
    # inside the 20-229 palette either way
    for label in ("a", "web1", "198.51.100.1"):
        color = formatters.palette[hash(label) % len(formatters.palette)]
        assert 20 <= color < 230


def test_ansi256_rj_right_justifies_the_label(monkeypatch):
    monkeypatch.setattr(
        formatters.shutil,
        "get_terminal_size",
        lambda fallback: os.terminal_size((40, 10)),
    )
    lines = list(formatters.ansi256_rj(("web", False), "x"))
    (line,) = lines
    # text padded so [label] sits at column width
    assert line.rstrip("\n").endswith("[web]\033[0m")
    assert "x".ljust(40 - len("web") - 2) in line


def test_ansi256_rj_survives_a_piped_stdin():
    # The terminal-size probe must not raise when fd 0 is not a terminal
    # (a raw ioctl does), which would kill console_thread on every
    # formatted line. Under pytest stdin is captured: this must simply
    # produce output.
    (line,) = list(formatters.ansi256_rj(("web", False), "x"))
    assert "[web]" in line


def test_ip_hash_walks_consecutive_addresses_smoothly():
    # Non-digits collapse to one slot, so consecutive hosts get consecutive
    # values instead of jumping the palette
    assert formatters.ip_hash("198.51.100.1") == 1
    assert formatters.ip_hash("198.51.100.2") == 2
    assert formatters.ip_hash("abc") == 0


def test_ip_colorizer_cycles_seven_colors():
    for host in ("198.51.100.1", "198.51.100.2", "198.51.100.3"):
        (line,) = list(formatters.ip_colorizer((host, False), "payload"))
        color = 1 + formatters.ip_hash(host) % 7
        assert f"[{host}]" in line and f"3{color}m" in line
    (hl,) = list(formatters.ip_colorizer(("198.51.100.1", True), "payload"))
    assert hl.startswith("\033[30;4")


def test_ansi256_rj_accepts_a_non_str_label():
    # ip.lookup yields ipaddress objects as labels and has no __len__:
    # len(label) raised TypeError inside console_thread on every line
    import ipaddress

    (line,) = list(formatters.ansi256_rj((ipaddress.ip_address("198.51.100.1"), False), "x"))
    assert "[198.51.100.1]" in line


def test_ansi256_colors_survive_hash_randomization():
    # The colorizer contract, for the 256-color formatters: hash(label)
    # per-process randomization gave the same host a new palette color
    # every session. Two runs under different seeds must agree.
    import subprocess
    import sys

    script = (
        "from radssh.plugins.formatters import ansi256, ansi256_rj;"
        "print(''.join(ansi256(('web1', False), 'x')), end='');"
        "print(''.join(ansi256_rj(('web1', False), 'x')), end='')"
    )
    outputs = set()
    for seed in ("0", "424242"):
        run = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONHASHSEED": seed},
        )
        assert run.returncode == 0, run.stderr
        outputs.add(run.stdout)
    assert len(outputs) == 1
