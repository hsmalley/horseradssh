Frequently Asked Questions
==========================

<!-- Questions are numbered continuously across sections; readers cross-reference them. -->
<!-- markdownlint-disable-file MD029 -->

RadSSH project
--------------

1. What is RadSSH?

   RadSSH is a Python package that works with the Paramiko SSH package to implement a parallel shell-like environment for clusters of remote hosts using the SSH protocol.

2. How do I install RadSSH?

   The preferred installation method is **pip**. If you have internet connectivity, **pip** should find everything it needs on pypi.python.org.

3. What version(s) of Python does RadSSH work with?

   RadSSH runs on Python 3.10 and 3.11. Python 2 support was dropped with release 1.3.0; release 1.1.2 is the last version that supports Python 2. The plugin loader imports the `imp` module, which the standard library removed in Python 3.12, so plugins do not load on 3.12 or later. Paramiko 2.7 through 3.x is supported; Paramiko 4 and 5 removed `paramiko.DSSKey` and `paramiko.__version_info__`, both of which RadSSH calls. See `docs/how-to/install.md` for the version matrix and `docs/audit.md` for the plan to widen this window.

4. Does RadSSH work on Windows systems?

   Starting with release 1.1.2, RadSSH runs on Windows. The **colorama** module adapts the console formatting to Windows console output, and the conditional dependency on **pyreadline** provides the command-line input and editing features already available on Linux and macOS consoles.

5. What remote hosts can RadSSH connect to?

   In addition to Linux, Macintosh, and Solaris hosts, RadSSH has also been confirmed to some Linux based appliances, as well as Cisco IOS switches. Cisco switch connections, and possibly other hosts, may need to explicitly change some configuration settings, such as **force_tty** and **try_auth_none**.

RadSSH shell
------------

6. Can I use wildcard or hostname expansion, instead of listing each host individually?

   Not directly. You can use Bash to do some degree of expansion, either using braces (`192.168.100.{1..50}`, or `webfarm_{001..025}`), or you can provide a filename that is a text file with hosts (or IP addresses) listed one entry per line. More elaborate expansion and translation schemes can be implemented by custom plugin `lookup()` functions.

7. How do I change my configuration settings?
   All RadSSH configuration settings can be set either from the command line, or from a saved configuration settings file (`~/.radssh_config`). On the command line, use the form **--keyword=value**; in the configuration file, use **keyword=value**. To see the default configuration settings, you can run `python -m radssh.config`.

8. Do I need to create a .radssh_config settings file?

   It is not mandatory to have a `~/.radssh_config` file. Any settings that could be set in a config file can also be specified on the command line, via `--keyword=value` parameters. If you consistently use the same settings on the command line, it may be more convenient to save them in a config file.

9. Can I change the username that RadSSH uses for login?

   By default, the local `$USER` environment variable is used. This can be overridden by setting `username` in the configuration file `~/.radssh_config`. Or on the command line with `--username=newname`.

   Starting with version 1.1, RadSSH applies user settings from the ssh_config file (`~/.ssh/config`).

10. Why doesn't **exit** work?

It probably is working, it does not behave the way you expect it to.

The exit command line is actually being run on all the remote hosts. With no additional arguments, it produces no output and provides a status code of zero, indicating success. RadSSH issues the command like any other, and reports the output (zero bytes) to the console, and reports the summary of errors (none).

Try running `exit 1` or `exit $RANDOM` to see RadSSH reporting non-zero status codes.

If you actually want to exit the RadSSH session, use `*exit` or Ctrl-D.

11. I need to run some commands with **sudo**, and it isn't working.

If you need to enter your own password to invoke sudo, you are currently out of luck. RadSSH is not currently able to handle interactive prompting. See if the sudo configuration option NOPASSWD is available.

Most sudo configurations also, by default, require a TTY, which is also not established for RadSSH connections. Running commands with **sudo** under RadSSH requires both NOPASSWD and !requiretty.

12. I keep getting "Unable to verify host key" messages, and can't connect to hosts. Why is this?

By default, RadSSH will not interact with hosts that are not already known and trusted. SSH command line clients use `~/.ssh/known_hosts` to keep a record of hosts with verified and trusted keys. If RadSSH refuses to communicate with a host, make sure that you can connect with your normal ssh client. Automatic acceptance of new keys is available through the OpenSSH `StrictHostKeyChecking` setting in `~/.ssh/config`, which sacrifices some security for some convenience. See `docs/how-to/secure-credentials.md`.

13. Plugins are failing to load.

Plugins are used to add functionality to the RadSSH shell, but the core functionality is not dependent on any plugins. Failing to load plugins is treated as a warning, not an outright error. If you, the user, are not dependent on the functionality of any of the failed plugins, you can safely ignore the warning(s).

Most plugin load failures arise from not having a needed Python module for the plugin. The core plugins for RadSSH should only need modules from the Python Standard Library, but supplemental and third-party plugins are free to rely on other modules, which may or may not be available.

To see details on which plugins are failing to load, and the specific load errors, run `python -m radssh.plugins list`. (That command itself fails on Python 3.12 or later, because the plugin loader imports the removed `imp` module.) You can install the needed modules that the plugin depends on, or if you have no use for the functionality of the plugin, you can add the plugin name to the `disable_plugins` list.

User authentication
-------------------

14. Can I use SSH keys to authenticate instead of passwords?

Yes. RadSSH tries `~/.ssh/id_rsa`, `~/.ssh/id_dsa`, `~/.ssh/id_ecdsa`, and `~/.ssh/id_ed25519` by default, or filenames set with IdentityFile in the standard SSH configuration file (`~/.ssh/config`), as of RadSSH version 1.1. In addition, keys available via connection to ssh-agent will be tried.

You can also configure RadSSH to use keyfiles from other locations, through use of an AuthFile, which enables you to specify key files and passwords used for authentication.

15. Can I set a saved password in ~/.radssh_config?

No. It is a bad idea to have a settings file contain sensitive information, like a password in plain text. If you want to save passwords in a file, you should probably look into setting up an AuthFile.

16. Can I set a saved password in an AuthFile?

Yes. In addition, you should probably use the radssh.pkcs utility to save the password(s) in encrypted form rather than plain text.
