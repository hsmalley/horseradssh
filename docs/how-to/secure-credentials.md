# How to secure credentials

This guide shows you how to keep passwords out of plain-text files and out of your config.

## Recommended approach: SSH keys + encrypted passwords

RadSSH supports two authentication styles: SSH public key (preferred) and password. The shell uses keys first when available, then falls back to passwords.

- SSH keys: RadSSH reads `~/.ssh/config` `IdentityFile`, `IdentitiesOnly`, and `~/.ssh/known_hosts`—standard OpenSSH trust.
- Password: stored in `~/.radssh_auth` (plaintext) or, better, encrypted via the `radssh.pkcs` utility.

Work through the rest of this guide in that order:

1. Generate a key pair and install the public key on your hosts.
2. Encrypt each password with `python -m radssh.pkcs`.
3. Write the entries into `~/.radssh_auth` and make it owner-only.
4. Audit the file so a forgotten plaintext entry doesn't linger.

## Generate a key (if you don't have one)

```bash
ssh-keygen -t ed25519 -C "radssh"
```

For RSA (if your server stack still needs it):

```bash
ssh-keygen -t rsa -b 4096 -C "radssh"
```

The default `~/.ssh/id_rsa` / `~/.ssh/id_ed25519` is picked up automatically.

## Encrypt a password

Use a key you own (typically `~/.ssh/id_rsa`):

```bash
python -m radssh.pkcs "MyPassword"
```

The utility prints a Base64-encoded ciphertext, made with Public Key Cryptography Standards (PKCS) Optimal Asymmetric Encryption Padding (OAEP). It uses SHA-256, the Secure Hash Algorithm (SHA) in its 256-bit form. Copy it into your auth file on a `PKCSOAEP256` line:

```text
PKCSOAEP256|*|<base64-ciphertext>
```

Only the public-key holder can encrypt; only the private-key holder can decrypt. This means a shared auth file can hold encrypted passwords for machines you control without exposing plaintext to anyone who reads the file.

### Legacy `PKCSOAEP` lines

The original `PKCSOAEP` line type used SHA-1 OAEP, the PyCrypto-era default. HorseradSSH still reads those lines, but treats the type as legacy: create new entries as `PKCSOAEP256`. To produce ciphertext for a `PKCSOAEP` line—for example, for a host that still runs an older RadSSH—pass `--sha1`:

```bash
python -m radssh.pkcs --sha1 "MyPassword"
```

A line and its ciphertext must use the same hash. A mismatched pairing fails to decrypt with an error; it never returns garbage.

## Use the AuthFile

AuthFiles let you bind passwords and keys to host filters (hostnames, subnets, wildcards):

```text
# Common password for neptune
password|neptune|C0p3rn1cu5

# Encrypted password for the DMZ subnet
PKCSOAEP256|*.dmz.example.org|<base64-ciphertext>

# Keys for a specific hostname family
keyfile|db*|/home/mysqldba/admin/id_ed25519
```

The path defaults to `~/.radssh_auth` and is set via `authfile=` in the config. See [Reference → AuthFile format](../reference/authfile-format.md).

On Portable Operating System Interface (POSIX) systems, keep it owner-only. An editor leaves a new file at `0644`, and RadSSH refuses to load an auth file that group or others can reach:

```bash
chmod 600 ~/.radssh_auth
```

## Audit the AuthFile

> **Warning:** `python -m radssh.authmgr <file>` prints every stored password in cleartext to the terminal. Only run it where nobody can read your screen, and clear your scrollback afterward.

With no arguments, the command prints its usage text only:

```bash
python -m radssh.authmgr
```

## What not to do

- Don't put plaintext passwords in `~/.radssh_config`—the file is world-readable by default on many systems.
- Don't use `hostkey.verify=accept_new` (a 1.x-era setting) to silently accept host keys. Use the OpenSSH `StrictHostKeyChecking` setting instead. See [Explanation → Host key verification](../explanation/host-key-verification.md).
