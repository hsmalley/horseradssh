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
AuthManager module for setting up a concise, flexible collection of available
authentication possibilities to connect to multiple servers via Paramiko.
Supports loading from an authentication file that can contain passwords
or key files, and a way to match them to a host or hosts.
"""

import base64
import contextlib
import fnmatch
import logging
import os
import threading
import warnings
from collections.abc import Iterable
from typing import Any

import paramiko

from .config import default_username
from .console import console_mutex, user_password
from .ipmatch import glob_contains, parse_address, parse_network, peer_address
from .pkcs import PKCS_OAEP


class PlainText:
    """
    PlainText simply saves the string, and returns it. Nothing fancy.
    """

    def __init__(self, plaintext: str) -> None:
        self.plaintext = plaintext

    def __str__(self) -> str:
        return self.plaintext


class RSAES_OAEP_Text:
    """
    Class to permit decryption of password encoded with user's private key.
    Save the ciphertext, defer the decryption to plaintext until the
    plaintext is requested. Only decrypt on the initial get, save the result
    internally for subsequent calls. oaep_hash names the digest the
    ciphertext was made with: "sha1" for legacy PKCSOAEP lines (the
    default — existing ciphertext predates PKCSOAEP256), "sha256" for
    PKCSOAEP256 lines.
    """

    _decoder_rings: dict[str, PKCS_OAEP] = {}
    _decoder_rings_lock = threading.Lock()

    def __init__(self, ciphertext: str, oaep_hash: str = "sha1") -> None:
        # Do base64 decode at load time - no sense deferring that potential error
        self.ciphertext = base64.b64decode(ciphertext)
        self.plaintext: str | None = None
        self.oaep_hash = oaep_hash
        # Use a lock to avoid multiple threads decrypting
        self.lock = threading.Lock()

    @property
    def decoder_ring(self) -> PKCS_OAEP:
        """Shared PKCS_OAEP instance per OAEP hash, built on first use.

        Constructing this at class-definition time made the authmgr module
        abort at import when the default key was missing or in an
        unrecognized format. Deferring moves key problems
        to the use site. One ring per hash: a sha1 ring cannot decrypt sha256
        ciphertext, or vice versa.
        """
        cls = type(self)
        with cls._decoder_rings_lock:
            ring = cls._decoder_rings.get(self.oaep_hash)
            if ring is None:
                ring = cls._decoder_rings[self.oaep_hash] = PKCS_OAEP(oaep_hash=self.oaep_hash)
            return ring

    def __str__(self) -> str:
        with self.lock:
            if self.plaintext is None:
                # is None, not "not plaintext": an empty decrypted password
                # is falsy and re-ran the decrypt on EVERY call
                # decrypt_binary returns bytes, and __str__ must return str:
                # the TypeError that raised was swallowed by try_auth's
                # "Unusable password value" skip, so every PKCSOAEP entry
                # silently failed to authenticate in Python 3
                self.plaintext = self.decoder_ring.decrypt_binary(self.ciphertext).decode()
        return self.plaintext


# Paramiko 4+ dropped DSA private-key support (no DSSKey attribute). Route the
# DSA fallback through the flow's native failure type so its except-clauses keep
# working instead of hitting AttributeError.
_DSSKey = getattr(paramiko, "DSSKey", None)


def _dsa_key(*args: Any, **kwargs: Any) -> Any:
    """Load a DSA key when this Paramiko still ships DSSKey, else fail as SSHException."""
    if _DSSKey is None:
        raise paramiko.SSHException("DSA key support is not available in this Paramiko")
    return _DSSKey(*args, **kwargs)


# Key types _importKey tries, in order. DSA goes through _dsa_key because
# Paramiko 4+ removed the DSSKey class.
_KEY_TYPES = (
    ("RSA", paramiko.RSAKey),
    ("ECDSA", paramiko.ECDSAKey),
    ("Ed25519", paramiko.Ed25519Key),
    ("DSA", _dsa_key),
)


def _importKey(
    filename: str, allow_prompt: bool = True, logger: logging.Logger | None = None
) -> Any:
    """
    Import an SSH private key, trying RSA, ECDSA, Ed25519, and DSA in order.

    Returns a paramiko.PKey on success. On failure returns an exception
    instance rather than raising, because the caller stores the return value
    in the deferred_keys table in place of a key: a locked key with
    allow_prompt=False and three failed passphrase attempts return
    RuntimeError, as does an unrecognized file (carrying what each key
    type reported). A missing or unreadable file raises OSError instead:
    an environment problem, not a bad-key value to stash in
    deferred_keys - callers guard with os.path.exists().
    """

    def try_types(passphrase: str | None, failures: list[str]) -> Any:
        """Return a key loaded with `passphrase`, or None if no type matched.

        PasswordRequiredException propagates: it means the file is encrypted,
        which only the passphrase-less first pass can detect. Failures for
        individual key types land in `failures`.
        """
        for label, key_class in _KEY_TYPES:
            try:
                return key_class(filename=filename, password=passphrase)
            except paramiko.PasswordRequiredException:
                raise
            except OSError:
                # Environment problem, not a bad-key value: a missing or
                # unreadable file must still raise (callers guard with
                # os.path.exists) - do not fold it into failures
                raise
            except Exception as e:
                # Broad on purpose: cryptography raises NotImplementedError
                # for unnamed-curve ECDSA keys (old CentOS 6 files, upstream
                # radssh issue #30) - NOT an SSHException - and one
                # unsupported type must not abort the whole key load while
                # other types, other keys, and passwords stay untried.
                failures.append(f"{label} failure: {e!r}")
                if logger:
                    logger.debug("Failed to load %s as %s key\n\t%s", filename, label, repr(e))
        return None

    failures: list[str] = []
    try:
        key = try_types(None, failures)
    except paramiko.PasswordRequiredException:
        # The file is encrypted, and which type it is stays unknown until it
        # decrypts: every type must be tried per passphrase guess, or an
        # encrypted ed25519/ecdsa key can never open.
        if not allow_prompt:
            return RuntimeError(f"private key is passphrase-protected: {filename}")
        for _attempt in range(3):
            passphrase = user_password(f"Enter passphrase for private key [{filename}]: ")
            round_failures: list[str] = []
            try:
                key = try_types(passphrase, round_failures)
            except paramiko.PasswordRequiredException:
                key = None
            if key is not None:
                if logger:
                    logger.debug(
                        "Loaded passphrase-protected %s key from %s", key.get_name(), filename
                    )
                return key
            if logger:
                logger.debug(
                    "Passphrase attempt failed for %s: %s",
                    filename,
                    " | ".join(round_failures),
                )
            with console_mutex:
                # worker threads print here: keep prompts from interleaving
                print(
                    f"Passphrase did not open {filename}: "
                    f"{round_failures[0] if round_failures else 'no detail'}"
                )
        return RuntimeError(f"3 failed passphrase attempts for {filename}")

    if key is not None:
        if logger:
            logger.debug("Loaded %s key from %s", key.get_name(), filename)
        return key
    summary = " | ".join(failures)
    if logger:
        logger.error("Unable to load key from [%s] | %s", filename, summary)
    # Return, rather than raise the exception - Caller just needs something to
    # fill the deferred_keys entry with that's not a paramiko.PKey and not None.
    return RuntimeError(f"Unrecognized key: {filename} ({summary})")


class AuthManager:
    """Manage keys and passwords used for paramiko authentication"""

    def __init__(
        self,
        default_user: str | None = None,
        auth_file: str | None = "./.radssh_authfile",
        default_password: str | None = None,
        try_auth_none: bool = True,
    ) -> None:
        self.keys: list[tuple[str | None, Any]] = []
        self.passwords: list[tuple[str | None, Any]] = []
        self.default_passwords: dict[str | None, Any] = {}
        self.try_auth_none = try_auth_none
        self.logger = logging.getLogger("radssh.auth")
        self.import_lock = threading.Lock()
        if default_password:
            self.add_password(PlainText(default_password))
        self.deferred_keys: dict[str, Any] = {}
        if default_user:
            self.default_user = default_user
        else:
            # Shared with config.load_default_settings: os.environ["USER"]
            # raised KeyError wherever the variable is absent — cron,
            # systemd units, containers, and CI runners
            self.default_user = default_username()

        # Lazy: the eager paramiko.Agent() in __init__ opened the agent
        # socket once per AuthManager and never closed it - a leaked fd even
        # when the agent was never consulted. First access opens it;
        # close() releases it, and the property reopens on demand so a
        # shared AuthManager survives one cluster closing.
        self._agent_connection: paramiko.Agent | None = None
        # RLock: agent_keys() and close() hold it around the connection,
        # and the agent_connection property re-enters from inside them
        self._agent_lock = threading.RLock()

        if auth_file:
            self.read_auth_file(auth_file)

    def read_auth_file(self, auth_file: str) -> None:
        """
        Read in settings from an authfile. See docs for example format.
        On POSIX, refuses to load an authfile that group or others can reach:
        it may hold plaintext passwords, so it is loaded or skipped, never
        half-trusted. Skipped is non-fatal, the same as a missing file.
        """
        # Callers pass the setting value verbatim (docs show ~/...), so expand
        # it here; the shell already expands before calling, which is a no-op
        auth_file = os.path.expanduser(auth_file)
        if os.name == "posix":
            try:
                mode = os.stat(auth_file).st_mode
            except OSError:
                mode = None  # missing file: open() below stays quiet as before
            if mode is not None and mode & 0o077:
                message = (
                    f"Auth file {auth_file} has mode {mode & 0o7777:04o} (group or other "
                    f"access); not loading it. Fix with: chmod 600 {auth_file}"
                )
                warnings.warn(RuntimeWarning(message), stacklevel=2)
                self.logger.error(message)
                return
        try:
            with open(auth_file, "rb") as f:
                # Decode before the first line parses: a bad byte skips the
                # whole file instead of loading a prefix of its credentials
                for line_no, line in enumerate(f.read().decode("utf-8").split("\n"), 1):
                    line = line.rstrip("\n\r")
                    # Strip BEFORE the comment test: fields[0] only starts
                    # with "#" when the line itself does, so "  # note" fell
                    # through to len(fields) == 1 and loaded as the default
                    # password for every host
                    stripped = line.strip()
                    if not stripped or stripped.startswith("#"):
                        continue
                    fields = line.split("|", 2)
                    host_filter = fields.pop(1) if len(fields) == 3 else None
                    data = fields[-1]
                    if fields[0] == "password" or len(fields) == 1:
                        self.add_password(PlainText(data), host_filter)
                        self.logger.info(
                            "PlainText password loaded from %s (line %d)", auth_file, line_no
                        )
                    elif fields[0] in ("PKCSOAEP", "PKCSOAEP256"):
                        # PKCSOAEP is the legacy SHA-1 type, decode-only;
                        # PKCSOAEP256 is what radssh.pkcs writes by default
                        oaep_hash = "sha1" if fields[0] == "PKCSOAEP" else "sha256"
                        try:
                            encrypted_password = RSAES_OAEP_Text(data, oaep_hash=oaep_hash)
                            self.add_password(encrypted_password, host_filter)
                            self.logger.info(
                                "%s encrypted password loaded from %s (line %d)",
                                fields[0],
                                auth_file,
                                line_no,
                            )
                        except Exception as e:
                            warnings.warn(
                                RuntimeWarning(
                                    f"Failed to load base64 PKCS encrypted password from {auth_file} (line {int(line_no):d})\n\t{repr(e)}"
                                ),
                                stacklevel=2,
                            )
                            self.logger.error(
                                "Failed to load base64 PKCS encrypted password from %s (line %d)\n\t%s",
                                auth_file,
                                line_no,
                                repr(e),
                            )
                    elif fields[0] == "keyfile":
                        k = os.path.expanduser(data)
                        if os.path.exists(k):
                            self.deferred_keys[k] = None
                            self.add_key(k, host_filter)
                            self.logger.info(
                                "Deferred load of SSH private key [%s] from %s (line %d)",
                                k,
                                auth_file,
                                line_no,
                            )
                        else:
                            self.logger.error(
                                "Nonexistent private key file [%s] referenced by %s (line %d)",
                                k,
                                auth_file,
                                line_no,
                            )
                            # raise ValueError('Unable to load key from [%s]' % k)
                    else:
                        warnings.warn(
                            RuntimeWarning(
                                f"Unsupported auth type [{auth_file}:{int(line_no):d}] {fields[0]}"
                            ),
                            stacklevel=2,
                        )
                        self.logger.error(
                            'Unsupported auth type "%s" referenced in %s (line %d)',
                            fields[0],
                            auth_file,
                            line_no,
                        )
        except OSError as e:
            # Unreadable is as non-fatal as missing, but say so: later auth
            # failures otherwise give no hint that zero credentials loaded
            self.logger.error("Auth file %s could not be read: %s", auth_file, e)
        except UnicodeDecodeError as e:
            message = f"Auth file {auth_file} is not valid UTF-8; not loading it ({e})"
            warnings.warn(RuntimeWarning(message), stacklevel=2)
            self.logger.error(message)

    def add_password(self, password: Any, filter: str | None = None) -> None:
        """Append to list of passwords to try based on filtering, but only keep at most one default"""
        if filter:
            self.passwords.append((filter, password))
        else:
            self.default_passwords[None] = password

    def add_key(self, key: Any, filter: str | None = None) -> None:
        """Append to a list of explicit keys to try, separate from any agent keys"""
        self.keys.append((filter, key))

    def authenticate(self, T: Any, sshconfig: dict[str, Any] | None = None) -> Any:
        """
        Try available ways to authenticate a paramiko Transport.
        Attempts are made in the following progression:
        - Keys listed in ssh_config as IdentityFile
        - User keys (~/.ssh/id_rsa, id_ed25519, id_dsa, id_ecdsa) if loaded
        - Explicit keys loaded from authfile (for matched hostname/IP)
        - Keys available via SSH Agent (if enabled)
        - Passwords loaded from authfile
        - Default password (if set)
        """
        if sshconfig is None:
            sshconfig = {}
        if T.is_authenticated():
            return
        if not T.is_active():
            T.connect()
        auth_user = sshconfig.get("user", self.default_user)
        allow_prompt = sshconfig.get("batchmode", "no") == "no"
        preferred_auth_types = []
        for auth_type in sshconfig.get("preferredauthentications", ["publickey", "password"]):
            if auth_type not in preferred_auth_types:
                preferred_auth_types.append(auth_type)
        # Do an auth_none() call for 3 reasons:
        #    1) Get server response for available auth mechanisms
        #    2) OpenSSH 4.3 (CentOS5) fails to send banner unless this is done
        #       http://www.frostjedi.com/phpbb3/viewtopic.php?f=46&t=168230#p391496
        #    3) https://github.com/paramiko/paramiko/issues/432 workaround requires
        #       hacky save/restore of banner to keep Transport.get_banner() content
        try:
            auth_success = False
            T.save_banner = None
            server_authtypes_supported = preferred_auth_types
            if self.try_auth_none:
                T.auth_none(auth_user)
                # If by some miracle or misconfiguration, auth_none succeeds...
                return True
        except paramiko.BadAuthenticationType as e:
            if hasattr(T.auth_handler, "banner"):
                T.save_banner = T.auth_handler.banner
            server_authtypes_supported = e.allowed_types

        # Go by ordering specified in ssh_config, only trying the ones accepted by the remote host
        # Set by the first interactive prompt: paramiko folds
        # keyboard-interactive into the same password prompt, so a second
        # round must not ask again for a secret that just failed
        password_prompted = False
        for auth_type in preferred_auth_types:
            if auth_success:
                # An earlier method already authenticated the transport. The
                # password branch only breaks on its first attempt's success,
                # not after the default-password or prompt loop succeeds, so
                # check here rather than trusting every branch to break: a
                # second auth request on a live session can raise out of
                # try_auth and report an authenticated host as a failure.
                break
            if auth_type not in server_authtypes_supported:
                continue
            if auth_type == "publickey" and sshconfig.get("pubkeyauthentication", "yes") == "yes":
                # Try explicit keys first
                identity_keys = []
                for keyfile in sshconfig.get(
                    "identityfile",
                    ["~/.ssh/id_rsa", "~/.ssh/id_ed25519", "~/.ssh/id_dsa", "~/.ssh/id_ecdsa"],
                ):
                    k = os.path.expanduser(keyfile)
                    if os.path.exists(k):
                        # setdefault, not check-then-set: between a `not in`
                        # test and the write, another thread can import this
                        # key, and the None placeholder would clobber the
                        # loaded object. (try_auth's own import is already
                        # double-checked under import_lock - that path was
                        # never racy.)
                        self.deferred_keys.setdefault(k, None)
                        identity_keys.append((None, k))
                auth_success = self.try_auth(
                    T, identity_keys, False, auth_user, allow_prompt=allow_prompt
                )
                if auth_success:
                    break
                if sshconfig.get("identitiesonly", "no") == "no":
                    # Try loaded authmgr keys
                    auth_success = self.try_auth(
                        T, self.keys, False, auth_user, allow_prompt=allow_prompt
                    )
                    if auth_success:
                        break
                    # Next, try agent keys, if enabled. agent_available,
                    # not truthiness: bool(paramiko.Agent()) is True with
                    # SSH_AUTH_SOCK unset, and consulting the property
                    # opens a socket just to be asked - every host on an
                    # agent-less machine paid for a pointless pair. One
                    # shared connection, reads serialized under the lock:
                    # the old per-host paramiko.Agent() was a second
                    # connect (and close) per host at max_threads.
                    if self.agent_available:
                        agent_candidates = [(None, x) for x in self.agent_keys()]
                        auth_success = self.try_auth(T, agent_candidates, False, auth_user)
                        if auth_success:
                            break
            elif (
                auth_type == "password" and sshconfig.get("passwordauthentication", "yes") == "yes"
            ) or (
                auth_type == "keyboard-interactive"
                and sshconfig.get("kbdinteractiveauthentication", "yes") == "yes"
            ):
                # Paramiko will fake keyboard-interactive as password authentication
                auth_success = self.try_auth(
                    T, self.passwords, True, auth_user, allow_prompt=allow_prompt
                )
                if auth_success:
                    break
                # Try "universal" default password if it is set
                if self.default_passwords.get(None):
                    auth_success = self.try_auth(
                        T, [(None, self.default_passwords[None])], True, auth_user
                    )
                try:
                    retries = int(sshconfig.get("numberofpasswordprompts", 3))
                except TypeError, ValueError:
                    # fall back instead of failing the connect opaquely on a
                    # garbage ssh_config value
                    self.logger.warning(
                        'Invalid NumberOfPasswordPrompts "%s"; using 3',
                        sshconfig.get("numberofpasswordprompts"),
                    )
                    retries = 3
                if sshconfig.get("batchmode", "no") == "yes":
                    retries = 0
                # The lock guards the shared password TABLE only. Holding it
                # across try_auth - which talks to the remote server - stalled
                # every other thread needing _importKey or its own prompt
                # until this host answered or timed out. Prompts stay
                # serialized by console_mutex (user_password).
                already_prompted = password_prompted  # asked by an EARLIER round
                with self.import_lock:
                    password = self.default_passwords.get(auth_user)
                while not auth_success and retries > 0 and T.is_active():
                    if not password:
                        if already_prompted:
                            # Already asked in the password round: do not
                            # hand the operator more prompts for a secret
                            # that just failed
                            break
                        password = PlainText(
                            user_password(f"Please enter a password for ({auth_user}@{T.name}) :")
                        )
                        password_prompted = True
                        retries -= 1
                    auth_success = self.try_auth(T, [(None, password)], True, auth_user)
                    if auth_success:
                        # If the password worked, save it (shared table)
                        with self.import_lock:
                            self.default_passwords[auth_user] = password
                    else:
                        # Wipe password and prompt again, if able. Worker
                        # thread: console_mutex keeps prompts from interleaving
                        with console_mutex:
                            print("Password incorrect")
                        password = None

        # Part 2 of save_banner workaround - shove it into the current auth_handler
        if T.save_banner:
            T.auth_handler.banner = T.save_banner
        return auth_success

    def __str__(self) -> str:
        return f"<{self.__class__.__name__} for {self.default_user} : [{len(self.keys):d} Keys, Agent {'Enabled' if self.agent_available else 'Disabled'}, {len(self.passwords):d} Passwords]>"

    @property
    def agent_connection(self) -> paramiko.Agent:
        """The ssh-agent connection, opened on first use."""
        with self._agent_lock:
            if self._agent_connection is None:
                self._agent_connection = paramiko.Agent()
            return self._agent_connection

    def agent_keys(self) -> Any:
        """Keys offered by the shared agent socket.

        One connection for the AuthManager's life; the read is serialized
        because concurrent get_keys() on one Agent would interleave its
        request and reply on the same socket. Only the read is locked -
        the authentication that consumes the keys runs outside it.
        """
        with self._agent_lock:
            return list(self.agent_connection.get_keys())

    def close(self) -> None:
        """Release the lazily-opened agent socket (reopen-on-demand)."""
        with self._agent_lock:
            if self._agent_connection is not None:
                # Early Paramiko raised AttributeError closing an agent with no
                # running ssh-agent (no .conn) - suppress and drop the reference
                with contextlib.suppress(AttributeError):
                    self._agent_connection.close()
                self._agent_connection = None

    @property
    def agent_available(self) -> bool:
        """An SSH agent we can actually talk to.

        bool(paramiko.Agent()) is True even with SSH_AUTH_SOCK unset
        (verified on Paramiko 5.1), so truthiness alone reported "Agent
        Enabled" on machines with no agent at all. Env first: no reason
        to open the socket just to answer "Disabled".
        """
        return bool(os.environ.get("SSH_AUTH_SOCK")) and bool(self.agent_connection)

    def try_auth(
        self,
        T: Any,
        candidates: Iterable[tuple[str | None, Any]],
        as_password: bool = False,
        auth_user: str | None = None,
        allow_prompt: bool = True,
    ) -> Any:
        if not auth_user:
            auth_user = self.default_user
        for host_filter, value in candidates:
            if not T.is_active():
                self.logger.error("Remote dropped connection")
                return None
            if host_filter and host_filter != "*":
                # peer_address, not getpeername: on a tunneled transport
                # the socket is the jump host, and the filter scopes a
                # password to the TARGET's network. The peer is not always
                # an IP: a hostname target (radssh_peer) or a ProxyCommand
                # socket ("unknown", "") makes parse_address raise, so a
                # name falls through to fnmatch instead
                peer = str(peer_address(T)[0])
                try:
                    remote_ip: Any = parse_address(peer)
                except ValueError:
                    remote_ip = None
                if remote_ip is None:
                    # Network filters cannot match a name that never parsed:
                    # fail closed on them, match target name or peer string
                    if not (
                        fnmatch.fnmatch(T.name, host_filter) or fnmatch.fnmatch(peer, host_filter)
                    ):
                        continue
                else:
                    try:
                        if not glob_contains(host_filter, remote_ip):
                            continue
                    except ValueError:
                        try:
                            if remote_ip not in parse_network(host_filter):
                                continue
                        except ValueError:
                            # Not a glob or network - try name based matching (fnmatch style, not regex)
                            if not fnmatch.fnmatch(T.name, host_filter):
                                continue
            try:
                if as_password:
                    try:
                        key = str(value)
                    except Exception as e:
                        self.logger.debug("Unusable password value (%s): [%s]", str(e), repr(value))
                        continue

                    self.logger.debug("Trying password (%s) for %s", "<hidden>", peer_address(T)[0])
                    # Quirky Force10 servers request a further password attempt
                    # for a second stage - retry while "password" stays offered,
                    # but BOUNDED: a server that always answers "password" would
                    # otherwise hold this thread forever
                    for _stage in range(4):
                        if "password" not in T.auth_password(auth_user, str(key)):
                            break
                    else:
                        self.logger.warning(
                            "Server still offered a password stage after 4 rounds for %s; "
                            "giving up on this password",
                            auth_user,
                        )
                else:
                    # Actual keys may not be loaded yet. Only loaded when actively used, so
                    # we don't prompt for passphrases unless we absolutely have to.
                    # Python3: paramiko.AgentKey is not hashable, but also not eligible for
                    # deferred loading, so don't try to lookup in dict as its not hashable, and
                    # can't be used as a dict key.
                    self.logger.debug(
                        "Trying private key (%s) for %s", repr(value), peer_address(T)[0]
                    )
                    if isinstance(value, paramiko.AgentKey) or value not in self.deferred_keys:
                        # Not deferred - the value IS the key
                        key = value
                    elif not self.deferred_keys[value]:
                        # Deferred, and not yet loaded - try _importKey() to load it
                        # limit to single thread for the _importKey() call
                        with self.import_lock:
                            if not self.deferred_keys[value]:
                                self.deferred_keys[value] = _importKey(
                                    value, allow_prompt=allow_prompt, logger=self.logger
                                )
                        key = self.deferred_keys[value]
                    else:
                        # Deferred and already loaded
                        key = self.deferred_keys[value]
                    try:
                        if isinstance(key, paramiko.PKey):
                            T.auth_publickey(auth_user, key)
                        else:
                            self.logger.error("Skipping SSH key %s (%s)", value, str(key))
                    except paramiko.BadAuthenticationType:
                        # Server configured to reject keys, don't bother trying any others
                        return None
                if T.is_authenticated():
                    return key
            except paramiko.AuthenticationException:
                pass

        return None


def dump_auth(sample: AuthManager, show_secrets: bool = False) -> None:
    """Print one AuthManager's contents for inspection.

    Passwords stay masked unless show_secrets: diagnostic output lands in
    terminals, scrollback, CI logs, and pastebins.
    """
    from .known_hosts import printable_fingerprint

    hint = "" if show_secrets else "; pass --show-secrets to reveal"
    print(sample)
    if sample.keys:
        print(f"Explicit keys ({len(sample.keys):d})")
        for host_filter, keyfile in sample.keys:
            # Fallback for a key registered without a deferred entry
            # (AuthManager.add_key)
            key_info = str(keyfile)
            if keyfile in sample.deferred_keys:
                try:
                    key = _importKey(keyfile, allow_prompt=False)
                    if isinstance(key, Exception):
                        # _importKey RETURNS its failure (a locked key with
                        # no prompt, an unrecognized file) instead of
                        # raising: key.get_name() then raised AttributeError
                        # and the generic handler below mislabeled every
                        # failure as "Passphrase-Protected"
                        key_info = f"{keyfile} ({key})"
                    else:
                        key_info = f"{keyfile} ({key.get_name()}:{int(key.get_bits()):d} bit)"
                except OSError:
                    key_info = f"{keyfile} (missing or unreadable)"
                except Exception:
                    key_info = f"{keyfile} (Passphrase-Protected)"
            if not host_filter:
                host_filter = "(ALL)"
            print("\t", key_info, "for hosts matching:", host_filter)
    else:
        print("No explicit keys loaded")
    if sample.agent_available:
        agent_keys = sample.agent_connection.get_keys()
        print(f"SSH Agent available (contains {len(agent_keys):d} keys)")
        for key in agent_keys:
            print("\t", key.get_name(), printable_fingerprint(key))
    else:
        print("No SSH Agent connection")
    if sample.passwords:
        print(f"Explicit passwords ({len(sample.passwords):d}){hint}")
        for host_filter, password in sample.passwords:
            if not host_filter:
                host_filter = "(ALL)"
            shown = repr(str(password)) if show_secrets else "<hidden>"
            print("\t", shown, "for hosts matching:", host_filter)
    else:
        print("No explicit passwords loaded")
    if sample.default_passwords:
        # str() each value: repr() of the dict printed object addresses, so
        # --show-secrets revealed nothing for this slot
        shown = (
            repr({k: str(v) for k, v in sample.default_passwords.items()})
            if show_secrets
            else "<hidden>"
        )
        print(f"Authfile includes a default password [{shown}]{hint}")


def main(argv: list[str] | None = None) -> None:
    import sys

    argv = list(sys.argv[1:] if argv is None else argv)
    show_secrets = "--show-secrets" in argv
    argv = [a for a in argv if a != "--show-secrets"]
    logging.basicConfig(level=logging.ERROR)
    if not argv:
        print("RadSSH AuthManager")
        print("Usage: python -m radssh.authmgr [--show-secrets] <authfile> [...]")
    for authfile in argv:
        authfile = os.path.expanduser(authfile)
        # Bandit B106: empty string by design - this CLI dumps an authfile
        # and holds no credential of its own
        sample = AuthManager(None, auth_file=authfile, default_password="")  # nosec B106
        print("\nLoaded authfile:", authfile)
        dump_auth(sample, show_secrets=show_secrets)


if __name__ == "__main__":
    main()
