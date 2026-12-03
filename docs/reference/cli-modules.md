# CLI modules reference

RadSSH ships six command-line modules, each invoked as `python -m radssh.<module>`. The install also provides one console script, `horseradssh`, which starts the interactive shell (it maps to `radssh.shell:radssh_shell_main` in `pyproject.toml`).

Run these on Python 3.14 or newer with Paramiko 4 or 5; see [How-to → Install](../how-to/install.md#supported-python-versions) for the version matrix. Digital Signature Algorithm (DSA) key paths (`ssh-dss`) are unavailable on Paramiko 4 and 5, which removed the DSA key class; RadSSH skips those paths instead of failing.

## `python -m radssh`

Runtime diagnostic. Reports the RadSSH version, dependency versions and paths (Paramiko, cryptography, Python), platform info, and concurrent file/thread capacity checks. Use this to verify installation and to report bug details.

## `python -m radssh.shell <hosts...>`

The interactive shell. Arguments are hostnames or IP addresses (bash expansion works, for example `webfarm_{001..025}`). `--keyword=value` options override settings; a `--setting` with no matching key prints a warning instead of doing nothing quietly, naming the closest real setting when there is one. `-h` or `--help` prints command line help and exits without reading any config, loading plugins, or connecting; `--version` prints the version. The `horseradssh` console script runs the same entry point without the `python -m` spelling.

## `python -m radssh.config [> file]`

Prints the default settings template (comment-only). Save to `~/.radssh_config` to create a user settings file:

```bash
python -m radssh.config > ~/.radssh_config
```

## `python -m radssh.pkcs [--encrypt|--decrypt] [--key=<path>] [--sha1|--sha256] <plaintext>`

RSA-OAEP encryption/decryption using the default `~/.ssh/id_rsa` (or `--key`). Defaults to encrypt mode with the Secure Hash Algorithm (SHA) in its 256-bit form, over Optimal Asymmetric Encryption Padding (OAEP). That combination is what `PKCSOAEP256` AuthFile lines hold; pass `--sha1` to match legacy `PKCSOAEP` lines or ciphertext an older RadSSH must read. Use `--decrypt <ciphertext>` to decrypt with the same hash that encrypted it. Output is the Base64 ciphertext, or the decrypted plaintext.

## `python -m radssh.authmgr [path]`

Validate an AuthFile and print a summary of its contents (entry types, filters, file paths).

> **Warning:** When given an authfile path, this command prints every stored password to stdout in cleartext. don't run it on a shared screen, in a session recorder, or in any log you intend to keep. With no arguments it prints usage only.

## `python -m radssh.plugins list`

List loaded plugins (and any that failed to load, with the error).

## `python -m radssh.plugins install <plugin> [<dest>]`

Install a plugin `.py` file into the system plugins directory. Writes outside your home directory, so run it as administrator/root.
