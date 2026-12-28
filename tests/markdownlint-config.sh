#!/bin/bash
# Requires the installed editor runtime and markdownlint-cli2.
set -euo pipefail

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
actual_home=$HOME
runtime=${RENORM_DATA:-$actual_home/.local/share/renormterm/runtime}
RT_MARKDOWNLINT=$(command -v markdownlint-cli2)
export RT_MARKDOWNLINT
command -v node >/dev/null || { echo "markdownlint-cli2 needs Node.js on PATH" >&2; exit 1; }
test -x "$RT_MARKDOWNLINT"
temp=
trap 'if [[ -n $temp ]]; then rm -rf -- "$temp"; fi' EXIT
if [[ $(uname -s) == Darwin ]]; then
    temp=$(mktemp -d /private/tmp/rt-markdownlint.XXXXXX)
else
    temp=$(mktemp -d /tmp/rt-markdownlint.XXXXXX)
fi
python3 -B - "$temp/plan.json" <<'PYTHON'
import json, os, sys
components = {"markdown": {"linter": True, "formatter": True}}
with open(sys.argv[1], "w") as out:
    json.dump(dict(schema=6, tools={"markdownlint-cli2": dict(available=True, command=os.environ["RT_MARKDOWNLINT"])},
                   commands={}, aliases={}, features={}, configured_features={}, reasons={},
                   components=components, configured_components=components), out)
PYTHON
for dir in home data state cache run; do mkdir -p "$temp/$dir"; done

run_nvim() {
    local project=$1 config=$2 script=$3
    shift 3
    env HOME="$temp/home" XDG_CONFIG_HOME="$config" XDG_DATA_HOME="$temp/data" \
        XDG_STATE_HOME="$temp/state" XDG_CACHE_HOME="$temp/cache" \
        XDG_RUNTIME_DIR="$temp/run" RENORM_ROOT="$repo" RENORM_DATA="$runtime" \
        RENORM_STATE="$temp/state" RENORM_PLAN="$temp/plan.json" \
        RENORM_CACHE="$temp/cache/renormterm" RENORM_PROJECT_ROOT="$project" \
        NVIM_APPNAME=renormterm/nvim PATH="$runtime/commands:$runtime/mason/bin:$PATH" \
        "$@" nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" \
        -c "lua local ok,e=pcall(dofile,'$script'); if not ok then io.stderr:write(e); vim.cmd.cquit() end" -c 'qa!' 2>&1
}

# Public globs/fix cannot make automatic diagnostics edit another file.
safety="$temp/safety"
mkdir -p "$safety/project" "$temp/config-safety/markdownlint-cli2"
printf '{"globs":["other.md"],"fix":true,"config":{"default":true,"MD009":true}}\n' \
    >"$temp/config-safety/markdownlint-cli2/markdownlint-cli2.jsonc"
printf '# Other\n\nother trailing spaces   \n' >"$safety/project/other.md"
printf '# Target\n\ntarget trailing spaces   \n' >"$safety/project/target.md"
other_before=$(cksum "$safety/project/other.md")
cat >"$safety/check.lua" <<'LUA'
local project = vim.env.RENORM_PROJECT_ROOT
vim.cmd("edit " .. project .. "/target.md")
local function linter() return package.loaded.lint and package.loaded.lint.linters["markdownlint-cli2"] end
vim.wait(4000, function()
  local l = linter()
  return l and l.cwd == project and vim.tbl_contains(l.args, "--no-globs")
end, 100)
local l = linter()
assert(l and l.cwd == project and vim.tbl_contains(l.args, "--no-globs"),
  "nvim-lint markdownlint args are missing --no-globs")
require("lint").try_lint()
local reported = false
vim.wait(4000, function()
  for _, item in ipairs(vim.diagnostic.get(0)) do
    if tostring(item.message):find("MD009", 1, true) then reported = true; return true end
  end
end, 100)
assert(reported, "automatic diagnostics did not report target MD009")
print("markdownlint diagnostic globs safety passed")
LUA
run_nvim "$safety/project" "$temp/config-safety" "$safety/check.lua" RT_PROJECT="$safety/project" >"$temp/safety.log" || { cat "$temp/safety.log"; exit 1; }
cat "$temp/safety.log"
[ "$(cksum "$safety/project/other.md")" = "$other_before" ]

# Diagnostics (stdin) and manual formatting (temporary copy) both use only the
# workspace-root config; opposite rules in docs/ are deliberately not applied.
run_nested() {
    local name=$1 root_config=$2 sub_config=$3 strict=$4
    local ws="$temp/$name" config="$temp/config-$name"
    mkdir -p "$ws/docs/deep" "$config"
    printf '%s\n' "$root_config" >"$ws/.markdownlint-cli2.jsonc"
    printf '%s\n' "$sub_config" >"$ws/docs/.markdownlint-cli2.jsonc"
    printf '# Title\n\nThis is a deliberately long line that exceeds twenty characters easily and keeps going   \n' \
        >"$ws/docs/deep/a.md"
    cat >"$ws/check.lua" <<'LUA'
local project = vim.env.RENORM_PROJECT_ROOT
vim.cmd("edit " .. project .. "/docs/deep/a.md")
local function linter() return package.loaded.lint and package.loaded.lint.linters["markdownlint-cli2"] end
vim.wait(4000, function() local l = linter(); return l and l.cwd == project end, 100)
local lint = require("lint")
lint.try_lint()
local function status()
  local md013, md009 = false, false
  for _, item in ipairs(vim.diagnostic.get(0)) do
    local text = tostring(item.message)
    md013 = md013 or text:find("MD013", 1, true) ~= nil
    md009 = md009 or text:find("MD009", 1, true) ~= nil
  end
  return md013, md009
end
if vim.env.RT_STRICT == "1" then
  vim.wait(4000, function() return status() end, 100)
else
  vim.wait(1500)
end
local md013, md009 = status()
assert(md013 == (vim.env.RT_STRICT == "1"), "diagnostics did not use workspace-root MD013: " .. tostring(md013))
assert(md009 == (vim.env.RT_STRICT == "1"), "diagnostics did not use workspace-root MD009: " .. tostring(md009))
local ok, err = require("conform").format({ async = false })
assert(ok, tostring(err))
local last = vim.api.nvim_buf_get_lines(0, -2, -1, false)[1]
local trailing = last:find("   $") ~= nil
assert(trailing == (vim.env.RT_STRICT ~= "1"), "manual formatting did not use workspace-root MD009: " .. tostring(trailing))
print("markdownlint workspace-root config passed: " .. vim.env.RT_CASE)
LUA
    run_nvim "$ws" "$config" "$ws/check.lua" RT_STRICT="$strict" RT_CASE="$name" >"$temp/$name.log" || { cat "$temp/$name.log"; exit 1; }
    cat "$temp/$name.log"
    rg -q "markdownlint workspace-root config passed: $name" "$temp/$name.log"
}
run_nested root_strict \
    '{"config":{"default":true,"MD013":{"line_length":20},"MD009":true}}' \
    '{"config":{"default":true,"MD013":false,"MD009":false}}' 1
run_nested root_off \
    '{"config":{"default":true,"MD013":false,"MD009":false}}' \
    '{"config":{"default":true,"MD013":{"line_length":20},"MD009":true}}' 0
printf 'markdownlint configuration tests passed\n'
