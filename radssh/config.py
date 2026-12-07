#
# Copyright (c) 2014, 2016, 2018, 2020 LexisNexis Risk Data Management Inc.
#
# This file is part of the RadSSH software package.
#
# RadSSH is free software, released under the Revised BSD License.
# You are permitted to use, modify, and redistribute this software
# according to the Revised BSD License, a copy of which should be
# included with the distribution as file LICENSE.txt
#

"""Configuration file module"""

import difflib
import getpass
import math
import os
import re
import sys
import warnings
from dataclasses import dataclass
from io import StringIO
from typing import Any, TextIO

system_settings_file = "/etc/radssh_config"
obsoleted = {
    "verbose": "Use loglevel=[CRITICAL|ERROR|WARNING|INFO|DEBUG] instead",
    "paramiko_log_level": "Use loglevel for controlling RadSSH and Paramiko logging",
    "hostkey.verify": "Set StrictHostKeyChecking in standard SSH Config file (~/.ssh/config)",
    "hostkey.known_hosts": "Set UserKnownHostsFile in standard SSH Config file (~/.ssh/config)",
    "ssh-identity": "Set IdentityFile in standard SSH Config file (~/.ssh/config)",
    "ssh-agent": "Set IdentitiesOnly in standard SSH Config file (~/.ssh/config)",
}

default_config = """
# Package supplied configuration settings
### All lines starting with # are comments
### All other lines should be of the form keyword=value

### Shell Behavior Defaults
# NOTE: verbose and paramiko_log_level settings are obsolete
# Use loglevel instead, and logging from both RadSSH and paramiko get captured to radssh.log
#
# loglevel can be set to [CRITICAL|ERROR|WARNING|INFO|DEBUG]
loglevel=ERROR

shell.prompt=RadSSH $
shell.console=color
# To see last few lines of output of in-flight jobs when pressing Ctrl-C
# set this parameter to the number of lines to retain. Can be very memory
# intensive.
stalled_job_buffer=0
# Report when command entered is modified (by a plugin) prior to executing
show_altered_commands=off

# Automatically invoke *tty when the cluster has exactly one ready host
auto_tty=off

max_threads=120
# Automatic re-attempts for connect failures another attempt could fix
# (reset, EOF, refused, timeout). Host key and credential failures are never
# retried; the wait grows exponentially and is jittered so a mass failure does
# not retry in lockstep. Set connect.retries=0 to disable.
connect.retries=3
# Base seconds between connect attempts (multiplied per attempt)
connect.retry_delay=0.5
# Automatically save log files into date/time-stamped local directory
logdir=session_%Y%m%d_%H%M%S
# Log all normal output to given filename in logdir. Set empty to turn off
# NOTE: This logging is in addition to host-by-host logging
log_out=out.log
# Log all error output to given filename in logdir. Set empty to turn off
# NOTE: This is in addition to host-by-host error logging
log_err=err.log

# Command line history file, saved across sessions
historyfile=~/.radssh_history

# Available modes: {stream, ordered, off}
output_mode=stream
# When output_mode is ordered, [No Output] is shown as a placeholder for
# hosts without any output to show, as an explicit annotation. Use
# ordered_placeholder=off to disable this
ordered_placeholder=on

# Can override character encoding (will use sys.stdout.encoding if not specified)
# character_encoding=UTF-8

# Avoiding runaway commands with either too much output, or
# waiting indefinitely at a user prompt...
# quota.bytes is per host: 4 MiB stops one chatty host ballooning the
# session (N x cap is the session's worst case); 0 keeps all output in memory
quota.time=0
quota.lines=0
quota.bytes=4194304

# Connection & Authentication Options
# Username defaults via default_username(): $SSH_USER, $USER, $USERNAME,
# then the OS-reported login (getpass), then "default"
# username=root
# Supplemental authentication file for more keys and/or passwords
authfile=~/.radssh_auth

# Network Tweaks
socket.timeout=30
keepalive=180
# Transport back end for this session: paramiko (the default and the floor
# for everything) or mitogen (the optional, measured opt-in: exec +
# streaming past the command crossover, needs pip install
# 'horseradssh[mitogen]' and a python3 on each target). File transfer dials
# paramiko per host, *tty shells stay paramiko's, and mitogen's own
# sudo/via/kubectl connection methods are unused either way.
transport_backend=paramiko
# Suffix search list for *auth re-dials when a hostname doesn't resolve
domains=

# Extensions to the shell via plugins
# System plugin collections always loaded from ${EXEC}/plugins
# User plugins loaded from directories listed here (optional)
plugins=
# Selectively disable plugins, if for some reason you want to
# avoid loading some system (or user) plugins that normally load
disable_plugins=
# The alias plugin imports your local shell aliases by sourcing your
# shell rc file in a subprocess at every startup - off unless you opt in
plugin.alias.source=off

# Options hostkey.verify and hostkey.known_hosts are obsoleted
# in favor of using standard SSH Config settings StrictHostKeyChecking
# and UserKnownHostsFile. RadSSH can use a different config settings
# file by overriding the path to 'ssh_config' here:
ssh_config=~/.ssh/config

# Enable loading of user specific settings (and command line options)
# Only if this is set.
user.settings=~/.radssh_config

# Rudimentary command safeguards
# First, outright forbid commands that should only be run with a TTY
# which RadSSH typically does not provide...
commands.forbidden=telnet,ftp,sftp,vi,vim,ssh
# Also, for commands that could have devastating side effects, have
# RadSSH prompt the user if they are 100% sure they want to run...
commands.restricted=rm,reboot,shutdown,halt,poweroff,telinit

# Some SSH hosts do not support exec_command invocation, and require
# a session to be used via invoke_shell() instead. In addition, based
# on observation, the underlying transport is terminated when the session
# is closed, so the open session MUST stay persistent across command
# invocations.
# Identify such "problem" hosts by their SSH Server version string, which
# can be gathered using ssh-keyscan.
force_tty=Cisco,force10networks
# In addition, allow custom command(s) to be issued at signon and signoff
# to permit session to behave as RadSSH expects, without user input...
force_tty.signon=term length 0
force_tty.signoff=term length 20

# Should RadSSH initially send auth_none request (needed for OpenSSH 4.3 banner)
try_auth_none=off

# Additional settings for plugins (that support settings) can be
# set in this configuration, using the syntax plugin.PLUGIN_NAME.KEYWORD=value
plugin.star_tty.prompt_delay=5
"""


@dataclass(frozen=True)
class SettingSpec:
    """Metadata for one settings key: what python -m radssh.setup needs
    to display, edit, and validate it.

    kind is one of "str" (free text, including list-valued settings),
    "int", "float", "bool" (on/off), or "choice" (one of choices).
    Defaults are deliberately absent: they live in default_config and
    load_default_settings(), so there is one source of truth to drift
    against, not two.
    """

    kind: str
    help: str
    choices: tuple[str, ...] = ()


# Every settings key the setup editor offers, in template order. Keys a
# plugin reads out of the settings dict but the embedded defaults never
# provide (the plugin ships its own fallback) are listed too, so the
# editor can set them. A test pins this dict to load_default_settings()
# and the config-settings reference: a new setting that skips one of
# the three fails the suite instead of hiding from the editor.
settings_schema: dict[str, SettingSpec] = {
    "loglevel": SettingSpec(
        "choice",
        "CRITICAL|ERROR|WARNING|INFO|DEBUG for the session and Paramiko logs",
        ("CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"),
    ),
    "shell.prompt": SettingSpec("str", "Prompt shown at each command line"),
    "shell.console": SettingSpec(
        "choice",
        "color, monochrome, or module.function formatter from a loaded plugin",
        ("color", "monochrome"),
    ),
    "stalled_job_buffer": SettingSpec(
        "int", "Keep last N lines of output for in-flight jobs on Ctrl-C (0 = off)"
    ),
    "show_altered_commands": SettingSpec(
        "bool", "Report when a plugin alters your command before executing"
    ),
    "auto_tty": SettingSpec("bool", "Enter *tty when the cluster has exactly one ready host"),
    "max_threads": SettingSpec("int", "Upper bound on the connection/command thread pool"),
    "connect.retries": SettingSpec(
        "int", "Automatic re-attempts for transient connect failures (0 disables)"
    ),
    "connect.retry_delay": SettingSpec(
        "float", "Base seconds between connect retries, doubled and jittered per attempt"
    ),
    "logdir": SettingSpec("str", "Session log directory; %Y%m%d... strftime elements expand"),
    "log_out": SettingSpec("str", "Combined stdout log filename in logdir (empty turns it off)"),
    "log_err": SettingSpec("str", "Combined stderr log filename in logdir (empty turns it off)"),
    "historyfile": SettingSpec("str", "Command history file, saved across sessions"),
    "output_mode": SettingSpec(
        "choice", "How host output is presented", ("stream", "ordered", "off")
    ),
    "ordered_placeholder": SettingSpec(
        "bool", "Show [No Output] placeholder for silent hosts in ordered mode"
    ),
    "character_encoding": SettingSpec("str", "Output encoding (default: sys.stdout.encoding)"),
    "quota.time": SettingSpec(
        "float", "Abort a command after this many seconds of silence (0 = unlimited)"
    ),
    "quota.lines": SettingSpec("int", "Abort a command after this many lines (0 = unlimited)"),
    "quota.bytes": SettingSpec(
        "int", "Abort after this many bytes per host; 0 keeps all output in memory"
    ),
    "username": SettingSpec(
        "str", "Login name for SSH sessions (default: $SSH_USER, $USER, $USERNAME, OS login)"
    ),
    "authfile": SettingSpec("str", "AuthFile path (supplemental keys and passwords)"),
    "socket.timeout": SettingSpec("float", "Socket/read timeout in seconds"),
    "keepalive": SettingSpec("int", "Seconds between keepalive probes"),
    "transport_backend": SettingSpec(
        "choice",
        "Session transport back end",
        ("paramiko", "mitogen"),
    ),
    "domains": SettingSpec(
        "str", "Space-separated DNS suffixes *auth retries when a hostname stops resolving"
    ),
    "plugins": SettingSpec("str", "Plugin directories to load, separated by ;"),
    "disable_plugins": SettingSpec("str", "Plugin names to skip, separated by ,"),
    "plugin.alias.source": SettingSpec(
        "bool", "on: import local shell aliases at startup by sourcing your shell rc file"
    ),
    "ssh_config": SettingSpec(
        "str", "OpenSSH config file read for connection and host-key settings"
    ),
    "user.settings": SettingSpec(
        "str", "User settings file path; blank disables user settings and command-line options"
    ),
    "commands.forbidden": SettingSpec("str", "Commands the shell refuses to run, comma-separated"),
    "commands.restricted": SettingSpec(
        "str", "Commands run only after typing 100% at STOP, comma-separated"
    ),
    "force_tty": SettingSpec(
        "str", "SSH server version strings that need a forced tty, comma-separated"
    ),
    "force_tty.signon": SettingSpec("str", "Command issued at signon for forced-tty hosts"),
    "force_tty.signoff": SettingSpec("str", "Command issued at signoff for forced-tty hosts"),
    "try_auth_none": SettingSpec("bool", "on: send an initial auth-none probe (OpenSSH 4.3)"),
    "plugin.star_tty.prompt_delay": SettingSpec("float", "Seconds before the *tty prompt appears"),
    "plugin.star_tty.rc_file": SettingSpec("str", "File of startup commands for *tty"),
    "plugin.sftp.script_exec": SettingSpec(
        "str", "Wrapper for scripts pushed by *push/*run; %s receives the command"
    ),
    "plugin.sftp.temp_dir": SettingSpec(
        "str", "Remote directory *push/*run place the script in (plugin default: /tmp)"
    ),
    "plugin.star_cd.paths": SettingSpec("str", "Extra $PATH entries appended remotely"),
    "genders_file": SettingSpec(
        "str", "Path to the genders database (top-level key, not plugin.genders.*)"
    ),
}

# shell.console accepts a plugin formatter as module.function; the other
# choice settings are closed lists.
_formatter_form = re.compile(r"^[A-Za-z_]\w*\.\w+$")


def validate_setting(key: str, value: str) -> str | None:
    """Return None when value is acceptable for key, else the reason.

    Same tolerance rules the shell applies: plugin.* keys are free
    (plugins read them themselves), obsolete keys name their replacement,
    and an unknown key gets the closest real name - a setup tool that
    writes a typo into a file is worse than one that refuses to.
    """
    if key in obsoleted:
        return f"[{key}] is obsolete and ignored - {obsoleted[key]}"
    spec = settings_schema.get(key)
    if spec is None:
        if key.startswith("plugin."):
            return None
        close = difflib.get_close_matches(key, list(settings_schema), n=1)
        hint = f"; did you mean [{close[0]}]" if close else ""
        return f"unknown setting [{key}] - no RadSSH setting by that name{hint}"
    if spec.kind == "bool" and value not in ("on", "off"):
        return f"{key} must be on or off, not {value!r}"
    if (
        spec.kind == "choice"
        and value not in spec.choices
        and not (key == "shell.console" and _formatter_form.match(value))
    ):
        options = "|".join(spec.choices)
        return f"{key} must be one of {options}, not {value!r}"
    if spec.kind == "int" and (not _finite(value) or float(value) != int(float(value))):
        return f"{key} must be a whole number, not {value!r}"
    if spec.kind == "float" and not _finite(value):
        return f"{key} must be a number, not {value!r}"
    return None


def _finite(value: str) -> bool:
    """True when value parses as a finite float (nan/inf are not settings)."""
    try:
        return math.isfinite(float(value))
    except TypeError, ValueError:
        return False


def load_settings_file(f: TextIO) -> dict[str, str]:
    """Load settings from a file-like object, returning a dict"""
    settings = {}
    for line_number, line in enumerate(f, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            setting = line.split("=", 1)
            settings[setting[0].strip()] = setting[1].strip()
        else:
            if hasattr(f, "name"):
                warnings.warn_explicit(
                    f"Invalid line in settings file [{line}]", RuntimeWarning, f.name, line_number
                )
            else:
                warnings.warn(
                    RuntimeWarning(
                        f'Invalid line in default settings (Line {int(line_number):d}) "{line}"'
                    ),
                    stacklevel=2,
                )
    return settings


def _numeric_setting(value: Any, key: str, default: float, stacklevel: int) -> float:
    """Resolve one settings value to a finite float, or warn and fall back.

    Settings files hold strings while the API hands over real numbers, so
    both must survive. A non-numeric or non-finite value warns and returns
    the default instead of raising: one bad line in a config file must not
    end the session before the first connection is attempted.
    """
    try:
        number = float(value)
    except TypeError, ValueError:
        number = math.nan
    if not math.isfinite(number):
        warnings.warn(
            RuntimeWarning(f'Invalid numeric setting "{key}" = {value!r}; using {default}'),
            stacklevel=stacklevel,
        )
        return float(default)
    return number


def parse_int(value: Any, key: str, default: int = 0) -> int:
    """Integer settings value: truncates a fractional string ("10.5" -> 10)."""
    return int(_numeric_setting(value, key, default, 3))


def parse_float(value: Any, key: str, default: float = 0.0) -> float:
    """Float settings value: for settings where fractions are meaningful
    (quota.time, connect.retry_delay)."""
    return _numeric_setting(value, key, default, 3)


def obsoleted_check(d: dict[str, str], filename: str | None = None) -> None:
    """Check settings dict against the obsoleted options"""
    for k in obsoleted:
        if k in d:
            warnings.warn(
                f"OBSOLETE: [{k}] found in {filename} is ignored.\n\t{obsoleted[k]}", stacklevel=2
            )
            d.pop(k)


def default_username() -> str:
    """Resolve the default login name for the shell and AuthManager alike.

    Documented precedence — $SSH_USER, $USER, $USERNAME — then the OS
    (getpass checks LOGNAME, LNAME, and the password database), so a
    cron job or systemd unit without $USER still resolves instead of
    raising KeyError. "default" is the last
    resort, unchanged from the old settings chain.
    """
    for name in ("SSH_USER", "USER", "USERNAME"):
        user = os.environ.get(name)
        if user:
            return user
    try:
        return getpass.getuser()
    except OSError:
        return "default"


def load_default_settings() -> dict[str, str]:
    """Load just the default settings, ignoring system and user settings files"""
    # Start with the default_config settings from the module
    defaults = StringIO(default_config)
    settings = load_settings_file(defaults)
    # Fill default username and character encodings from derived values
    # not in the default_config template string.
    if "username" not in settings:
        settings["username"] = default_username()
    if "character_encoding" not in settings:
        if sys.stdout.encoding:
            settings["character_encoding"] = sys.stdout.encoding
        else:
            settings["character_encoding"] = "UTF-8"
    return settings


def command_line_settings(
    cmdline_args: list[str] | None = None,
    permitted: bool = True,
    known: set[str] | None = None,
) -> dict[str, str]:
    """Load settings from command line args of the form "--keyword=value"

    Mutates cmdline_args in place: consumed --keyword=value entries are
    removed from the list, and radssh_shell_main uses what remains as
    the connect list. Callers that need their list intact must
    pass a copy.

    `known` names the settings that exist (the merged defaults). When it
    is given, a bare "--keyword value" is accepted for one of those
    keywords - OpenSSH-style spacing. Only a KNOWN keyword consumes its
    neighbor: a mistyped bare flag still warns and leaves the next token
    in the connect list, so a hostname can never be swallowed by an
    unknown option. Without `known`, bare flags behave as before: warn,
    drop, keep the neighbors.
    """
    if cmdline_args is None:
        cmdline_args = []
    settings: dict[str, str] = {}
    kept: list[str] = []
    args = list(cmdline_args)
    i = 0
    while i < len(args):
        arg = args[i]
        i += 1
        if not arg.startswith("--"):
            kept.append(arg)
            continue
        key, separator, attached = arg[2:].partition("=")
        if separator:
            value: str | None = attached
        else:
            # Bare --keyword: consume the neighbor only for a known setting
            neighbor = args[i] if i < len(args) else None
            if (
                known is not None
                and key in known
                and neighbor is not None
                and not neighbor.startswith("--")
            ):
                value = neighbor
                i += 1
                warnings.warn(
                    RuntimeWarning(
                        f"Command line option: {arg} {value} (space-separated; "
                        f"prefer {arg}={value})"
                    ),
                    stacklevel=2,
                )
            else:
                value = None
        if value is None:
            warnings.warn(
                RuntimeWarning(
                    f"Invalid command line option: {arg} (ignored) - "
                    "command line settings take the form --keyword=value"
                ),
                stacklevel=2,
            )
            continue
        if not permitted:
            warnings.warn(
                RuntimeWarning(
                    f"Command line option: {arg} (ignored) - User settings disabled by administrator"
                ),
                stacklevel=2,
            )
            continue
        commandline_setting = {key: value}
        obsoleted_check(commandline_setting, "command line argument")
        settings.update(commandline_setting)
    cmdline_args[:] = kept
    return settings


def load_settings(cmdline_args: list[str] | dict[str, str] | None = None) -> dict[str, str]:
    """Load a full settings dict from defaults, system, user, and command line settings"""
    settings = load_default_settings()
    # Also load the system-wide settings
    if os.path.exists(system_settings_file):
        with open(system_settings_file, encoding="utf-8") as f:
            system_settings = load_settings_file(f)
            obsoleted_check(system_settings, system_settings_file)
            settings.update(system_settings)
    # If admin has not disabled user settings, load them and finally the command line settings
    if settings.get("user.settings"):
        user_settings_file = os.path.expanduser(settings.get("user.settings", ""))
        if os.path.exists(user_settings_file):
            with open(user_settings_file, encoding="utf-8") as f:
                user_settings = load_settings_file(f)
                obsoleted_check(user_settings, user_settings_file)
                settings.update(user_settings)
    if cmdline_args and settings.get("user.settings"):
        if isinstance(cmdline_args, list):
            cmdline_dict = command_line_settings(cmdline_args)
            settings.update(cmdline_dict)
        else:
            settings.update(cmdline_args)
    return settings


def main() -> None:
    """Print the RadSSH default settings as reference"""
    for x in default_config.split("\n"):
        if x.startswith("#"):
            print(f"##{str(x)}")
        elif not x.strip():
            print()
        else:
            print(f"# {str(x)}")


if __name__ == "__main__":
    main()
