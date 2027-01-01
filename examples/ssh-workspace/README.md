# Chat, review and Merge over SSH

Run these commands from your local Mundane checkout. You need Python 3.11+,
the system SSH client and a tool-capable model endpoint. The remote computer
needs Python 3.11+, Git, a writable temporary directory outside the project
and a trusted Git project. Mundane supplies the worker on each connection.

## Check SSH access

Use an existing SSH alias or add a block like this to your local
`~/.ssh/config`. Replace the host, user, port and key path with your own.
On Windows, `~` is your user profile directory.

```sshconfig
Host dev-server
    HostName dev.example.org
    User alex
    Port 22
    IdentityFile ~/.ssh/id_ed25519
```

If the alias already lives in `~/.ssh/dev-server.conf` and you normally use
`ssh -F`, add an [Include](https://man.openbsd.org/ssh_config.5#Include)
line to `~/.ssh/config` before any `Host` or `Match` blocks. Use the actual
filename. Mundane uses the default OpenSSH configuration. Its `--config`
option selects a Mundane TOML file.

```sshconfig
Include ~/.ssh/dev-server.conf
```

Run `ssh dev-server` once. Verify any new host key fingerprint with the
host administrator before accepting it, then exit the remote shell. If
your key needs a passphrase, load it into your local SSH agent. Mundane
uses [OpenSSH batch mode](https://man.openbsd.org/ssh_config.5#BatchMode),
so both checks below must work without a prompt. Substitute `python` if
that is the Python 3.11+ command on the host. For commit review, also
check that `ssh -T -o BatchMode=yes dev-server git --attr-source=HEAD --version`
prints the Git version without an unknown option error.

```sh
ssh -T -o BatchMode=yes dev-server python3 --version
ssh -T -o BatchMode=yes dev-server git --version
```

## Start a read-only chat

Copy [config.toml](config.toml) to a fresh file named `remote.toml` beside
the checkout directory. Set your model endpoint and ID, SSH alias and
absolute remote repository path. The sample's `127.0.0.1` refers to the
computer running Mundane. For a Windows host, try
`workspace = "C:/Projects/my-app"` and `python = "python"` if that is the
command you verified above. If `python` is too old, try `py -3 --version`
on the host and set `python = "py -3"` if it selects Python 3.11 or later.
Check the grant paths in the TOML before connecting. The first command
needs no model. It reports the worker version, root counts, write policy
and availability of Git tools.

```sh
python -m mundane doctor --worker --config ../remote.toml
python -m mundane chat --worker --config ../remote.toml
```

Check the host and path in the startup message. Try this request.

> What files have uncommitted changes? Use `git_status` and summarize the working tree.

Type `/exit` to finish. At the unsaved chat prompt, type `save` to keep
the conversation locally or `discard` to leave without saving.

Both commands load only the selected local TOML file. With `--worker`,
`"."` grants reads under the remote workspace. Omitting `--worker` from chat
would run locally and interpret the sample's `"."` beside the TOML.

To try an edit, set `writable_dirs = ["src"]` if the project has a `src`
directory. Restart chat, request a small change and review the diff on
your local terminal. Type `yes` to save it remotely or press Enter to decline.

## Review two remote commits

Choose a base and head that differ. For a feature branch checked out on
the remote host, compare `main` to `HEAD`. You can replace both names with
commit IDs from the remote repository. Choose a fresh report filename
because your local shell creates or replaces the file.

```sh
python -m mundane review main HEAD --worker --config ../remote.toml > ../remote-review.md
```

Progress stays in the terminal. Review uses committed changes and
ignores edits you made in chat until you commit them.

## Analyze a merge or transfer changes

Start with branches available in the remote repository. To open the plan in
the local browser, add this section to the same `../remote.toml` file.

```toml
[browser]
merge = true
```

Run both commands locally. The worker runs Git on the remote host.

```sh
python -m mundane merge --worker --config ../remote.toml --branches main HEAD
python -m mundane.browser --worker --config ../remote.toml
```

Choose **Merge** and open the plan under **Saved plans**. For a merge
already in progress use `--active` instead of `--branches main HEAD`.
For a [transfer](../../docs/merge.md), choose **New plan** → **Transfer changes**.
Paste a diff or specify files in the remote workspace. Saving requires
write access and your approval for each file.

See [where operations run](../../docs/configuration.md#where-ssh-operations-run)
and [how to recover after a disconnect](../../docs/configuration.md#ssh-connection-recovery).
