# Moshi workspace

Use Moshi on iPhone to reach a dedicated Linux shell, keep work in tmux, and operate coding agents with separate workspace credentials. The pilot serves OpenSSH over Tailscale on TCP 2224. A device-specific SSH key controls terminal access. Moshi pairing and end-to-end encryption control agent notifications and the phone-native Chat View.

Scope and decisions are tracked in [issue #265](https://github.com/alex-mextner/.files/issues/265). See [Moshi documentation](https://getmoshi.app/docs), [Tailscale connections](https://getmoshi.app/docs/tailscale), and [Free vs Pro](https://getmoshi.app/docs/subscription).

## What works from the phone

| Feature | Workspace use |
| --- | --- |
| Terminal and tmux | Free SSH opens the workspace shell. Use `tmux new-session -A -s work` to create or reattach to a durable session after a network drop. Moshi Pro adds a session picker and automatic tmux reattachment. |
| Oh My Pi and Codex | The optional tools image supplies both native Linux clients. Run one agent per tmux window. With the encrypted hook daemon active, supported plans, questions, approvals, and transcript cards can appear in Moshi. Some controls require the agent's terminal. |
| Notifications | With the hook paired and encrypted, Moshi can deliver supported Inbox, push, and Live Activity events. Approvals, Apple Watch actions, and Chat View have plan or trial limits. |
| Mobile tools | The keyboard toolbar, hardware keyboard, and on-device dictation are available for terminal work. Host file browsing, Git diff viewing, and other gateway features depend on the app plan and compatible hook. The pilot disables automatic dev-server discovery and HTTP probing. |

Pricing and store requirements are maintained by Moshi and Apple. See [Pricing](https://getmoshi.app/pricing), the [App Store listing](https://apps.apple.com/app/id6757859949), [Chat View](https://getmoshi.app/docs/chat-view), [Oh My Pi support](https://getmoshi.app/docs/chat-view-omp), and [Codex support](https://getmoshi.app/docs/chat-view-codex).

## Access and isolation

Installing a phone key and hooks under the desktop account was rejected for this pilot. A stolen phone credential or compromised agent would inherit that account's files, sessions, and privileges. The container gives the phone a separate `moshi` account and named volumes. A dedicated virtual machine is the stronger boundary when the workspace will handle untrusted workloads or when sharing the host kernel is unacceptable.

- The ingress service publishes TCP 2224 on the configured host Tailscale address and permits the exact configured phone address. It forwards to a non-root OpenSSH server on an internal network. Login uses a public key for user `moshi`. The deployment uses SSH throughout, with no Mosh UDP ports.
- The workspace runs with a read-only container root, dropped Linux capabilities, privilege escalation disabled, and process, memory, and CPU limits. Only workspace data is persistent and writable. The desktop home, desktop tmux sockets, SSH agent, Docker socket, and host credentials have no mount into the workspace.
- SSH agent forwarding, passwords, root login, and remote forwarding are disabled. Local TCP forwarding has one allowed destination, the hook gateway at `127.0.0.1:24543` inside the workspace.
- Runtime HTTPS egress uses a dedicated proxy. It permits TLS connections to `api.getmoshi.app:443` initially. The operator can add an exact provider hostname as needed. The proxy blocks access to private destinations. Build downloads use a separate path from the running workspace.
- The daemon starts only after the workspace has an active encryption key. Background usage polling, host metrics, dev-server discovery, inline visuals, Git fetching, and self-updates are disabled in the managed hook configuration. Moshi's relay still receives routing metadata. See [End-to-end encryption](https://getmoshi.app/docs/e2ee).

## Prepare the host

Use an x86-64 Linux host with Python 3.12 or newer, curl, Docker Engine 28 or newer with isolated bridge gateways, and Docker Compose v2. The operator needs ordinary access to the Docker daemon. Run these commands from the repository root as that operator. Install Tailscale on the server and phone and connect them to the same tailnet. Record both Tailscale IPv4 addresses from the devices' own Tailscale views. These are local provisioning inputs. Keep them, and device keys, outside Git.

```sh
module=ubuntu/modules/moshi-workspace/install.py

python3 "$module" configure --server '<server-tailnet-ipv4>' --phone '<phone-tailnet-ipv4>'
python3 "$module" build
python3 "$module" plan
```

For the client image, add `--tools` to both `configure` and `build`. `configure --tools` selects that image for the workspace and keeps the selection across later configuration changes. The client downloads add about 468 MB before unpacking. A trusted SSH builder can be selected with `build --builder <ssh-alias>`. Verify its host key before using it. The operator machine stages at least 1.1 GB for the tools build. Set `MOSHI_BUILD_TMPDIR=/path/on/an/external-volume` to place those temporary files on a selected disk.

In Moshi, generate a dedicated Ed25519 key and export only its public half. Save the public key in a temporary local file or a local key-management directory outside the repository. Apply the public key and start the workspace.

```sh
python3 "$module" configure --server '<server-tailnet-ipv4>' --phone '<phone-tailnet-ipv4>' --public-key '<iphone-public-key-file>'
ubuntu-tweak apply --only moshi-workspace --commit
python3 "$module" check
python3 "$module" status
```

The module is disabled by default. Enable it in a machine profile only for an explicit rollout. On a new host, repeat the build and service setup using that host's local settings. Pairing still requires the operator to authorize the phone's exact tailnet address and public key and the phone user to verify the server fingerprint. Omit `--provider` to keep the current allowlist when updating local access. If you supply one or more `--provider` flags, supply the full intended list.

## Connect and enroll from iPhone

1. In Moshi choose **New Connection**, set the host to the server's Tailscale IPv4, port to **2224**, user to **moshi**, and transport to **SSH**. Select the dedicated private key saved in Moshi.
2. Get the workspace's Ed25519 SSH host fingerprint from the operator's `status` output and compare it to Moshi's recorded connection fingerprint before entering any token or account credential. Manual Moshi connections remember the first presented key, so this comparison matters. A changed fingerprint requires checking the cause and comparing the replacement through the same trusted channel. See [Moshi host key verification](https://getmoshi.app/docs/connections#host-key-verification).
3. Open a terminal and confirm the constrained shell works. Create or reattach to tmux with `tmux new-session -A -s work`. Reconnect once from the phone to check that the tmux session persists.
4. In Moshi's **Settings → Hooks**, get the pairing token. At the interactive workspace shell, run `moshi-enroll` and paste the token into its hidden prompt. An unenrolled workspace initially runs SSH alone. The enrollment command pairs the workspace and then enables encryption. At this point the host operator can run `python3 "$module" activate` to restart the workspace with the encrypted hook active.
5. Reconnect in Moshi over verified SSH so the phone can fetch the host's encryption key. Run an agent inside tmux after its authentication and project are ready. Confirm a harmless prompt completes and its event reaches the phone. Where a plan includes Chat View, enable **Show as Chat** under **Settings → Agents → Chat View** and open the agent view.

Upstream's interactive `moshi-hook set --first-run` has a separate encryption option. With it selected, it can mint an encryption key before first pairing. The stand-alone `moshi-hook e2ee enable` command in the pinned release requires a paired host, which is why `moshi-enroll` uses the pair-first sequence. The workspace stays in SSH-only mode if active encryption cannot be confirmed.

Enable Face ID for SSH key use and, if appropriate, for app resume. Keep credential sync and SSH agent forwarding off. Select an on-device dictation provider and hide notification previews on the lock screen if job names or summaries are sensitive. Review the scope before joining more devices to a Moshi license. See [Security and sync](https://getmoshi.app/docs/security-sync).

## Install clients, authenticate, and add work

1. **Clients.** Select and build the tools image as described above, then apply it through the module. `omp --version` and `codex --version` are local checks and need no provider account. Bun is bundled in the compiled Oh My Pi client. On the primary Ubuntu host, `codex sandbox -- /usr/bin/pwd` exited 1 because Bubblewrap could not create its nested namespace. The Codex binary is installed, but its standard sandboxed shell cannot run under that host’s current kernel and container restrictions. Use a separately isolated VM for that workflow. Oh My Pi has been version-checked. An authenticated provider request is a separate acceptance step.
2. **Provider access.** Authorize the exact provider API and sign-in hosts needed for the chosen workflow with `configure --provider <fully-qualified-host>`, repeated for each additional hostname, and apply the updated policy. Use `configure --clear-providers` to remove every optional provider and `configure --no-tools` to select the core image. Apply the changes. Use a separate workspace login or scoped credential inside the workspace. Leave desktop provider sessions, signing keys, Telegram credentials, and API tokens in their original environment. After hook installation, use Codex's `/hooks` to review hook trust. Codex's shared background server can misattribute tmux panes. See [Moshi troubleshooting](https://getmoshi.app/docs/troubleshooting).
3. **Projects.** Start with an empty workspace. Bring in a reviewed checkout of a project that belongs in this boundary and use scoped repository access if needed. The operator decides which Git or package domains to allow. Keep credentials and repositories that need the desktop account out of this pilot.
4. **Earlier access.** Once the new endpoint is verified, remove any obsolete Moshi or phone public key from the old privileged login, if one was previously installed. Remove obsolete host pairing in the app and replace any credential exposed through that access. Revoking workspace access leaves unrelated host SSH keys alone.

## Maintain, stop, or revoke

| Action | Operator command or check |
| --- | --- |
| Preview | `python3 "$module" plan` shows intended configuration. |
| Check and inspect | `python3 "$module" check` checks the applied module. `python3 "$module" status` reports the workspace state. A running stack alone does not prove that a phone has fetched the encryption key. |
| Resume after enrollment | `python3 "$module" activate` reloads the stack after encryption is confirmed. Reconnect from the phone to obtain the key. |
| Stop | `python3 "$module" stop` stops the service. Check status before relying on a stop or restart for access control. |
| Revoke a phone | Run `python3 "$module" revoke` to stop sessions and retire that generation’s home, SSH host key, authorization file and E2EE identity. Replacing an admitted phone key also creates a fresh generation. The old volumes remain offline for deliberate recovery of reviewed project files. Remove the old paired host on the vendor account and any separately issued agent credentials. A previously delivered message may have been read. Enroll the replacement phone against the new SSH fingerprint and E2EE identity. See [E2EE key management](https://getmoshi.app/docs/e2ee). |
| Update or roll back | Review changed release pins and build the desired revision. Preview and apply that revision. Check the SSH restriction, hook policy, and relay before using it for real work. Keep the previous image available for rollback and preserve workspace volumes when changing images. |

The [build manifest](images.py) pins the release SHA-256 for [moshi-hook 0.4.72](https://github.com/rjyo/homebrew-moshi/blob/main/Formula/moshi-hook.rb), [Oh My Pi 19.2.1](https://github.com/can1357/oh-my-pi/releases/tag/v19.2.1), and [Codex CLI 0.163.0](https://github.com/openai/codex/releases/tag/rust-v0.163.0). The [Dockerfile](Dockerfile) pins the Debian base digest and signed snapshot. The build verifies that release bytes match the pinned hashes. Those pins depend on upstream publishing and release integrity.

## Acceptance checks and limits

- Check that SSH is reachable from the approved phone and fails from another tailnet source. Verify the workspace host fingerprint, a successful tmux reattach, and rejection of an unauthorized key.
- Confirm the default proxy permits the Moshi API and rejects an unlisted destination. Confirm the shell has no desktop data, socket, or credentials, and that SSH local forwarding is limited to the hook gateway.
- Check `moshi-hook e2ee status --json` for `policy` set to `on`, a positive `epoch`, and a nonempty `kid`. On iPhone, reconnect through SSH and verify a fresh encrypted agent event and one action or Chat View message. Keep SSH-only access until this is confirmed for the device.
- The containers share the host kernel. Resource limits cover CPU, memory, and process count. Named volumes can still consume disk. The egress allowlist limits destinations but does not inspect the contents of encrypted traffic to allowed providers. Keep sensitive material outside this workspace unless the boundary and approved destinations are appropriate for it.
