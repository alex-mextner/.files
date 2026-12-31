# .files
dotfiles (mac, webdev, frontend, iterm)

#### Fresh machine

```sh
git clone https://github.com/alex-mextner/.files ~/.files
~/.files/installer.sh --dry-run   # print what it would do, change nothing
~/.files/installer.sh             # macOS or Ubuntu: links, Homebrew and its formulae
```

`installer.sh` runs on macOS and on Ubuntu. On Ubuntu it ends by running the `ubuntu-tweak` engine (or prints how to
install it): apt packages, GNOME settings and services are the engine's, see [ubuntu/README.md](ubuntu/README.md).

#### Shell startup files

| File | Read by | Holds |
| --- | --- | --- |
| `.profile` | login sh/bash, the Ubuntu session, `.zprofile` | sh-compatible environment: PATH, brew shellenv, EDITOR, BUN_INSTALL, cargo |
| `.zprofile` | zsh login shells | sources `.profile`, zsh-syntax login env |
| `.zshrc` | every interactive zsh | history, options, keybindings, aliases, completion, prompt, zplug plugins |
| `~/.zshenv` | every zsh, also `ssh host cmd` | not in this repository: the engine links only the three files above |


#### LSPB native code tools (opt-in alpha)

The explicit `bin/lspb` adapter uses the verified [HyperIDE App alpha.3 native
LSPB contract](https://git.hyperide.ai/hyperide/hyperide-app/src/commit/4beb8524411e38ef68ccc8e77cc52e24c2587a09/hyper/hyper)
and retains an exact-version alpha.2 compatibility fallback.
It does not install or update a binary, replace existing tools, start the editor, or change
shell startup. The existing dotfiles PATH entry makes it available once this change is installed.

Configure the absolute path to a locally verified executable and the expected SHA-256 from
its trusted build record (not a checksum obtained from the same untrusted download):

```sh
export LSPB_HYPER_BIN="/absolute/path/to/verified/hyper"
export LSPB_HYPER_SHA256="<expected SHA-256 from the verified artifact>"
lspb doctor
lspb capabilities                # alpha.3: machine-readable supported operations
lspb check-syntax src/App.tsx    # alpha.3: syntax only, not type checking
lspb ast src/App.tsx             # ESTree JSON on stdout
lspb format-preview src/App.tsx  # prints only; does not modify the source
lspb serve                       # stdio TypeScript LSP; launch as a language-server process
```

Only the native JavaScript and TypeScript syntax worker and TSB language server in
`HyperIDE App 0.0.1-alpha.2` through `0.0.1-alpha.10` are supported. Alpha.3 and later dispatch
directly to `hyper lspb`; alpha.2 lacks `capabilities` and `check-syntax` and reports
an explicit unsupported-operation error. The wrapper is portable to Linux and macOS;
it **does not** establish a macOS native runtime build exists. An unconfigured machine
fails closed with a diagnostic. New versions must extend this tested contract explicitly.

The focused contract tests run without network access: `bash tests/lspb-pilot.test.sh`.
The CI workflow covers the shell adapter on Linux and macOS using an isolated runtime
fixture. Native parsing, semantic correctness, throughput and release gates belong in
HyperIDE App CI and are not covered by these shell tests.

#### Fancy Gallery

<br/>**PS1 version 1**:

<img width="492" alt="screen shot 2017-04-27 at 23 56 02" src="https://cloud.githubusercontent.com/assets/6201068/25504090/3bfb4c68-2ba5-11e7-923a-8ccb8fa18081.png">

<br/>**Start up random tips sometimes (~every 5th start)**

<img width="484" alt="screenshot 2019-02-18 at 16 24 22" src="https://user-images.githubusercontent.com/6201068/52954062-2a598200-339a-11e9-8dfc-5b5616503491.png">

<br/>**the fuck helper**

<img width="826" alt="screenshot 2019-02-18 at 13 09 54" src="https://user-images.githubusercontent.com/6201068/52954074-32192680-339a-11e9-8880-3a46b0e0cda5.png">

<br/>**git lol and git lola — log prettifiers**

<img width="616" alt="screenshot 2019-02-17 at 13 34 55" src="https://user-images.githubusercontent.com/6201068/52954132-642a8880-339a-11e9-8c6f-f99dadf0e461.png">

<br/>**git diff as diff-so-fancy** (by line + by word, best gui diffs like)

<img width="1140" alt="screenshot 2019-02-16 at 00 07 08" src="https://user-images.githubusercontent.com/6201068/52954167-7e646680-339a-11e9-943c-1abf3c569576.png">

<br/>**shell syntax highlighting**

![screenshot 2019-02-14 at 13 55 40](https://user-images.githubusercontent.com/6201068/52954210-a5bb3380-339a-11e9-82aa-84f8fb21c0f4.png)

<br/>**short alias proactive suggest** (force short aliases usage)

<img width="616" alt="screenshot 2019-01-29 at 12 23 34" src="https://user-images.githubusercontent.com/6201068/52954292-d733ff00-339a-11e9-9090-ee91fea98f3c.png">

<br/>**funny shit happens**

![telegram-cloud-file-2-255411053-180556--2134020241385532112](https://user-images.githubusercontent.com/6201068/52954434-3f82e080-339b-11e9-8fb9-eecb16314181.jpg)

<br/>**custom git smart suggest utils**

![telegram-cloud-file-2-257125856-16910-2002596048701755077](https://user-images.githubusercontent.com/6201068/52954455-490c4880-339b-11e9-8bb6-d9b46c00444a.jpg)

#### todo

- path `.files/bin`
- automate symlinks
- track all git init/clone directories for futher system reinstallation/upgrage
- try to use `.ondirc` ([example](https://github.com/tenorok/dotfiles/blob/master/bash_osx#L1-L11))
- add rare used git aliases tip, add rare used bin tip

#### Ubuntu (user level, no root)

```sh
git clone https://github.com/alex-mextner/.files ~/.files
~/.files/install-ubuntu.sh --plan   # what it would change
~/.files/install-ubuntu.sh          # link, merge, zplug, vim-plug, submodules, rig global config
rig apply commit                    # converge the machine to rig/config.yaml
```

It links `.zprofile .zshrc .vimrc .gitattributes .hyper.js .tmux`, adds one marked block each to the
machine's `~/.profile` and `~/.bashrc`, includes `.gitconfig.shared` from `~/.gitconfig`
and merges `rig/config.yaml` into `~/.config/rig/config.yaml`. Machine-specific files are merged,
never overwritten; running it twice changes nothing. A private submodule whose repository this machine cannot
read is reported as a `manual:` step (the script names the owner account) instead of failing.

Interactive `omp`, `claude`, `codex` and `opencode` start hosted in abduco under rig's crash supervisor: `rig/config.yaml`
declares `harness_wrappers`, and `harness-wrappers.sh` (sourced last by `.profile`, `.zprofile`, `.zshrc` and the blocks
the installer merges into `~/.profile` and `~/.bashrc`) puts `~/.local/share/rig/bin` before the real binaries, since rig
never edits `PATH`. Print mode, subcommands and `--help` pass straight through. `tests/harness-wrappers.test.sh` checks
the helper in bash, zsh and dash and the merged startup files as login and non-login interactive shells.
