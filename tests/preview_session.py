"""Regression for the shared preview pane lifecycle in a real workspace."""

import base64
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import time
from tempfile import TemporaryDirectory
import zipfile

from renorm_deps import write_pdf


PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP438AAAAQBAYDFKhhdAAAAAElFTkSuQmCC"
)


def write_xlsx(path):
    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
</Types>"""
    relationships = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""
    workbook = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
<sheets><sheet name="Main" sheetId="1" r:id="rId1"/></sheets>
</workbook>"""
    workbook_relationships = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
</Relationships>"""
    sheet = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<sheetData>
<row r="1"><c r="A1" t="inlineStr"><is><t>Name</t></is></c><c r="B1" t="inlineStr"><is><t>Value</t></is></c></row>
<row r="2"><c r="A2" t="inlineStr"><is><t>Alpha</t></is></c><c r="B2"><v>42</v></c></row>
</sheetData>
</worksheet>"""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", relationships)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_relationships)
        archive.writestr("xl/worksheets/sheet1.xml", sheet)


def pdf_text(path):
    """Extract settled PDF text; an in-progress export may still be unreadable."""
    assert shutil.which("pdftotext"), "pdftotext (Poppler) is required for Typst PDF content checks"
    try:
        result = subprocess.run(["pdftotext", str(path), "-"], capture_output=True, text=True,
                                timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout if result.returncode == 0 else ""


def preview_shortcuts(manager, project, source, keys, resize, wait, attach_second=None):
    def preview_panes():
        return [pane for pane in manager.panes(project) or []
                if manager.is_preview(pane) and not pane["exited"]
                and not pane.get("is_suppressed")]

    def all_preview_panes():
        return [pane for pane in manager.panes(project) or []
                if manager.is_preview(pane) and not pane["exited"]
                and not pane.get("is_suppressed")]

    def preview_records():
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
        return next((pane for pane in preview_panes() if not pane["exited"] and client_focused(pane)), None)

    def geometry(pane):
        return tuple(pane.get(key) for key in ("pane_x", "pane_y", "pane_columns", "pane_rows"))

    def preview_resource(pane):
        return Path(pane["terminal_command"].rsplit(" ", 1)[-1])

    def close_viewer(pane):
        manager.zellij("--session", project, "action", "write-chars",
                       "--pane-id", f"terminal_{pane['id']}", "q")

    def pin(pane):
        expression = ("luaeval(\"(function() local deadline=vim.uv.now()+2000 "
                      "while vim.uv.now()<deadline do "
                      f"if require('renorm.preview').pin('terminal_{pane['id']}') then return 1 end "
                      "vim.wait(50) end return 0 end)()\")")
        assert manager.editor(project, expression) == "1", "preview did not become pinnable"
        wait("Preview pinned", lambda: next(
            (item for item in preview_panes() if item["id"] == pane["id"]), {}
        ).get("title", "").endswith(" ⚑"))


    def editor_pane():
        return next((pane for pane in manager.panes(project) or [] if manager.is_editor(pane)), {})

    def open_file(path):
        wait("The editor opened the preview", lambda:
             manager.editor(project, f"execute('IdePreview {path.relative_to(source)}')") is not None)

    def focus_editor():
        keys(b"\x12lh")
        wait("Layout returns to the editor", editor_focused)

    def dismiss_blocking_prompt():
        # Nvim's ttyfast startup DSR query times out in the test's raw PTY
        # (E1568) and leaves a hit-enter prompt, which suspends resize
        # handling. Real terminals answer the query; clear it before
        # asserting dimensions.
        if manager.editor(project, "mode(1)") in ("r", "rm", "r?"):
            keys(b"\x1b")
            wait("Editor input prompt dismissed",
                 lambda: manager.editor(project, "mode(1)") not in ("r", "rm", "r?"))

    def tiled_panes():
        return [pane for pane in manager.panes(project) or []
                if not pane.get("is_plugin") and not pane.get("is_floating")
                and not pane.get("is_suppressed") and not pane.get("exited")]

    def even_columns():
        panes = sorted(tiled_panes(), key=lambda pane: pane.get("pane_x", 0))
        if not panes:
            return False
        return (len({pane.get("pane_y") for pane in panes}) == 1
                and len({pane.get("pane_rows") for pane in panes}) == 1
                and max(pane.get("pane_columns", 0) for pane in panes)
                - min(pane.get("pane_columns", 0) for pane in panes) <= 1
                and len({pane.get("pane_x") for pane in panes}) == len(panes))

    def even_rows():
        panes = sorted(tiled_panes(), key=lambda pane: pane.get("pane_y", 0))
        if not panes:
            return False
        return (len({pane.get("pane_x") for pane in panes}) == 1
                and len({pane.get("pane_columns") for pane in panes}) == 1
                and max(pane.get("pane_rows", 0) for pane in panes)
                - min(pane.get("pane_rows", 0) for pane in panes) <= 1
                and len({pane.get("pane_y") for pane in panes}) == len(panes))

    def even_layout():
        return even_columns() or even_rows()

    with TemporaryDirectory(prefix="preview-", dir=source) as folder:
        image = Path(folder) / "image.png"
        image.write_bytes(PIXEL_PNG)
        pdf = image.with_name("document.pdf")
        write_pdf(pdf)
        original_columns = manager.editor(project, "&columns")
        resize(30, 128)
        wait("Editor has room for a side-by-side preview",
             lambda: int(manager.editor(project, "&columns") or 0) >= 105)
        wait("The preview command is registered", lambda: manager.editor(project, "exists(':IdePreview')") == "2")
        open_file(image)
        original = wait("Image preview opened", preview_focused)
        pin(original)
        assert not original["is_fullscreen"]
        focus_flag = "luaeval('vim.g.renorm_editor_focused and 1 or 0')"
        wait("Neovim dims its internal highlight when the preview is focused",
             lambda: manager.editor(project, focus_flag) == "0")
        focus_editor()
        wait("Neovim restores its inner highlight on focus",
             lambda: manager.editor(project, focus_flag) == "1")
        open_file(image)
        refocused = wait("Repeated image open focused the preview", preview_focused)
        assert refocused["id"] == original["id"] and not refocused["is_fullscreen"]
        zoom_geometry = geometry(editor_pane())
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
        assert geometry(editor_pane()) == zoom_geometry, "pure zoom changed the editor layout"
        focus_editor()

        image_region = geometry(original)
        open_file(pdf)
        document = wait("PDF opened beside the image",
                        lambda: (p := preview_focused()) and p["id"] != original["id"] and p)
        assert manager.editor(project, "1") == "1"
        def inside(pane, region):
            x, y, columns, rows = geometry(pane)
            rx, ry, rcolumns, rrows = region
            return (x >= rx and y >= ry
                    and x + columns <= rx + rcolumns and y + rows <= ry + rrows)
        assert inside(document, image_region), (image_region, geometry(document))
        assert any(item["id"] == original["id"] for item in preview_panes()), (
            "the pinned target disappeared when a sibling opened")
        pin(document)
        assert len(preview_panes()) == 2
        document_region = geometry(document)
        markdown = image.with_name("reading.md")
        markdown.write_text("# Preview fixture\n\nBefore save\n")
        open_file(markdown)
        reading = wait("Markdown opened in its own pane",
                       lambda: (p := preview_focused()) and "reading.md" in p["title"] and p)
        assert inside(reading, document_region), (document_region, geometry(reading))
        pin(reading)
        assert len(preview_panes()) == 3
        assert manager.editor(project, f"bufnr('{markdown}')") == "-1"
        editor_id = editor_pane()["id"]
        pin_geometry = {item["id"]: geometry(item) for item in tiled_panes()}
        pin_expression = (
            "(require('renorm.preview').pin("
            + json.dumps(f"terminal_{reading['id']}") + ") and 1 or 0)")
        assert manager.editor(project, "luaeval(" + json.dumps(pin_expression) + ")") == "1"
        wait("Preview unpinned without changing layout", lambda:
             not next(item for item in all_preview_panes()
                      if item["id"] == reading["id"])["title"].endswith(" ⚑"))
        assert {item["id"]: geometry(item) for item in tiled_panes()} == pin_geometry, \
            "unpinning applied a global layout"
        assert manager.editor(project, "luaeval(" + json.dumps(pin_expression) + ")") == "1"
        wait("Preview repinned", lambda:
             next(item for item in all_preview_panes()
                  if item["id"] == reading["id"])["title"].endswith(" ⚑"))
        assert {item["id"]: geometry(item) for item in tiled_panes()} == pin_geometry, \
            "pinning applied a global layout"
        zoom_region = geometry(reading)
        keys(b"\x12lZ")
        wait("First zoom enters outer fullscreen", lambda:
             (p := preview_focused()) and p["is_fullscreen"])
        keys(b"\x12ln")
        time.sleep(.4)
        assert (p := preview_focused()) and p["is_fullscreen"], \
            "Hide/Show Editor left Pane Zoom"
        assert not editor_pane().get("is_suppressed"), \
            "Hide/Show Editor changed the hidden state during Pane Zoom"
        keys(b"\x12lZ")
        wait("Zoom restores the visible layout", lambda:
             all(not item.get("is_fullscreen") for item in tiled_panes()))
        assert geometry(reading) == zoom_region, "pure zoom changed the preview layout"
        keys(b"\x12ln")
        wait("Editor hidden with multiple pinned previews",
             lambda: editor_pane().get("is_suppressed"))
        hidden_geometry = {item["id"]: geometry(item) for item in preview_panes()}
        keys(b"\x12lZ")
        wait("Zoom works from Editor Hidden", lambda:
             (p := preview_focused()) and p["is_fullscreen"])
        assert editor_pane().get("is_suppressed"), "zoom restored a hidden editor"
        keys(b"\x12lZ")
        wait("Hidden zoom returns to the hidden layout", lambda:
             all(not item.get("is_fullscreen") for item in preview_panes()))
        assert editor_pane().get("is_suppressed"), "leaving zoom changed Editor Hidden"
        assert {item["id"]: geometry(item) for item in preview_panes()} == hidden_geometry, \
            "hidden zoom round-trip changed the layout"
        keys(b"\x12ln")
        wait("First editor restore after hidden zoom applies even columns", lambda:
             editor_focused() and even_columns() and len(tiled_panes()) == 4
             and editor_pane().get("id") == editor_id)
        for cycle in (1, 2):
            keys(b"\x12ln")
            wait(f"Editor hidden with multiple pinned previews ({cycle})",
                 lambda: editor_pane().get("is_suppressed") and even_columns()
                 and len(tiled_panes()) == 3)
            keys(b"\x12ln")
            wait(f"Editor restored in even columns with multiple pinned previews ({cycle})", lambda:
                 editor_focused() and even_columns() and len(tiled_panes()) == 4
                 and editor_pane().get("id") == editor_id)

        def markdown_screen():
            return manager.zellij("--session", project, "action", "dump-screen",
                                  "--pane-id", f"terminal_{reading['id']}").stdout

        wait("Markdown content is rendered", lambda: "Before save" in markdown_screen())
        markdown.write_text("# Preview fixture\n\nAfter save\n")
        wait("Markdown refreshes when the source is saved", lambda: "After save" in markdown_screen())
        typst = image.with_name("watch.typ")
        typst.write_text("= Typst fixture\n")
        lsp_disabled = manager.editor(
            project, "luaeval(" + json.dumps(
                "require('renorm.features').language('typst', 'lsp') and 0 or 1") + ")") == "1"

        def tinymist_clients():
            value = manager.editor(
                project, "luaeval(" + json.dumps(
                    "#vim.lsp.get_clients({name='tinymist'})") + ")")
            return int(value or 0)

        if lsp_disabled:
            assert tinymist_clients() == 0
        open_file(typst)
        wait("Typst opened beside the other previews",
             lambda: (p := preview_focused()) and "watch.typ" in p["title"] and p)
        assert len(preview_panes()) == 4
        if lsp_disabled:
            wait("Live preview acquired Tinymist without the Typst LSP component",
                 lambda: tinymist_clients() >= 1)
        else:
            wait("Live preview uses the editor Tinymist client",
                 lambda: tinymist_clients() >= 1)
        time.sleep(.3)
        keys(b"q")
        wait("Typst closed independently", lambda: len(preview_panes()) == 3)
        if lsp_disabled:
            wait("Live preview released the preview-only Tinymist client",
                 lambda: tinymist_clients() == 0)
        else:
            wait("Closing the last live preview released Tinymist with no Typst buffer",
                 lambda: tinymist_clients() == 0)
        open_file(pdf)
        wait("Repeated PDF focuses the exact pane", lambda: (p := preview_focused()) and p["id"] == document["id"])
        time.sleep(.3)
        keys(b"q")
        wait("PDF closes independently", lambda: len(preview_panes()) == 2)
        open_file(markdown)
        wait("Repeated Markdown focuses the exact pane", lambda: (p := preview_focused()) and p["id"] == reading["id"])
        time.sleep(.3)
        keys(b"q")
        wait("Markdown closes independently", lambda: len(preview_panes()) == 1)

        open_file(image)
        wait("Image remains available after the other panes close", preview_focused)
        editor_pane_before = editor_pane()
        editor = editor_pane_before["id"]
        live = image.with_name("live.txt")
        live.write_text("on disk\n")
        assert manager.editor(project, f"execute('edit {live}')") is not None
        assert manager.editor(project, "setline(1, 'unsaved preview regression')") == "0"
        keys(b"\x12ln")
        wait("Hide Neovim while a preview remains", lambda: editor_pane().get("is_suppressed"))
        keys(b"\x12ln")
        wait("Restore the same editor in the tiled layout", lambda: editor_focused()
             and not editor_pane().get("is_floating") and editor_pane().get("id") == editor
             and even_layout())
        # Adaptive layout may resize the editor pane; the responsive sidebar
        # recreates its window on that resize. Test the Esc restore against the
        # settled layout.
        layout = manager.editor(project, "string(winlayout())")
        keys(b"\x12ln")
        wait("Editor hidden again", lambda: editor_pane().get("is_suppressed"))
        keys(b"\x1b")
        wait("Image Esc restored the hidden editor", lambda:
             not preview_records() and editor_focused()
             and editor_pane().get("id") == editor and even_columns())
        assert manager.editor(project, "getline(1)") == "unsaved preview regression"
        assert manager.editor(project, "&modified") == "1"
        assert manager.editor(project, "string(winlayout())") == layout
        assert manager.editor(project, "execute('edit!')") is not None
        keys(b"\x12ln")
        assert not editor_pane().get("is_suppressed")
        open_file(image)
        image_mode = wait("Image preview can open after Esc", preview_focused)

        keys(b"\x12lZ")
        wait("Zoom enters outer fullscreen", lambda: (p := preview_focused()) and p["is_fullscreen"])
        keys(b"\x12ln")
        time.sleep(.4)
        assert (p := preview_focused()) and p["is_fullscreen"], \
            "Hide/Show Editor left Pane Zoom"
        assert not editor_pane().get("is_suppressed"), \
            "Hide/Show Editor changed the hidden state during Pane Zoom"
        keys(b"\x12lZ")
        wait("Second zoom returns to the normal layout", lambda:
             all(not item.get("is_fullscreen") for item in preview_panes())
             and even_columns() and editor_pane().get("id") == editor)

        keys(b"\x12ln")
        wait("Editor hidden before single-pane zoom", lambda: editor_pane().get("is_suppressed"))
        keys(b"\x12lZ")
        time.sleep(.4)
        assert editor_pane().get("is_suppressed"), "single-pane zoom changed Editor Hidden"
        assert all(not item.get("is_fullscreen") for item in preview_panes()), \
            "single visible content pane entered Pane Zoom"
        keys(b"\x12ln")
        wait("Editor restored after single-pane zoom no-op", lambda:
             editor_focused() and even_columns() and editor_pane().get("id") == editor)

        open_file(image)
        wait("Preview focused before shortcut regression", preview_focused)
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
        wait("The file tree shortcut restores its previous visibility",
             lambda: manager.editor(project, tree_count) == count)
        open_file(image)
        wait("The preview can regain focus after a workspace shortcut", preview_focused)
        keys(b"\x12bc")
        wait("Tabs closes the preview and restores the editor", lambda: not preview_records() and editor_focused())
        dismiss_blocking_prompt()
        resize(28, 100)
        wait("Editor restored its original width",
             lambda: manager.editor(project, "&columns") == original_columns)
        open_file(image)
        narrow = wait("Narrow preview opened without hiding the editor", preview_focused)
        assert narrow["pane_columns"] < 100 and not narrow["is_fullscreen"]
        assert not editor_pane().get("is_suppressed")
        keys(b"\x12lh")
        wait("Layout focuses the editor beside the preview", editor_focused)
        open_file(image)
        assert wait("Narrow preview was focused again", preview_focused)["id"] == narrow["id"]
        time.sleep(.3)
        keys(b"q")
        wait("Closing the narrow preview restores the editor", lambda: not preview_records() and editor_focused())
        dismiss_blocking_prompt()
        resize(34, 140)
        same_name = [Path(folder) / directory / "shared.typ" for directory in ("one", "two")]
        for index, path in enumerate(same_name):
            path.parent.mkdir()
            path.write_text(f"= Document {index}\n")
        open_file(same_name[0])
        first_watch = wait("The first same-name Typst preview opens", preview_focused)
        pin(first_watch)
        open_file(same_name[1])
        second_watch = wait("The second same-name Typst preview opens",
                            lambda: (p := preview_focused()) and p["id"] != first_watch["id"] and p)
        first_pdf, second_pdf = (Path(p["terminal_command"].rsplit(" ", 2)[-2])
                                 for p in (first_watch, second_watch))
        assert first_pdf != second_pdf
        # Rendering is complete when the PDF text matches each source, rather
        # than relying on a byte-stability sleep.
        wait("Both same-name Typst documents rendered their own content",
             lambda: "Document 0" in pdf_text(first_pdf) and "Document 1" in pdf_text(second_pdf))
        wait("Save only the first same-name Typst source", lambda: manager.editor(
            project, f"execute('edit {same_name[0]}')") is not None)
        assert manager.editor(project, "setline(1, '= Updated first Typst source')") == "0"
        assert manager.editor(project, "execute('write')") is not None
        wait("The first same-name preview rendered its update",
             lambda: "Updated first Typst source" in pdf_text(first_pdf))
        assert "Document 1" in pdf_text(second_pdf), pdf_text(second_pdf)
        assert "Updated first Typst source" not in pdf_text(second_pdf)
        keys(b"q")
        wait("The second preview closes without removing the first PDF",
             lambda: len(preview_panes()) == 1 and first_pdf.is_file())
        open_file(same_name[0])
        wait("The remaining Typst preview is focused", lambda: client_focused(first_watch))
        keys(b"q")
        wait("Both same-name preview resources are cleaned",
             lambda: not preview_panes() and not first_pdf.parent.exists() and not second_pdf.parent.exists())

        # Tinymist must resolve a real import. Saving only the imported file
        # has to rebuild the main document's preview.
        chapter = Path(folder) / "preview-chapter.typ"
        main = Path(folder) / "preview-main.typ"
        chapter.write_text("Initial imported chapter\n")
        main.write_text('#include "preview-chapter.typ"\n')
        open_file(main)
        imported_watch = wait("The imported Typst document preview opened", preview_focused)
        imported_pdf = Path(imported_watch["terminal_command"].rsplit(" ", 2)[-2])
        wait("The imported Typst content rendered", lambda: "Initial imported chapter" in pdf_text(imported_pdf))
        wait("Edit the imported Typst chapter", lambda: manager.editor(
            project, f"execute('edit {chapter}')") is not None)
        assert manager.editor(project, "setline(1, 'Updated imported chapter')") == "0"
        assert manager.editor(project, "execute('write')") is not None
        wait("Saving the import refreshed the main Typst preview",
             lambda: "Updated imported chapter" in pdf_text(imported_pdf))
        keys(b"q")
        wait("The imported Typst preview closed",
             lambda: not preview_panes() and not imported_pdf.parent.exists())

        if attach_second:
            resize(32, 140)
            second = attach_second()
            wait("Two preview clients are attached", lambda: manager.client_count(project) == 2)
            open_file(image)
            image_pane = wait("A client focused the image", preview_focused)
            editor = editor_pane()
            wait("The other client keeps editor focus", lambda: client_focused(editor))
            second.disconnect()
            wait("The second client detached", lambda: manager.client_count(project) == 1)
            open_file(image)
            wait("The remaining client can focus the image", lambda: client_focused(image_pane))
            keys(b"q")
            wait("The image closes after detaching the other client", lambda: not preview_panes())

        pandoc = manager.editor(project, "exepath('pandoc')")
        typst = manager.editor(project, "exepath('typst')")
        if not pandoc or not typst:
            print("Document conversion checks skipped: Pandoc or Typst is unavailable.", flush=True)
        else:
            document = Path(folder) / "conversion.md"
            document.write_text("# Converted title\n\nBody text.\n\n| A | B |\n| --- | --- |\n| 1 | 2 |\n\n"
                                f"![pixel](pixel.png)\n")
            (Path(folder) / "pixel.png").write_bytes(PIXEL_PNG)
            docx, pptx, xlsx = (Path(folder) / name for name in ("report.docx", "slides.pptx", "data.xlsx"))
            subprocess.run([pandoc, "conversion.md", "-o", "report.docx"], check=True, cwd=folder)
            subprocess.run([pandoc, "conversion.md", "-o", "slides.pptx"], check=True, cwd=folder)
            write_xlsx(xlsx)
            digest = hashlib.sha256(docx.read_bytes()).hexdigest()

            def matching(part):
                return [pane for pane in preview_panes() if part in (pane.get("terminal_command") or "")]

            def converted(part):
                return next(iter(matching(part)), None)

            def close_pane(pane):
                manager.zellij("--session", project, "action", "write-chars",
                               "--pane-id", f"terminal_{pane['id']}", "q")
                wait(f"Preview {pane['id']} closed", lambda: pane["id"] not in
                     {current["id"] for current in preview_panes()})

            def resource(pane):
                return Path(pane["terminal_command"].rsplit(" ", 1)[-1])

            def screen(pane):
                return manager.zellij("--session", project, "action", "dump-screen",
                                      "--pane-id", f"terminal_{pane['id']}").stdout

            open_file(docx)
            docx_pdf = wait("DOCX defaulted to a PDF preview", lambda: converted("preview.pdf"))
            pin(docx_pdf)
            assert (resource(docx_pdf) / "converted.typ").is_file()
            assert list((resource(docx_pdf) / "media").glob("*")), "DOCX media was not extracted"
            open_file(docx)
            assert wait("Repeated DOCX PDF focuses the same pane", lambda: (p := preview_focused()) and p["id"] == docx_pdf["id"])
            keys(b"\x12pm")
            docx_markdown = wait("DOCX Markdown opened from the focused PDF preview",
                                 lambda: converted("converted.md"))
            pin(docx_markdown)
            assert (resource(docx_markdown) / "converted.md").is_file()
            assert (resource(docx_markdown) / "media").is_dir()
            assert len(preview_panes()) >= 2
            wait("DOCX Markdown shows converted content", lambda: "Converted title" in screen(docx_markdown)
                 and "Body text" in screen(docx_markdown))
            assert hashlib.sha256(docx.read_bytes()).hexdigest() == digest
            markdown_count = len(matching("converted.md"))
            keys(b"\x12pm")
            wait("Repeated Markdown preview focuses the same pane", lambda: client_focused(docx_markdown))
            assert len(matching("converted.md")) == markdown_count

            # Preview shortcuts reach a hidden editor without restoring it.
            keys(b"\x12ln")
            wait("The editor hides while document previews remain", lambda: editor_pane().get("is_suppressed"))
            keys(b"\x12pp")
            wait("PDF preview focuses while the editor is hidden", lambda: client_focused(docx_pdf))
            assert editor_pane().get("is_suppressed")
            keys(b"\x12pm")
            wait("Markdown preview focuses while the editor is hidden", lambda: client_focused(docx_markdown))
            assert editor_pane().get("is_suppressed")
            keys(b"\x12ln")
            wait("The editor restores after preview shortcuts", editor_focused)
            keys(b"\x12ln")
            wait("The editor hides before Preview Settings", lambda: editor_pane().get("is_suppressed"))
            keys(b"\x12ps")
            wait("Preview Settings restores the hidden editor", editor_focused)
            wait("Preview Settings opens its picker",
                 lambda: manager.editor(project, "&filetype") == "snacks_picker_input")
            manager.editor(project, "execute('close')")
            wait("Preview Settings closes", lambda: manager.editor(project, "&filetype") != "snacks_picker_input")

            open_file(pptx)
            wait("PPTX defaulted to a second PDF preview", lambda: len(matching("preview.pdf")) == 2)
            pptx_pane = matching("preview.pdf")[-1]
            assert (resource(pptx_pane) / "preview.pdf").is_file()
            pin(pptx_pane)

            open_file(xlsx)
            wait("XLSX defaulted to a second Markdown preview", lambda: len(matching("converted.md")) == 2)
            xlsx_pane = matching("converted.md")[-1]
            wait("XLSX Markdown focused", lambda: client_focused(xlsx_pane))
            keys(b"\x12lZ")
            wait("XLSX Markdown entered fullscreen for table inspection",
                 lambda: (pane := matching("converted.md")[-1]) and pane.get("is_fullscreen"))
            wait("XLSX Markdown shows its table", lambda: "Alpha" in screen(xlsx_pane) and "Name" in screen(xlsx_pane))
            keys(b"\x12lZ")
            wait("XLSX Markdown left fullscreen",
                 lambda: all(not item.get("is_fullscreen") for item in preview_panes()))
            for pane in (pptx_pane, xlsx_pane):
                close_pane(pane)
            wait("The earlier document previews close", lambda: len(preview_panes()) == 2)

            typst_source = Path(folder) / "typeset.typ"
            typst_source.write_text("= Typst title\n\nBody text.\n")

            def type_pane(fragment):
                return next((pane for pane in preview_panes()
                             if pane.get("title", "").startswith(f"Preview · {typst_source.name}")
                             and fragment in (pane.get("terminal_command") or "")), None)

            open_file(typst_source)
            typst_native = wait("Typst native PDF preview opened", lambda: type_pane("preview.pdf"))
            wait("Typst native PDF preview focused", lambda: client_focused(typst_native))
            pin(typst_native)

            keys(b"\x12pm")
            typst_markdown = wait("Typst Markdown preview opened from the native PDF",
                                  lambda: type_pane("converted.md"))
            wait("Typst Markdown preview focused", lambda: client_focused(typst_markdown))
            assert (resource(typst_markdown) / "converted.md").is_file()
            assert typst_native["id"] != typst_markdown["id"]
            keys(b"\x12lZ")
            wait("Typst Markdown entered fullscreen for content inspection",
                 lambda: (pane := type_pane("converted.md")) and pane.get("is_fullscreen"))
            wait("Typst Markdown shows converted content", lambda: "Typst title" in screen(typst_markdown)
                 and "Body text" in screen(typst_markdown))
            keys(b"\x12lZ")
            wait("Typst Markdown left fullscreen",
                 lambda: all(not item.get("is_fullscreen") for item in preview_panes()))
            pin(typst_markdown)
            for pane in (docx_pdf, docx_markdown):
                close_pane(pane)

            def static_pane():
                return next((pane for pane in preview_panes()
                             if pane.get("title", "").startswith(f"Preview · {typst_source.name}")
                             and " _view pdf " in (pane.get("terminal_command") or "")), None)

            manager.editor(project, f"execute('IdePdfPreview {typst_source.relative_to(source)}')")
            typst_static = wait("Typst static PDF preview opened", static_pane)
            wait("Typst static PDF preview focused", lambda: client_focused(typst_static))
            # The nested split layout can leave the replacement slot narrow. A
            # fullscreen round-trip gives the reader room without changing the
            # tiled layout contract.
            keys(b"\x12lZ")
            wait("Typst static preview entered fullscreen", lambda: (p := static_pane())
                 and p.get("is_fullscreen"))
            wait("Typst static reader started", lambda: "NORMAL" in manager.zellij(
                "--session", project, "action", "dump-screen",
                "--pane-id", f"terminal_{typst_static['id']}").stdout)
            keys(b"\x12lZ")
            wait("Typst static preview returned to the tiled layout", lambda: (p := static_pane())
                 and not p.get("is_fullscreen"))
            assert typst_static["id"] != typst_native["id"]
            assert resource(typst_static) != resource(typst_native)
            static_pdf = resource(typst_static) / "preview.pdf"
            assert static_pdf.is_file()
            wait("Edit the static Typst source", lambda: manager.editor(
                project, f"execute('edit {typst_source.relative_to(source)}')") is not None)
            assert manager.editor(project, "setline(1, '= Updated static title')") == "0"
            assert manager.editor(project, "execute('write')") is not None
            wait("Static Typst preview recompiled after save",
                 lambda: "Updated static title" in pdf_text(static_pdf))
            typst_resources = [resource(typst_native), resource(typst_static), resource(typst_markdown)]
            keys(b"q")
            wait("Typst static PDF closes independently",
                 lambda: static_pane() is None and type_pane("converted.md"))
            keys(b"q")
            wait("Typst Markdown closes independently",
                 lambda: type_pane("converted.md") is None and type_pane("preview.pdf"))
            keys(b"q")
            wait("Typst native PDF closes independently", lambda: type_pane("preview.pdf") is None)
            wait("Typst preview resources were removed",
                 lambda: not any(path.exists() for path in typst_resources))

            bad = Path(folder) / "broken.docx"
            bad.write_text("not a docx")
            before = len(preview_panes())
            manager.editor(project, f"execute('IdePreview {bad.relative_to(source)}')")
            wait("A failed conversion reports its error without blocking the editor",
                 lambda: "broken.docx" in (manager.editor(project, "execute('messages')") or ""))
            assert len(preview_panes()) == before, "a failed conversion opened a pane"

            for pane in (docx_pdf, docx_markdown):
                close_pane(pane)
            wait("All converted preview panes were removed", lambda: not preview_panes())
            for label, path in (("DOCX PDF", resource(docx_pdf)), ("DOCX Markdown", resource(docx_markdown)),
                                ("PPTX PDF", resource(pptx_pane)), ("XLSX Markdown", resource(xlsx_pane))):
                wait(f"{label} preview resources were removed ({path})", lambda path=path: not path.exists())
            wait("The editor is focused after document previews close", editor_focused)

        # The temporary preview files must not leave tabs in the calling scenario.
        cleanup = """(function(prefix)
          for _, buf in ipairs(vim.fn.getbufinfo({ buflisted = 1 })) do
            if vim.startswith(buf.name, prefix) then vim.cmd.bdelete(buf.bufnr) end
          end
          return 1
        end)(_A)"""
        assert manager.editor(project, "luaeval(" + json.dumps(cleanup) + "," + json.dumps(folder + "/") + ")") == "1"

        def lua(expression):
            return manager.editor(project, "luaeval(" + json.dumps(expression) + ")")

        def open_temp(path):
            expression = (
                "(function() local p=" + json.dumps(str(path))
                + "; require('renorm.files').open_file(p, function() vim.cmd.edit(p) end); "
                "local b=vim.fn.bufnr(p); return require('renorm.file_tabs').temporary(b) and 1 or 0 end)()"
            )
            wait("Temporary source tab opened", lambda: lua(expression) == "1")

        def is_temporary(path):
            return lua("require('renorm.file_tabs').temporary(vim.fn.bufnr("
                       + json.dumps(str(path)) + ")) and 1 or 0") == "1"

        promo = Path(folder) / "promote-source.md"
        promo.write_text("# Promote\n")
        open_temp(promo)
        open_file(promo)
        wait("Existing preview source was promoted", lambda: not is_temporary(promo))
        keys(b"q")
        wait("Promoted preview closed", lambda: not preview_panes())

        notes = Path(folder) / "unrelated-notes.txt"
        notes.write_text("notes\n")
        open_temp(notes)
        open_file(image)
        wait("Unrelated preview opened", preview_focused)
        assert is_temporary(notes), "an unrelated preview changed the temporary file tab"
        keys(b"q")
        wait("Unrelated preview closed", lambda: not preview_panes())
        assert is_temporary(notes)

        failed = Path(folder) / "failed-preview.md"
        failed.write_text("# Failed\n")
        open_temp(failed)
        original_open = lua("(function() local ws=require('renorm.workspace'); "
                            "vim.g.__renorm_preview_open=ws.open; "
                            "ws.open=function() return nil end; return 1 end)()")
        assert original_open == "1"
        manager.editor(project, f"execute('IdePreview {failed.relative_to(source)}')")
        time.sleep(0.5)
        assert is_temporary(failed), "a failed preview promoted the temporary source tab"
        assert lua("(function() local ws=require('renorm.workspace'); "
                   "ws.open=vim.g.__renorm_preview_open; vim.g.__renorm_preview_open=nil; return 1 end)()") == "1"


        open_file(image)
        replaced = wait("Unpinned image preview opened", preview_focused)
        in_place_geometry = {key: replaced[key] for key in ("pane_x", "pane_y", "pane_columns", "pane_rows")}
        replaced_resource = preview_resource(replaced)

        def preview_started(pane):
            expression = (
                "(function() local path=require('renorm.preview').source_for_pane("
                + json.dumps(f"terminal_{pane['id']}") + "); "
                "if not path then return 0 end; "
                "for _,item in ipairs(require('renorm.preview').snapshot()) do "
                "if item.path==path then return 1 end end; return 0 end)()"
            )
            return lua(expression) == "1"

        wait("Unpinned image predecessor ready for replacement",
             lambda: (replaced_resource / "ready").exists() and preview_started(replaced))

        def replacement_committed(old, geometry):
            new = preview_focused()
            if not new or new["id"] == old["id"]:
                return None
            if any(item["id"] == old["id"] for item in manager.panes(project) or []):
                return None
            if {key: new[key] for key in geometry} != geometry:
                return None
            return new

        # A viewer that exits before readiness must preserve the predecessor.
        broken = Path(folder) / "broken.png"
        broken.write_bytes(b"not an image")
        open_file(broken)
        wait("Failed replacement preserved its predecessor", lambda:
             [pane["id"] for pane in preview_records()] == [replaced["id"]]
             and replaced_resource.exists()
             and preview_focused()["id"] == replaced["id"])
        assert not replaced.get("is_suppressed") and not replaced["exited"]

        open_file(pdf)
        in_place = wait("Unpinned preview replaced in the predecessor region",
                        lambda: replacement_committed(replaced, in_place_geometry))
        wait("Predecessor owned resources were released",
             lambda: not replaced_resource.exists())
        wait("Replacement viewer is ready", lambda: "NORMAL" in manager.zellij(
            "--session", project, "action", "dump-screen",
            "--pane-id", f"terminal_{in_place['id']}").stdout)
        keys(b"q")
        wait("In-place preview closed", lambda: not preview_records())

        # Closing the replacement must not restore its predecessor.
        for first, second in ((pdf, markdown), (markdown, pdf)):
            open_file(first)
            original_pane = wait("Replacement regression first preview opened",
                                 lambda: preview_focused())
            original_geometry = {key: original_pane[key]
                                 for key in ("pane_x", "pane_y", "pane_columns", "pane_rows")}
            original_resource = preview_resource(original_pane)
            wait("Replacement regression first preview ready",
                 lambda: (original_resource / "ready").exists() and preview_started(original_pane))
            open_file(second)
            replacement_pane = wait(
                "Replacement regression second preview took the predecessor region",
                lambda: replacement_committed(original_pane, original_geometry))
            wait("Replaced predecessor owned resources were released",
                 lambda: not original_resource.exists())
            time.sleep(0.8)
            close_viewer(replacement_pane)
            wait("Closing the replacement leaves no preview record", lambda: not preview_records())
            time.sleep(0.4)
            assert not preview_records(), "a closed replacement resurrected its predecessor"
            assert all(item["id"] != original_pane["id"] for item in manager.panes(project) or []), \
                "a closed replacement resurrected its predecessor pane"

        # Repeated alternating replacements keep one owner and one directory.
        def titled(name):
            return next((pane for pane in preview_panes()
                         if not pane["exited"] and name in pane["title"]
                         and client_focused(pane)), None)
        for cycle in range(2):
            for path, title in ((pdf, "document.pdf"), (markdown, "reading.md"),
                                (pdf, "document.pdf")):
                open_file(path)
                rpc_started = time.monotonic()
                assert manager.editor(project, "1") == "1"
                rpc_elapsed = time.monotonic() - rpc_started
                assert rpc_elapsed < 1.0, (cycle, title, rpc_elapsed)
                current_pane = wait(f"Alternating {title} replaces its predecessor ({cycle})",
                                    lambda title=title: titled(title))
                wait(f"Alternating {title} ready ({cycle})", lambda:
                     (Path(preview_resource(current_pane)) / "ready").exists()
                     and preview_started(current_pane))
        wait("Alternating replacements settled to one preview",
             lambda: len(preview_records()) == 1)
        dirs = [pane["terminal_command"].rsplit(" ", 1)[-1] for pane in preview_records()]
        assert len(dirs) == len(set(dirs)), dirs
        records = preview_records()
        live = [pane for pane in records if not pane["exited"] and not pane.get("is_suppressed")]
        stale = [pane for pane in records if pane["exited"] or pane.get("is_suppressed")]
        assert len(live) == 1, records
        assert not stale, records
        close_viewer(titled("document.pdf"))
        wait("Alternating replacement closed", lambda: not preview_records())

        # Replacement preserves multiple pinned previews and their geometry.
        open_file(image)
        pinned_image = wait("Pinned image for replacement regression", preview_focused)
        pin(pinned_image)
        open_file(pdf)
        pinned_pdf = wait("Pinned PDF for replacement regression",
                          lambda: (p := preview_focused()) and p["id"] != pinned_image["id"] and p)
        pin(pinned_pdf)
        markdown.write_text("# Replacement\n\nOriginal\n")
        open_file(markdown)
        old_unpinned = wait("Unpinned preview beside pinned previews",
                            lambda: (p := preview_focused()) and p["id"] not in
                            (pinned_image["id"], pinned_pdf["id"]) and p)
        wait("Unpinned predecessor ready beside pinned previews",
             lambda: (Path(preview_resource(old_unpinned)) / "ready").exists()
             and preview_started(old_unpinned))
        pinned_ids = (pinned_image["id"], pinned_pdf["id"])
        pinned_before = {
            pane["id"]: pane for pane in manager.panes(project) or []
            if pane["id"] in pinned_ids
        }
        assert set(pinned_before) == set(pinned_ids)
        pinned_geometry = {pane_id: geometry(pane) for pane_id, pane in pinned_before.items()}
        replacement = Path(folder) / "replacement.md"
        replacement.write_text("# Replacement\n\nUpdated\n")
        open_file(replacement)
        replacement_pane = wait("Replacement beside pinned previews committed",
                                lambda: (p := preview_focused()) and p["id"] not in
                                (pinned_image["id"], pinned_pdf["id"], old_unpinned["id"]) and p)
        wait("Replacement predecessor disappeared beside pinned previews",
             lambda: all(item["id"] != old_unpinned["id"]
                         for item in manager.panes(project) or []))
        wait("Replacement beside pinned previews ready",
             lambda: preview_started(replacement_pane))
        current_panes = {pane["id"]: pane for pane in manager.panes(project) or []}
        for pane_id in pinned_ids:
            current = current_panes.get(pane_id)
            assert current and not current["exited"] and not current.get("is_suppressed")
            assert current["title"].endswith(" ⚑"), current
            before_geometry = pinned_geometry[pane_id]
            after_geometry = geometry(current)
            assert after_geometry[2] >= max(1, before_geometry[2] // 2), (
                before_geometry, after_geometry)
            assert after_geometry[3] >= max(1, before_geometry[3] // 2), (
                before_geometry, after_geometry)
            assert lua(
                f"(function() return require('renorm.workspace').focus('terminal_{pane_id}') and 1 or 0 end)()"
            ) == "1"
            wait("Pinned preview remains usable", lambda current=current: client_focused(current))
            assert lua(
                f"(function() return require('renorm.workspace').focus('terminal_{replacement_pane['id']}') and 1 or 0 end)()"
            ) == "1"
            wait("Replacement refocused after pinned check",
                 lambda: client_focused(replacement_pane))
        close_viewer(replacement_pane)
        wait("Replacement beside pinned previews closed",
             lambda: [pane["id"] for pane in preview_records()] ==
             [pinned_image["id"], pinned_pdf["id"]])
        for pinned in (pinned_image, pinned_pdf):
            close_viewer(pinned)
        wait("Pinned replacement fixtures closed", lambda: not preview_records())

        # Rapid Markdown opens cancel older pending replacements without creating
        # a second pane for one resource directory.
        rapid = []
        for index in range(4):
            path = Path(folder) / f"rapid-markdown-{index}.md"
            path.write_text(f"# Rapid {index}\n")
            rapid.append(path)
        for path in rapid:
            open_file(path)
        final = wait("Final rapid Markdown preview is visible", preview_focused)
        wait("Rapid pending replacements settled", lambda: len(preview_records()) == 1)
        commands = [pane["terminal_command"] for pane in preview_records()]
        assert len(commands) == len(set(commands)), commands
        close_viewer(final)
        wait("Rapid Markdown preview closed", lambda: not preview_records())

        # p P is contextual: an unrelated preview must not be selected.
        open_file(image)
        unrelated = wait("Unrelated preview for contextual pin", preview_focused)
        target = Path(folder) / "context-target.txt"
        target.write_text("target\n")
        assert manager.editor(project, f"execute('edit {target.relative_to(source)}')") is not None
        wait("Contextual target is the current file", lambda:
             manager.editor(project, "expand('%:t')") == target.name)
        time.sleep(0.5)
        manager.editor(project, "execute('messages clear')")
        manager.editor(project, "luaeval(\"require('renorm.preview').pin_command()\")")
        time.sleep(0.3)
        messages = manager.editor(project, "execute('messages')") or ""
        unrelated_now = next(item for item in all_preview_panes() if item["id"] == unrelated["id"])
        assert "Open a preview for the current file first." in messages, messages
        assert not next(item for item in all_preview_panes()
                        if item["id"] == unrelated["id"])["title"].endswith(" ⚑")
        assert "E482" not in messages, messages
        close_viewer(unrelated)
        wait("Contextual pin regression closed", lambda: not preview_records())

        # A manual pane move must persist until an actual hide/show; restoring
        # the hidden editor then applies the global even layout.
        open_file(image)
        wait("Manual layout preview opened", preview_focused)
        focus_editor()
        editor_id = editor_pane()["id"]
        before_move = geometry(editor_pane())
        moved = manager.zellij("--session", project, "action", "move-pane",
                               "--pane-id", f"terminal_{editor_id}", "right")
        assert moved.returncode == 0, moved.stderr
        moved_geometry = wait("Manual pane movement changes the editor position", lambda:
                              (value := geometry(editor_pane())) != before_move and value)
        keys(b"\x12lZ")
        wait("Zoom after manual movement enters fullscreen", lambda:
             any(item.get("is_fullscreen") for item in manager.panes(project) or []))
        keys(b"\x12lZ")
        wait("Pure zoom leaves the manual layout untouched", lambda:
             all(not item.get("is_fullscreen") for item in manager.panes(project) or [])
             and geometry(editor_pane()) == moved_geometry)
        keys(b"\x12lZ")
        wait("Zoom after manual movement enters fullscreen again", lambda:
             any(item.get("is_fullscreen") for item in manager.panes(project) or []))
        fullscreen_layout = {item["id"]: geometry(item) for item in tiled_panes()}
        keys(b"\x12ln")
        time.sleep(.4)
        assert any(item.get("is_fullscreen") for item in manager.panes(project) or []), \
            "Hide/Show Editor exited manual-layout zoom"
        assert not editor_pane().get("is_suppressed"), \
            "Hide/Show Editor changed hidden state during manual-layout zoom"
        assert {item["id"]: geometry(item) for item in tiled_panes()} == fullscreen_layout, \
            "refused Hide/Show Editor changed the manual layout"
        keys(b"\x12lZ")
        wait("Leaving manual-layout zoom restores the moved layout", lambda:
             all(not item.get("is_fullscreen") for item in manager.panes(project) or [])
             and geometry(editor_pane()) == moved_geometry)
        keys(b"\x12ln")
        wait("Hide after manual movement applies the global layout", lambda:
             editor_pane().get("is_suppressed")
             and all(not item.get("is_fullscreen") for item in preview_panes()))
        keys(b"\x12ln")
        wait("Hidden-editor restore applies the global even layout", lambda:
             editor_focused() and even_layout()
             and editor_pane().get("id") == editor_id)

        # A visible floating pane (the Manager uses one) must not become part of
        # tiled placement decisions.
        floating = manager.zellij("--session", project, "action", "new-pane", "--floating",
                                  "--name", "Manager", "--", "/bin/sh", "-c", "sleep 600").stdout.strip()
        wait("Floating Manager pane opened", lambda: any(
            not pane.get("is_plugin") and pane.get("is_floating")
            and pane.get("id") == int(floating.split("_")[-1])
            for pane in manager.panes(project) or []))
        keys(b"\x12ln")
        wait("Editor hides with a floating Manager pane", lambda: editor_pane().get("is_suppressed"))
        keys(b"\x12ln")
        wait("Editor restores in an even layout with a floating Manager pane", lambda:
             editor_focused() and even_layout() and editor_pane().get("id") == editor_id)
        manager.zellij("--session", project, "action", "close-pane", "--pane-id", floating)
        close_viewer(next(pane for pane in all_preview_panes()
                          if not pane["exited"]))
        wait("Manual layout preview closed", lambda: not preview_records())

        # Temporary source tabs from this scenario must not survive into later
        # workspace switching, where a deleted file would block the close.
        assert manager.editor(project, "luaeval(" + json.dumps(cleanup) + ","
                              + json.dumps(folder + "/") + ")") == "1"

    print("Preview coexistence, focus, fullscreen, hide and close checks passed.", flush=True)


def preview_sync(manager, project, source, keys, wait):
    """Targeted live source/PDF synchronization checks when the viewer supports it."""
    def preview_panes():
        return [pane for pane in manager.panes(project) or []
                if manager.is_preview(pane) and not pane["exited"]]

    def editor_focused():
        editor = next((pane for pane in manager.panes(project) or [] if manager.is_editor(pane)), None)
        result = manager.zellij("--session", project, "action", "list-clients")
        return bool(editor and not result.returncode
                    and re.search(rf"\bterminal_{editor['id']}\b", result.stdout))

    def pane_focused(pane):
        result = manager.zellij("--session", project, "action", "list-clients")
        return bool(pane and not result.returncode
                    and re.search(rf"\bterminal_{pane['id']}\b", result.stdout))

    def focus_editor():
        manager.editor(project, "luaeval(\"require('renorm.workspace').focus('terminal_'..vim.env.ZELLIJ_PANE_ID)\")")
        wait("The synchronization editor is focused", editor_focused)

    def focus_pane(pane):
        manager.editor(project, "luaeval(\"require('renorm.workspace').focus('terminal_"
                       + str(pane["id"]) + "')\")")
        wait("The synchronization preview is focused", lambda: pane_focused(pane))

    def pane_layout():
        return sorted((pane["id"], bool(pane.get("is_fullscreen")), bool(pane.get("is_suppressed")),
                       bool(pane.get("is_floating")), pane.get("tab_id"))
                      for pane in manager.panes(project) or [])

    def bridge_count():
        bridge = """(function()
          local count = 0
          for _, channel in ipairs(vim.api.nvim_list_chans()) do
            for _, argument in ipairs(channel.argv or {}) do
              if argument:find("renorm_tinymist_sync.py", 1, true) then count = count + 1 end
            end
          end
          return count
        end)()"""
        return int(manager.editor(project, "luaeval(" + json.dumps(bridge) + ")") or -1)

    def tinymist_clients():
        return int(manager.editor(
            project, "luaeval(" + json.dumps(
                "#vim.lsp.get_clients({name='tinymist'})") + ")") or 0)

    def sync_visible(pane):
        expression = f"require('renorm.preview').sync_visible({{pane='terminal_{pane['id']}'}}) and 1 or 0"
        return manager.editor(project, "luaeval(" + json.dumps(expression) + ")") == "1"

    def open_file(path):
        wait("Open the synchronization fixture", lambda:
             manager.editor(project, f"execute('IdePreview {path.relative_to(source)}')") is not None)

    def action(verb, pane, *args):
        return manager.zellij("--session", project, "action", verb,
                              "--pane-id", f"terminal_{pane['id']}", *args)

    def resource(pane):
        return Path(pane["terminal_command"].rsplit(" ", 1)[-1])

    def mark(pane, name):
        action("write", pane, *map(str, b":mark " + name.encode() + b"\r"))
        def found():
            for path in resource(pane).rglob("marks.json"):
                data = manager.read_json(path) or {}
                for document in (data.get("documents") or {}).values():
                    value = (document.get("marks") or {}).get(name)
                    if value:
                        return value
        return wait("TermPDF recorded " + name, found)

    def sync_message():
        return manager.editor(
            project, "luaeval(\"require('renorm.sync').message() or ''\")") or ""

    # Capture transient warnings: sync clears its message and Neovim may turn a
    # warning into a blocking hit-enter prompt.
    manager.editor(project, "luaeval(\"(function() _G.RENORM_WARNINGS={}; "
                   "local echo=vim.api.nvim_echo; vim.api.nvim_echo=function(c,h,o) "
                   "if c and c[1] and c[1][1] then table.insert(_G.RENORM_WARNINGS, tostring(c[1][1])) end; "
                   "return echo(c,h,o) end; local notify=vim.notify; "
                   "vim.notify=function(m,l,o) table.insert(_G.RENORM_WARNINGS, tostring(m)); "
                   "return notify(m,l,o) end; return 1 end)()\")")

    def warnings():
        return manager.editor(
            project, "luaeval(\"table.concat(_G.RENORM_WARNINGS or {}, '\\\\n')\")") or ""

    def assert_quiet_close():
        observed = warnings()
        assert "TermPDF synchronization is unavailable" not in observed, observed
        assert "Preview unavailable for" not in observed, observed
        assert "Press ENTER" not in editor_screen(), editor_screen()

    def editor_screen():
        editor = next((item for item in manager.panes(project) or [] if manager.is_editor(item)), None)
        if not editor:
            return ""
        return manager.zellij("--session", project, "action", "dump-screen",
                              "--pane-id", f"terminal_{editor['id']}").stdout

    with TemporaryDirectory(prefix="preview-sync-", dir=source) as folder:
        path = Path(folder) / "sync.typ"
        path.write_text("= 第一页\n第一页正文。\n#pagebreak()\n= 第二页\n第二页正文。\n")
        open_file(path)
        pane = wait("The synchronization Typst preview opened", lambda:
                    next((item for item in preview_panes()
                          if item.get("title", "").startswith("Preview · sync.typ")
                          and "preview.pdf" in (item.get("terminal_command") or "")), None))
        wait("The synchronization TermPDF viewer started", lambda:
             "NORMAL" in action("dump-screen", pane).stdout)
        marker = resource(pane) / "control-socket"
        if not marker.is_file():
            action("write-chars", pane, "q")
            wait("The ordinary synchronization fixture closed", lambda: not preview_panes())
            assert_quiet_close()
            print("Synchronization checks skipped: TermPDF has no control socket.", flush=True)
            return

        wait("TermPDF synchronization is ready", lambda:
             manager.editor(project, "1") == "1")
        wait("Open the synchronization source", lambda:
             manager.editor(project, f"execute('edit {path}')") is not None)
        manager.editor(project, "luaeval(\"(function() vim.api.nvim_win_set_cursor(require('renorm.terminals').editor_window(), {5, 0}); return 1 end)()\")")
        wait("The synchronization source cursor moved", lambda:
             manager.editor(project, "luaeval(\"vim.api.nvim_win_get_cursor(require('renorm.terminals').editor_window())[1]\")") == "5")
        focus_editor()
        manager.editor(project, "luaeval(\"vim.api.nvim_feedkeys(vim.api.nvim_replace_termcodes(' pj', true, false, true), 'mx', false)\")")
        time.sleep(2)
        forward = mark(pane, "sync-forward")
        assert forward["page_index"] == 1, (
            forward, manager.editor(project, "execute('messages')"))
        assert editor_focused(), "source-to-PDF navigation moved editor focus away"

        before = mark(pane, "sync-before")
        focus_pane(pane)
        action("write-chars", pane, "s")
        time.sleep(1)
        line = int(manager.editor(project, "luaeval(\"vim.api.nvim_win_get_cursor(require('renorm.terminals').editor_window())[1]\")") or 0)
        assert 4 <= line <= 5, line
        assert editor_focused(), "PDF-to-source navigation did not focus the editor"
        after = mark(pane, "sync-after")
        assert after["page_index"] == before["page_index"], (before, after)
        assert after.get("zoom_percent") == before.get("zoom_percent"), (before, after)
        focus_editor()

        def forward_to(line, page_index):
            manager.editor(project, "luaeval(\"(function() vim.api.nvim_win_set_cursor(require('renorm.terminals').editor_window(), {"
                           + str(line) + ", 0}); return 1 end)()\")")
            manager.editor(project, "luaeval(" + json.dumps("require('renorm.sync').jump(_A)")
                           + "," + json.dumps(str(path)) + ")")
            def check():
                value = mark(pane, f"forward-{line}-{page_index}")
                return value if value["page_index"] == page_index else None
            return wait(f"Forward navigation reaches page {page_index + 1}", check)

        # Repeated forward navigation in the same preview.
        for line, page_index in ((2, 0), (5, 1), (2, 0)):
            forward_to(line, page_index)
        assert editor_focused(), "source-to-PDF navigation moved focus away from the editor"

        # Repeated reverse navigation must stay responsive in the same preview.
        for index, key in enumerate(("gg", "G", "gg", "G")):
            focus_pane(pane)
            previous = int(manager.editor(project, "line('.')") or 0)
            action("write-chars", pane, key)
            time.sleep(0.2)
            started = time.monotonic()
            action("write-chars", pane, "s")
            line = previous
            while time.monotonic() < started + 2:
                line = int(manager.editor(project, "line('.')") or 0)
                if line != previous:
                    break
                time.sleep(0.02)
            elapsed = time.monotonic() - started
            assert line != previous, (index, key, line)
            assert elapsed < 1.0, (index, key, elapsed)
            wait("Repeated reverse navigation focuses the editor", editor_focused, timeout=2)
            time.sleep(0.2)

        # Observe the actual points sent by a blank mouse click and a native
        # text cursor event. The fixture has only two lines at the page top.
        observe = """(function()
          _G.sync_points = {}
          local send = vim.fn.chansend
          vim.fn.chansend = function(id, data)
            if type(data) == "string" and data:find('"src"', 1, true) then
              table.insert(_G.sync_points, vim.json.decode(data))
              if #_G.sync_points == 2 then vim.fn.chansend = send end
            end
            return send(id, data)
          end
          return 1
        end)()"""
        manager.editor(project, "luaeval(" + json.dumps(observe) + ")")
        focus_pane(pane)
        action("write-chars", pane, "gg")
        time.sleep(0.2)
        x = pane["pane_x"] + pane["pane_columns"] // 2
        y = pane["pane_y"] + pane["pane_rows"] // 2
        keys(f"\x1b[<0;{x};{y}M\x1b[<0;{x};{y}mggs".encode())
        wait("Text immediately after a blank click reaches the source", lambda:
             1 <= int(manager.editor(project, "line('.')") or 0) <= 2, timeout=2)
        points = json.loads(manager.editor(project, 'luaeval("vim.json.encode(_G.sync_points)")'))
        assert len(points) == 2 and points[0]["y"] > points[1]["y"] + 50, points
        print("Blank and text points:", points, flush=True)

        wait("Reverse mapping after a blank click focuses the editor", editor_focused)

        # Rapid input must leave the preview responsive.
        focus_pane(pane)
        action("write-chars", pane, "gg")
        time.sleep(0.2)
        for _ in range(3):
            action("write-chars", pane, "s")
            time.sleep(0.03)
        action("write-chars", pane, "G")
        time.sleep(0.2)
        action("write-chars", pane, "s")
        wait("Rapid reverse clicks converge on the latest position", lambda:
             4 <= int(manager.editor(project, "line('.')") or 0) <= 5)
        assert "PDF link mapping timed out" not in sync_message()

        focus_editor()
        editor = next((item for item in manager.panes(project) or []
                       if manager.is_editor(item)), None)
        position = manager.editor(
            project,
            "luaeval(\"(function() local p=vim.fn.screenpos(require('renorm.terminals').editor_window(), 2, 1); return p.row .. ',' .. p.col end)()\")")
        row, col = (int(value) for value in position.split(","))
        keys(f"\x1b[<0;{col + editor['pane_content_x']};{row + editor['pane_content_y']}M".encode())
        keys(f"\x1b[<0;{col + editor['pane_content_x']};{row + editor['pane_content_y']}m".encode())
        wait("The source mouse event reached the editor", lambda:
             manager.editor(project, "getmousepos().screencol") == str(col)
             and manager.editor(project, "getmousepos().screenrow") == str(row))
        time.sleep(2)
        mouse = mark(pane, "sync-mouse")
        assert mouse["page_index"] == 0, (mouse, position, col, row, editor["pane_content_x"], editor["pane_content_y"])

        # Fullscreen reading mode disables both directions without moving panes
        # or restarting the bridge.
        bridge_before = bridge_count()
        clients_before = tinymist_clients()
        focus_pane(pane)
        keys(b"\x12lZ")
        wait("The synchronization preview entered fullscreen",
             lambda: (p := preview_panes()) and p[0]["id"] == pane["id"] and p[0]["is_fullscreen"])
        wait("Fullscreen disables synchronization visibility", lambda: not sync_visible(pane))
        fullscreen_layout = pane_layout()
        fullscreen_before = mark(pane, "sync-fullscreen-before")
        action("write-chars", pane, "s")
        manager.editor(project, "luaeval(" + json.dumps("require('renorm.sync').jump(_A)")
                       + "," + json.dumps(str(path)) + ")")
        time.sleep(1.5)
        fullscreen_after = mark(pane, "sync-fullscreen-after")
        assert fullscreen_after["page_index"] == fullscreen_before["page_index"], (
            fullscreen_before, fullscreen_after)
        assert pane_layout() == fullscreen_layout, "fullscreen synchronization changed the layout"
        assert pane_focused(pane), "fullscreen synchronization moved PDF focus"
        assert bridge_count() == bridge_before, "fullscreen synchronization restarted the bridge"
        assert tinymist_clients() == clients_before, "fullscreen synchronization restarted Tinymist"
        assert sync_message() == "", sync_message()

        keys(b"\x12lZ")
        wait("The synchronization preview left fullscreen",
             lambda: (p := preview_panes()) and not p[0]["is_fullscreen"])
        wait("Split layout restores synchronization visibility", lambda: sync_visible(pane))
        focus_editor()
        forward_to(5, 1)
        assert editor_focused(), "source-to-PDF navigation did not resume after fullscreen"
        manager.editor(project, "luaeval(\"(function() vim.api.nvim_win_set_cursor(require('renorm.terminals').editor_window(), {1, 0}); return 1 end)()\")")
        focus_pane(pane)
        before_resume = int(manager.editor(project, "line('.')") or 0)
        action("write-chars", pane, "s")
        wait("PDF-to-source navigation resumed after fullscreen",
             lambda: int(manager.editor(project, "line('.')") or 0) != before_resume)
        wait("Resumed reverse navigation focuses the editor", editor_focused)

        # Hiding Neovim has the same reading-mode suppression without revealing
        # a floating editor or restarting synchronization services.
        focus_editor()
        keys(b"\x12ln")
        wait("The editor is hidden for synchronization",
             lambda: next((item for item in manager.panes(project) or []
                           if manager.is_editor(item)), {}).get("is_suppressed"))
        wait("Hidden editor disables synchronization visibility", lambda: not sync_visible(pane))
        hidden_layout = pane_layout()
        hidden_bridge = bridge_count()
        hidden_clients = tinymist_clients()
        focus_pane(pane)
        hidden_before = mark(pane, "sync-hidden-before")
        action("write-chars", pane, "s")
        manager.editor(project, "luaeval(" + json.dumps("require('renorm.sync').jump(_A)")
                       + "," + json.dumps(str(path)) + ")")
        time.sleep(1.5)
        hidden_after = mark(pane, "sync-hidden-after")
        assert hidden_after["page_index"] == hidden_before["page_index"], (hidden_before, hidden_after)
        assert pane_layout() == hidden_layout, "hidden-editor synchronization changed the layout"
        assert pane_focused(pane), "hidden-editor synchronization moved PDF focus"
        assert bridge_count() == hidden_bridge, "hidden-editor synchronization restarted the bridge"
        assert tinymist_clients() == hidden_clients, "hidden-editor synchronization restarted Tinymist"
        assert not any(item.get("is_floating") and manager.is_editor(item)
                       for item in manager.panes(project) or []), "a floating editor was revealed"
        assert sync_message() == "", sync_message()
        keys(b"\x12ln")
        wait("The editor returned after hidden synchronization",
             lambda: not next((item for item in manager.panes(project) or []
                               if manager.is_editor(item)), {}).get("is_suppressed"))
        wait("Restored editor resumes synchronization visibility", lambda: sync_visible(pane))

        action("write-chars", pane, "q")
        wait("The synchronization preview closed", lambda: not preview_panes())
        wait("The synchronization socket was removed", lambda: not marker.exists())
        assert_quiet_close()

        chapter = Path(folder) / "chapter.typ"
        main = Path(folder) / "import-main.typ"
        chapter.write_text("Chapter page one.\n")
        main.write_text('#include "chapter.typ"\n')
        open_file(main)
        imported_pane = wait("The imported-file synchronization preview opened", lambda:
                             next((item for item in preview_panes()
                                   if item.get("title", "").startswith("Preview · import-main.typ")
                                   and "preview.pdf" in (item.get("terminal_command") or "")), None))
        imported_pdf = Path(imported_pane["terminal_command"].rsplit(" ", 2)[-2])
        imported_marker = resource(imported_pane) / "control-socket"
        wait("The imported synchronization PDF rendered", lambda:
             "Chapter page one" in pdf_text(imported_pdf))
        wait("Open the imported synchronization source", lambda:
             manager.editor(project, f"execute('edit {chapter}')") is not None)
        editor = next(item for item in manager.panes(project) or [] if manager.is_editor(item))
        action("write", editor, *map(str, b"Go#pagebreak()\rUnsaved imported page two.\x1b")).check_returncode()
        wait("Unsaved imported edits reached the PDF", lambda:
             "Unsaved imported page two" in pdf_text(imported_pdf))
        manager.editor(project, "luaeval(\"(function() vim.api.nvim_win_set_cursor(require('renorm.terminals').editor_window(), {3, 0}); return 1 end)()\")")
        manager.editor(project, "luaeval(" + json.dumps("require('renorm.sync').jump(_A)")
                       + "," + json.dumps(str(chapter)) + ")")
        time.sleep(2)
        imported_forward = mark(imported_pane, "sync-import-forward")
        assert imported_forward["page_index"] == 1, imported_forward
        focus_pane(imported_pane)
        action("write-chars", imported_pane, "s")
        time.sleep(1)
        assert manager.editor(project, "expand('%:t')") == "chapter.typ"
        imported_line = int(manager.editor(project, "line('.')") or 0)
        assert 2 <= imported_line <= 3, imported_line
        assert editor_focused(), "imported source did not receive focus"
        action("write-chars", imported_pane, "q")
        wait("The imported synchronization preview closed", lambda: not preview_panes())
        wait("The synchronization socket was removed", lambda: not imported_marker.exists())
        assert_quiet_close()

        multi = [Path(folder) / name for name in ("multi-a.typ", "multi-b.typ")]
        contents = ("= Multi one\nFirst page.\n#pagebreak()\n= Multi two\nSecond page.\n"
                    "#pagebreak()\n= Multi three\nThird page.\n")
        multi_panes = {}
        for path in multi:
            path.write_text(contents)
            open_file(path)
            multi_panes[path.name] = wait("The " + path.name + " synchronization preview opened",
                                          lambda path=path:
                                          next((item for item in preview_panes()
                                                if item.get("title", "").startswith(f"Preview · {path.name}")
                                                and "preview.pdf" in (item.get("terminal_command") or "")), None))
            if path == multi[0]:
                expression = ("luaeval(\"(function() local deadline=vim.uv.now()+2000 "
                              "while vim.uv.now()<deadline do "
                              f"if require('renorm.preview').pin('terminal_{multi_panes[path.name]['id']}') "
                              "then return 1 end vim.wait(50) end return 0 end)()\")")
                assert manager.editor(project, expression) == "1", "preview did not become pinnable"
                wait("The first multi preview is pinned", lambda: next(
                    (item for item in preview_panes()
                     if item["id"] == multi_panes[path.name]["id"]), {}
                ).get("title", "").endswith(" ⚑"))
        assert len({pane["id"] for pane in multi_panes.values()}) == 2
        lines = {"multi-a.typ": 5, "multi-b.typ": 8}
        expected = {name: 0 for name in multi_panes}
        for path in multi:
            manager.editor(project, f"execute('edit {path}')")
            manager.editor(project, "luaeval(\"(function() vim.api.nvim_win_set_cursor(require('renorm.terminals').editor_window(), {"
                           + str(lines[path.name]) + ", 0}); return 1 end)()\")")
            manager.editor(project, "luaeval(" + json.dumps("require('renorm.sync').jump(_A)")
                           + "," + json.dumps(str(path)) + ")")
            time.sleep(2)
            forward = mark(multi_panes[path.name], "sync-" + path.stem)
            expected[path.name] = forward["page_index"]
            assert forward["page_index"] == (1 if path.name == "multi-a.typ" else 2), (path, forward)
            for other in multi:
                if other != path:
                    untouched = mark(multi_panes[other.name], "sync-" + other.stem + "-check")
                    assert untouched["page_index"] == expected[other.name], (path, other, untouched)
            focus_pane(multi_panes[path.name])
            action("write-chars", multi_panes[path.name], "s")
            time.sleep(1)
            assert manager.editor(project, "expand('%:t')") == path.name, path
            reverse_line = int(manager.editor(project, "line('.')") or 0)
            assert reverse_line in ({4, 5} if path.name == "multi-a.typ" else {7, 8}), reverse_line
            assert editor_focused(), path
        for path in multi:
            action("write-chars", multi_panes[path.name], "q")
            wait("The " + path.name + " synchronization preview closed",
                 lambda name=path.name: not any(
                     item["id"] == multi_panes[name]["id"] for item in preview_panes()))
        timeout_source = Path(folder) / "timeout.typ"
        timeout_source.write_text("= Timeout page\nVisible text.\n#let no_map = 1\n"
                                  "#pagebreak()\n= Timeout page two\nSecond page.\n")
        open_file(timeout_source)
        timeout_pane = wait("The timeout synchronization preview opened", lambda:
                            next((item for item in preview_panes()
                                  if item.get("title", "").startswith("Preview · timeout.typ")
                                  and "preview.pdf" in (item.get("terminal_command") or "")), None))
        manager.editor(project, f"execute('edit {timeout_source}')")
        wait("The mapping bridge started", lambda: bridge_count() == 1)
        focus_editor()
        # Warm up the actual preview, then issue consecutive jumps in one
        # editor turn so startup coalescing cannot mask a blocked second jump.
        def jumps(lines):
            script = """(function()
              local win = require('renorm.terminals').editor_window()
              for _, line in ipairs(_A) do
                vim.api.nvim_win_set_cursor(win, {line, 0})
                require('renorm.sync').jump(vim.api.nvim_buf_get_name(vim.api.nvim_win_get_buf(win)))
              end
              return 1
            end)()"""
            assert manager.editor(project, "luaeval(" + json.dumps(script) + ", " + json.dumps(lines) + ")") == "1"

        def on_page(index):
            return mark(timeout_pane, f"mapping-{time.monotonic_ns()}")["page_index"] == index

        jumps([6])
        wait("Forward mapping is ready", lambda: on_page(1))
        jumps([3, 2])
        wait("Valid input immediately after a definition reaches page one", lambda: on_page(0))
        jumps([6, 2, 6])
        wait("Rapid forward jumps reach page two", lambda: on_page(1))
        assert "mapping timed out" not in warnings(), warnings()
        assert sync_message() == "", sync_message()
        assert_quiet_close()

        # Close only this fixture's bridge input while its preview is live.
        disconnect = """(function()
          for _, channel in ipairs(vim.api.nvim_list_chans()) do
            for _, argument in ipairs(channel.argv or {}) do
              if argument:find("renorm_tinymist_sync.py", 1, true) then
                return vim.fn.chanclose(channel.id, "stdin")
              end
            end
          end
        end)()"""
        manager.editor(project, "luaeval(" + json.dumps(disconnect) + ")")
        wait("A lost bridge is reported", lambda: "synchronization bridge stopped" in warnings())
        if "Press ENTER" in editor_screen():
            keys(b"\r")
        action("write-chars", timeout_pane, "q")
        wait("The disconnected preview closed", lambda: not preview_panes())

        wait("The synchronization Tinymist client stopped", lambda:
             manager.editor(project, "luaeval(\"#vim.lsp.get_clients({name='tinymist'})\")") == "0")
        wait("The synchronization bridge stopped", lambda: bridge_count() == 0)
        print("Typst source/PDF synchronization checks passed.", flush=True)


def preview_rapid(manager, project, source, wait):
    """Unsaved, rapid and failed Typst edits must update or retain the PDF."""
    def preview_panes():
        return [pane for pane in manager.panes(project) or []
                if manager.is_preview(pane) and not pane["exited"]]

    def open_file(path):
        wait("Open the rapid-edit fixture", lambda:
             manager.editor(project, f"execute('IdePreview {path.relative_to(source)}')") is not None)

    with TemporaryDirectory(prefix="preview-rapid-", dir=source) as folder:
        path = Path(folder) / "rapid.typ"
        path.write_text("= Initial\n")
        open_file(path)
        pane = wait("The rapid-edit Typst preview opened", lambda:
                    next((item for item in preview_panes()
                          if item.get("title", "").startswith("Preview · rapid.typ")
                          and "preview.pdf" in (item.get("terminal_command") or "")), None))
        pdf = Path(pane["terminal_command"].rsplit(" ", 2)[-2])
        wait("The initial rapid-edit PDF rendered", lambda: "Initial" in pdf_text(pdf))
        wait("Open the rapid-edit source", lambda:
             manager.editor(project, f"execute('edit {path}')") is not None)
        editor = next(item for item in manager.panes(project) or [] if manager.is_editor(item))

        def type_keys(keys):
            # Drive Neovim's input loop so buffer edits emit TextChanged.
            manager.zellij("--session", project, "action", "write",
                           "--pane-id", f"terminal_{editor['id']}",
                           *map(str, keys)).check_returncode()

        type_keys(b"gg0C= First rapid edit\x1boRapid body\x1b")
        wait("Unsaved rapid edits reached the PDF",
             lambda: "First rapid edit" in pdf_text(pdf) and "Rapid body" in pdf_text(pdf))
        type_keys(b"gg0C= Final rapid edit\x1b")
        wait("Rapid edits converged on the latest PDF",
             lambda: "Final rapid edit" in pdf_text(pdf)
             and "First rapid edit" not in pdf_text(pdf))
        type_keys(b"gg0C#let broken =\x1b")
        wait("The invalid edit reached the buffer", lambda:
             manager.editor(project, "getline(1)") == "#let broken =")
        time.sleep(1)
        assert "Final rapid edit" in pdf_text(pdf), pdf_text(pdf)
        type_keys(b"gg0C= Recovered edit\x1b")
        wait("A valid edit recovered the rapid-edit PDF",
             lambda: "Recovered edit" in pdf_text(pdf))
        assert manager.editor(project, "execute('write')") is not None
        manager.zellij("--session", project, "action", "write-chars",
                       "--pane-id", f"terminal_{pane['id']}", "q")
        wait("The rapid-edit preview closed", lambda: not preview_panes())
        print("Rapid unsaved and compilation-recovery checks passed.", flush=True)


def preview_recovery(manager, project, source, connect, close_client, wait):
    def panes():
        return [pane for pane in manager.panes(project) or [] if manager.is_preview(pane) and not pane["exited"]]

    def by_title(name):
        return next((pane for pane in panes() if pane.get("title", "").startswith(f"Preview · {name}")), None)

    def by_viewer(name, fragment):
        return next((pane for pane in panes() if pane.get("title", "").startswith(f"Preview · {name}")
                     and fragment in (pane.get("terminal_command") or "")), None)

    def action(verb, pane, *args):
        return manager.zellij("--session", project, "action", verb, "--pane-id", f"terminal_{pane['id']}", *args)

    def pin(pane):
        expression = ("luaeval(\"(function() local deadline=vim.uv.now()+2000 "
                      "while vim.uv.now()<deadline do "
                      f"if require('renorm.preview').pin('terminal_{pane['id']}') then return 1 end "
                      "vim.wait(50) end return 0 end)()\")")
        assert manager.editor(project, expression) == "1", "preview did not become pinnable"
        wait("Preview pinned for recovery", lambda: next(
            (item for item in panes() if item["id"] == pane["id"]), {}
        ).get("title", "").endswith(" ⚑"))

    def records():
        saved = manager.read_json(manager.path(project) / "layout.json") or {}
        return {(Path(item["path"]).name, item["kind"]): item for item in saved.get("previews", [])}

    with TemporaryDirectory(prefix="preview-recovery-", dir=source) as folder:
        base = Path(folder)
        markdown = base / "reading.md"
        markdown.write_text("# Heading\n\n[label](https://example.invalid)\n\n| A | B |\n| --- | --- |\n| a | b |\n"
                            "\n```lua\nlocal value = 42\n```\n\n"
                            + "\n".join(f"Paragraph {line:02d}" for line in range(80)) + "\n")
        pdf = base / "reading.pdf"
        write_pdf(pdf)
        image = base / "reading.png"
        image.write_bytes(PIXEL_PNG)
        for path in (markdown, pdf, image):
            wait(f"Open {path.name} for recovery", lambda:
                 manager.editor(project, f"execute('IdePreview {path.relative_to(source)}')") is not None)
            pane = wait(f"The {path.name} reader opens", lambda: by_title(path.name))
            pin(pane)
        md_pane = by_title(markdown.name)
        pdf_pane = by_title(pdf.name)
        image_pane = by_title(image.name)
        assert md_pane and pdf_pane and image_pane
        typst = base / "typeset.typ"
        typst.write_text("= Recovery\n\nBody\n")
        wait("Open Typst native preview for recovery", lambda:
             manager.editor(project, f"execute('IdePreview {typst.relative_to(source)}')") is not None)
        typst_native = wait("Typst native preview opens", lambda: by_viewer(typst.name, "preview.pdf"))
        pin(typst_native)
        wait("Open Typst Markdown preview for recovery", lambda:
             manager.editor(project, f"execute('IdeMarkdownPreview {typst.relative_to(source)}')") is not None)
        typst_markdown = wait("Typst Markdown preview opens", lambda: by_viewer(typst.name, "converted.md"))
        pin(typst_markdown)

        def resource(pane):
            return Path(pane["terminal_command"].rsplit(" ", 1)[-1])

        def viewport(pane):
            return manager.read_json(resource(pane) / "state.json") or {}

        rendered = wait("Markdown heading, link, table, and code block render",
                        lambda: (result := action("dump-screen", md_pane).stdout)
                        and "Heading" in result and "label" in result and "local value" in result and result)
        assert "# Heading" not in rendered and "https://example.invalid" not in rendered
        assert "| --- | --- |" not in rendered and "```lua" not in rendered
        action("write-chars", md_pane, "G")
        wait("The reading cursor moves to the last line",
             lambda: "Paragraph 79" in action("dump-screen", md_pane).stdout)
        wait("TermPDF has started", lambda: "NORMAL" in action("dump-screen", pdf_pane).stdout)
        action("write-chars", pdf_pane, "=")
        wait("The image viewer has written its state", lambda: "scale" in viewport(image_pane))
        action("write-chars", image_pane, "=")
        wait("The image viewer has zoomed", lambda: viewport(image_pane).get("scale") is not None)
        geometry = ("pane_x", "pane_y", "pane_columns", "pane_rows")

        def viewer(pane):
            command = pane.get("terminal_command") or ""
            if "converted.md" in command:
                return "markdown"
            if " image " in command:
                return "image"
            return "pdf"

        def arrangement():
            return {(pane["title"], viewer(pane)): tuple(pane[key] for key in geometry) for pane in panes()}

        saved_arrangement = arrangement()
        old_resources = [resource(pane) for pane in (md_pane, pdf_pane, image_pane, typst_native, typst_markdown)]
        close_client()
        wait("The client detached with previews alive", lambda: manager.client_count(project) == 0
             and not manager.client_records(project) and len(panes()) == 5)
        assert {resource(pane) for pane in panes()} == set(old_resources)
        assert all(path.exists() for path in old_resources)
        manager.prepare("close", project)
        wait("Close releases the workspace panes and resources",
             lambda: not panes() and not any(path.exists() for path in old_resources))
        saved = records()
        assert saved[(markdown.name, "markdown")]["state"]["view"]["lnum"] == len(markdown.read_text().splitlines()), saved
        zoom = saved[(pdf.name, "pdf")]["state"]["mark"]["zoom_percent"]
        assert zoom > 100 and saved[(pdf.name, "pdf")]["direction"] in ("right", "down"), saved
        assert (typst.name, "watch") in saved and (typst.name, "markdown") in saved, saved

        client = connect()
        wait("All saved previews return with their identities preserved", lambda:
             {(pane["title"], viewer(pane)) for pane in panes()} == set(saved_arrangement))
        def reasonable_layout():
            visible = [pane for pane in manager.panes(project) or []
                       if not pane.get("is_plugin") and not pane.get("exited")
                       and not pane.get("is_suppressed") and not pane.get("is_floating")]
            editor = next((pane for pane in visible if manager.is_editor(pane)), None)
            if len(visible) != 6 or editor is None or editor.get("is_suppressed"):
                return False
            if any(pane.get("tab_id") != editor.get("tab_id") for pane in visible):
                return False
            if any(pane.get("pane_columns", 0) <= 0 or pane.get("pane_rows", 0) <= 0
                   for pane in visible):
                return False
            for index, left in enumerate(visible):
                for right in visible[index + 1:]:
                    if (left["pane_x"] < right["pane_x"] + right["pane_columns"]
                            and right["pane_x"] < left["pane_x"] + left["pane_columns"]
                            and left["pane_y"] < right["pane_y"] + right["pane_rows"]
                            and right["pane_y"] < left["pane_y"] + left["pane_rows"]):
                        return False
            return True
        wait("Restored previews use a reasonable tiled layout", reasonable_layout)
        assert all(pane["title"].endswith(" ⚑") for pane in panes()), panes()
        assert all(resource(pane).exists() for pane in panes()), panes()
        md_pane = by_title(markdown.name)
        pdf_pane = by_title(pdf.name)
        wait("Markdown reopens at its saved position",
             lambda: "Paragraph 79" in action("dump-screen", md_pane).stdout)
        image_pane = by_title(image.name)
        wait("The image viewer restores its zoom", lambda: viewport(image_pane).get("scale")
             == saved[(image.name, "image")]["state"]["scale"])
        wait("Typst native and Markdown previews return", lambda: by_viewer(typst.name, "preview.pdf")
             and by_viewer(typst.name, "converted.md"))
        typst_native = by_viewer(typst.name, "preview.pdf")
        typst_markdown = by_viewer(typst.name, "converted.md")
        def recovered_pdf_zoom():
            # TermPDF's key hints take most of the status row in a narrow pane.
            # Ask the live reader for a fresh mark to inspect its actual zoom.
            action("write", pdf_pane, *map(str, b":mark recovery-check\r"))
            for path in resource(pdf_pane).rglob("marks.json"):
                for doc in (manager.read_json(path) or {}).get("documents", {}).values():
                    if doc.get("marks", {}).get("recovery-check", {}).get("zoom_percent") == zoom:
                        return True

        wait("TermPDF jumps to its saved position and zoom", recovered_pdf_zoom)
        action("write-chars", typst_markdown, "q")
        action("write-chars", typst_native, "q")
        wait("Typst previews close independently", lambda: by_viewer(typst.name, "preview.pdf") is None
             and by_viewer(typst.name, "converted.md") is None)
        action("write-chars", image_pane, "q")
        action("write-chars", pdf_pane, "q")
        wait("Closing one preview removes its layout record",
             lambda: len(panes()) == 1 and set(records()) == {(markdown.name, "markdown")})
        client.disconnect()
        wait("No clients remain for Stop", lambda: manager.client_count(project) == 0 and not manager.client_records(project))
        manager.prepare("stop", project)
        assert set(records()) == {(markdown.name, "markdown")}
        markdown.unlink()
        client = connect()
        wait("Editor returns when the preview source is missing", lambda: manager.editor(project, "1") == "1")
        wait("The missing preview is dropped", lambda: not panes() and records() == {})
        client.disconnect()
        wait("No clients remain for Forget", lambda: manager.client_count(project) == 0 and not manager.client_records(project))
        manager.prepare("forget", project)
        assert not (manager.path(project) / "layout.json").exists()
    print("Preview reading state, Close, Stop and Forget checks passed.", flush=True)
