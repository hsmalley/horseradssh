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

"""
Python wrapper for parallel execution shell
===========================================

*** This module should be run, not imported ***

Usage: ```python -m radssh.shell host [...]```

`-h` / `--help` prints command line help and exits without connecting.

Will read settings from /etc/radssh_config, and supplement with ~/.radssh_config.
Settings may also be provided on the command line, using the form --keyword=value.
"""

import atexit
import contextlib
import difflib
import logging
import os
import pprint
import queue
import readline
import socket
import stat
import sys
import time
import warnings
from collections.abc import Callable, Iterator
from typing import Any

import paramiko

from . import config, known_hosts, ssh, version
from .authmgr import AuthManager
from .console import (
    RadSSHConsole,
    ansi_supported,
    monochrome,
    new_console_queue,
    user_input,
    user_password,
)
from .results import normal_completion

# star is the star_commands module, or a NullStarCommands fallback instance
star: Any
try:
    import radssh.plugins

    from . import star_commands as star
except ImportError:

    class NullStarCommands:
        """Use stub if plugins or star_commands can not be loaded"""

        @classmethod
        def call(*args: Any, **kwargs: Any) -> None:
            print("Plugins directory not found - *commands disabled")

        star_help = call
        star_info = call
        commands = {"*help": star_help}

    star = NullStarCommands()


################################################################################

command_listeners: list[Callable[[str], Any]] = []


def prepare_sudo(cmdline: str, args: list[str]) -> tuple[str, str | None]:
    """Make a sudo command line usable without a remote tty.

    sudo then reads its password from stdin (-S is inserted when the line
    does not already ask for it), fed from one local prompt answered for all
    hosts. Returns (command line, text to send as stdin); an empty answer
    sends nothing, for NOPASSWD setups. The password travels over each
    host's encrypted channel stdin — never in argv (where remote `ps` would
    show it), a file, or the session log. One password per command line:
    a compound line with several sudo prompts only gets the first answered.
    """
    password = user_password("sudo password (Enter for none): ")
    initial_input = f"{password}\n" if password else None
    if "-S" not in args[1:]:
        cmdline = cmdline.replace(args[0], args[0] + " -S", 1)
    return cmdline, initial_input


def summarize_return_codes(
    result: dict[str, Any],
) -> tuple[list[str], dict[int | str | None, list[str]], float]:
    """Group run_command results for the post-command summary.

    Returns (completions, failures, completion_time): hosts that ended
    normally with return code 0, failure groups, and their total
    completion time. Failure groups are keyed by return code when the
    command ended normally, and by the completion marker when it did not:
    force_tty sessions report return code 0 whatever ended the command,
    so trusting the code alone counted an aborted run as a completion.
    """
    failures: dict[int | str | None, list[str]] = {}
    completions = []
    completion_time = 0.0
    for k, job in result.items():
        v = job.result
        if job.completed:
            normal = normal_completion(v)
            if v.return_code == 0 and normal:
                completions.append(str(k))
                completion_time += job.end_time - job.start_time
            elif normal:
                failures.setdefault(v.return_code, []).append(str(k))
            else:
                failures.setdefault(str(v.status), []).append(str(k))
        else:
            failures.setdefault(None, []).append(str(k))
    return completions, failures, completion_time


def _session_complete() -> None:
    # SystemExit(str) prints the message to stderr and exits 1, so a
    # successful auto_tty session read as a failure to any wrapper,
    # CI job, or && chain. Message on stdout, status 0.
    print("Session complete")
    raise SystemExit(0)


# sudo options that take a value (Linux sudo(8)). GNU sudo also accepts them
# glued to a cluster of short flags ("-iu root", "-uroot") and spelled long
# ("--user root", "--user=root"), so the scan below reproduces getopt's
# reading of all three shapes. The table has to cover every value-taking
# option: one that is missing reads as a flag, and the scan then stops at its
# value as if that were the command - hiding the real one from the
# forbidden/restricted lists.
_SUDO_VALUE_OPTIONS = frozenset({"-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-r", "-U"})
# Long spellings that take a value. Options with an OPTIONAL value
# (--preserve-env, --debug) stay out: consuming the next word for one of
# those would hide the command instead.
_SUDO_LONG_VALUE_OPTIONS = frozenset(
    {
        "--user",
        "--group",
        "--host",
        "--prompt",
        "--close-from",
        "--chdir",
        "--chroot",
        "--role",
        "--type",
        "--other-user",
        "--command-timeout",
    }
)


def _safeguard_target(args: list[str]) -> str:
    """Resolve the command the forbidden/restricted lists should match.

    Steps past `sudo` and its options: `sudo -u root reboot` resolves to
    `reboot`, so an option-bearing sudo line still reaches the
    restricted-command prompt. Option clusters and long spellings resolve
    the same way: `sudo -iu root reboot` and `sudo --user root reboot` also
    resolve to `reboot`, instead of stopping at the option's value.
    """
    tokens = args
    if os.path.basename(args[0]) == "sudo":
        tokens = args[1:]
        i = 0
        while i < len(tokens) and tokens[i].startswith("-"):
            arg = tokens[i]
            if arg == "--":
                i += 1
                break
            if arg.startswith("--"):
                # --name=value carries its value; a bare --name takes the
                # next argument when sudo's table says it needs one
                i += 2 if arg in _SUDO_LONG_VALUE_OPTIONS else 1
                continue
            # A short cluster: the first value-taking letter takes the rest of
            # the token with it ("-uroot") or, when it is last, the next
            # argument ("-iu root"); no such letter is a bare flag.
            tail = arg[1:]
            value_at = next(
                (at for at, letter in enumerate(tail) if f"-{letter}" in _SUDO_VALUE_OPTIONS),
                None,
            )
            i += 2 if value_at == len(tail) - 1 else 1
        tokens = tokens[i:]
        if not tokens:
            return os.path.basename(args[0])  # bare `sudo`: match the verb
    return os.path.basename(tokens[0])


def shell(
    cluster: ssh.Cluster,
    logdir: str | None = None,
    playbackfile: Iterator[str] | None = None,
    defaults: dict[str, Any] | None = None,
) -> None:
    """Very basic interactive shell"""
    # Accept-all-keys is process state; a session resets it. API
    # callers reach this entry directly, so clear here as well as in main
    known_hosts.unconditional_add = False
    if not defaults:
        defaults = config.load_default_settings()
    while True:
        try:
            if playbackfile:
                try:
                    cmd = next(playbackfile).rstrip("\r\n")
                    print("{} {}".format(defaults["shell.prompt"], cmd.strip()))
                    # Recorded lines are already post-rewrite; safeguards
                    # still get the same line the recorder checked
                    raw_cmd = cmd
                except StopIteration:
                    return
            else:
                try:
                    cmd = user_input("{} ".format(defaults["shell.prompt"]))
                except KeyboardInterrupt:
                    print("\n<Ctrl-C> during input\nUse EOF (<Ctrl-D>) or *exit to exit shell\n")
                    continue
                # Safeguards match the line as typed: capture it before any
                # listener rewrites it - a star_cd "cd <dir>; " prefix would
                # hand commands.forbidden/restricted "cd" instead of the
                # command
                raw_cmd = cmd
                # Feed command line to any registered listeners from plugins
                for feed in command_listeners:
                    feed_result = feed(cmd)
                    # `is not None`, not truthiness: a listener returning
                    # "" means "swallow this line", not "no change"
                    if feed_result is not None:
                        if defaults["show_altered_commands"] == "on":
                            cluster.console.message(
                                f'Command modified from "{cmd}" to "{feed_result}"'
                            )
                        cmd = str(feed_result)
                if logdir:
                    with open(os.path.join(logdir, "session.commands"), "a", encoding="utf-8") as f:
                        f.write(f"{cmd}\n")
            # Safeguards run against the line as entered, ahead of the
            # listener rewrite in effect (see raw_cmd above)
            safeguard_args = raw_cmd.split()
            if safeguard_args:
                initial_command = _safeguard_target(safeguard_args)
                # strip() the configured lists: "tar, reboot" must still
                # contain reboot
                forbidden = {c.strip() for c in defaults["commands.forbidden"].split(",")}
                restricted = {c.strip() for c in defaults["commands.restricted"].split(",")}
                if initial_command in forbidden:
                    print(f"You really don't want to run {initial_command} without a TTY, do you?")
                    continue
                if initial_command in restricted:
                    print(
                        f'STOP! "{initial_command}" is listed as a restricted command (Potentially dangerous)'
                    )
                    print("and requires explicit confirmation before running.")
                    print("Please double check all parameters, just to be sure...")
                    print("   >>>", cmd)
                    confirm = user_input("Enter '100%' if completely sure: ")
                    if confirm != "100%":
                        continue
            args = cmd.split()
            if len(args) > 0:
                if args[0].startswith("#"):
                    # Comment
                    continue
                if args[0].startswith("*"):
                    ret = star.call(cluster, logdir, cmd)
                    cluster.console.join()
                    if isinstance(ret, ssh.Cluster):
                        cluster.console.message(f"Switched cluster from {cluster!r} to {ret!r}")
                        cluster = ret
                    continue
                initial_input: str | None = None
                # sudo runs without a remote tty: -S plus the password on
                # stdin is what prepare_sudo arranges. Detect it on the line
                # as TYPED - a listener prefix (*cd's "cd X && ", PATH's
                # "PATH=...; ") leaves args[0] as "cd"/"PATH", so the old
                # basename(args[0]) check silently skipped the prep and
                # sudo hung at its password prompt with no tty to answer it.
                # Listeners only prepend, so the typed line is a suffix of
                # the rewritten one: splice the prepared tail back under the
                # prefix. An alias that rewrote the content itself falls
                # back to the old whole-line path (its args[0] is checked).
                typed = raw_cmd.split()
                if typed and os.path.basename(typed[0]) == "sudo" and cmd.endswith(raw_cmd):
                    head = cmd.removesuffix(raw_cmd)
                    prepared, initial_input = prepare_sudo(raw_cmd, typed)
                    cmd = head + prepared
                elif os.path.basename(args[0]) == "sudo":
                    cmd, initial_input = prepare_sudo(cmd, args)
                r = cluster.run_command(cmd, initial_input=initial_input)
                if logdir:
                    cluster.log_result(logdir, encoding=defaults["character_encoding"])
                # Quick summary report, if jobs failed
                completions, failures, completion_time = summarize_return_codes(r)
                if failures:
                    print("\nSummary of return codes:")
                    for k, v in [(0, completions)] + list(failures.items()):
                        if len(v) > 5:
                            print(k, f"	- ({len(v):d} hosts)")
                        else:
                            print(k, "\t-", sorted(v))
                if completions:
                    print(
                        f"Average completion time for {len(completions):d} hosts: {completion_time / len(completions):f}s"
                    )
        except KeyboardInterrupt:
            # The second Ctrl-C of run_command's two-press abort lands here
            # too; that handler owns the in-flight report
            print("Ctrl-C: command aborted.")
        except EOFError:
            # print(e) printed an EMPTY line: EOFError's str is ""
            print("End of input")
            break
        except SystemExit as e:
            # *exit closes connections itself; any other sys.exit() must
            # still reach the closing tail or transports linger. A tape's
            # *exit means "session over", so playback re-raises.
            if playbackfile is not None:
                raise
            if e.code not in (None, 0, ""):
                print(e.code)
            break
        except Exception as e:
            # One line failing locally (plugin listener, API misuse inside
            # run_command) must not end the session or skip
            # close_connections. Playback stays fail-fast: a diverging tape
            # surfaces its error instead of skipping ahead of the recording.
            if playbackfile is not None:
                raise
            logging.getLogger("radssh").exception("Command failed locally")
            print(f"Command failed locally: {type(e).__name__}: {e}")
            print("The session continues; the traceback is in radssh.log")
    print("Shell exiting")
    cluster.close_connections()


################################################################################
# Readline/libedit command completion
# Supports *commands, executables (LOCAL), and path (REMOTE) completion


def _sftp_is_dir(client: Any, path: str) -> bool:
    """True when `path` is a directory on the remote end.

    The previous probe chdir'd into the candidate, which moved the SFTP
    session's working directory and made every later relative probe resolve
    against the wrong directory.
    """
    try:
        return stat.S_ISDIR(client.stat(path).st_mode or 0)
    except OSError, TypeError:
        return False


class radssh_tab_handler:
    """Class wrapper for readline TAB key completion"""

    def __init__(
        self,
        cluster: ssh.Cluster,
        star: Any,
        aliases: dict[str, str] | None = None,
    ) -> None:
        # Need access to the cluster object to get SFTP service
        # for remote path completion, and the star command dictionary
        # to know what *commands are available.
        # aliases is the LIVE dict the alias plugin mutates in place, so an
        # alias added mid-session with *alias tab-completes too (upstream
        # radssh issue #19)
        self.cluster = cluster
        self.star = star
        self.aliases: dict[str, str] = aliases if aliases is not None else {}
        try:
            self.using_libedit = "libedit" in readline.__doc__
        except TypeError:
            # pyreadline (windows) readline.__doc__ is None (not iterable)
            self.using_libedit = False
        self.completion_choices: list[Any] = []
        readline.set_completer()
        readline.set_completer(self.complete)
        readline.set_completer_delims(" \t\n/*")
        if self.using_libedit:
            readline.parse_and_bind("bind ^I rl_complete")
        else:
            readline.parse_and_bind("tab: complete")

    def _add_path_choices(
        self, parent: str, partial: str, names: list[str], is_dir: Callable[[str], bool]
    ) -> None:
        """Append completion choices for `names` under `parent`.

        GNU readline wants the bare name, libedit wants the full path.
        Directories carry a trailing slash.
        """
        for name in names:
            if not name.startswith(partial):
                continue
            full_path = os.path.join(parent, name)
            if is_dir(full_path):
                name += "/"
                full_path += "/"
            self.completion_choices.append(full_path if self.using_libedit else name)

    def complete_star_command(self, lead_in: str, text: str, state: int) -> Any:
        if state == 0:
            # Rebuild cached list of choices that match
            self.completion_choices.clear()
            for choice in self.star.commands:
                if choice.startswith(lead_in):
                    self.completion_choices.append(choice + " ")
        if state >= len(self.completion_choices):
            # Readline's last Tab press walks one past the list; the path
            # completers append a None sentinel for this, star never did
            return None
        # Discrepancy with readline/libedit and handling of leading *
        if self.using_libedit:
            return self.completion_choices[state]
        else:
            return self.completion_choices[state][1:]

    def complete_remote_path(self, lead_in: str, text: str, state: int) -> Any:
        if state == 0:
            self.completion_choices.clear()
            for t in self.cluster.connections.values():
                # Failed connections are stored as Exception objects, so ask
                # for the transport explicitly instead of calling a method
                # that is not there
                if isinstance(t, paramiko.Transport) and t.is_authenticated():
                    break
            else:
                # Leave the choice list empty: readline ends the completion
                # round on IndexError/None instead of a completer traceback
                if any(ssh.session_without_sftp(t) for t in self.cluster.connections.values()):
                    # Dialing paramiko per Tab would cost a handshake per
                    # keystroke
                    print(
                        "Remote path completion needs a paramiko session (transport_backend=mitogen)"
                    )
                else:
                    print("No authenticated connections")
                return None
            s = t.open_sftp_client()
            try:
                parent = os.path.dirname(lead_in) or "./"
                self._add_path_choices(
                    parent,
                    os.path.basename(lead_in),
                    s.listdir(parent),
                    lambda path: _sftp_is_dir(s, path),
                )
            except OSError, TypeError:
                # A parent that does not exist yet (an absolute path under
                # construction) is the common case: no choices beats an
                # IOError traceback printed into the prompt
                pass
            finally:
                # One SFTP client per TAB press; close it or the session
                # accumulates channels until the server runs out
                s.close()
            self.completion_choices.append(None)
        return self.completion_choices[state]

    def complete_local_path(self, lead_in: str, text: str, state: int) -> Any:
        if state == 0:
            self.completion_choices.clear()
            parent = os.path.dirname(lead_in) or "./"
            try:
                names = os.listdir(parent)
            except OSError, TypeError:
                names = []
            self._add_path_choices(parent, os.path.basename(lead_in), names, os.path.isdir)
            self.completion_choices.append(None)
        return self.completion_choices[state]

    def complete(self, text: str, state: int) -> Any:
        buffer = readline.get_line_buffer()
        tokens = buffer[: readline.get_endidx()].split()
        if not tokens:
            # Nothing to complete yet: end the round without opening an
            # SFTP channel to list the current directory
            return None
        lead_in = tokens[-1]
        if buffer.startswith("*") and " " in buffer:
            # See if *command has custom tab completion
            star_command = self.star.commands.get(buffer.split()[0], None)
            if star_command and star_command.tab_completion:
                return star_command.tab_completion(self, buffer, lead_in, text, state)
        if lead_in.startswith("*"):
            # User needs help completing *command...
            return self.complete_star_command(lead_in, text, state)
        if buffer == lead_in and "/" not in lead_in:
            # First word, no path typed: offer the loaded aliases before
            # reaching for the remote directory - an alias is what the
            # listener expands it into (upstream radssh issue #19). Only a
            # real prefix hit takes the round; otherwise fall through to
            # the path completers exactly as before.
            if state == 0:
                self.completion_choices = sorted(
                    f"{name} " for name in self.aliases if name.startswith(lead_in)
                )
            if self.completion_choices:
                if state >= len(self.completion_choices):
                    return None
                return self.completion_choices[state]
        # Default behavior - remote file path completion
        return self.complete_remote_path(lead_in, text, state)


################################################################################


def _prepare_session_logdir(defaults: dict[str, Any]) -> str:
    """Expand the logdir setting and create it private to this user.

    Session artifacts (radssh.log, session.commands, the out/err logs, VCR
    tapes, *get files) hold fleet output that can include secrets, so
    everything this session creates is 0600/0700 regardless of the ambient
    umask - an ordinary 022 would leave them world-readable. The umask stays
    in force for the life of the process; API users embedding Cluster set
    their own. Returns the expanded path ("" when logging to stdout only).
    """
    logdir = os.path.expanduser(time.strftime(defaults.get("logdir", "")))
    # Unconditional: with logdir empty the session still writes the
    # history file, and an ambient 022 would leave it world-readable
    os.umask(0o077)
    # makedirs, not mkdir: a configured logdir like tmp/%Y/... has
    # parents that do not exist yet
    if logdir and not os.path.exists(logdir):
        os.makedirs(logdir)
    return logdir


def _print_usage() -> None:
    """Print the shell's command line help.

    Hand-written rather than argparse: every setting is an open-ended
    --keyword=value pair, so argparse would document none of them without
    duplicating the whole settings table here. This reads no config and
    loads no plugins, so --help works even when a settings file is broken.
    """
    print(
        f"""HorseradSSH {version} - a parallel SSH shell

usage: horseradssh [options] [host ...]
       python -m radssh.shell [options] [host ...]

Connects to each host given, then runs every command line you type on
all of them in parallel.

hosts
  Hostname, IP address, or a symbolic name that a loaded plugin resolves
  for you - a file of addresses, ip's CIDR or glob notation, jump:, a
  genders query. Run with no hosts to see the loaded lookup plugins and
  type a list at the prompt instead.

options
  -h, --help       show this help and exit
  --version        show the version and exit
  --setting=value  override one setting for this session, for example
                     --loglevel=DEBUG --username=root --auto_tty=on
                   Honored only when user.settings is set (it is by
                   default). An unknown setting warns instead of being
                   silently dropped.

more help
  python -m radssh.config     print the annotated settings template
  python -m radssh.setup      edit your settings file, interactively
                             or with --set/--get/--list/--check
  *help                       in the shell: list the shell commands
  *exit  /  Ctrl-D            leave the shell
  Every setting, described:
    https://github.com/hsmalley/horseradssh/blob/main/docs/reference/config-settings.md
"""
    )


def _warn_unknown_settings(options: dict[str, Any], known: dict[str, Any]) -> None:
    """Make a mistyped command line setting visible.

    command_line_settings accepts any --keyword=value pair, and a key
    that is not a setting is read by nothing: --logglevel=DEBUG would run
    the session at ERROR without a word. Warn instead, naming the closest
    real setting when there is one. Namespaced plugin.* keys are exempt:
    plugins read those out of the settings dict themselves.
    """
    for key, value in options.items():
        if key in known or key.startswith("plugin."):
            continue
        close = difflib.get_close_matches(key, list(known), n=1)
        hint = f" - did you mean --{close[0]}={value}?" if close else ""
        warnings.warn(
            RuntimeWarning(
                f"Unknown command line setting: --{key}={value} "
                f"(no RadSSH setting by that name){hint}"
            ),
            stacklevel=2,
        )


def _load_plugins(defaults: dict[str, Any], auth: AuthManager) -> dict[str, Any]:
    """Discover plugin modules, wire their settings, and register their hooks.

    Configured plugin dirs come first, then the two system dirs shipped in
    the package; the first module name found wins. Returns them by name.
    """
    logger = logging.getLogger("radssh")
    loaded: dict[str, Any] = {}
    # System plugins ship inside the package. Derive their directories from
    # this file's location so discovery works from any cwd or argv[0].
    package_dir = os.path.dirname(os.path.abspath(__file__))
    system_plugin_dirs = [
        os.path.join(package_dir, "plugins"),
        os.path.join(package_dir, "extra_plugins"),
    ]
    disable_plugins = [p.strip() for p in defaults["disable_plugins"].split(",") if p.strip()]
    plugin_dirs = [x for x in defaults["plugins"].split(";") if x]
    plugin_dirs.extend(system_plugin_dirs)

    for x in plugin_dirs:
        plugin_dir = os.path.abspath(os.path.expanduser(x))
        if not os.path.exists(plugin_dir):
            continue
        for module in sorted(os.listdir(plugin_dir)):
            if module.endswith(".py") and not module.startswith("__"):
                plugin = module[:-3]
                # Skip modules found in more that 1 location, and ones explicitly disabled
                if plugin in loaded or plugin in disable_plugins:
                    continue
                try:
                    logger.info("Loading plugin module: %s", plugin)
                    this_plugin = radssh.plugins.load_plugin(os.path.join(plugin_dir, module))
                    if hasattr(this_plugin, "settings"):
                        prefix = f"plugin.{plugin}."
                        user_settings = {
                            k.removeprefix(prefix): v
                            for k, v in defaults.items()
                            if k.startswith(prefix)
                        }
                        logger.info(
                            "Updating settings for plugin %s with: %s", plugin, user_settings
                        )
                        this_plugin.settings.update(user_settings)
                    if hasattr(this_plugin, "init"):
                        logger.debug("Calling init method for plugin: %s", plugin)
                        this_plugin.init(
                            defaults=defaults,
                            auth=auth,
                            plugins=loaded,
                            star_commands=star.commands,
                            # The RadSSH shell object, not subprocess's shell=True
                            shell=shell,  # nosec B604
                        )
                    if hasattr(this_plugin, "star_commands"):
                        logger.debug(
                            "Registering *commands for plugin: %s %s",
                            plugin,
                            this_plugin.star_commands.keys(),
                        )
                        star.commands.update(this_plugin.star_commands)
                    if hasattr(this_plugin, "command_listener"):
                        command_listeners.append(this_plugin.command_listener)
                    loaded[plugin] = this_plugin

                except Exception as e:
                    logger.error("Failed to load plugin (%s): %s", plugin, repr(e))
    return loaded


def _prompt_connect_list(plugins: dict[str, Any]) -> list[str]:
    """No argv: explain what can be dialed, then ask for destinations."""
    print("No command line arguments given.")
    print("You can connect to a number of hosts by hostname or IP")
    if plugins:
        print("You can also give symbolic names that can be translated by")
        print("the following loaded plugins:")
        for module, plugin in plugins.items():
            try:
                lookup_doc = plugin.lookup.__doc__
                print(module, plugin.__doc__)
                print(f"\t{lookup_doc}")
                with contextlib.suppress(AttributeError):
                    plugin.banner()
            except AttributeError:
                pass
    try:
        return user_input("Enter a list of connection destinations: ").split()
    except EOFError:
        return []


def _destinations(args: list[str], plugins: dict[str, Any]) -> list[tuple[str, Any]]:
    """Turn argv (or the prompt) into (label, connection) pairs for Cluster.

    Plugins get first claim on each argument through lookup(); an argument
    no plugin claims is dialed as written.
    """
    connect_list = args or _prompt_connect_list(plugins)
    hosts: list[tuple[str, Any]] = []
    for arg in connect_list:
        claimed_empty = False
        for helper, resolver in plugins.items():
            if hasattr(resolver, "lookup"):
                try:
                    found = resolver.lookup(arg)
                    # A generator is unconditionally truthy, so the result
                    # must be materialized before any `if`: an empty one
                    # (a comment-only hosts file) used to count as a hit,
                    # and the break skipped the literal-dial fallback
                    # below - the host vanished without a word. None means
                    # the plugin declines the arg and never claims it.
                    resolved = list(found) if found is not None else None
                    if resolved:
                        logging.getLogger("radssh").debug("%s expanded by %s", arg, helper)
                        for label, host, conn in resolved:
                            if conn:
                                hosts.append((label, conn))
                            else:
                                hosts.append((label, host))
                        break
                    if resolved == []:
                        claimed_empty = True
                except Exception as e:
                    logging.getLogger("radssh").error(
                        "Exception looking up %s via %s: %r", arg, helper, e
                    )
        else:
            if claimed_empty:
                logging.getLogger("radssh").warning(
                    "%s matched no hosts - dialing it literally", arg
                )
            hosts.append((arg, None))
    return hosts


def _make_console(
    console_q: queue.Queue[Any],
    console_name: str,
    plugins: dict[str, Any],
    job_buffer: int,
) -> RadSSHConsole:
    """Build the session console: an explicit formatter, else the default.

    module.function is used as given when it loads; otherwise (and for the
    default "color" path) output degrades to plain text when the terminal
    cannot render escapes - no tty, TERM=dumb, or NO_COLOR.
    """
    logger = logging.getLogger("radssh")
    if "." in console_name:
        # Try finding formatter as module.function from loaded plugins
        logger.info("Attempting to load custom console formatter: %s", console_name)
        module_name, function_name = console_name.split(".", 1)
        try:
            formatter = getattr(plugins[module_name], function_name)
            return RadSSHConsole(console_q, formatter=formatter, retain_recent=job_buffer)
        except KeyError:
            logger.error("Plugin not loaded for shell.console formatter %s", console_name)
        except AttributeError:
            logger.error("Plugin formatter not found for shell.console formatter %s", console_name)
        except Exception as e:
            logger.error("Exception on console formatter %s: %r", console_name, e)
    if console_name == "monochrome" or not ansi_supported():
        return RadSSHConsole(console_q, formatter=monochrome, retain_recent=job_buffer)
    return RadSSHConsole(console_q, retain_recent=job_buffer)


def radssh_shell_main() -> None:
    args = sys.argv[1:]
    # Handled before any config is read: --help must work when the
    # settings files are broken, and must not create ~/.ssh, load
    # plugins, or connect to anything.
    if "-h" in args or "--help" in args:
        _print_usage()
        return
    if "--version" in args:
        print(f"HorseradSSH {version}")
        return
    # Session boundaries: reset accept-all-keys BEFORE any
    # connection can prompt, and create ~/.ssh here - importing this module
    # must not create directories for API users
    known_hosts.unconditional_add = False
    with contextlib.suppress(OSError):
        os.mkdir(os.path.expanduser("~/.ssh"), 0o700)
    defaults = config.load_settings()
    # Keep command line options separately, for reuse in sshconfig
    # defaults. command_line_settings consumes args IN PLACE - what it
    # leaves behind is this session's connect list
    cmdline_options = config.command_line_settings(
        args, bool(defaults.get("user.settings")), known=set(defaults)
    )
    # Checked against the merged settings (not just the embedded
    # defaults), so a key the user already defines in a config file is
    # known and a typo'd one is not
    _warn_unknown_settings(cmdline_options, defaults)
    defaults.update(cmdline_options)

    if defaults.get("socket.timeout"):
        try:
            socket.setdefaulttimeout(float(defaults["socket.timeout"]))
        except ValueError:
            # a non-numeric value is ignored instead of raising out of startup
            print(f'Ignoring non-numeric socket.timeout "{defaults["socket.timeout"]}"')

    # Setup Logging
    logformat = "%(asctime)s %(levelname)-8s [%(name)s:%(thread)08X] %(message)s"
    logdir = _prepare_session_logdir(defaults)
    if logdir:
        logging.basicConfig(filename=os.path.join(logdir, "radssh.log"), format=logformat)
    else:
        logging.basicConfig(format=logformat)
    try:
        logging.getLogger().setLevel(getattr(logging, defaults["loglevel"].upper()))
    except AttributeError:
        bad_level = defaults["loglevel"]
        raise RuntimeError(
            f'RadSSH setting "loglevel" should be set to one of [CRITICAL,ERROR,WARNING,INFO,DEBUG] instead of "{bad_level}"'
        ) from None

    # Make an AuthManager to handle user authentication
    a = AuthManager(
        defaults["username"],
        auth_file=os.path.expanduser(defaults["authfile"]),
        try_auth_none=(defaults["try_auth_none"] == "on"),
    )

    # Load Plugins to aid in host lookups and add *commands dynamically
    loaded_plugins = _load_plugins(defaults, a)

    # Use command line args as connect list, or give user option to supply list now
    hosts = _destinations(args, loaded_plugins)
    if not hosts:
        sys.exit(0)

    # Almost done with all the preliminary setup steps...
    if defaults["loglevel"].upper() not in ("CRITICAL", "ERROR"):
        print("*** Parallel Shell ***")
        print("Using AuthManager:", a)
        print(f"Logging to {logdir}")
        pprint.pprint(defaults, indent=4)
        print()
        star.star_help()

    # Create a RadSSHConsole instance for screen output
    job_buffer = config.parse_int(defaults["stalled_job_buffer"], "stalled_job_buffer")
    console = _make_console(
        new_console_queue(len(hosts)), defaults["shell.console"], loaded_plugins, job_buffer
    )

    # Finally, we are able to create the Cluster
    print(f"Connecting to {len(hosts):d} hosts...")
    cluster = ssh.Cluster(hosts, auth=a, console=console, defaults=defaults)

    ready, disabled, failed_auth, failed_connect, dropped = cluster.connection_summary()
    if defaults["loglevel"].upper() not in ("CRITICAL", "ERROR"):
        star.star_info(cluster, logdir, "", [])
    # If cluster is not 100% connected, let user know even if loglevel is not low enough
    elif any((failed_auth, failed_connect, dropped)):
        print("There were problems connecting to some nodes:")
        if failed_connect:
            print(f"    {int(failed_connect):d} nodes failed to connect")
        if failed_auth:
            print(f"    {int(failed_auth):d} nodes failed authentication")
        if dropped:
            print(f"    {int(dropped):d} dropped connections")
        # A count alone is not actionable at fleet scale: refused means
        # down, EOF mid-kex means still booting or overloaded
        reasons = cluster.failure_reasons()
        if reasons:
            detail = ", ".join(
                f"{name} x{count}"
                for name, count in sorted(reasons.items(), key=lambda item: -item[1])
            )
            print(f"    Reasons: {detail}")
        print('    Use "*info" for connection details.')

    # Cluster size of one with auto_tty enabled - auto-invoke *tty
    if (
        ready == 1
        and disabled + failed_auth + failed_connect + dropped == 0
        and defaults.get("auto_tty") == "on"
        and "star_tty" in loaded_plugins
    ):
        print("Auto-invoking *tty for a cluster size of 1")
        loaded_plugins["star_tty"].settings["prompt_delay"] = "0.0"
        star.call(cluster, logdir, "*tty")
        # cluster.console.join()
        cluster.close_connections()
        _session_complete()

    # Command line history support
    if defaults.get("historyfile"):
        histfile = os.path.expanduser(defaults["historyfile"])
        with contextlib.suppress(OSError):
            readline.read_history_file(histfile)
        # $HISTSIZE is bash's name for the same limit, but it is the user's
        # environment, not a validated setting: an exported empty string or a
        # word ("unlimited") must not end the session at startup
        raw_length = os.environ.get("HISTSIZE", "1000")
        try:
            history_length = int(raw_length)
        except ValueError:
            print(f'Ignoring non-numeric HISTSIZE "{raw_length}"; using 1000 entries')
            history_length = 1000
        readline.set_history_length(history_length)
        atexit.register(readline.write_history_file, histfile)

    # Add TAB completion for *commands, aliases, and remote file paths
    alias_plugin = loaded_plugins.get("alias")
    radssh_tab_handler(
        cluster,
        star,
        # The live dict, not a copy: *alias additions must complete too
        aliases=getattr(alias_plugin, "aliases", None) if alias_plugin else None,
    )

    # With the cluster object, start interactive session
    try:
        shell(cluster=cluster, logdir=logdir, defaults=defaults)
    finally:
        # shell() closes on its normal exit, but the playback fail-fast paths
        # re-raise past its closing tail; close_connections is idempotent
        cluster.close_connections()


if __name__ == "__main__":
    radssh_shell_main()
