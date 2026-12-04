# CLI modules reference

RadSSH ships seven command-line modules, each invoked as `python -m radssh.<module>`. The install also provides one console script, `horseradssh`, which starts the interactive shell (it maps to `radssh.shell:radssh_shell_main` in `pyproject.toml`).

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

## `python -m radssh.setup [options]`

Create and edit the user settings file (`~/.radssh_config`, or whatever `user.settings` names).

With no options on a terminal it opens a full-screen editor: every setting, the value in force — yours, the system file's, or the built-in default, each marked — and what the key means. Settings with fixed choices (`on`/`off`, `loglevel`, `output_mode`, and `shell.console` with its 256-color formatters such as `formatters.ansi256`) open a picker listing the valid values on `Enter`; free-text settings open a validated prompt. `r` drops an override back to its default, `s` saves, `q` quits. Saving copies the previous file to `<file>.bak` first, writes only your overrides (anything unset keeps its default), and sets the file to `0600`.

Scripted use — one mode per invocation, except `--set` and `--unset`, which combine:

| Option            | Effect                                                                                                                                                                                |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--list`          | Print every setting, the value in force, and its source (user file, system file, default)                                                                                              |
| `--get KEY`       | Print one setting's value in force; an unknown key exits 1 with the closest real name                                                                                                  |
| `--set KEY=VALUE` | Set an override (repeatable). An invalid value writes nothing and exits 2                                                                                                              |
| `--unset KEY`     | Remove one override (repeatable)                                                                                                                                                      |
| `--check`         | Validate the file. Invalid values and obsolete keys exit 1; a key RadSSH doesn't know is noted but kept                                                                               |
| `--dump`          | Print the file as the tool would write it                                                                                                                                             |

Without a terminal the editor is not attempted: a bare invocation prints the scripted alternatives and exits 2. The embedded defaults and the annotated template stay available through `python -m radssh.config`, which this module does not replace.

## `python -m radssh.pkcs [--encrypt|--decrypt] [--key=<path>] [--sha1|--sha256] <plaintext>`

RSA-OAEP encryption/decryption using the default `~/.ssh/id_rsa` (or `--key`). Defaults to encrypt mode with the Secure Hash Algorithm (SHA) in its 256-bit form, over Optimal Asymmetric Encryption Padding (OAEP). That combination is what `PKCSOAEP256` AuthFile lines hold; pass `--sha1` to match legacy `PKCSOAEP` lines or ciphertext an older RadSSH must read. Use `--decrypt <ciphertext>` to decrypt with the same hash that encrypted it. Output is the Base64 ciphertext, or the decrypted plaintext.

## `python -m radssh.authmgr [path]`

Validate an AuthFile and print a summary of its contents (entry types, filters, file paths).

> **Warning:** When given an authfile path, this command prints every stored password to stdout in cleartext. don't run it on a shared screen, in a session recorder, or in any log you intend to keep. With no arguments it prints usage only.

## `python -m radssh.plugins list`

List loaded plugins (and any that didn't load, with the error).

## `python -m radssh.plugins install <plugin> [<dest>]`

Install a plugin `.py` file into the system plugins directory. Writes outside your home directory, so run it as administrator/root.
