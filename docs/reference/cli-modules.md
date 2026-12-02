# CLI modules reference

RadSSH ships five command-line modules. Each is invoked as `python -m radssh.<module>`.

## `python -m radssh`

Runtime diagnostic. Reports the RadSSH version, dependency versions and paths (Paramiko, cryptography, netaddr, Python), platform info, and concurrent file/thread capacity checks. Use this to verify installation and to report bug details.

## `python -m radssh.shell <hosts...>`

The interactive shell. Arguments are hostnames or IP addresses (bash expansion works; e.g. `webfarm_{001..025}`). `--keyword=value` options override settings.

## `python -m radssh.config [> file]`

Prints the default settings template (comment-only). Save to `~/.radssh_config` to create a user settings file.

## `python -m radssh.pkcs [--encrypt|--decrypt] [--key=<path>] <plaintext>`

RSA-OAEP encryption/decryption using the default `~/.ssh/id_rsa` (or `--key`). Defaults to encrypt mode. Use `--decrypt <ciphertext>` to decrypt. Output is the Base64 ciphertext, or the decrypted plaintext.

## `python -m radssh.authmgr [path]`

Validate an AuthFile and print a summary of its contents (entry types, filters, file paths). Does not print plaintext passwords.

## `python -m radssh.plugins list`

List loaded plugins (and any that failed to load, with the error).

## `python -m radssh.plugins install <plugin> [<dest>]`

Install a plugin `.py` file into the system plugins directory. Requires administrative rights.
