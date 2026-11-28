"""Regression for the shared preview pane lifecycle in a real workspace."""

import base64
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from renorm_deps import write_pdf


def preview_shortcuts(manager, project, source, keys, resize, wait):
    def preview_panes():
        return [pane for pane in manager.panes(project) or [] if manager.is_preview(pane)]

    def preview():
        panes = preview_panes()
        return panes[0] if len(panes) == 1 else None

    def client_focused(pane):
        result = manager.zellij("--session", project, "action", "list-clients")
        return not result.returncode and re.search(rf"\bterminal_{pane['id']}\b", result.stdout)

    def editor_focused():
        return any(manager.is_editor(pane) and client_focused(pane) for pane in manager.panes(project) or [])

    def preview_focused():
        pane = preview()
        if pane and client_focused(pane):
            return pane

    def open_file(path):
        wait("The editor opened the preview", lambda:
             manager.editor(project, f"execute('IdePreview {path.relative_to(source)}')") is not None)

    def focus_editor():
        keys(b"\x12lh")
        wait("Layout returns to the editor", editor_focused)

    def pane_geometry(pane):
        return tuple(pane[field] for field in ("pane_x", "pane_y", "pane_columns", "pane_rows"))

    with TemporaryDirectory(prefix="preview-", dir=source) as folder:
        image = Path(folder) / "image.png"
        image.write_bytes(base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP438AAAAQBAYDFKhhdAAAAAElFTkSuQmCC"
        ))
        pdf = image.with_name("document.pdf")
        write_pdf(pdf)
        resize(30, 128)
        wait("Editor has room for a side-by-side preview",
             lambda: int(manager.editor(project, "&columns") or 0) >= 105)
        wait("The preview command is registered", lambda: manager.editor(project, "exists(':IdePreview')") == "2")
        open_file(image)
        original = wait("Image preview opened", preview_focused)
        assert not original["is_fullscreen"]
        focus_editor()
        open_file(image)
        refocused = wait("Repeated image open focused the preview", preview_focused)
        assert refocused["id"] == original["id"] and not refocused["is_fullscreen"]
        keys(b"\x12lZ")
        wait("Layout put the image preview in fullscreen", lambda: (p := preview_focused()) and p["is_fullscreen"])
        open_file(image)
        fullscreen = preview()
        assert fullscreen["id"] == original["id"] and fullscreen["is_fullscreen"], fullscreen
        focus_editor()
        open_file(image)
        wait("Reopening from the fullscreen editor refocuses the same fullscreen preview",
             lambda: (p := preview_focused()) and p["id"] == original["id"] and p["is_fullscreen"])
        keys(b"\x12lZ")
        wait("Layout restored the image split", lambda: (p := preview()) and not p["is_fullscreen"])
        focus_editor()

        open_file(pdf)
        replacement = wait("PDF replaced the image preview",
                           lambda: (p := preview_focused()) and p["id"] != original["id"] and p)
        assert pane_geometry(replacement) == pane_geometry(original)
        focus_editor()
        open_file(pdf)
        refocused = wait("Repeated PDF open focused the preview", preview_focused)
        assert refocused["id"] == replacement["id"] and not refocused["is_fullscreen"]
        keys(b"q")
        wait("PDF q closed the preview and restored the editor", lambda: not preview_panes() and editor_focused())

        open_file(image)
        wait("Image preview reopened", preview_focused)
        keys(b"\x1b")
        wait("Image Esc closed the preview and restored the editor", lambda: not preview_panes() and editor_focused())
        open_file(image)
        wait("Image preview can open after Esc", preview_focused)
        keys(b"\x12pp")
        keys(b"\x12bn")
        keys(b"\x12bp")
        wait("Preview and tab shortcuts leave the preview focused", preview_focused)
        tree_count = """luaeval("#Snacks.picker.get({source='explorer'})")"""
        count = manager.editor(project, tree_count)
        assert count is not None
        keys(b"\x12e")
        wait("The file tree shortcut returns to Neovim from a preview",
             lambda: editor_focused() and manager.editor(project, tree_count) not in (count, None))
        keys(b"\x12e")
        wait("The file tree shortcut restores its previous visibility", lambda: manager.editor(project, tree_count) == count)
        open_file(image)
        wait("The preview can regain focus after a workspace shortcut", preview_focused)
        keys(b"\x12bx")
        wait("Tabs closes the preview and restores the editor", lambda: not preview_panes() and editor_focused())
        resize(28, 100)
        wait("Editor restored its original width", lambda: manager.editor(project, "&columns") == "100")
        open_file(image)
        narrow = wait("Narrow preview opened without hiding the editor", preview_focused)
        assert narrow["pane_columns"] == 100 and not narrow["is_fullscreen"]
        keys(b"\x12lk")
        wait("Layout focuses the editor above the preview", editor_focused)
        open_file(image)
        assert wait("Narrow preview was focused again", preview_focused)["id"] == narrow["id"]
        keys(b"q")
        wait("Closing the narrow preview restores the editor", lambda: not preview_panes() and editor_focused())
    print("Preview pane reuse, focus, fullscreen and close checks passed.", flush=True)
