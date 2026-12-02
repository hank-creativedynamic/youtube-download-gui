/* Native, Unicode Windows launcher. No C runtime or installed Python required.
 * The backend and bundled command-line tools live beside this executable.
 */
#define WIN32_LEAN_AND_MEAN
#define UNICODE
#define _UNICODE
#include <windows.h>

#define CAPACITY 32768
static WCHAR bundle[CAPACITY], python[CAPACITY], script[CAPACITY];
static WCHAR data_dir[CAPACITY], command_line[CAPACITY], log_path[CAPACITY];
static STARTUPINFOW startup;
static PROCESS_INFORMATION child;

static DWORD length(const WCHAR *value) {
    DWORD count = 0;
    while (value[count]) ++count;
    return count;
}

static BOOL append(WCHAR *target, const WCHAR *suffix) {
    DWORD current = length(target), addition = length(suffix), index;
    if (current + addition >= CAPACITY) return FALSE;
    for (index = 0; index <= addition; ++index) target[current + index] = suffix[index];
    return TRUE;
}

static BOOL copy(WCHAR *target, const WCHAR *source) {
    target[0] = 0;
    return append(target, source);
}

static void fail(const WCHAR *message) {
    MessageBoxW(NULL, message, L"youtube download gui", MB_OK | MB_ICONERROR);
    ExitProcess(1);
}

static BOOL is_file(const WCHAR *path) {
    DWORD attributes = GetFileAttributesW(path);
    return attributes != INVALID_FILE_ATTRIBUTES && !(attributes & FILE_ATTRIBUTE_DIRECTORY);
}

void mainCRTStartup(void) {
    DWORD count, exit_code, result;
    HANDLE log_file, input;
    SECURITY_ATTRIBUTES security = {sizeof(SECURITY_ATTRIBUTES), NULL, TRUE};
    count = GetModuleFileNameW(NULL, bundle, CAPACITY);
    if (!count || count >= CAPACITY) fail(L"The app's folder path is too long. Move the complete folder to a shorter path and try again.");
    while (count && bundle[count - 1] != L'\\') --count;
    if (!count) fail(L"Could not locate the app's folder.");
    bundle[count - 1] = 0;
    if (!copy(python, bundle) || !append(python, L"\\python\\pythonw.exe") ||
        !copy(script, bundle) || !append(script, L"\\app\\harbor.py"))
        fail(L"The app's folder path is too long.");
    if (!is_file(python) || !is_file(script))
        fail(L"Extract the entire downloaded ZIP before opening the app. Keep this executable, app, bin, and python folders together.");

    count = GetEnvironmentVariableW(L"LOCALAPPDATA", data_dir, CAPACITY);
    if (!count || count >= CAPACITY || !append(data_dir, L"\\youtube download gui"))
        fail(L"Could not locate your local application-data folder.");
    if (!CreateDirectoryW(data_dir, NULL) && GetLastError() != ERROR_ALREADY_EXISTS)
        fail(L"The app cannot write its settings folder. Check your Windows account's folder permissions and try again.");
    result = GetFileAttributesW(data_dir);
    if (result == INVALID_FILE_ATTRIBUTES || !(result & FILE_ATTRIBUTE_DIRECTORY))
        fail(L"The app's settings path is not a folder.");
    if (!SetEnvironmentVariableW(L"YTDLP_GUI_BUNDLE_DIR", bundle) ||
        !SetEnvironmentVariableW(L"YTDLP_GUI_DATA_DIR", data_dir) ||
        !SetEnvironmentVariableW(L"YTDLP_GUI_STANDALONE", L"1") ||
        !SetEnvironmentVariableW(L"PYTHONUTF8", L"1") ||
        !SetEnvironmentVariableW(L"PYTHONIOENCODING", L"utf-8"))
        fail(L"Could not prepare the app's local environment.");

    if (!copy(log_path, data_dir) || !append(log_path, L"\\launcher.log"))
        fail(L"The app's settings-folder path is too long.");
    log_file = CreateFileW(log_path, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE,
                           &security, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (log_file == INVALID_HANDLE_VALUE)
        fail(L"The app cannot create its startup log. Check your application-data folder's permissions and try again.");
    input = CreateFileW(L"NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                       &security, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (input == INVALID_HANDLE_VALUE) {
        CloseHandle(log_file);
        fail(L"Could not prepare the app's background process.");
    }
    if (!copy(command_line, L"\"") || !append(command_line, python) ||
        !append(command_line, L"\" -B \"") || !append(command_line, script) ||
        !append(command_line, L"\" --open"))
        fail(L"The app's folder path is too long.");

    startup.cb = sizeof(startup);
    startup.dwFlags = STARTF_USESTDHANDLES;
    startup.hStdInput = input;
    startup.hStdOutput = log_file;
    startup.hStdError = log_file;
    result = CreateProcessW(python, command_line, NULL, NULL, TRUE, CREATE_NO_WINDOW,
                            NULL, data_dir, &startup, &child);
    CloseHandle(input);
    CloseHandle(log_file);
    if (!result)
        fail(L"Windows could not start the bundled app. Extract the entire ZIP, and check whether security software blocked a bundled file.");
    CloseHandle(child.hThread);
    result = WaitForSingleObject(child.hProcess, 2500);
    if (result == WAIT_OBJECT_0 && GetExitCodeProcess(child.hProcess, &exit_code) && exit_code) {
        CloseHandle(child.hProcess);
        fail(L"The app stopped during startup. Its startup log is at %LOCALAPPDATA%\\youtube download gui\\launcher.log.");
    }
    CloseHandle(child.hProcess);
    ExitProcess(0);
}
