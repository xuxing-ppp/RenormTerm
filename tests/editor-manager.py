"""Run the Manager action in the transfer fixture's isolated HOME."""

from functools import partial
import os
from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import renorm_app as app
import renorm_manager_ui
import renorm_settings_ui


def main(choice):
    # The fixture has no deployment. Use the existing read-only runtime and
    # Neovim, and replace only terminal input/display with headless commands.
    assert app.HOME == Path.cwd() and (app.HOME / "transfer.lua").is_file()
    app.nvim_env = partial(app.nvim_env, Path(os.environ["RENORM_DATA"]))
    app.startup_validation = lambda *_: None
    app.tool_command = lambda name: shutil.which(name)
    popen = subprocess.Popen

    def headless(args, **kwargs):
        if args[0] == shutil.which("nvim"):
            cmds = ["-c", "luafile transfer.lua"]
            if choice != "file":
                cmds.extend(args[-2:])
                args = args[:-2]
                cmds.extend(["-c", """lua if not vim.wait(8000, function()
                    return vim.fn.filereadable(vim.env.RENORM_RESTORE_RESULT)==1
                    end, 30) then vim.cmd.cquit() end"""])
            cmds.extend(["-c", "qa!"])
            args = [args[0], "--headless", "-n", *cmds, *args[1:]]
        return popen(args, **kwargs)

    ui = renorm_manager_ui.ManagerUI(app)
    ui._prompt = Mock()
    ui._prompt.choose.return_value = choice
    if choice == "file":
        action = {"action": "personal"}
    else:
        action = next(row["payload"] for row in ui._maintenance_entries()
                      if row.get("id") == "action:restore-personal")
    with patch.object(renorm_settings_ui, "curses"), patch.object(subprocess, "Popen", headless):
        ui._run_action(action)
    if ui._prompt.confirm.called:
        raise AssertionError(ui._prompt.confirm.call_args)
    print(ui.notice)


if __name__ == "__main__":
    main(sys.argv[1])
