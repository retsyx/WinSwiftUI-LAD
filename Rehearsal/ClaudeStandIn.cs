// A stand-in for Claude Code, for rehearsing LAD's whole path to an agent
// without one: README.md beside this file.
//
// It is one plain Windows program, as the real CLI is: it reads what LAD's
// launcher hands a child, starts the `lad` MCP server from the `--mcp-config`
// it was given with CreateProcess, speaks MCP to it over pipes, and speaks
// stream-json to LAD on its own standard input and output. It contacts
// nothing else: no network, no other program but the ones named below.
//
// Everything it was given goes into a folder of its own per invocation,
// under `record` beside the program: arguments, environment, working
// directory, who started it, every frame in and out, every MCP exchange, the
// files it found in the task workspace, and an audit of every path in all of
// those (path-audit.txt): whether a Windows program can use it.
//
// What it does is chosen by a word in the prompt:
//   (none)                commentary, lad_runtime, write design.py, lad_build,
//                         lad_inspect, lad_render, lad_screenshot, the final response
//   REHEARSALPERMISSION   asks lad_request_permission first, and says what LAD answered
//   REHEARSALHOLD         starts the MCP server and one more child, then waits for
//                         ever, ignoring LAD's interrupt, as a CLI that does not stop
//
// Built by rehearse.ps1 with the C# compiler Windows carries (.NET Framework
// 4), so it is C# 5 and needs nothing installed.

using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;

static class ClaudeStandIn
{
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = int.MaxValue, RecursionLimit = 256 };
    static readonly UTF8Encoding Utf8 = new UTF8Encoding(false);
    static readonly object Gate = new object();
    static string record = "";
    static Stream output;
    static readonly BlockingCollection<Dictionary<string, object>> Incoming = new BlockingCollection<Dictionary<string, object>>();
    static volatile bool inputClosed;
    static volatile bool interrupted;
    static volatile bool ignoreInterrupt;
    static readonly List<string> Audit = new List<string>();

    // The model and effort the one real prompt will use, as the CLI lists
    // them (the shape is that of LAD's own ClaudeModelCatalogTests), among
    // others, with another model configured: the choice has to be made in
    // LAD's controls to reach the task's arguments.
    const string Models = @"{""models"":[
 {""value"":""default"",""resolvedModel"":""claude-opus-5-5"",""displayName"":""Default (recommended)"",""description"":""Opus 5.5"",""supportsEffort"":true,""supportedEffortLevels"":[""low"",""medium"",""high"",""xhigh"",""max""]},
 {""value"":""opus"",""resolvedModel"":""claude-opus-5-5"",""displayName"":""Opus 5.5"",""description"":""For complex work"",""supportsEffort"":true,""supportedEffortLevels"":[""low"",""medium"",""high"",""xhigh"",""max""]},
 {""value"":""sonnet"",""resolvedModel"":""claude-sonnet-5-5"",""displayName"":""Sonnet 5.5"",""description"":""Efficient"",""supportsEffort"":true,""supportedEffortLevels"":[""low"",""medium"",""high"",""xhigh"",""max""]},
 {""value"":""claude-haiku-4-5-20251001"",""resolvedModel"":""claude-haiku-4-5-20251001"",""displayName"":""Haiku 4.5"",""description"":""Fast""}
],""account"":{""subscriptionType"":""stand-in""}}";
    const string Settings = @"{""effective"":{""model"":""sonnet""},""applied"":{""model"":""claude-sonnet-5-5"",""effort"":""high""}}";

    const string Design = "import cadquery as cq\n\n" +
        "# A 20 mm cube with a 6 mm hole through it, written by the rehearsal's stand-in.\n" +
        "result = cq.Workplane(\"XY\").box(20, 20, 20).faces(\">Z\").workplane().hole(6)\n";

    static int Main(string[] args)
    {
        output = Console.OpenStandardOutput();
        string kind = args.Contains("--mcp-config") ? "task" : args.Contains("--no-session-persistence") ? "control" : "other";
        try
        {
            string folder = Path.Combine(Path.GetDirectoryName(Process.GetCurrentProcess().MainModule.FileName), "record");
            record = Path.Combine(folder, DateTime.Now.ToString("yyyyMMdd-HHmmss-fff") + "-" + Process.GetCurrentProcess().Id + "-" + kind);
            Directory.CreateDirectory(record);
            RecordStart(args);
        }
        catch (Exception error)
        {
            Console.Error.WriteLine("stand-in: no record could be made: " + error.Message);
            return 3;
        }
        try
        {
            if (kind == "other")
            {
                Console.Out.WriteLine("0.0.0 (Claude Code stand-in)");
                return 0;
            }
            var reader = new Thread(ReadInput) { IsBackground = true };
            reader.Start();
            int status = kind == "control" ? Control() : Task(args);
            Log("ended with " + status);
            return status;
        }
        catch (Exception error)
        {
            Log("FAILED: " + error);
            Console.Error.WriteLine("stand-in: " + error.Message);
            return 1;
        }
        finally
        {
            // Written as it grows too: LAD may end this process at any moment.
            WriteAudit();
        }
    }

    // MARK: The record

    static void Log(string line)
    {
        lock (Gate) { File.AppendAllText(Path.Combine(record, "log.txt"), DateTime.Now.ToString("HH:mm:ss.fff") + " " + line + "\r\n", Utf8); }
    }

    static void Save(string name, string text)
    {
        string path = Path.Combine(record, name);
        Directory.CreateDirectory(Path.GetDirectoryName(path));
        File.WriteAllText(path, text, Utf8);
    }

    static void Append(string name, string line)
    {
        lock (Gate) { File.AppendAllText(Path.Combine(record, name), line + "\n", Utf8); }
    }

    static void RecordStart(string[] args)
    {
        Save("arguments.json", Json.Serialize(args));
        var environment = new SortedDictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (System.Collections.DictionaryEntry entry in Environment.GetEnvironmentVariables()) environment[(string)entry.Key] = (string)entry.Value;
        Save("environment.json", Json.Serialize(environment));
        Save("working-directory.txt", Environment.CurrentDirectory);
        Save("command-line.txt", Environment.CommandLine);
        int parent = ParentProcessId();
        string image = "(not found: it has ended)";
        try { image = Process.GetProcessById(parent).MainModule.FileName; } catch (Exception) { }
        Save("started-by.txt", "process " + parent + "\r\n" + image + "\r\nas process " + Process.GetCurrentProcess().Id + "\r\n"
             + Process.GetCurrentProcess().MainModule.FileName + "\r\n");

        for (int index = 0; index < args.Length; index++)
        {
            string where = "argument " + index + (index > 0 && args[index - 1].StartsWith("--") ? " (" + args[index - 1] + ")" : "");
            AuditValue(where, args[index]);
        }
        foreach (var pair in environment)
        {
            if (string.Equals(pair.Key, "PATH", StringComparison.OrdinalIgnoreCase))
            {
                foreach (string entry in pair.Value.Split(';')) AuditPath("environment PATH entry", entry, true);
            }
            else if (LooksSet(pair.Key)) AuditValue("environment " + pair.Key, pair.Value);
        }
        AuditPath("working directory", Environment.CurrentDirectory, true);
        WriteAudit();
    }

    // The variables LAD or its launcher set or pass for the task; the rest are the machine's own.
    static bool LooksSet(string name)
    {
        string[] names = { "HOME", "TMPDIR", "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "CFFIXED_USER_HOME",
                           "LAD_PYTHON", "LAD_WORKSPACE", "XDG_CACHE_HOME", "PIP_CACHE_DIR", "MPLCONFIGDIR", "LAD_ROOT" };
        return names.Any(n => string.Equals(n, name, StringComparison.OrdinalIgnoreCase));
    }

    // MARK: The audit of paths

    static readonly Regex MacForm = new Regex(@"(?<![A-Za-z0-9_.:/\\-])/[A-Za-z]:[/\\][^\s""'<>|*?`]*");
    static readonly Regex DriveForm = new Regex(@"(?<![A-Za-z0-9_/])[A-Za-z]:[/\\][^\s""'<>|*?`]*");
    static readonly Regex PosixDrive = new Regex(@"(?<![A-Za-z0-9_.:/\\-])/[a-z]/(Users|Windows|Program Files)[^\s""'<>|*?`]*");
    static readonly Regex MacOnly = new Regex(@"(?<![A-Za-z0-9_.:/\\-])/(tmp|private|var|Users|usr|opt|bin|sbin|Library|Applications|System|dev)(/[^\s""'<>|*?`]*)?(?![A-Za-z0-9_])");

    /// A value that may be a path, a text with paths in it, or JSON holding either.
    static void AuditValue(string where, string value)
    {
        if (string.IsNullOrEmpty(value)) return;
        string trimmed = value.TrimStart();
        if (trimmed.StartsWith("{") || trimmed.StartsWith("["))
        {
            try { AuditTree(where, Json.DeserializeObject(value)); return; } catch (Exception) { }
        }
        AuditText(where, value);
    }

    static void AuditTree(string where, object node)
    {
        var map = node as Dictionary<string, object>;
        if (map != null) { foreach (var pair in map) AuditTree(where + "." + pair.Key, pair.Value); return; }
        var list = node as object[];
        if (list != null) { for (int index = 0; index < list.Length; index++) AuditTree(where + "[" + index + "]", list[index]); return; }
        var text = node as string;
        if (text != null) AuditValue(where, text);
    }

    static void AuditText(string where, string text)
    {
        var seen = new HashSet<string>();
        foreach (Match match in MacForm.Matches(text)) if (seen.Add(match.Value)) Verdict("MAC-FORM", where, match.Value);
        foreach (Match match in PosixDrive.Matches(text)) if (seen.Add(match.Value)) Verdict("POSIX-DRIVE-FORM", where, match.Value);
        foreach (Match match in MacOnly.Matches(text)) if (seen.Add(match.Value)) Verdict("MAC-ONLY", where, match.Value);
        foreach (Match match in DriveForm.Matches(text))
        {
            // Not the tail of a path in the Mac form, which is reported above.
            if (match.Index > 0 && text[match.Index - 1] == '/') continue;
            if (seen.Add(match.Value)) AuditPath(where, match.Value, false);
        }
    }

    /// A path in Windows' form: does it name something? `whole` says the value was the path and nothing else.
    static void AuditPath(string where, string path, bool whole)
    {
        if (string.IsNullOrEmpty(path)) { if (whole) Verdict("EMPTY", where, path); return; }
        if (whole && (MacForm.IsMatch(path) || path.StartsWith("/"))) { AuditText(where, path); return; }
        string candidate = path;
        // Prose ends a path with punctuation that is not part of it.
        while (true)
        {
            bool exists = false;
            try { exists = File.Exists(candidate) || Directory.Exists(candidate) || File.Exists(candidate + ".exe"); } catch (Exception) { }
            if (exists) { Verdict("ok", where, candidate); return; }
            if (!whole && candidate.Length > 3 && ".,:;)]}".IndexOf(candidate[candidate.Length - 1]) >= 0)
                candidate = candidate.Substring(0, candidate.Length - 1);
            else break;
        }
        Verdict("missing", where, path);
    }

    static void Verdict(string verdict, string where, string path)
    {
        lock (Audit) { Audit.Add(verdict + "\t" + where + "\t" + path); }
    }

    static void WriteAudit()
    {
        try
        {
            lock (Audit)
            {
                var lines = Audit.Distinct().OrderBy(line => line.StartsWith("ok\t") ? 1 : 0).ToList();
                Save("path-audit.txt", "verdict\twhere\tpath\r\n" + string.Join("\r\n", lines) + "\r\n");
            }
        }
        catch (Exception) { }
    }

    // MARK: stream-json with LAD

    static void ReadInput()
    {
        try
        {
            using (var reader = new StreamReader(Console.OpenStandardInput(), Utf8))
            {
                string line;
                while ((line = reader.ReadLine()) != null)
                {
                    Append("frames-from-lad.jsonl", line);
                    Dictionary<string, object> frame = null;
                    try { frame = Json.DeserializeObject(line) as Dictionary<string, object>; } catch (Exception) { }
                    if (frame == null) { Log("a line from LAD that is not a JSON object"); continue; }
                    AuditTree("frame from LAD (" + Text(frame, "type") + ")", frame);
                    WriteAudit();
                    var request = frame.ContainsKey("request") ? frame["request"] as Dictionary<string, object> : null;
                    if (Text(frame, "type") == "control_request" && request != null && Text(request, "subtype") == "interrupt")
                    {
                        Log("LAD sent an interrupt" + (ignoreInterrupt ? ", which this scenario ignores" : ""));
                        if (ignoreInterrupt) continue;
                        interrupted = true;
                        Send(D("type", "control_response", "response", D("subtype", "success", "request_id", Text(frame, "request_id"))));
                        continue;
                    }
                    Incoming.Add(frame);
                }
            }
        }
        catch (Exception error) { Log("reading from LAD failed: " + error.Message); }
        inputClosed = true;
        Incoming.CompleteAdding();
        Log("LAD closed the input");
    }

    static void Send(Dictionary<string, object> frame)
    {
        string line = Json.Serialize(frame);
        Append("frames-to-lad.jsonl", line);
        byte[] bytes = Utf8.GetBytes(line + "\n");
        lock (output) { output.Write(bytes, 0, bytes.Length); output.Flush(); }
    }

    static Dictionary<string, object> D(params object[] pairs)
    {
        var map = new Dictionary<string, object>();
        for (int index = 0; index + 1 < pairs.Length; index += 2) map[(string)pairs[index]] = pairs[index + 1];
        return map;
    }

    static string Text(Dictionary<string, object> map, string key)
    {
        object value;
        return map != null && map.TryGetValue(key, out value) && value is string ? (string)value : "";
    }

    // MARK: The control connection (the model catalog)

    static int Control()
    {
        foreach (var frame in Incoming.GetConsumingEnumerable())
        {
            if (Text(frame, "type") != "control_request") continue;
            var request = frame.ContainsKey("request") ? frame["request"] as Dictionary<string, object> : null;
            string subtype = Text(request, "subtype"), identity = Text(frame, "request_id");
            if (subtype == "initialize")
                Send(D("type", "control_response", "response", D("subtype", "success", "request_id", identity, "response", Json.DeserializeObject(Models))));
            else if (subtype == "get_settings")
                Send(D("type", "control_response", "response", D("subtype", "success", "request_id", identity, "response", Json.DeserializeObject(Settings))));
            else
                Send(D("type", "control_response", "response", D("subtype", "error", "request_id", identity, "error", "The stand-in does not answer " + subtype)));
            Log("answered " + subtype);
        }
        return 0;
    }

    // MARK: A task

    static Process server;
    static Stream serverInput;
    static readonly BlockingCollection<string> ServerLines = new BlockingCollection<string>();
    static int nextRequest = 1;
    static int nextTool = 1;
    static readonly List<int> Children = new List<int>();

    static string Option(string[] args, string name)
    {
        int index = Array.IndexOf(args, name);
        return index >= 0 && index + 1 < args.Length ? args[index + 1] : null;
    }

    static int Task(string[] args)
    {
        foreach (string name in new[] { "--mcp-config", "--settings", "--json-schema", "--append-system-prompt" })
        {
            string value = Option(args, name);
            if (value != null) Save(name.TrimStart('-') + (name == "--append-system-prompt" ? ".txt" : ".json"), value);
        }
        // The instructions, when they come in a file: read as the CLI reads them.
        string instructions = Option(args, "--append-system-prompt-file");
        if (instructions != null)
        {
            try { Save("append-system-prompt.txt", File.ReadAllText(instructions, Utf8)); }
            catch (Exception error) { Log("the instructions file could not be read: " + error.Message); }
        }
        string workspace = Environment.CurrentDirectory;
        RecordWorkspace(workspace, "workspace-at-start");

        // The first message is the request.
        Dictionary<string, object> first;
        if (!Incoming.TryTake(out first, 30000)) { Log("no request came within 30 s"); return 2; }
        string prompt = "";
        try
        {
            var content = (object[])((Dictionary<string, object>)first["message"])["content"];
            prompt = Text((Dictionary<string, object>)content[0], "text");
        }
        catch (Exception) { }
        Save("request.txt", prompt);
        bool hold = prompt.Contains("REHEARSALHOLD"), permission = prompt.Contains("REHEARSALPERMISSION");
        ignoreInterrupt = hold;
        string uuid = Text(first, "uuid");
        string session = Option(args, "--resume") ?? Guid.NewGuid().ToString();

        // The MCP server, as the configuration says, started as any Windows program starts another.
        string status = "failed";
        object[] tools = new object[0];
        try
        {
            StartServer(Option(args, "--mcp-config"));
            var initialized = Call("initialize", D("protocolVersion", "2025-06-18", "capabilities", D(),
                                                    "clientInfo", D("name", "claude-code-stand-in", "version", "0.0.0")));
            Notify("notifications/initialized");
            var listed = Call("tools/list", D());
            tools = (object[])((Dictionary<string, object>)listed["result"])["tools"];
            Save("mcp-tools.txt", string.Join("\r\n", tools.Select(tool => Text((Dictionary<string, object>)tool, "name"))) + "\r\n");
            Log("the lad server answered initialize and lists " + tools.Length + " tools; protocol "
                + Text((Dictionary<string, object>)initialized["result"], "protocolVersion"));
            status = "connected";
        }
        catch (Exception error) { Log("the lad MCP server could not be used: " + error.Message); }

        Send(D("type", "command_lifecycle", "command_uuid", uuid, "state", "queued"));
        Send(D("type", "command_lifecycle", "command_uuid", uuid, "state", "started"));
        Send(D("type", "system", "subtype", "init", "session_id", session, "model", Option(args, "--model") ?? "(none given)",
               "cwd", workspace, "mcp_servers", new object[] { D("name", "lad", "status", status) }));
        // The CLI replays the message it was given (--replay-user-messages).
        var replay = new Dictionary<string, object>(first);
        replay["isReplay"] = true;
        replay["session_id"] = session;
        Send(replay);
        if (status != "connected") return WaitForInputToClose(1);

        if (hold) return Hold();

        Say("I will model a 20 mm cube with a 6 mm hole through it, build it and look at it. (This is the rehearsal's stand-in, not an agent.)");
        Tool("lad_runtime", D());
        if (interrupted) return Interrupted();

        if (permission)
        {
            var answer = Tool("lad_request_permission", D("operation", "Download a file from example.com (the rehearsal asks; nothing is downloaded)",
                                                          "reason", "To rehearse LAD's permission question."));
            Say("LAD answered the permission request: " + Shorten(ResultText(answer), 400));
            if (interrupted) return Interrupted();
        }

        // The design program, written into the task workspace as the agent's own file tool would.
        string program = Path.Combine(workspace, "design.py");
        string write = "toolu_standin_" + nextTool++;
        Send(Assistant(D("type", "tool_use", "id", write, "name", "Write", "input", D("file_path", program, "content", Design))));
        File.WriteAllText(program, Design, Utf8);
        Send(ToolResult(write, "File created successfully at: " + program, false));

        var built = Tool("lad_build", D("programPath", "design.py", "title", "Rehearsal cube", "summary", "A 20 mm cube with a 6 mm hole through it."));
        if (interrupted) return Interrupted();
        string artifact = Find(ResultText(built), "artifactID");
        Log("lad_build: " + (IsError(built) ? "ERROR " : "") + "artifact " + (artifact ?? "(none)"));
        if (artifact != null && !IsError(built))
        {
            Tool("lad_inspect", D("artifactID", artifact));
            Tool("lad_render", D("artifactID", artifact, "view", "isometric"));
            Tool("lad_screenshot", D());
        }
        if (interrupted) return Interrupted();
        RecordWorkspace(workspace, "workspace-at-end");

        Dictionary<string, object> final;
        if (artifact != null && !IsError(built))
        {
            final = D("status", "ready", "message", "The rehearsal cube is ready: 20 mm on a side, with a 6 mm hole through it.",
                      "model", D("title", "Rehearsal cube", "summary", "A 20 mm cube with a 6 mm hole through it.", "units", "mm",
                                 "script", Design, "reorganizePartIDs", new object[0]),
                      "assetIDs", new object[0]);
        }
        else
        {
            final = D("status", "message", "message", "The stand-in could not build its cube: " + Shorten(ResultText(built), 1500),
                      "model", null, "assetIDs", new object[0]);
        }
        Say("The cube is built and checked.");
        string structured = "toolu_standin_" + nextTool++;
        Send(Assistant(D("type", "tool_use", "id", structured, "name", "StructuredOutput", "input", final)));
        Send(ToolResult(structured, "Structured output provided successfully", false));
        Send(D("type", "result", "subtype", "success", "is_error", false, "result", Json.Serialize(final), "structured_output", final,
               "num_turns", nextTool, "session_id", session));
        Send(D("type", "command_lifecycle", "command_uuid", uuid, "state", "completed"));
        return WaitForInputToClose(0);
    }

    static int Interrupted()
    {
        Log("the turn ends: interrupted");
        Send(D("type", "result", "subtype", "error_during_execution", "is_error", true, "result", "Interrupted", "num_turns", nextTool));
        return WaitForInputToClose(0);
    }

    /// A CLI that does not stop when asked: it has a tool running and a child of its own, and waits.
    static int Hold()
    {
        Say("Holding, as the rehearsal asked: a command is running and will not end by itself.");
        string identity = "toolu_standin_" + nextTool++;
        Send(Assistant(D("type", "tool_use", "id", identity, "name", "Bash", "input", D("command", "ping -n 3600 127.0.0.1"))));
        var info = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "PING.EXE"), "-n 3600 127.0.0.1")
        {
            UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardInput = true,
        };
        var child = Process.Start(info);
        lock (Children) { Children.Add(child.Id); }
        Save("children.txt", string.Join("\r\n", Children.Select(id => id.ToString())) + "\r\n");
        Log("holding with children " + string.Join(", ", Children));
        Thread.Sleep(Timeout.Infinite);
        return 0;
    }

    static int WaitForInputToClose(int status)
    {
        // LAD closes the input when it has the result; the server goes with it.
        while (!inputClosed) Thread.Sleep(50);
        try { if (serverInput != null) serverInput.Close(); } catch (Exception) { }
        try { if (server != null && !server.WaitForExit(5000)) { Log("the lad server did not end when its input closed; ending it"); server.Kill(); } }
        catch (Exception) { }
        return status;
    }

    static void Say(string text)
    {
        Send(Assistant(D("type", "text", "text", text)));
    }

    static Dictionary<string, object> Assistant(Dictionary<string, object> block)
    {
        return D("type", "assistant", "uuid", Guid.NewGuid().ToString(), "parent_tool_use_id", null,
                 "message", D("role", "assistant", "content", new object[] { block }));
    }

    static Dictionary<string, object> ToolResult(string identity, object content, bool error)
    {
        return D("type", "user", "parent_tool_use_id", null,
                 "message", D("role", "user", "content", new object[] {
                     D("type", "tool_result", "tool_use_id", identity, "content", content, "is_error", error) }));
    }

    // MARK: MCP with LAD's server

    static void StartServer(string configuration)
    {
        var parsed = (Dictionary<string, object>)Json.DeserializeObject(configuration);
        var lad = (Dictionary<string, object>)((Dictionary<string, object>)parsed["mcpServers"])["lad"];
        string command = Text(lad, "command");
        var arguments = ((object[])lad["args"]).Select(value => (string)value).ToArray();
        var info = new ProcessStartInfo(command, string.Join(" ", arguments.Select(Quote)))
        {
            UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = Environment.CurrentDirectory,
            RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
            StandardOutputEncoding = Utf8, StandardErrorEncoding = Utf8,
        };
        Save("mcp-server-command.txt", command + "\r\n" + info.Arguments + "\r\n");
        server = Process.Start(info);
        lock (Children) { Children.Add(server.Id); }
        Save("children.txt", string.Join("\r\n", Children.Select(id => id.ToString())) + "\r\n");
        serverInput = server.StandardInput.BaseStream;
        var lines = new Thread(() =>
        {
            string line;
            while ((line = server.StandardOutput.ReadLine()) != null) ServerLines.Add(line);
            ServerLines.CompleteAdding();
        }) { IsBackground = true };
        lines.Start();
        var errors = new Thread(() =>
        {
            string line;
            while ((line = server.StandardError.ReadLine()) != null) Append("mcp-server-stderr.txt", line);
        }) { IsBackground = true };
        errors.Start();
    }

    /// An argument as CommandLineToArgvW reads it back.
    static string Quote(string argument)
    {
        if (argument.Length > 0 && argument.IndexOfAny(new[] { ' ', '\t', '"' }) < 0) return argument;
        var quoted = new StringBuilder("\"");
        int backslashes = 0;
        foreach (char c in argument)
        {
            if (c == '\\') { backslashes++; continue; }
            if (c == '"') { quoted.Append('\\', backslashes * 2 + 1); quoted.Append('"'); }
            else { quoted.Append('\\', backslashes); quoted.Append(c); }
            backslashes = 0;
        }
        quoted.Append('\\', backslashes * 2);
        quoted.Append('"');
        return quoted.ToString();
    }

    static void Notify(string method)
    {
        WriteServer(D("jsonrpc", "2.0", "method", method));
    }

    static void WriteServer(Dictionary<string, object> message)
    {
        string line = Json.Serialize(message);
        Append("mcp.jsonl", "> " + line);
        byte[] bytes = Utf8.GetBytes(line + "\n");
        serverInput.Write(bytes, 0, bytes.Length);
        serverInput.Flush();
    }

    static Dictionary<string, object> Call(string method, Dictionary<string, object> parameters)
    {
        int identity = nextRequest++;
        WriteServer(D("jsonrpc", "2.0", "id", identity, "method", method, "params", parameters));
        var deadline = DateTime.UtcNow.AddMinutes(20);
        while (true)
        {
            string line;
            if (!ServerLines.TryTake(out line, 250))
            {
                if (ServerLines.IsCompleted) throw new IOException("the lad server closed its output (exit code " + ExitCode() + ")");
                if (DateTime.UtcNow > deadline) throw new TimeoutException("the lad server did not answer " + method + " in 20 minutes");
                continue;
            }
            Append("mcp.jsonl", "< " + (line.Length > 4000 ? line.Substring(0, 4000) + "... (" + line.Length + " characters)" : line));
            Dictionary<string, object> reply = null;
            try { reply = Json.DeserializeObject(line) as Dictionary<string, object>; } catch (Exception) { }
            if (reply == null || !reply.ContainsKey("id") || !(reply["id"] is int) || (int)reply["id"] != identity) continue;
            if (reply.ContainsKey("error")) throw new IOException(method + " failed: " + Json.Serialize(reply["error"]));
            return reply;
        }
    }

    static string ExitCode()
    {
        try { return server.WaitForExit(2000) ? server.ExitCode.ToString() : "still running"; } catch (Exception) { return "unknown"; }
    }

    /// Calls a tool of LAD's through the server, with the frames the CLI shows LAD around it.
    static Dictionary<string, object> Tool(string name, Dictionary<string, object> arguments)
    {
        string identity = "toolu_standin_" + nextTool++;
        Send(Assistant(D("type", "tool_use", "id", identity, "name", "mcp__lad__" + name, "input", arguments)));
        Dictionary<string, object> result;
        try
        {
            result = (Dictionary<string, object>)Call("tools/call", D("name", name, "arguments", arguments))["result"];
        }
        catch (Exception error)
        {
            result = D("isError", true, "content", new object[] { D("type", "text", "text", error.Message) });
        }
        var content = result.ContainsKey("content") ? result["content"] as object[] : null;
        int image = 0;
        var shown = new List<object>();
        foreach (var item in content ?? new object[0])
        {
            var block = item as Dictionary<string, object>;
            if (Text(block, "type") == "image")
            {
                byte[] bytes = Convert.FromBase64String(Text(block, "data"));
                string file = name + "-" + identity + (image++ == 0 ? "" : "-" + image) + ".png";
                File.WriteAllBytes(Path.Combine(record, file), bytes);
                Log(name + " returned an image of " + bytes.Length + " bytes -> " + file);
                shown.Add(D("type", "image", "source", D("type", "base64", "media_type", "image/png", "data", "AAAA")));
            }
            else
            {
                string text = Text(block, "text");
                Save(name + "-" + identity + ".txt", text);
                AuditValue("result of " + name, text);
                shown.Add(D("type", "text", "text", text));
            }
        }
        Log(name + (IsError(result) ? " FAILED: " : ": ") + Shorten(ResultText(result), 300));
        Send(ToolResult(identity, shown.ToArray(), IsError(result)));
        WriteAudit();
        return result;
    }

    static bool IsError(Dictionary<string, object> result)
    {
        object value;
        return result.TryGetValue("isError", out value) && value is bool && (bool)value;
    }

    static string ResultText(Dictionary<string, object> result)
    {
        var content = result.ContainsKey("content") ? result["content"] as object[] : null;
        return string.Join("\n", (content ?? new object[0]).Select(item => Text(item as Dictionary<string, object>, "text")));
    }

    static string Shorten(string text, int length)
    {
        text = text.Replace("\r", " ").Replace("\n", " ");
        return text.Length <= length ? text : text.Substring(0, length) + "...";
    }

    /// The value of a key anywhere in a JSON text, or nil.
    static string Find(string json, string key)
    {
        var match = Regex.Match(json ?? "", "\"" + Regex.Escape(key) + "\"\\s*:\\s*\"([^\"]+)\"");
        return match.Success ? match.Groups[1].Value : null;
    }

    // MARK: The task workspace, as an agent's own tools would find it

    static void RecordWorkspace(string workspace, string label)
    {
        try
        {
            var listing = new StringBuilder();
            foreach (string path in Directory.EnumerateFileSystemEntries(workspace, "*", SearchOption.AllDirectories).OrderBy(p => p, StringComparer.OrdinalIgnoreCase))
            {
                string relative = path.Substring(workspace.Length).TrimStart('\\');
                if (relative.StartsWith(".cache") || relative.StartsWith("tmp\\")) continue;
                if (Directory.Exists(path)) { listing.AppendLine(relative + "\\"); continue; }
                var info = new FileInfo(path);
                listing.AppendLine(relative + "\t" + info.Length);
                string extension = info.Extension.ToLowerInvariant();
                if (info.Length > 1024 * 1024 || !new[] { ".json", ".md", ".txt", ".py", ".toml", "" }.Contains(extension)) continue;
                string text;
                try { text = File.ReadAllText(path, Utf8); } catch (Exception) { continue; }
                Save(Path.Combine(label, relative), text);
                AuditValue("workspace file " + relative, text);
            }
            Save(label + ".txt", listing.ToString());
            WriteAudit();
        }
        catch (Exception error) { Log("the workspace could not be listed: " + error.Message); }
    }

    // MARK: Who started this process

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
}
