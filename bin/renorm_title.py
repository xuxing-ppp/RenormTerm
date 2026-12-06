"""Terminal window titles shared by the RenormTerm presentation surfaces."""

import os
import sys


def clean(text):
    return "".join(character for character in str(text)
                   if character >= " " and character != "\x7f")


def project_name(path):
    value = os.path.basename(os.path.normpath(path))
    return clean(value or path)


def workspace(path):
    return project_name(path) + " | Workspace"


def set_title(title, stream=None):
    stream = stream or sys.stdout
    try:
        if not stream.isatty():
            return False
        stream.write("\x1b]2;" + clean(title) + "\x07")
        stream.flush()
    except (AttributeError, OSError, ValueError):
        return False
    return True
