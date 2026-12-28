# Third-party notices

RenormTerm's own code and documentation are under the [MIT License](LICENSE).
Third-party code, generated data, and binaries retain their respective terms.

## Distributed with this repository

The Zellij popup is the repository's bundled executable. When redistributing
it, include the [popup notices](config/zellij/popup/THIRD_PARTY_NOTICES.txt)
and the [Rust standard-library copyright report](config/zellij/popup/RUST-COPYRIGHT-library.html)
with the binary. The notices include applicable license and attribution texts,
and identify where to obtain the corresponding MPL-covered source. Keep these
materials with release archives that contain the popup.

The source review covered the visible Git history, including the original
Neovim and Zellij configuration and the introduction of the popup. The review
found no attributable copied passages in the comparisons against LazyVim,
its starter, kickstart.nvim, and Zellij examples. The Neovim configuration
uses lazy.nvim's public setup API. The popup uses `zellij-tile`, which is
compiled into the WASM and credited in its notices.

## Vendored Unicode library

Terminal Unicode grapheme segmentation and display widths are provided by the
pure-Python `wcwidth` library vendored with its embedded data under
`bin/vendor/`, with the fixed upstream artifact and license recorded in
[the vendor notices](bin/vendor/README.md). Its files ship in release archives;
nothing is downloaded or installed at build or run time.

| Library | Version | Unicode data | Main upstream terms and source |
| --- | --- | --- | --- |
| wcwidth | 0.9.6 | 18.0.0 | MIT, copyright (c) 2014 Jeff Quast; includes the Markus Kuhn permissive notice. [Pure-Python wheel](https://pypi.org/project/wcwidth/0.9.6/) |

Its license file is retained beside the source. The Unicode data tables are
derived from the Unicode Character Database and distributed under the
[Unicode License V3](bin/vendor/UNICODE-LICENSE.txt), copyright © 1991-2026
Unicode, Inc., with the full notice in the vendor directory.

## Upstream release downloads

The installer obtains these versioned artifacts directly from their upstreams
or unpacks a matching archive supplied by the user. The repository includes
the URLs and SHA-256 checksums. The installer preserves the release notices
listed in [the tool manifest](deps/tools.json) alongside the installed tool.
The table identifies the main project terms. A release can contain additional
components under their own terms.

| Tool | Pinned version | Main upstream terms and source |
| --- | --- | --- |
| Zellij | 0.46.1 | MIT. [License](https://github.com/zellij-org/zellij/blob/v0.46.1/LICENSE.md) |
| TermPDF | 0.6.0 | MIT. [License](https://github.com/NiJingzhe/TermPDF/blob/v0.6.0/LICENSE) |
| PDFium, from TermPDF | chromium/7789 | BSD-style with additional terms for included components. [Exact binary notices](deps/termpdf-PDFIUM-NOTICES.txt) · [Source release](https://github.com/bblanchon/pdfium-binaries/releases/tag/chromium/7789) |
| Typst | 0.15.1 | Apache-2.0 with additional notices. [Source release](https://github.com/typst/typst/tree/v0.15.1) |
| Pandoc | 3.14 | GPL-2.0-or-later with upstream exceptions. [Exact binary notices](deps/pandoc-NOTICES.txt) · [Source release](https://github.com/jgm/pandoc/tree/3.14) |
| Tree-sitter CLI | 0.27.3 | MIT. [License](https://github.com/tree-sitter/tree-sitter/blob/v0.27.3/LICENSE) |
| Neovim | 0.13.0 | Apache-2.0 and Vim-licensed portions. [License](https://github.com/neovim/neovim/blob/v0.13.0/LICENSE.txt) |
| lazygit | 0.68.0 | MIT. [Source release](https://github.com/jesseduffield/lazygit/tree/v0.68.0) |
| GitHub CLI | 2.107.0 | MIT. [Release](https://github.com/cli/cli/releases/tag/v2.107.0) |
| ripgrep | 16.0.0 | Unlicense OR MIT. [License statement](https://github.com/BurntSushi/ripgrep/blob/16.0.0/COPYING) |
| fd | 10.5.2 | MIT OR Apache-2.0. [Source release](https://github.com/sharkdp/fd/tree/v10.5.2) |

Both pinned TermPDF archives contain the same PDFium libraries as the
corresponding chromium/7789 archives. The installer adds their accompanying
PDFium notices to the installation. The pinned Zellij, Tree-sitter CLI
and Pandoc archives contain only an executable; Pandoc's copyright and
GPL notices are added from the source release. Neovim's archives include the
netrw license in the runtime tree, while the top-level Neovim license is in
the source release. Before mirroring or repackaging any upstream binary, check its
complete release-specific obligations and obtain any missing materials.

## Neovim plugins, parsers, and language tools

The installer fetches the plugins from their upstream repositories at the
commits in the [core lock](config/nvim/lazy-lock.json) and the
[first-launch lock](config/nvim/starter/lazy-lock.json). The license entries
below come from those commits. `bufferline.nvim` and `nvim-lint` load as
separately fetched GPL v3 plugins. RenormTerm's plugin specifications and
configuration use their interfaces. The source review found no copied
passages from either locked plugin, and the repository ships neither plugin.
A downstream package that includes them must assess the GPL source and notice
obligations for that distribution.

| Terms | Plugins at their locked commits |
| --- | --- |
| MIT | `blink.cmp`, `blink.lib`, `conform.nvim`, `gitsigns.nvim`, `mini.pairs`, `nvim-web-devicons`, `render-markdown.nvim`, `venv-selector.nvim` |
| Apache-2.0 | `lazy.nvim`, `mason.nvim`, `nvim-lspconfig`, `nvim-treesitter`, `snacks.nvim`, `which-key.nvim` |
| GPL v3 | `bufferline.nvim`, `nvim-lint` |

Tree-sitter grammars are fetched and compiled at installation. The locked
`nvim-treesitter` revision selects the grammar revisions. RenormTerm requests
Bash, C, C++, Diff, JSON, Lua, Markdown, Markdown inline, Python, TOML, and
Typst. The upstream license files at these grammar revisions use MIT.
[Locked parser registry](https://github.com/nvim-treesitter/nvim-treesitter/blob/8ba77e79d8d734ac2184bfee0aaff397d3eb7f49/lua/nvim-treesitter/parsers.lua)

Mason acquires the selected versions from [mason.txt](deps/mason.txt) and
[mason-optional.txt](deps/mason-optional.txt) on the user's machine.
The table records inspected versions. Packages marked `@latest` may resolve
to different versions on a fresh installation. The
npm and release sources below were identified from their
installation receipts. The terms describe the named upstream tool.

| Tool | Version | Main upstream terms and source |
| --- | --- | --- |
| bash-language-server | 5.8.1 | MIT. [npm package metadata](https://registry.npmjs.org/bash-language-server/5.8.1) |
| clangd | 23.1.0 | Apache-2.0 with LLVM exceptions, with additional terms in `LICENSE.TXT`. [Release](https://github.com/clangd/clangd/releases/tag/23.1.0) |
| json-lsp | 4.10.0 | MIT. [vscode-langservers-extracted npm package metadata](https://registry.npmjs.org/vscode-langservers-extracted/4.10.0) |
| lua-language-server | 3.19.4 | MIT. [License](https://github.com/LuaLS/lua-language-server/blob/3.19.4/LICENSE) |
| markdownlint-cli2 | 0.24.2 | MIT. [npm package metadata](https://registry.npmjs.org/markdownlint-cli2/0.24.2) |
| marksman | 2026-02-08 | MIT. [License](https://github.com/artempyanykh/marksman/blob/2026-02-08/LICENSE) |
| pyright | 1.1.414 | MIT. [npm package metadata](https://registry.npmjs.org/pyright/1.1.414) |
| ruff | 0.17.7 | MIT. [Source release](https://github.com/astral-sh/ruff/tree/0.17.7) |
| shfmt | 3.15.0 | BSD-3-Clause. [License](https://github.com/mvdan/sh/blob/v3.15.0/LICENSE) |
| stylua | 2.7.0 | MPL-2.0. [License](https://github.com/JohnnyMorganz/StyLua/blob/v2.7.0/LICENSE.md) |
| taplo | 0.10.0 | MIT. [License](https://github.com/tamasfe/taplo/blob/0.10.0/LICENSE) |
| tinymist | 0.15.14 | Apache-2.0. [License](https://github.com/Myriad-Dreamin/tinymist/blob/v0.15.14/LICENSE) |
| tex-fmt | 0.5.8 | MIT. [Release](https://github.com/WGUNDERWOOD/tex-fmt/releases/tag/v0.5.8) |
| texlab | 5.26.0 | GPL v3. [License](https://github.com/latex-lsp/texlab/blob/v5.26.0/LICENSE) · [Cargo manifest](https://raw.githubusercontent.com/latex-lsp/texlab/v5.26.0/Cargo.toml) |

## System packages

APT and Homebrew install separate packages. The OS release, repositories, and
local tool selection determine the installed version. See
[apt.txt](deps/apt.txt) and the actual Ubuntu package's
`/usr/share/doc/<package>/copyright` for its full terms. The main licenses for
Git, Neovim, ripgrep, fd, lazygit, GitHub CLI, curl, and tmux are GPL-2.0-only,
Apache-2.0 with Vim terms, Unlicense OR MIT, MIT OR Apache-2.0, MIT, MIT, curl,
and ISC respectively. [Ubuntu package catalog](https://packages.ubuntu.com/)
The remaining package families include timg (GPL v2), Node.js (MIT plus
third-party terms), npm (Artistic-2.0 plus additional terms), Ubuntu build tools
(package-specific terms including GPL), GLib utilities (LGPL-2.1-or-later),
systemd utilities (primarily LGPL-2.1-or-later, with file-level exceptions), and
ChkTeX on Ubuntu or an existing MacTeX installation (GPL-2.0-or-later).
The macOS installer can use Homebrew's
[tmux formula](https://formulae.brew.sh/formula/tmux). Python and platform tools
are provided by the user's system. RenormTerm builds its own native macOS helper
locally with Swift. Unicode display data is bundled with the application and
does not use a system package.
