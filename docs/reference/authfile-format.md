# AuthFile format reference

An AuthFile (default `~/.radssh_auth`) stores collections of passwords and keys to use for authentication. Plaintext passwords and passwords encrypted with Public Key Cryptography Standards (PKCS) Optimal Asymmetric Encryption Padding (OAEP) are both supported.

## Format

- Lines starting with `#` are comments.
- Non-comment lines have one, two, or three fields separated by `|`; a line with no `|` is a single field.
- `|` is the field separator: a password must not contain `|`. A three-field line reads as `type|filter|password`, so a `|` inside a password silently becomes part of the filter.
- The parser can't detect that mix-up: `password|p@ss|word` is indistinguishable from a scoped entry.
- Single-field line: the password itself, applied to every host (bare-password form, handled by `AuthManager.read_auth_file`).
- Field 1 of a multi-field line: `password`, `PKCSOAEP256`, `PKCSOAEP`, or `keyfile`.
- Field 2 of a three-field line: a filter (hostname pattern, subnet, or glob).
- Last field: the plaintext password, the Base64 ciphertext, or the path to a keyfile.

Each accepted shape:

- One field: `INSECURE`—default password for every host
- Two fields: `password|also_insecure`—default password for every host
- Three fields: `password|neptune|C0p3rn1cu5`—password for hosts matching `neptune`

The one-field and two-field forms both register as default passwords; the three-field form's filter scopes the entry to matching hosts (see `AuthManager.add_password`).

## Examples

```text
# Common password for all hosts
password|also_insecure

# Password for a specific host
password|neptune|C0p3rn1cu5

# Password for a glob of hosts
password|*.dmz.example.org|INSECURE

# Password for an IP subnet
password|203.0.113.0/24|Chewbacca

# Encrypted password (RSA-OAEP, SHA-256) for the whole cluster
PKCSOAEP256|*|nPIC8J08T7x4G1PsZ...

# Legacy encrypted password (RSA-OAEP, SHA-1) — read for compatibility, not for new entries
PKCSOAEP|*|nPIC8J08T7x4G1PsZ...

# Keyfile for a hostname family
keyfile|db*|/home/mysqldba/admin/id_ed25519
```

## Filters

- Plain hostname: `neptune`
- Glob: `*.dmz.example.org` (matches any subdomain)
- IPv4 subnet: `203.0.113.0/24`
- IPv4 glob: `203.0.113.100-120`

Any combination can match; the entry that matches first wins.

To create entries, see [How-to → Secure credentials](../how-to/secure-credentials.md).

## Security notes

- Plaintext passwords are supported for convenience but should be avoided where possible. Use `PKCSOAEP256` entries with the `radssh.pkcs` utility instead. The older `PKCSOAEP` type uses the Secure Hash Algorithm (SHA) in its SHA-1 form with OAEP and is still read, but new entries shouldn't use it.
- The file must be reachable by the shell user only on Portable Operating System Interface (POSIX) systems. RadSSH refuses to load an auth file that group or others can read or write (an editor's `0644` default is the usual mistake). It says so—`chmod 600 <path>`—then continues without the file, the same as a missing one.
- The file is read as UTF-8, independent of the process locale. A file that isn't valid UTF-8 is skipped whole with a warning, the same as a missing file, rather than loading a prefix of its credentials.
- RadSSH only reads the authfile, never writes it (`AuthManager.read_auth_file`).
