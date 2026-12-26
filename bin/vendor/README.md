# Vendored Unicode library

RenormTerm ships the pure-Python Unicode implementation and data below as
application files under `bin/vendor/`. It is imported from the application
directory and requires no download, package installation, compiler or system
library at build or run time.

| Library | Version | Unicode data | License | Upstream artifact (SHA-256) |
| --- | --- | --- | --- | --- |
| [wcwidth](https://pypi.org/project/wcwidth/0.9.6/) | 0.9.6 | 18.0.0 (grapheme segmentation and generated character width tables) | MIT, see `wcwidth/LICENSE` | `wcwidth-0.9.6-py3-none-any.whl`: `a1e564ff7fc57c735e8d798048c2be7ccad6f6e8caa5e2e44979ec56b98aa85c` |

The wcwidth package is copied unchanged from the 0.9.6 pure-Python wheel
(`wcwidth/`); the optional C extension is not distributed or loaded.
`renorm_display.py` uses the library's grapheme segmentation (`iter_graphemes`)
and grapheme-aware width calculation (`width`) through the existing display
interface.

The generated Unicode data is derived from the Unicode Character Database and
used under the [Unicode License V3](UNICODE-LICENSE.txt). The upstream copyright
and permission notices are retained in `wcwidth/LICENSE` and summarized in the
repository's `THIRD_PARTY_NOTICES.md`.
