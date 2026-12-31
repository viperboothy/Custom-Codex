/* Relocatable launcher. Run only this installation's embedded interpreter. */
#ifdef _WIN32
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#include <windows.h>
#include <wchar.h>

static WCHAR directory[32768], interpreter[32768], line[32768];

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, LPWSTR args, int show) {
    DWORD len = GetModuleFileNameW(NULL, directory, 32768);
    if (!len || len >= 15500) goto problem;
    WCHAR *last = wcsrchr(directory, L'\\');
    if (!last) goto problem;
    *last = 0;
    swprintf(interpreter, 32768, L"%ls\\Resources\\runtime\\pythonw.exe", directory);
    const WCHAR *option = wcscmp(args, L"--background") == 0 ? L" --background" : L"";
    swprintf(line, 32768, L"\"%ls\" -E -s -B -X utf8 \"%ls\\Resources\\app\\app.py\"%ls",
             interpreter, directory, option);
    STARTUPINFOW start = {0};
    start.cb = sizeof(start);
    PROCESS_INFORMATION proc = {0};
    if (!CreateProcessW(interpreter, line, NULL, NULL, FALSE, CREATE_NO_WINDOW,
                        NULL, directory, &start, &proc)) goto problem;
    CloseHandle(proc.hThread);
    CloseHandle(proc.hProcess);
    return 0;
problem:
    MessageBoxW(NULL, L"Extract the entire Custom Codex download, then open Custom Codex.exe again.",
                L"Custom Codex", MB_OK | MB_ICONERROR);
    return 1;
}
#else
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#ifdef __APPLE__
extern int _NSGetExecutablePath(char *, uint32_t *);
#endif

int main(int argc, char **argv) {
    char name[PATH_MAX], base[PATH_MAX], python[PATH_MAX], entry[PATH_MAX];
#ifdef __APPLE__
    uint32_t n = sizeof(name);
    if (_NSGetExecutablePath(name, &n) != 0) return 1;
#else
    ssize_t n = readlink("/proc/self/exe", name, sizeof(name) - 1);
    if (n < 1 || n >= sizeof(name) - 1) return 1;
    name[n] = 0;
#endif
    if (!realpath(name, base)) return 1;
    char *sep = strrchr(base, '/');
    if (!sep) return 1;
    *sep = 0;
#ifdef __APPLE__
    sep = strrchr(base, '/');
    if (!sep) return 1;
    *sep = 0;
#else
    char libs[PATH_MAX * 2];
    char *prior = getenv("LD_LIBRARY_PATH");
    if (snprintf(libs, sizeof(libs), "%s/Resources/x11%s%s", base, prior ? ":" : "",
                 prior ? prior : "") >= sizeof(libs)) return 1;
    setenv("LD_LIBRARY_PATH", libs, 1);
#endif
    if (snprintf(python, sizeof(python), "%s/Resources/runtime/bin/python3.12", base) >= sizeof(python) ||
        snprintf(entry, sizeof(entry), "%s/Resources/app/app.py", base) >= sizeof(entry)) return 1;
    char *options[] = { python, "-E", "-s", "-B", "-X", "utf8", entry,
                        (argc > 1 && !strcmp(argv[1], "--background")) ? "--background" : NULL, NULL };
    execv(python, options);
    perror("Extract the complete Custom Codex download");
    return 1;
}
#endif
