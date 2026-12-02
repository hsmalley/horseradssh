# CLI modules reference

RadSSH ships six command-line modules. Each is invoked as `python -m radssh.<module>`. RadSSH has no console script entry points, so the module form is the only supported spelling.

Run these on Python 3.10 or 3.11 with Paramiko 2.7 through 3.x. The status column records what happens elsewhere; see [How-to → Install](../how-to/install.md#supported-python-versions).

| Module           | Status on Python 3.12+                                                              | Status on Paramiko 4/5                                                  |
| ---------------- | ----------------------------------------------------------------------------------- | ----------------------------------------------------------------------- |
| `radssh`         | Works                                                                               | `AttributeError: module 'paramiko' has no attribute '__version_info__'` |
| `radssh.shell`   | Starts; every `*` command prints `Plugins directory not found - *commands disabled` | Works, with DSA key paths unavailable                                   |
| `radssh.config`  | Works                                                                               | Works                                                                   |
| `radssh.pkcs`    | Works                                                                               | Works                                                                   |
| `radssh.authmgr` | Works                                                                               | DSA key import paths raise `AttributeError`                             |
| `radssh.plugins` | `ModuleNotFoundError: No module named 'imp'`                                        | Works                                                                   |

## `python -m radssh`

Runtime diagnostic. Reports the RadSSH version, dependency versions and paths (Paramiko, cryptography, netaddr, Python), platform info, and concurrent file/thread capacity checks. Use this to verify installation and to report bug details.

## `python -m radssh.shell <hosts...>`

The interactive shell. Arguments are hostnames or IP addresses (bash expansion works, for example `webfarm_{001..025}`). `--keyword=value` options override settings.

## `python -m radssh.config [> file]`

Prints the default settings template (comment-only). Save to `~/.radssh_config` to create a user settings file.

## `python -m radssh.pkcs [--encrypt|--decrypt] [--key=<path>] <plaintext>`

RSA-OAEP encryption/decryption using the default `~/.ssh/id_rsa` (or `--key`). Defaults to encrypt mode. Use `--decrypt <ciphertext>` to decrypt. Output is the Base64 ciphertext, or the decrypted plaintext.

## `python -m radssh.authmgr [path]`

Validate an AuthFile and print a summary of its contents (entry types, filters, file paths).

> **Warning:** When given an authfile path, this command prints every stored password to stdout in cleartext (`radssh/authmgr.py:511-519`). Do not run it on a shared screen, in a session recorder, or in any log you intend to keep. With no arguments it prints usage only.

## `python -m radssh.plugins list`

List loaded plugins (and any that failed to load, with the error).

## `python -m radssh.plugins install <plugin> [<dest>]`

Install a plugin `.py` file into the system plugins directory. Writes outside your home directory, so run it as administrator/root.
