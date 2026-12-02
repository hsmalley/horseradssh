# AuthFile format reference

An AuthFile (default `~/.radssh_auth`) stores collections of passwords and keys to use for authentication. Plaintext passwords and PKCS-OAEP-encrypted passwords are both supported.

## Format

- Lines starting with `#` are comments.
- Non-comment lines have 3 (or 2) space-separated fields separated by `|`.
- Field 1 is `password` or `keyfile` (or `PKCSOAEP`).
- Field 2 is an optional filter (hostname pattern, subnet, glob).
- Field 3 is the plaintext password, the Base64 ciphertext, or the path to a keyfile.

## Examples

```
# Common password for all hosts
password|also_insecure

# Password for a specific host
password|neptune|C0p3rn1cu5

# Password for a glob of hosts
password|*.dmz.company.org|INSECURE

# Password for an IP subnet
password|192.168.65.0/24|Chewbacca

# Encrypted password (RSA-OAEP) for the whole cluster
PKCSOAEP|*|nPIC8J08T7x4G1PsZ...

# Keyfile for a hostname family
keyfile|db*|/home/mysqldba/admin/id_ed25519
```

## Filters

- Plain hostname: `neptune`
- Glob: `*.dmz.company.org` (matches any subdomain)
- IPv4 subnet: `192.168.65.0/24`
- IPv4 glob: `192.168.65.100-120`

Any combination can match; the first matching entry wins.

## Security notes

- Plaintext passwords are supported for convenience but should be avoided where possible. Use `PKCSOAEP` entries with the `radssh.pkcs` utility instead.
- The file is intended to be readable by the shell user only.
- The authfile is never modified by RadSSH itself.
