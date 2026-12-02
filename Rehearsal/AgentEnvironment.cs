// Gives an agent the user's own profile while LAD lives in a box: README.md.
//
// LAD hands an agent its whole environment. A LAD run in a box (a home and
// profile of the run's own, so that nothing of the user's is written) would
// hand Claude Code that box for a profile, where it has no sign-in. This
// program is what such a LAD is given as its Claude (`-claudePath`). It
// starts the program named by LAD_AGENT_PROGRAM with exactly the command
// line it was given itself and its own standard streams, in an environment
// that is its own except for:
//
//   LAD_AGENT_ENV_<NAME>=<value>   <NAME> is set to <value> (the script that
//                                  runs LAD captured it from the real
//                                  environment: USERPROFILE, APPDATA,
//                                  LOCALAPPDATA, HOMEDRIVE, HOMEPATH)
//   HOME, CFFIXED_USER_HOME        removed: they are the box's, and a LAD the
//                                  user started would not have set them
//   LAD_AGENT_*                    removed: they are this program's own
//
// It waits for the program and returns its exit code. The program is its
// child, so it is in the job LAD's launcher made for this one, and stopping a
// task in LAD ends both, and everything the program started.
//
// With LAD_AGENT_RECORD naming a folder, it writes one short file there: who
// started it, what it started, the variables it set and removed, and how
// many arguments it passed on. Never the arguments' text: they hold the
// user's prompt.
//
// Built by rehearse.ps1 with the C# compiler Windows carries, so it is C# 5.

using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

static class AgentEnvironment
{
    const string Prefix = "LAD_AGENT_", Setting = "LAD_AGENT_ENV_";

    static int Main(string[] args)
    {
        string program = Environment.GetEnvironmentVariable("LAD_AGENT_PROGRAM");
        string record = Environment.GetEnvironmentVariable("LAD_AGENT_RECORD");
        var notes = new List<string>();
        try
        {
            if (string.IsNullOrEmpty(program) || !File.Exists(program))
                throw new InvalidOperationException("LAD_AGENT_PROGRAM does not name a program: " + (program ?? "(not set)"));

            // The environment the program gets.
            var environment = new SortedDictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (System.Collections.DictionaryEntry entry in Environment.GetEnvironmentVariables())
                environment[(string)entry.Key] = (string)entry.Value;
            var set = new List<string>();
            var removed = new List<string>();
            foreach (string name in new List<string>(environment.Keys))
            {
                if (!name.StartsWith(Setting, StringComparison.OrdinalIgnoreCase)) continue;
                string target = name.Substring(Setting.Length);
                if (target.Length == 0) continue;
                environment[target] = environment[name];
                set.Add(target + "=" + environment[name]);
            }
            foreach (string name in new List<string>(environment.Keys))
            {
                bool own = name.StartsWith(Prefix, StringComparison.OrdinalIgnoreCase);
                bool boxed = string.Equals(name, "HOME", StringComparison.OrdinalIgnoreCase)
                    || string.Equals(name, "CFFIXED_USER_HOME", StringComparison.OrdinalIgnoreCase);
                if (!own && !boxed) continue;
                environment.Remove(name);
                if (boxed) removed.Add(name);
            }

            notes.Add("started by process " + ParentProcessId() + " " + ParentImage());
            notes.Add("as process " + Process.GetCurrentProcess().Id + " " + Process.GetCurrentProcess().MainModule.FileName);
            notes.Add("program " + program);
            notes.Add("arguments passed on: " + args.Length + " (their text is not recorded)");
            foreach (string entry in set) notes.Add("set " + entry);
            foreach (string name in removed) notes.Add("removed " + name);

            // Exactly the command line this program was given, under the program's name.
            string commandLine = Quote(program) + Tail(Environment.CommandLine);
            var block = new StringBuilder();
            foreach (var pair in environment)
            {
                if (pair.Key.Length == 0 || pair.Key.IndexOf('=') >= 0) continue;
                block.Append(pair.Key).Append('=').Append(pair.Value).Append('\0');
            }
            block.Append('\0');

            var startup = new STARTUPINFO();
            startup.cb = Marshal.SizeOf(typeof(STARTUPINFO));
            startup.dwFlags = 0x00000100;  // STARTF_USESTDHANDLES: this program's own, which LAD's launcher made inheritable
            startup.hStdInput = GetStdHandle(-10);
            startup.hStdOutput = GetStdHandle(-11);
            startup.hStdError = GetStdHandle(-12);
            PROCESS_INFORMATION information;
            // CREATE_UNICODE_ENVIRONMENT. No new job, no breaking away from LAD's: the program is in the job this one is in.
            if (!CreateProcessW(program, new StringBuilder(commandLine), IntPtr.Zero, IntPtr.Zero, true, 0x00000400,
                                block.ToString(), null, ref startup, out information))
                throw new Win32Exception(Marshal.GetLastWin32Error(), "the program could not be started");
            notes.Add("the program runs as process " + information.dwProcessId);
            Write(record, notes);
            CloseHandle(information.hThread);
            WaitForSingleObject(information.hProcess, 0xFFFFFFFF);
            uint code;
            GetExitCodeProcess(information.hProcess, out code);
            CloseHandle(information.hProcess);
            notes.Add("the program ended with " + unchecked((int)code));
            Write(record, notes);
            return unchecked((int)code);
        }
        catch (Exception error)
        {
            notes.Add("FAILED: " + error.Message);
            Write(record, notes);
            Console.Error.WriteLine("LAD's agent could not be started with the user's profile: " + error.Message);
            return 127;
        }
    }

    static string file;

    static void Write(string folder, List<string> notes)
    {
        if (string.IsNullOrEmpty(folder)) return;
        try
        {
            Directory.CreateDirectory(folder);
            if (file == null)
                file = Path.Combine(folder, "wrapper-" + DateTime.Now.ToString("yyyyMMdd-HHmmss-fff") + "-" + Process.GetCurrentProcess().Id + ".txt");
            File.WriteAllLines(file, notes.ToArray(), new UTF8Encoding(false));
        }
        catch (Exception) { }
    }

    /// The command line after the program's own name, as Windows splits it: with its leading space, or empty.
    static string Tail(string commandLine)
    {
        int index = 0;
        if (commandLine.Length > 0 && commandLine[0] == '"')
        {
            index = commandLine.IndexOf('"', 1);
            index = index < 0 ? commandLine.Length : index + 1;
        }
        else
        {
            while (index < commandLine.Length && commandLine[index] != ' ' && commandLine[index] != '\t') index++;
        }
        return commandLine.Substring(index);
    }

    static string Quote(string path)
    {
        return "\"" + path + "\"";
    }

    static string ParentImage()
    {
        try { return Process.GetProcessById(ParentProcessId()).MainModule.FileName; }
        catch (Exception) { return "(it has ended)"; }
    }

    [StructLayout(LayoutKind.Sequential)]
    struct ProcessBasicInformation
    {
        public IntPtr Reserved1, PebBaseAddress, Reserved2a, Reserved2b, UniqueProcessId, InheritedFromUniqueProcessId;
    }

    [DllImport("ntdll.dll")]
    static extern int NtQueryInformationProcess(IntPtr process, int kind, ref ProcessBasicInformation information, int size, out int returned);

    static int ParentProcessId()
    {
        var information = new ProcessBasicInformation();
        int returned;
        int status = NtQueryInformationProcess(Process.GetCurrentProcess().Handle, 0, ref information, Marshal.SizeOf(information), out returned);
        return status == 0 ? information.InheritedFromUniqueProcessId.ToInt32() : 0;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct STARTUPINFO
    {
        public int cb;
        public string lpReserved, lpDesktop, lpTitle;
        public int dwX, dwY, dwXSize, dwYSize, dwXCountChars, dwYCountChars, dwFillAttribute, dwFlags;
        public short wShowWindow, cbReserved2;
        public IntPtr lpReserved2, hStdInput, hStdOutput, hStdError;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct PROCESS_INFORMATION
    {
        public IntPtr hProcess, hThread;
        public int dwProcessId, dwThreadId;
    }

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool CreateProcessW(string application, StringBuilder commandLine, IntPtr processAttributes, IntPtr threadAttributes,
        bool inheritHandles, uint flags, string environment, string directory, ref STARTUPINFO startup, out PROCESS_INFORMATION information);

    [DllImport("kernel32.dll")] static extern IntPtr GetStdHandle(int which);
    [DllImport("kernel32.dll")] static extern uint WaitForSingleObject(IntPtr handle, uint milliseconds);
    [DllImport("kernel32.dll")] static extern bool GetExitCodeProcess(IntPtr process, out uint code);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
}
