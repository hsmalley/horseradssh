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
PKCS - Encryption/Decryption helper built on the cryptography package

Uses a key (RSA) to encrypt and/or decrypt a short plaintext message, like a password.

See: http://tools.ietf.org/html/rfc3447
"""

import base64
import os
from typing import Any, cast

import cryptography
import cryptography.hazmat.backends
import cryptography.hazmat.primitives
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import (
    load_pem_private_key,
    load_ssh_public_key,
)

from .console import user_password

load_ssh_private_key: Any
try:
    # ssh-keygen has written OPENSSH-format private keys (instead of PEM)
    # since OpenSSH 7.8; loading them needs cryptography >= 40.
    from cryptography.hazmat.primitives.serialization import load_ssh_private_key
except ImportError:
    load_ssh_private_key = None


class PKCSError(Exception):
    pass


class PKCS1_OAEP:
    """RSA-OAEP over one loaded key: public key encrypts, private key decrypts."""

    def __init__(self, setup: PKCS_OAEP, oaep_hash: str) -> None:
        keydata = setup.keydata
        if keydata is None:
            raise PKCSError(f"No RSA Key available: [{setup.keyfile}]")
        self.backend = cryptography.hazmat.backends.default_backend()
        if oaep_hash == "sha256":
            digest: hashes.HashAlgorithm = hashes.SHA256()
        elif oaep_hash == "sha1":
            # Bandit B303: SHA-1 OAEP is the PyCrypto-era default that
            # every existing PKCSOAEP authfile line was encrypted with —
            # this branch exists to decode those lines. New ciphertext
            # is PKCSOAEP256 (SHA-256); see PKCS_OAEP.oaep_hash.
            digest = hashes.SHA1()  # nosec B303
        else:
            raise PKCSError(f"Unsupported OAEP hash [{oaep_hash}] (sha1, sha256)")
        self.oaep = padding.OAEP(
            mgf=padding.MGF1(algorithm=digest),
            algorithm=digest,
            label=None,
        )
        if keydata.startswith(b"ssh-rsa"):
            self.private_key: Any = None
            # Any: the union load_ssh_public_key returns includes key
            # types without encrypt(); this class is RSA-only by contract
            self.public_key: Any = load_ssh_public_key(keydata, self.backend)
        else:
            if b"BEGIN OPENSSH PRIVATE KEY" in keydata:
                if load_ssh_private_key is None:
                    raise PKCSError(
                        f"OPENSSH key format requires cryptography >= 40 [{setup.keyfile}]"
                    )
                load_key = load_ssh_private_key
            else:
                load_key = load_pem_private_key
            try:
                self.private_key = load_key(
                    keydata, password=setup.default_passphrase, backend=self.backend
                )
            except TypeError:
                if setup.default_passphrase:
                    # No need to interactively prompt - we failed
                    raise
                # user_password returns str; cryptography requires bytes
                # (a str raises "Cannot convert str instance to a buffer")
                passphrase = user_password(f"Enter passphrase for [{setup.keyfile}]: ")
                self.private_key = load_key(
                    keydata,
                    password=passphrase.encode("utf-8"),
                    backend=self.backend,
                )
            self.public_key = self.private_key.public_key()

    def encrypt(self, msg: bytes) -> bytes:
        return cast(bytes, self.public_key.encrypt(msg, self.oaep))

    def decrypt(self, data: bytes) -> bytes:
        if not self.private_key:
            raise PKCSError("Unable to decrypt - No private key")
        return cast(bytes, self.private_key.decrypt(data, self.oaep))


class PKCS_OAEP:
    """
    Asymmetric key encryptor/decryptor based on PKCS#1 RSAES-OAEP
    Based on a loadable RSA key (private or public), provide encrypt() and
    decrypt() operations for short plaintext input (length is limited by
    the size of the loaded key).  Encryption can be done with either
    private or public key; Decryption requires private key only.

    oaep_hash selects the OAEP digest: "sha256" (the default — what new
    ciphertext should use, stored on PKCSOAEP256 authfile lines) or
    "sha1" (kept only to decode existing PKCSOAEP lines, the PyCrypto-era
    default).
    """

    def __init__(
        self,
        keyfile: str = "~/.ssh/id_rsa",
        default_passphrase: bytes | None = None,
        oaep_hash: str = "sha256",
    ) -> None:
        self.keyfile = os.path.expanduser(keyfile)
        self.default_passphrase = default_passphrase
        self.oaep_hash = oaep_hash
        try:
            with open(self.keyfile, "rb") as f:
                self.keydata: bytes | None = f.read()
            # Peek to see if it looks like a pubkey or private key
            if self.keydata.startswith(b"ssh-rsa "):
                self.cipher_object: PKCS1_OAEP | None = PKCS1_OAEP(self, oaep_hash)
            elif (
                b"BEGIN RSA PRIVATE KEY" in self.keydata
                or b"BEGIN OPENSSH PRIVATE KEY" in self.keydata
                # PKCS#8: what cryptography, openssl genpkey, and most
                # modern tools emit - load_pem_private_key accepts it;
                # only this header gate refused it
                or b"BEGIN ENCRYPTED PRIVATE KEY" in self.keydata
                or b"BEGIN PRIVATE KEY" in self.keydata
            ):
                # Defer loading the key, in case a passphrase is required
                # Handle that when/if the key is needed to instantiate the cipher.
                # OPENSSH is the ssh-keygen default format since OpenSSH 7.8.
                self.cipher_object = None
            else:
                raise PKCSError("Key format not recognized", keyfile)
        except OSError:
            self.cipher_object = None
            self.keydata = None

    def _cipher(self) -> PKCS1_OAEP:
        """
        Obtain a usable cipher object based on the text representation of the key
        loaded from the file.  Allows defering the possible passphrase prompting
        until the key (and resulting cipher) is actually used. Downside is that if
        there is a more fundamental format issue with the key data, we encounter
        it here.
        """
        if self.cipher_object:
            return self.cipher_object
        if not self.keydata:
            raise PKCSError(f"No RSA Key available: {self.keyfile}")
        self.cipher_object = PKCS1_OAEP(self, self.oaep_hash)

        return self.cipher_object

    def encrypt_binary(self, blob: bytes) -> bytes:
        """Encrypt a bytestring, returning ciphertext as binary"""
        try:
            return self._cipher().encrypt(blob)
        except Exception as e:
            raise PKCSError(f"Unable to encrypt - {str(e)}") from e

    def encrypt(self, plaintext: str) -> str:
        """Encrypt a string, returning base64 encoded ciphertext"""
        return base64.b64encode(self.encrypt_binary(plaintext.encode())).decode()

    def decrypt_binary(self, blob: bytes) -> bytes:
        """Decrypt ciphertext passed in binary form back into plaintext"""
        try:
            return self._cipher().decrypt(blob)
        except Exception as e:
            raise PKCSError(f"Unable to decrypt - {str(e)}") from e

    def decrypt(self, ciphertext: str) -> str:
        """Decrypt ciphertext passed in as a base64 encoded string back into plaintext"""
        try:
            data = base64.b64decode(ciphertext)
        except Exception as e:
            raise PKCSError(f"Ciphertext cannot be base64 decoded: {str(e)}") from e
        return self.decrypt_binary(data).decode()


__all__ = ["PKCSError", "PKCS_OAEP"]


##################################################################


def main(args: list[str]) -> None:
    """
    Command line processing: arguments processed in order, beginning in encrypt mode.
    Special arguments:
        --decrypt, -d: Switch to Decrypt mode for subsequent parameters
        --encrypt, -e: Switch to Encrypt mode for subsequent parameters
        --key=/path/to/keyfile: Use a different RSA key (public or private)
        --sha256 / --sha1: Select the OAEP hash (default sha256, which is
            what PKCSOAEP256 authfile lines hold; sha1 matches legacy
            PKCSOAEP lines and ciphertext older RadSSH releases must read)
        --show: Print decrypted values in full. Without it, decrypt mode
            prints only the value's length - this CLI inspects the authfile,
            but its output tends to land in scrollback, logs, and captures.
    All other command line arguments will be attempted to be used as
    plaintext or base64-encoded ciphertext for encrypt/decrypt calls.
    """
    encoding_mode = True
    keypath = "~/.ssh/id_rsa"
    oaep_hash = "sha256"
    show_plaintext = False
    pkcs = PKCS_OAEP(keypath, oaep_hash=oaep_hash)
    print(f"Using RSA keyfile: [{pkcs.keyfile}] (OAEP {oaep_hash})")

    for x in args:
        if x == "--decrypt" or x == "-d":
            print("Switching to Decrypt mode")
            encoding_mode = False
        elif x == "--encrypt" or x == "-e":
            print("Switching to Encrypt mode")
            encoding_mode = True
        elif x in ("--sha1", "--sha256"):
            oaep_hash = x[2:]
            pkcs = PKCS_OAEP(keypath, oaep_hash=oaep_hash)
            print(f"Switching to OAEP {oaep_hash}")
        elif x == "--show":
            show_plaintext = True
            print("Decrypted values will be printed in full")
        elif x.startswith("--key="):
            print(f"Switching to key: {x[6:]}")
            keypath = x[6:]
            pkcs = PKCS_OAEP(keypath, oaep_hash=oaep_hash)
        else:
            try:
                result = pkcs.encrypt(x) if encoding_mode else pkcs.decrypt(x)
            except PKCSError as e:
                # One bad operand must not end this diagnostic CLI with a
                # bare traceback: report it and keep going (the hint is --key=)
                print(f"[{x}] -> [FAILED: {e}]")
                continue
            if encoding_mode or show_plaintext:
                print(f"[{x}] -> [{result}]")
            else:
                # Masked by default: decrypted secrets do not belong in
                # scrollback, session logs, or captured terminal output
                print(f"[{x}] -> [{'*' * 8}] ({len(str(result)):d} chars, --show to print)")


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1:
        main(sys.argv[1:])
    else:
        print(__doc__)
        print(main.__doc__)
