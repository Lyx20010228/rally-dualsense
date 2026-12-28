"""无控制台的 Win32 子进程。只接受桌面程序传入的匿名管道。"""
import ctypes as ct
import io
import os
import sys


def pipe_stream(index):
    import msvcrt
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.GetStdHandle.argtypes = (ct.c_ulong,)
    kernel.GetStdHandle.restype = ct.c_void_p
    kernel.GetFileType.argtypes = (ct.c_void_p,)
    handle = kernel.GetStdHandle(-10 - index)
    if not handle or kernel.GetFileType(handle) != 3:
        raise RuntimeError("RallyEngine requires RallyDS")
    flags = os.O_BINARY | (os.O_WRONLY if index else os.O_RDONLY)
    fd = msvcrt.open_osfhandle(handle, flags)
    binary = os.fdopen(fd, "wb" if index else "rb", buffering=0)
    return io.TextIOWrapper(binary, encoding="utf-8", errors="backslashreplace",
                            line_buffering=True, write_through=True)


if __name__ == "__main__":
    try:
        sys.stdin, sys.stdout = pipe_stream(0), pipe_stream(1)
        sys.stderr = sys.stdout
    except (OSError, RuntimeError):
        os._exit(2)
    import traceback
    code = 2
    try:
        import run
        sys.argv = [sys.argv[0], "--studio"]
        code = run.main()
    except BaseException:
        traceback.print_exc()
    finally:
        sys.stdout.flush()
        os._exit(code)
