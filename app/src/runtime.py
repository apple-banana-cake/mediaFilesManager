"""Native Windows integration for the local media manager."""
import os
import subprocess

_child_job=None


def disable_window_transitions(hwnd):
    """Suppress the DWM animation when this window changes size or state."""
    import ctypes
    from ctypes import wintypes
    try:
        setter = ctypes.windll.dwmapi.DwmSetWindowAttribute
    except (AttributeError, OSError):
        return
    disabled = wintypes.BOOL(True)
    setter(wintypes.HWND(hwnd), 3, ctypes.byref(disabled), ctypes.sizeof(disabled))


def desktop_channel(library_id, port):
    return f"mfm-desktop-{library_id}-{port}"


def activate_desktop(library_id, port):
    """A connection only raises the matching window. No commands or URLs are accepted."""
    from PySide6.QtNetwork import QLocalSocket
    socket = QLocalSocket()
    socket.connectToServer(desktop_channel(library_id, port))
    connected = socket.waitForConnected(300)
    socket.disconnectFromServer()
    return connected


def open_chrome_pairing(url):
    """Use the normal Chrome profile, including its installed capture extension."""
    import shutil
    from pathlib import Path
    executable = shutil.which("google-chrome") or shutil.which("chrome")
    if os.name == "nt":
        for key in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
            root = os.environ.get(key)
            if root:
                path = Path(root) / "Google/Chrome/Application/chrome.exe"
                if path.is_file():
                    executable = str(path)
                    break
    if not executable:
        return False
    try:
        subprocess.Popen([executable, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=0x01000000 if _child_job else 0)
        return True
    except OSError:
        return False

def install_child_job():
    """Keep this returned handle alive: Windows closes it on exit and kills descendants.

    Failure is reported to the visible console; it does not prevent library access.
    This job contains this process and its own descendants, never the user's Chrome.
    """
    global _child_job
    if os.name!="nt":return None
    import ctypes
    from ctypes import wintypes
    size=ctypes.c_size_t
    class Basic(ctypes.Structure):
        _fields_=[("process_time",ctypes.c_longlong),("job_time",ctypes.c_longlong),
            ("flags",wintypes.DWORD),("min_working_set",size),("max_working_set",size),
            ("active_processes",wintypes.DWORD),("affinity",size),("priority",wintypes.DWORD),("scheduling",wintypes.DWORD)]
    class IO(ctypes.Structure):
        _fields_=[(name,ctypes.c_ulonglong) for name in ("read_ops","write_ops","other_ops","read_bytes","write_bytes","other_bytes")]
    class Extended(ctypes.Structure):
        _fields_=[("basic",Basic),("io",IO),("process_memory",size),("job_memory",size),("peak_process_memory",size),("peak_job_memory",size)]
    kernel=ctypes.WinDLL("kernel32",use_last_error=True)
    kernel.CreateJobObjectW.argtypes=(ctypes.c_void_p,wintypes.LPCWSTR);kernel.CreateJobObjectW.restype=wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes=(wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD)
    kernel.GetCurrentProcess.restype=wintypes.HANDLE
    kernel.AssignProcessToJobObject.argtypes=(wintypes.HANDLE,wintypes.HANDLE)
    kernel.CloseHandle.argtypes=(wintypes.HANDLE,)
    handle=kernel.CreateJobObjectW(None,None)
    if not handle:raise ctypes.WinError(ctypes.get_last_error())
    info=Extended();info.basic.flags=0x2000|0x0800 # KILL_ON_JOB_CLOSE plus explicit BREAKAWAY_OK
    if not kernel.SetInformationJobObject(handle,9,ctypes.byref(info),ctypes.sizeof(info)) or not kernel.AssignProcessToJobObject(handle,kernel.GetCurrentProcess()):
        error=ctypes.get_last_error();kernel.CloseHandle(handle);raise ctypes.WinError(error)
    _child_job=handle
    return handle


def open_web_version(demo=False):
    """Start the web launcher independently of the desktop window's lifetime."""
    import sys
    from pathlib import Path
    from . import paths
    frozen = getattr(sys, "frozen", False)
    executable = Path(sys.executable)
    options = {}
    if os.name == "nt":
        if not frozen:
            executable = executable.with_name("python.exe")
        options["creationflags"] = subprocess.CREATE_NEW_CONSOLE | (0x01000000 if _child_job else 0)
    else:
        options["start_new_session"] = True
    command = [str(executable)]
    if not frozen:
        command.append(str(paths.APP_DIR / "main.py"))
    command.append("--console")
    if demo:
        command.extend(("--demo", "--port", "0"))
    subprocess.Popen(command, cwd=paths.BASE_DIR, **options)


def open_browser(url):
    """Launch the browser outside the media job, so exiting never kills Chrome."""
    if os.name=="nt" and _child_job:
        executable=os.path.join(os.environ.get("SystemRoot",r"C:\Windows"),"System32","rundll32.exe")
        try:
            subprocess.Popen([executable,"url.dll,FileProtocolHandler",url],
                creationflags=0x01000000|0x08000000, # BREAKAWAY_FROM_JOB | NO_WINDOW
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,close_fds=True)
            return True
        except OSError:
            # Do not retry inside the job: a newly launched Chrome would inherit it.
            return False
    import webbrowser
    return webbrowser.open(url)


def reveal_file(path):
    """Open the containing folder and select the file on the calling Windows desktop."""
    if os.name != "nt":
        raise ValueError("打开所在文件夹目前需要 Windows")

    import ctypes
    from ctypes import wintypes

    pointer = ctypes.c_void_p
    com = ctypes.OleDLL("ole32")
    cleanup = ctypes.WinDLL("ole32")
    shell = ctypes.OleDLL("shell32")
    com.CoInitializeEx.argtypes = (pointer, wintypes.DWORD)
    cleanup.CoUninitialize.argtypes = ()
    cleanup.CoUninitialize.restype = None
    cleanup.CoTaskMemFree.argtypes = (pointer,)
    cleanup.CoTaskMemFree.restype = None
    shell.SHParseDisplayName.argtypes = (wintypes.LPCWSTR, pointer, ctypes.POINTER(pointer),
                                         wintypes.ULONG, pointer)
    shell.SHOpenFolderAndSelectItems.argtypes = (pointer, wintypes.UINT, pointer, wintypes.DWORD)

    item = pointer()
    com.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    try:
        shell.SHParseDisplayName(os.fspath(path), None, ctypes.byref(item), 0, None)
        # With zero child items, the Shell opens the item's parent and selects it.
        shell.SHOpenFolderAndSelectItems(item, 0, None, 0)
    finally:
        cleanup.CoTaskMemFree(item)
        cleanup.CoUninitialize()
    bring_explorer_forward(path.parent, selected=path)


def open_folder(path):
    """Open the folder itself in Windows Explorer."""
    if os.name != "nt":
        raise ValueError("打开所在文件夹目前需要 Windows")
    os.startfile(path, "explore")
    bring_explorer_forward(path)


def bring_explorer_forward(folder, *, selected=None):
    """Find the Explorer window for this directory, restore it and raise it once."""
    import ctypes
    from ctypes import wintypes

    # Explorer can reuse a window, so the launching process ID does not identify it.
    search = r"""
$shell = New-Object -ComObject Shell.Application
$folder = $env:MFM_EXPLORER_FOLDER.TrimEnd('\')
$selected = $env:MFM_EXPLORER_SELECTION
for ($attempt = 0; $attempt -lt 18; $attempt++) {
    foreach ($window in $shell.Windows()) {
        try {
            $location = [uri]$window.LocationURL
            if (!$location.IsFile -or $location.LocalPath.TrimEnd('\') -ne $folder) { continue }
            if ($selected) {
                $items = $window.Document.SelectedItems()
                if ($items.Count -ne 1 -or $items.Item(0).Path -ne $selected) { continue }
            }
            [Console]::WriteLine($window.HWND)
            exit
        } catch {}
    }
    Start-Sleep -Milliseconds 100
}
"""
    powershell = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32',
                              'WindowsPowerShell', 'v1.0', 'powershell.exe')
    try:
        result = subprocess.run(
            [powershell, '-NoProfile', '-NonInteractive', '-STA', '-Command', search],
            env={**os.environ, 'MFM_EXPLORER_FOLDER': os.fspath(folder),
                 'MFM_EXPLORER_SELECTION': os.fspath(selected) if selected else ''},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=4, text=True
        )
        handle = int(result.stdout.strip())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return

    user = ctypes.WinDLL('user32')
    hwnd = wintypes.HWND
    user.IsWindow.argtypes = (hwnd,)
    user.IsIconic.argtypes = (hwnd,)
    user.ShowWindow.argtypes = (hwnd, ctypes.c_int)
    user.GetForegroundWindow.restype = hwnd
    user.GetWindowLongW.argtypes = (hwnd, ctypes.c_int)
    user.SetForegroundWindow.argtypes = (hwnd,)
    user.SetWindowPos.argtypes = (hwnd, hwnd, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, wintypes.UINT)
    if not user.IsWindow(handle):
        return
    if user.IsIconic(handle):
        user.ShowWindow(handle, 9)  # SW_RESTORE
    if user.GetForegroundWindow() == handle or user.SetForegroundWindow(handle):
        return
    # Raise above ordinary windows even when Windows reserves keyboard focus.
    flags = 0x0001 | 0x0002 | 0x0010 | 0x0040  # NOSIZE | NOMOVE | NOACTIVATE | SHOWWINDOW
    was_topmost = user.GetWindowLongW(handle, -20) & 0x0008  # GWL_EXSTYLE, WS_EX_TOPMOST
    if user.SetWindowPos(handle, -1, 0, 0, 0, 0, flags) and not was_topmost:  # HWND_TOPMOST
        user.SetWindowPos(handle, -2, 0, 0, 0, 0, flags)  # HWND_NOTOPMOST
