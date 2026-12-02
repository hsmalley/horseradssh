#
# Copyright (c) 2014, 2016, 2018, 2020 LexisNexis Risk Data Management Inc.
#
# This file is part of the RadSSH software package.
#
# RadSSH is free software, released under the Revised BSD License.
# You are permitted to use, modify, and redsitribute this software
# according to the Revised BSD License, a copy of which should be
# included with the distribution as file LICENSE.txt
#

"""
PKCS - Encryption/Decryption helper derived from cryptography (or PyCrypto)

Uses a key (RSA) to encrypt and/or decrypt a short plaintext message, like a password.

See: http://tools.ietf.org/html/rfc3447
"""

import base64
import os
import warnings

from .console import user_password

try:
    import cryptography
    import cryptography.hazmat.backends
    import cryptography.hazmat.primitives
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.serialization import (
        load_pem_private_key,
        load_ssh_public_key,
    )

    try:
        # ssh-keygen has written OPENSSH-format private keys (instead of PEM)
        # since OpenSSH 7.8; loading them needs cryptography >= 40.
        from cryptography.hazmat.primitives.serialization import load_ssh_private_key
    except ImportError:
        load_ssh_private_key = None

    # Replace PyCrypto OAEP functionality with crytpography
    # cryptography.io way - RSA private key object provides decrypt,
    # public key object provides encrypt, but each needs a padding
    # parameter of OAEP that needs to be constructed.
    class PKCS1_OAEP:
        def __init__(self, setup):
            self.backend = cryptography.hazmat.backends.default_backend()
            self.oaep = padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA1()),  # nosec B303
                algorithm=hashes.SHA1(),  # nosec B303
                label=None,
            )
            if setup.keydata.startswith(b"ssh-rsa"):
                self.private_key = None
                self.public_key = load_ssh_public_key(setup.keydata, self.backend)
            else:
                if b"BEGIN OPENSSH PRIVATE KEY" in setup.keydata:
                    if load_ssh_private_key is None:
                        raise PKCSError(
                            f"OPENSSH key format requires cryptography >= 40 [{setup.keyfile}]"
                        )
                    load_key = load_ssh_private_key
                else:
                    load_key = load_pem_private_key
                try:
                    self.private_key = load_key(
                        setup.keydata, password=setup.default_passphrase, backend=self.backend
                    )
                except TypeError:
                    if setup.default_passphrase:
                        # No need to interactively prompt - we failed
                        raise
                    passphrase = user_password(f"Enter passphrase for [{setup.keyfile}]: ")
                    self.private_key = load_key(
                        setup.keydata, password=passphrase, backend=self.backend
                    )
                self.public_key = self.private_key.public_key()

        def encrypt(self, msg):
            return self.public_key.encrypt(msg, self.oaep)

        def decrypt(self, data):
            if not self.private_key:
                raise PKCSError("Unable to decrypt - No private key")
            return self.private_key.decrypt(data, self.oaep)


except ImportError:
    # Earlier versions of PyCrypto do not have PKCS1_OAEP
    # Handle this gracefully by making the class still able to be instantiated
    # but attempts to encrypt/decrypt raising exceptions instead of import or
    # class constructor.
    import Crypto.PublicKey.RSA as RSA  # nosec B413

    warnings.warn(
        Warning(
            "PyCrypto module is no longer actively maintained - consider installing cryptography"
        ),
        stacklevel=2,
    )
    try:
        import Crypto.Cipher.PKCS1_OAEP  # nosec B413
        # Provide a wrapper around the base PyCrypto PKCS1_OAEP class
        # PyCrypto way - instantiate a PCKS1_OAEP object with the RSA key
        # (public or private) and the class provides encrypt/decrypt methods

        def PKCS1_OAEP(setup):
            # Construct the key object from the source - may need to prompt for passphrase
            try:
                try:
                    rsakey = RSA.importKey(setup.keydata, setup.default_passphrase)
                except ValueError:
                    if setup.default_passphrase:
                        # No need to interactively prompt - we failed
                        raise
                    passphrase = user_password(f"Enter passphrase for [{setup.keyfile}]: ")
                    rsakey = RSA.importKey(setup.keydata, passphrase)
            except Exception as e:
                raise PKCSError(f"Unable to load key - {str(e)}") from e
            return Crypto.Cipher.PKCS1_OAEP.new(rsakey)

    except ImportError:
        warnings.warn(
            Warning(
                "PyCrypto module does not support PKCS1_OAEP. Encrypt/Decrypt operations disabled"
            ),
            stacklevel=2,
        )
        PKCS1_OAEP = None


class PKCSError(Exception):
    pass


class PKCS_OAEP:
    """
    Asymmetric key encryptor/decryptor based on PKCS#1 RSAES-OAEP
    Based on a loadable RSA key (private or public), provide encrypt() and
    decrypt() operations for short plaintext input (length is limited by
    the size of the loaded key).  Encryption can be done with either
    private or public key; Decryption requires private key only.
    """

    def __init__(self, keyfile="~/.ssh/id_rsa", default_passphrase=None):
        self.keyfile = os.path.expanduser(keyfile)
        self.default_passphrase = default_passphrase
        try:
            with open(self.keyfile, "rb") as f:
                self.keydata = f.read()
            # Peek to see if it looks like a pubkey or private key
            if self.keydata.startswith(b"ssh-rsa "):
                self.cipher_object = PKCS1_OAEP(self)
            elif (
                b"BEGIN RSA PRIVATE KEY" in self.keydata
                or b"BEGIN OPENSSH PRIVATE KEY" in self.keydata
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
        self.unsupported = not PKCS1_OAEP

    def _cipher(self):
        """
        Obtain a usable cipher object based on the text representation of the key
        loaded from the file.  Allows defering the possible passphrase prompting
        until the key (and resulting cipher) is actually used. Downside is that if
        there is a more fundamental format issue with the key data, we encounter
        it here.
        """
        if not PKCS1_OAEP:
            raise PKCSError("PKCS1_OAEP cipher unavailable in this version of PyCrypto")
        if self.cipher_object:
            return self.cipher_object
        if not self.keydata:
            raise PKCSError(f"No RSA Key available: {self.keyfile}")
        self.cipher_object = PKCS1_OAEP(self)

        return self.cipher_object

    def encrypt_binary(self, blob):
        """Encrypt a bytestring, returning ciphertext as binary"""
        try:
            return self._cipher().encrypt(blob)
        except Exception as e:
            raise PKCSError(f"Unable to encrypt - {str(e)}") from e

    def encrypt(self, plaintext):
        """Encrypt a string, returning base64 encoded ciphertext"""
        return base64.b64encode(self.encrypt_binary(plaintext.encode())).decode()

    def decrypt_binary(self, blob):
        """Decrypt ciphertext passed in binary form back into plaintext"""
        try:
            return self._cipher().decrypt(blob)
        except Exception as e:
            raise PKCSError(f"Unable to decrypt - {str(e)}") from e

    def decrypt(self, ciphertext):
        """Decrypt ciphertext passed in as a base64 encoded string back into plaintext"""
        try:
            data = base64.b64decode(ciphertext)
        except Exception as e:
            raise PKCSError(f"Ciphertext cannot be base64 decoded: {str(e)}") from e
        return self.decrypt_binary(data).decode()


__all__ = ["PKCSError", "PKCS_OAEP"]


##################################################################


def main(args):
    """
    Command line processing: arguments processed in order, beginning in encrypt mode.
    Special arguments:
        --decrypt, -d: Switch to Decrypt mode for subsequent parameters
        --encrypt, -e: Switch to Encrypt mode for subsequent parameters
        --key=/path/to/keyfile: Use a different RSA key (public or private)
    All other command line arguments will be attempted to be used as
    plaintext or base64-encoded ciphertext for encrypt/decrypt calls.
    """
    encoding_mode = True
    pkcs = PKCS_OAEP()
    print(f"Using RSA keyfile: [{pkcs.keyfile}]")

    for x in args:
        if x == "--decrypt" or x == "-d":
            print("Switching to Decrypt mode")
            encoding_mode = False
        elif x == "--encrypt" or x == "-e":
            print("Switching to Encrypt mode")
            encoding_mode = True
        elif x.startswith("--key="):
            print(f"Switching to key: {x[6:]}")
            pkcs = PKCS_OAEP(x[6:])
        else:
            result = pkcs.encrypt(x) if encoding_mode else pkcs.decrypt(x)
            print(f"[{x}] -> [{result}]")


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1:
        main(sys.argv[1:])
    else:
        print(__doc__)
        print(main.__doc__)
