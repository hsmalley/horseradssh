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
KnownHosts Module
Alternative to Paramiko HostKey checking, with better support for more
elaborate constructs in the known_hosts file format, as well as speed
improvements by not decoding all keys at load time, and avoiding checking
for duplicates.
"""

import base64
import contextlib
import fnmatch
import hashlib
import logging
import os
import stat
import sys
import tempfile
import threading
from collections import defaultdict
from collections.abc import Iterator
from typing import Any

import paramiko

from .console import user_input
from .ipmatch import parse_address, peer_address

# Keep a dict of the files we have loaded
_loaded_files: dict[str, KnownHosts] = {}
_loaded_stats: dict[
    str, tuple[int, int] | None
] = {}  # filename -> (st_mtime_ns, st_size) at load time
_lock = threading.RLock()
unconditional_add = False


def printable_fingerprint(k: Any) -> str:
    """SHA256 (ssh-keygen default) and legacy MD5 fingerprints of the key"""
    # ssh-keygen -lf has shown SHA256 for years: an operator confirming a
    # key out-of-band must be able to compare like-for-like. The legacy
    # colon MD5 stays for old docs and muscle memory
    blob = base64.b64decode(k.get_base64())
    sha256 = base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    fingerprint = k.get_fingerprint()
    # Handle Python3 bytes or Python2 8-bit string style...
    if isinstance(fingerprint[0], int):
        seq = [int(x) for x in fingerprint]
    else:
        seq = [ord(x) for x in fingerprint]
    md5 = ":".join([f"{x:02x}" for x in seq])
    return f"SHA256:{sha256} {md5}"


def load(filename: str) -> KnownHosts:
    """Load a known_hosts file, reloading it when the file changed on disk

    The size and mtime signature decides: an edited file is re-read on the
    next lookup, a file that appears after startup is picked up too, and a
    DELETED file stops vouching for anything (stat_key None is not
    "unchanged"). Writes go through add()/save(), which refresh the
    recorded signature after persisting, so a session's own write never
    looks like an external edit.
    """
    filename = os.path.expanduser(filename)
    with _lock:
        try:
            st = os.stat(filename)
            stat_key = (st.st_mtime_ns, st.st_size)
        except OSError:
            stat_key = None
        cached = _loaded_files.get(filename)
        if cached is None or _loaded_stats.get(filename) != stat_key:
            try:
                _loaded_files[filename] = KnownHosts(filename)
            except (OSError, UnicodeDecodeError) as e:
                # A non-UTF-8 byte raised UnicodeDecodeError DURING line
                # iteration and escaped the OSError-only handler, failing the
                # connect with a traceback unrelated to the host key; OpenSSH
                # reads known_hosts byte-oriented and would see a garbage
                # comment only
                logger = logging.getLogger("radssh.keys")
                if stat_key is None:
                    # Routine: the file simply is not there (fresh account;
                    # /etc/ssh/ssh_known_hosts is optional). Missing is not
                    # a trust event - keep it at info
                    logger.info(f"Unable to load known_hosts from {filename}: {str(e)}")
                else:
                    # The file EXISTS but could not be loaded: the trust
                    # store is silently empty, so accept-new would TOFU every
                    # host in the fleet - a trust event, not a routine skip
                    logger.error(f"Unable to load known_hosts from {filename}: {str(e)}")
                _loaded_files[filename] = KnownHosts()
                _loaded_files[filename]._filename = filename
            _loaded_stats[filename] = stat_key
    return _loaded_files[filename]


def verify_transport_key(t: Any, hostname: str, port: int | str, sshconfig: dict[str, Any]) -> None:
    """
    With an active transport, verify the host key against known_hosts.
    Log and raise exception if key fails to pass verification.
    """
    hostkey = t.get_remote_server_key()
    sys_known_hosts = load(sshconfig.get("globalknownhostsfile", "/etc/ssh/ssh_known_hosts"))
    user_known_hosts = load(sshconfig.get("userknownhostsfile", "~/.ssh/known_hosts"))

    def check_record(name: Any, is_ip: bool = False) -> bool:
        """Check the known_hosts records for `name` against the offered key.

        Returns True when no record of this key type exists and
        StrictHostKeyChecking allows adding one; raises when a recorded key
        is revoked or conflicts, when strict mode forbids a missing record,
        or when accept-new meets a host pinned under a different key type.
        """
        context = f" (IP {name})" if is_ip else ""
        # Operator messages print 1-based line numbers below: entry.lineno is
        # the 0-based _lines index, and a wrong number sends the operator to
        # the wrong known_hosts line during a possible-spoofing incident
        keys = list(sys_known_hosts.matching_keys(name, int(port)))
        keys.extend(user_known_hosts.matching_keys(name, int(port)))

        def same_type(entry: Any) -> bool:
            return bool(entry.key.get_name() == hostkey.get_name())

        def same_key(entry: Any) -> bool:
            # Full blob equality: paramiko's get_fingerprint() is the MD5 of
            # the key blob and must not be the identity of a trust decision -
            # a revoked or accepted key is exactly THIS key, not whatever
            # shares its digest
            return bool(
                entry.key.get_name() == hostkey.get_name()
                and entry.key.get_base64() == hostkey.get_base64()
            )

        # Pass 1: markers are security decisions and beat everything else.
        # @revoked refuses the key it names even though the line is an exact
        # match - OpenSSH rejects revoked keys under any StrictHostKeyChecking,
        # and silently accepting one would defeat the point of revoking it.
        # @cert-authority cannot be validated at all (paramiko exposes no
        # CA-signature API), so any same-type CA line refuses the connection
        # loudly rather than letting a fingerprint comparison stand in for a
        # CA check that never happens.
        for entry in keys:
            if not same_type(entry):
                continue
            if entry.marker == "@revoked" and same_key(entry):
                message = (
                    f"Host {hostname}{context} key is marked @revoked - "
                    f"refusing connection [{entry.filename}:{int(entry.lineno) + 1:d}]"
                )
                logging.getLogger("radssh.keys").error(message)
                raise HostKeyError(message)
            if entry.marker == "@cert-authority":
                message = (
                    f"Host {hostname}{context} offered a {hostkey.get_name()} key, but "
                    f"@cert-authority validation is unsupported - refusing connection "
                    f"[{entry.filename}:{int(entry.lineno) + 1:d}]"
                )
                logging.getLogger("radssh.keys").error(message)
                raise HostKeyError(message)

        # Pass 2: plain entries accept on an exact match and reject a recorded
        # key of the same type that differs (silent key replacement).
        # Marker lines never take part: a revocation of key A must neither
        # vouch for nor conflict with a different offered key B.
        # All same-type entries are read before judging: an exact match
        # anywhere wins (a rotation leaves old+new lines for one host);
        # only "no line matches" is a conflict.
        plain = [entry for entry in keys if same_type(entry) and not entry.marker]
        for entry in plain:
            if same_key(entry):
                return False
        if plain:
            entry = plain[0]
            message = (
                f"Host {hostname}{context} failed SSH key validation - "
                f"conflicting entry [{entry.filename}:{int(entry.lineno) + 1:d}]"
            )
            logging.getLogger("radssh.keys").warning(message)
            raise HostKeyError(message)
        # No record of this key type for the name
        strict_mode = sshconfig.get("stricthostkeychecking", "ask")
        if strict_mode == "yes":
            found = f"IP {name} ({hostname})" if is_ip else hostname
            logging.getLogger("radssh.keys").warning(
                f"No host key found for {found} and StrictHostKeyChecking=yes"
            )
            if is_ip:
                raise HostKeyError(f"Missing known_hosts entry for IP: {name} ({hostname})")
            raise HostKeyError(f"Missing known_hosts entry for: {hostname}")
        if strict_mode == "accept-new":
            # OpenSSH: accept-new auto-adds only for a host with NO entry at
            # all. A host pinned under a different key type is a changed
            # key, not a new host - accepting it would hand anyone who can
            # force a different host-key algorithm a free pass around the
            # pin (OpenSSH refuses this case outright).
            pinned = [entry for entry in keys if not entry.marker]
            if pinned:
                entry = pinned[0]
                message = (
                    f"Host {hostname}{context} is pinned to a "
                    f"{entry.key.get_name()} key, but the server offered a "
                    f"{hostkey.get_name()} key - refusing a new key type for a "
                    f"known host (StrictHostKeyChecking=accept-new) "
                    f"[{entry.filename}:{int(entry.lineno) + 1:d}]"
                )
                logging.getLogger("radssh.keys").warning(message)
                raise HostKeyError(message)
        return True

    add_host_entry = check_record(hostname)
    # Check key for IP entry as well?
    add_ip_entry = False
    verify_ip: Any = None
    if sshconfig.get("checkhostip", "no") == "yes":
        # peer_address carries the configured target for tunneled transports;
        # getpeername there reports the jump host, which would compare the
        # target's key against the jump host's line
        verify_ip = peer_address(t)[0]
        # CheckHostIP compares IP ADDRESSES: a ProxyCommand peer reports
        # "unknown" and a tunneled radssh_peer may carry a DNS name. Checked
        # as IPs, strict=yes demanded a known_hosts entry for the literal
        # "unknown" (and "host,unknown" could be written). The IP pass runs
        # only for a parseable address.
        try:
            parse_address(str(verify_ip))
        except ValueError:
            verify_ip = None
        if verify_ip is not None:
            add_ip_entry = check_record(verify_ip, is_ip=True)

    if not add_host_entry and not add_ip_entry:
        return
    entries = []
    if add_host_entry:
        if int(port) == 22:
            entries.append(hostname)
        else:
            entries.append(f"[{hostname}]:{port}")
    if add_ip_entry:
        if int(port) == 22:
            entries.append(verify_ip)
        else:
            entries.append(f"[{verify_ip}]:{port}")
    strict = sshconfig.get("stricthostkeychecking", "ask")
    if strict in ("no", "off", "accept-new"):
        # "accept-new" was falling through to the prompting path ("ask") and
        # "off" behaved as "ask" too - both silently mis-handled the setting.
        # accept-new reaches here only for a host with no entry: its refusal
        # of a new key type for an already-pinned host happened in
        # check_record above (OpenSSH: auto-add new, refuse changed).
        # "off" lands here deliberately stricter than OpenSSH (whose off
        # skips checks): pass 2 above still refuses a conflicting key under
        # ANY mode, and @revoked beats everything
        # add returns a HostKeyEntry, conditional_add a bool: callers here
        # read truthiness only
        add_key: Any = user_known_hosts.add
    else:
        add_key = user_known_hosts.conditional_add

    if sshconfig.get("hashknownhosts", "no") == "yes":
        # Each hashed entry must be added independently
        for keyval in entries:
            if not add_key(keyval, hostkey, True):
                raise HostKeyError(f"Declined host key for {keyval} - aborting connection")
    else:
        # Add host and IP entry as a single line
        if not add_key(",".join(entries), hostkey, False):
            raise HostKeyError(
                "Declined host key for {} - aborting connection".format(",".join(entries))
            )


class KnownHosts:
    """
    Implementation of SSH known_hosts file as a searchable object.
    Instead of Paramiko's lookup() returning a Dict (forcing a 1:1
    relation of (host, key_type) to key), KnownHosts search is an
    iterator of all matching keys, including support for markers
    @revoked and @cert-authority. See sshd man page for details.
    """

    def __init__(self, filename: str | None = None) -> None:
        """
        Load known_hosts file, or create an empty dictionary
        """
        self._lines: list[str | None] = []
        self._index: defaultdict[str, list[int]] = defaultdict(list)
        self._hashed_hosts: list[tuple[str, int]] = []
        self._wildcards: list[tuple[str, int]] = []
        self._match_memo: dict[
            tuple[str, int], list[HostKeyEntry]
        ] = {}  # (hostname, port) -> matching entries
        self._filename = filename
        # Disk signature of the content this instance is based on, refreshed
        # by load() and after every successful save(). save() compares it to
        # the live file to detect an external writer.
        self._loaded_stat: tuple[int, int] | None = None
        # Lines add() has appended but save() has not yet persisted - the
        # only content a stale-file rebuild must re-apply on top of disk.
        self._added: list[str] = []
        if filename is not None:
            self.load(filename)

    def add(self, hostname: str, key: Any, hash_hostname: bool = False) -> HostKeyEntry:
        """
        Add a host key entry to the table.  Any existing entries for
        ``hostname`` pair will be preserved.  Deletion or replacement
        is not implemented, but _lines entries can be flagged for
        deletion by setting entry to None.
        """
        # Per sshd man page on known_hosts:
        # It is permissible (but not recommended) to have several lines or
        # different host keys for the same names.
        # So if called to add, it is not necessary to check for duplication
        # here, and hope that the caller is handling conflicts.
        with _lock:
            lineno = len(self._lines)
            keyval = key.get_base64()
            keytype = key.get_name()
            if hash_hostname and not hostname.startswith("|"):
                # Index the unhashed hostname, but write the line hashed
                plain_name: str | None = hostname
                hostname = paramiko.HostKeys.hash_host(hostname)
            else:
                plain_name = None
            # Append the line before any index entry points at it: an index
            # pointing past the end of _lines would raise IndexError in a
            # concurrent host-key lookup.
            new_line = f"{hostname} {keytype} {keyval}"
            self._lines.append(new_line)
            if plain_name is not None:
                self._index[plain_name].append(lineno)
            elif hostname.startswith("|"):
                self._hashed_hosts.append((hostname, lineno))
            else:
                self._index[hostname].append(lineno)
            self._match_memo.clear()
            # Remembered until save() persists it: if the file changed under
            # us, save() rebuilds from disk and must re-apply this line.
            self._added.append(new_line)
            if self._filename:
                self.save()
        logging.getLogger("radssh.keys").info(
            f"Added new known_hosts entry for {hostname} ({printable_fingerprint(key)}) to {self._filename}"
        )
        return HostKeyEntry([hostname], key, lineno=lineno)

    def load(self, filename: str) -> None:
        """
        Load and index keys from OpenSSH known_hosts file. In order to
        preserve lines, the text content is stored in a list (_lines),
        and indexes are used to keep line number(s) per host, as well as
        index lists for hashed hosts and wildcard matches, which would
        both need to be sequentially scanned if the host is not found
        in the primary index lookup.

        If this method is called multiple times, the host keys are appended,
        not cleared.  So multiple calls to `load` will produce a concatenation
        of the loaded files, in order.
        """
        with _lock:
            self._match_memo.clear()  # lines and indexes are about to change
            # Stat BEFORE reading: recording the signature the file had
            # before the read can only over-report staleness (a rebuild from
            # disk that converges), while recording after the read could
            # capture a newer signature than the content held here - which
            # would hide a real external write from the next save().
            try:
                st = os.stat(filename)
                self._loaded_stat = (st.st_mtime_ns, st.st_size)
            except OSError:
                self._loaded_stat = None
            offset = len(self._lines)
            with open(filename, encoding="utf-8") as f:
                for lineno, line in enumerate(f):
                    self._lines.append(line.rstrip("\n"))
                    try:
                        e = HostKeyEntry.from_line(line, offset + lineno)
                        if e is not None:
                            self._index_entry(e, offset + lineno)
                    except (UnreadableKey, TypeError) as e:
                        # e.args[0] is the worked-out reason ("ssh-dss host keys
                        # require...", "Unknown certificate type", ...); without it
                        # the operator sees the line but not why it was rejected
                        reason = e.args[0] if getattr(e, "args", None) else e
                        logging.getLogger("radssh.keys").error(
                            f"Skipping unloadable key line ({filename}:{int(lineno + 1):d}): "
                            f"{line} [{reason}]"
                        )

    def _index_entry(self, e: HostKeyEntry, lineno: int) -> None:
        """Index one parsed entry by source lineno: hashed entry, negation,
        wildcard, or regular name. Negations stay unindexed - matching needs
        the whole line for negation logic and the optional @marker.
        """
        for h in e.hostnames or []:
            if h.startswith("|"):
                self._hashed_hosts.append((h, lineno))
            elif h.startswith("!"):
                # negation - do not index
                continue
            elif "*" in h or "?" in h:
                self._wildcards.append((h, lineno))
            else:
                self._index[h].append(lineno)

    def save(self, filename: str | None = None) -> None:
        """
        Save host keys into a file, in the format used by OpenSSH.  Keys added
        or modified after load will appear at the end of the file.  Original
        lines will be preserved (format and comments).  If multiple files
        were loaded, the saved file will be the concatenation of the loaded
        source files.  The file is written 0600 (owner read/write only).
        """
        if not filename:
            filename = self._filename
        logger = logging.getLogger("radssh.keys")
        if not filename:
            # Neither argument nor instance knows a path: the open below would
            # raise TypeError on None - report it like the other refusals
            logger.error("No known_hosts filename to save to")
            return
        with _lock:
            self._save_locked(filename, logger)

    def _save_locked(self, filename: str, logger: logging.Logger) -> None:
        """save() body, called with _lock held (RLock: add() nests here).

        Before writing, reconcile with the file on disk: if another tool
        wrote since this instance last read or wrote it, disk wins and only
        this session's not-yet-saved lines are re-applied on top. Without
        this, the rewrite below would erase keys this instance never saw.
        """
        try:
            st = os.stat(filename)
            disk_sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            disk_sig = None
        if disk_sig is not None and disk_sig != self._loaded_stat:
            try:
                fresh = KnownHosts(filename)
            except OSError:
                fresh = None  # unreadable now: keep memory, write what we have
            if fresh is not None:
                for pending in self._added:
                    if pending not in fresh._lines:
                        fresh._lines.append(pending)
                        lineno = len(fresh._lines) - 1
                        try:
                            entry = HostKeyEntry.from_line(pending, lineno)
                        except (UnreadableKey, TypeError) as e:
                            # Lines this instance wrote should always parse,
                            # but one that does not must not take the save -
                            # and the connection waiting on it - down with
                            # an unrelated-looking error. Same handling as
                            # load(): log the reason, skip the index entry;
                            # the line itself stays in _lines and is written.
                            reason = e.args[0] if getattr(e, "args", None) else e
                            logger.error(
                                f"Skipping unloadable key line during save ({filename}:{int(lineno + 1):d}): "
                                f"{pending} [{reason}]"
                            )
                            entry = None
                        if entry is not None:
                            fresh._index_entry(entry, lineno)
                self._lines = fresh._lines
                self._index = fresh._index
                self._hashed_hosts = fresh._hashed_hosts
                self._wildcards = fresh._wildcards
                self._match_memo = {}
                self._loaded_stat = fresh._loaded_stat
        # Open first, decide on the descriptor: every check below runs on the
        # file that was actually opened, so there is no stat/open window in
        # which the path is swapped for a device node (fchmod of /dev/null
        # fails EPERM - and as root would chmod the device itself: the
        # UserKnownHostsFile /dev/null idiom must record nothing, not touch
        # the node) or for another user's file. Symlinks are followed on
        # purpose - dotfiles setups routinely symlink known_hosts - and the
        # ownership check is the guard that keeps a redirected write away
        # from files we do not own. realpath() resolves a symlink once, up
        # front, so the finished file replaces the link's TARGET beside it
        # - never the link itself.
        target = os.path.realpath(filename)
        fd: int | None
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT, 0o600)
        except OSError as e:
            # Unwritable location (or O_CREAT on a directory): refuse loudly
            # rather than dropping the trust update silently
            logger.error("Unable to write known_hosts %s: %s", filename, e)
            return
        tmp_path: str | None = None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                # Session-only trust: nothing to record, and no writes
                # against the node
                return
            if os.name == "posix" and st.st_uid != os.geteuid():
                logger.error(
                    "Refusing to write known_hosts %s: owned by uid %d, not %d",
                    filename,
                    st.st_uid,
                    os.geteuid(),
                )
                return
            os.close(fd)
            fd = None
            # Write beside the target, then rename over it: a reader in
            # another process (a concurrent ssh or ssh-keyscan) sees either
            # the old file or the new one, never an empty or half-written
            # one. The cost of that guarantee: the DIRECTORY must be
            # writable, not just the file itself.
            tmp_fd, tmp_path = tempfile.mkstemp(
                prefix=".known_hosts.", dir=os.path.dirname(target) or "."
            )
            # mkstemp creates 0600 regardless of umask, so no other user can
            # mint a trusted host key in the window before the rename
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
                for line in self._lines:
                    if line is not None:
                        f.write(line + "\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
            # Everything add() just made is on disk now. Recording the
            # post-write signature HERE is what keeps the next load() from
            # seeing this session's own write as an external edit - the old
            # miss forked a second cached KnownHosts whose later save
            # truncated this instance's keys away.
            self._added.clear()
            try:
                st = os.stat(filename)
                self._loaded_stat = (st.st_mtime_ns, st.st_size)
            except OSError:
                self._loaded_stat = None
            if filename != self._filename:
                # Saving to ANOTHER file must not record this instance's
                # signature there: load(other) would see "unchanged" and
                # hand back whatever stale object the cache held, missing
                # what was just written (latent trap with no current caller,
                # F-018) - leave that name unknown so it reloads
                _loaded_files.pop(filename, None)
                _loaded_stats.pop(filename, None)
            else:
                _loaded_stats[filename] = self._loaded_stat
        except OSError as e:
            # A failed write must not take the caller (and the connection
            # waiting on the trust update) down with it
            logger.error("Unable to write known_hosts %s: %s", filename, e)
        finally:
            if fd is not None:
                os.close(fd)
            if tmp_path is not None:
                # best effort: the rename, not the temp file, is the save
                with contextlib.suppress(OSError):
                    os.unlink(tmp_path)

    def matching_keys(self, hostname: str, port: int = 22) -> Iterator[HostKeyEntry]:
        """
        Generator for identifying all the matching HostKey entries for
        a given hostname or IP. Finds matches on exact lookup, hashed
        lookup, and wildcard matching, and pays heed to negation entries.

        Results memoize per (hostname, port): one connect runs this four
        times per host (connection_worker and check_record each read both
        files). add(), load(), and clear() drop the memo when the table
        changes; a reload from disk builds a fresh object. The hashed scan
        stays linear on a cold lookup - OpenSSH salts every line
        independently, so only the memo (not a dict probe) can remove the
        repeat cost.
        """
        if hostname and port != 22:
            hostname = f"[{hostname}]:{int(port):d}"
        memo_key = (hostname, port)
        # Build (or fetch) the full result list under _lock, then yield
        # outside it: holding the lock across yields would keep it held
        # while a caller sits on a half-consumed generator (a caller that
        # takes one item and drops the rest).
        with _lock:
            results = self._match_memo.get(memo_key)
            if results is None:
                built: list[HostKeyEntry] = []
                # One line can carry an exact name AND a wildcard ("web1,*"):
                # the three scans below must yield that line once, not twice
                # (duplicate entries reached check_record and matching callers)
                seen: set[int] = set()

                def emit(lineno: int, negation_matters: bool) -> None:
                    if lineno in seen:
                        return
                    e = HostKeyEntry.from_line(self._lines[lineno], lineno, self._filename)
                    if e is None or (negation_matters and e.negated(hostname)):
                        return
                    seen.add(lineno)
                    built.append(e)

                for lineno in self._index.get(hostname, ()):
                    emit(lineno, True)
                for h, lineno in self._hashed_hosts:
                    if h.startswith("|1|") and paramiko.HostKeys.hash_host(hostname, h) == h:
                        emit(lineno, False)
                for pattern, lineno in self._wildcards:
                    if HostKeyEntry.wildcard_match(hostname, pattern):
                        emit(lineno, True)
                self._match_memo[memo_key] = built
                results = built
        yield from results

    def clear(self) -> None:
        """
        Remove all host keys from the dictionary.
        """
        with _lock:
            self._lines = []
            self._index = defaultdict(list)
            self._hashed_hosts = []
            self._wildcards = []
            self._match_memo.clear()
            self._added = []

    def conditional_add(self, host: str, key: Any, hash_hostname: bool = False) -> bool:
        """
        Add new host key, with confirmation by the user, which may be
        Yes, No, or All (which auto-replies Yes to all subsequent calls)
        """
        global unconditional_add
        with _lock:
            if unconditional_add:
                self.add(host, key, hash_hostname)
                return True
        # Prompt outside the lock: holding it across a human reply blocks
        # every other thread that only wants to load or look up keys.
        # console_mutex in user_input still serializes the prompts.
        fingerprint = printable_fingerprint(key)
        if not sys.stdin.isatty():
            # Headless (redirected stdin): input() would die with a bare
            # EOFError inside a dispatcher thread, hiding why the connect
            # failed. Name the host, the key, and the non-interactive fix.
            raise HostKeyError(
                f"New {key.get_name()} key for {host} (fingerprint [{fingerprint}]) "
                "needs confirmation, but stdin is not a terminal. Connect once from a "
                "terminal to accept it, or set StrictHostKeyChecking=yes with this key "
                "already in known_hosts (StrictHostKeyChecking=no accepts new keys "
                "without asking)."
            )
        reply = ""
        while reply.upper() not in ("Y", "N", "A"):
            reply = user_input(
                f"Accept new {key.get_name()} key with fingerprint [{fingerprint}] for host {host} ? (y/n/a) "
            )
        if reply.upper() == "N":
            return False
        with _lock:
            if reply.upper() == "A":
                unconditional_add = True
            self.add(host, key, hash_hostname)
        return True


class UnreadableKey(Exception):
    pass


class HostKeyError(Exception):
    """Host key verification refused the connection.

    Deliberately distinct from the transport-level failures (EOF, reset,
    timeout) that another attempt could fix: a conflicting or missing key is
    a security decision, so callers must not retry it away.
    """


class HostKeyEntry:
    """
    Close reimplementation of Paramiko HostKeys.HostKeyEntry, with added
    support for markers (@revoked, @cert-authority), SSH1 key format, and
    inclusion of line number for found matches.
    """

    def __init__(
        self,
        hostnames: list[str] | None = None,
        key: Any = None,
        marker: str | None = None,
        # lineno is an int wherever the code reads it, but from_line's default
        # carries None through: left Any rather than forcing int | None into
        # every int(entry.lineno) format site
        lineno: Any = None,
        filename: str | None = None,
    ) -> None:
        self.hostnames = hostnames
        self.key = key
        self.marker = marker
        self.lineno = lineno
        self.filename = filename

    @classmethod
    def from_line(
        cls, line: str | None, lineno: int | None = None, filename: str | None = None
    ) -> HostKeyEntry | None:
        """
        Parses the given line of text to find the name(s) for the host,
        the type of key, and the key data.
        """
        if not line or not line.strip():
            return None
        fields = line.strip().split()
        if not fields or fields[0].startswith("#"):
            return None
        if fields[0].startswith("@"):
            marker = fields[0]
            fields = fields[1:]
        else:
            marker = None

        if len(fields) < 3:
            raise UnreadableKey("Invalid known_hosts line", line, lineno)

        names: Any
        key: Any
        names, keytype, key = fields[:3]
        # names holds the patterns as text, then the split list; key starts
        # as base64 text, becomes bytes, then a paramiko key object: both
        # change shape, so both are declared Any before the unpacking
        names = names.split(",")

        # Decide what kind of key we're looking at and create an object
        # to hold it accordingly.
        key = key.encode("ascii")
        # SSH-2 Key format consists of 2 (text) fields
        #     keytype, base64_blob
        try:
            if keytype == "ssh-rsa":
                key = paramiko.RSAKey(data=base64.b64decode(key))
            elif keytype == "ssh-dss":
                if not hasattr(paramiko, "DSSKey"):
                    raise UnreadableKey(
                        "ssh-dss host keys require Paramiko with DSSKey support",
                        line,
                        lineno,
                        filename,
                    )
                key = paramiko.DSSKey(data=base64.b64decode(key))
            elif keytype.startswith("ecdsa-sha2-nistp"):
                key = paramiko.ECDSAKey(data=base64.b64decode(key), validate_point=False)
            elif keytype == "ssh-ed25519":
                key = paramiko.Ed25519Key(data=base64.b64decode(key))
            elif keytype.endswith("-cert-v01@openssh.com"):
                # OpenSSH host certificates: paramiko's key classes accept the
                # cert blob and load the embedded public key, so a cert-typed
                # line compares on the same name and fingerprint as the plain
                # key (and as a cert presented during kex). @cert-authority
                # CA-chain validation stays unsupported: paramiko exposes no
                # CA-signature API, so such markers load but are refused by
                # verify_transport_key when they match - a CA line must never
                # silently pass on a fingerprint comparison.
                base_type = keytype.removesuffix("-cert-v01@openssh.com")
                if base_type.startswith("ecdsa-sha2-"):
                    key = paramiko.ECDSAKey(data=base64.b64decode(key), validate_point=False)
                elif base_type == "ssh-ed25519":
                    key = paramiko.Ed25519Key(data=base64.b64decode(key))
                elif base_type in ("rsa-sha2-256", "rsa-sha2-512", "ssh-rsa"):
                    key = paramiko.RSAKey(data=base64.b64decode(key))
                else:
                    raise UnreadableKey("Unknown certificate type", line, lineno, filename)
            else:
                # Unknown key types land here and are skipped with a logged
                # error. OpenSSH certificate lines (*-cert-v01@openssh.com)
                # are handled by the branch above, not here.
                raise UnreadableKey("Unsupported key type", line, lineno, filename)
            return cls(names, key, marker, lineno, filename)
        except UnreadableKey:
            # Already reasoned about above (missing DSSKey, unknown cert base
            # type, ...): re-wrapping would nest the message without adding
            # information
            raise
        except Exception as e:
            raise UnreadableKey(f"Invalid known_hosts line ({e})", line, lineno, filename) from e

    def negated(self, hostname: str) -> bool:
        """
        Check if the hostname is in the entry list of hostnames as a matching
        negated pattern. This indicates that the key represented on the line
        fails to match for the given host, even if it does match other pattern(s)
        on the current line.
        """
        for pattern in self.hostnames or []:
            if pattern.startswith("!") and self.wildcard_match(hostname, pattern[1:]):
                return True
        return False

    @staticmethod
    def wildcard_match(hostname: str, pattern: str) -> bool:
        """
        Match against patterns using '*' and '?' using simplified fnmatch
        """
        # Simplified = add steps to disable fnmatch handling of [ and ]
        fn_pattern = ""
        for c in pattern:
            if c == "[":
                fn_pattern += "[[]"
            elif c == "]":
                fn_pattern += "[]]"
            else:
                fn_pattern += c
        return fnmatch.fnmatch(hostname, fn_pattern)
