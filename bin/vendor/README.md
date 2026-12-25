# Vendored Unicode libraries

RenormTerm ships the pure-Python Unicode segmentation and width implementations
below as application files under `bin/vendor/`. They are imported from the
application directory and require no download, package installation, compiler or
system library at build or run time.

| Library | Version | Unicode data | License | Upstream artifact (SHA-256) |
| --- | --- | --- | --- | --- |
| [uniseg](https://pypi.org/project/uniseg/0.10.1/) | 0.10.1 | 16.0.0 (`unidata_version`; UAX #29, UAX #14, UAX #44, UTS #51) | MIT, see `uniseg/LICENSE` | `uniseg-0.10.1.tar.gz`: `5224267916fc01132cb2f7bf60882402dde72ab52c6977184827e4d9d6676de6` |
| [wcwidth](https://pypi.org/project/wcwidth/0.9.6/) | 0.9.6 | 18.0.0 (generated Unicode character width tables) | MIT, see `wcwidth/LICENSE` | `wcwidth-0.9.6-py3-none-any.whl`: `a1e564ff7fc57c735e8d798048c2be7ccad6f6e8caa5e2e44979ec56b98aa85c` |

The uniseg source files and LICENSE are copied unchanged from the 0.10.1 source
distribution (`src/uniseg/*.py`). Documentation and packaging metadata are not
included. The wcwidth package is copied unchanged from the 0.9.6 pure-Python
wheel (`wcwidth/`); the optional C extension is not distributed or loaded.

Both libraries embed their generated Unicode data in their Python source. The
data is derived from the Unicode Character Database and is used under the
[Unicode License V3](UNICODE-LICENSE.txt). Upstream copyright and permission
notices are retained in each library's `LICENSE` file and summarized in the
repository's `THIRD_PARTY_NOTICES.md`. Only RenormTerm's `renorm_display.py`
adapts the libraries' grapheme clusters and character widths to the existing
display interface.
