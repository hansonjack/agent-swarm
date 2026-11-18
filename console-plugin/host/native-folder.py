"""Fill a Windows folder dialog (Electron dialog.showOpenDialog) with a path.

Called by the console plugin's `nativeFolder` prepare step: the client has just
opened its own folder picker, and this types the workspace path into it and
confirms, so the conversation is created in the right directory.

Usage: python native-folder.py <path> [--confirm "选择文件夹|确定|打开"]
Prints one JSON object; never raises for a missing dialog (exit 3 instead).
"""
import json
import sys
import time

try:
    import uiautomation as auto
except Exception as error:  # pragma: no cover - optional dependency
    print(json.dumps({"ok": False, "reason": "UIA_UNAVAILABLE", "detail": str(error)}))
    sys.exit(4)

CONFIRM_NAMES = ("选择文件夹", "确定", "打开", "Select Folder", "OK", "Open")


def find_dialog(timeout=12.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for class_name in ("#32770", "Chrome_WidgetWin_0"):
            dialog = auto.WindowControl(searchDepth=1, ClassName=class_name)
            if dialog.Exists(0.3):
                return dialog
        time.sleep(0.4)
    return None


def set_path(dialog, path):
    for depth in (2, 3, 4):
        edit = dialog.EditControl(searchDepth=depth)
        if edit.Exists(0.4):
            try:
                edit.GetValuePattern().SetValue(path)
                return True
            except Exception:
                try:
                    edit.SendKeys(path, waitTime=0.02)
                    return True
                except Exception:
                    pass
    return False


def confirm(dialog, names):
    for name in names:
        button = dialog.ButtonControl(Name=name, searchDepth=4)
        if button.Exists(0.4):
            try:
                button.GetInvokePattern().Invoke()
                return name
            except Exception:
                try:
                    button.Click()
                    return name
                except Exception:
                    pass
    return None


def main(argv):
    if not argv:
        print(json.dumps({"ok": False, "reason": "USAGE"}))
        return 2
    path = argv[0]
    names = CONFIRM_NAMES
    if "--confirm" in argv:
        custom = argv[argv.index("--confirm") + 1]
        names = tuple(item.strip() for item in custom.split("|") if item.strip())

    dialog = find_dialog()
    if dialog is None:
        print(json.dumps({"ok": False, "reason": "DIALOG_NOT_FOUND"}))
        return 3
    filled = set_path(dialog, path)
    time.sleep(0.4)
    pressed = confirm(dialog, names)
    time.sleep(0.6)
    print(json.dumps({"ok": bool(filled and pressed), "dialog": dialog.Name,
                      "filled": filled, "confirmed": pressed, "path": path},
                     ensure_ascii=False))
    return 0 if (filled and pressed) else 5


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
