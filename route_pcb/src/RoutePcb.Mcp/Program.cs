using System.Diagnostics;
using System.Text;
using System.Text.Json;
using RoutePcb.Core;

Console.InputEncoding = new UTF8Encoding(false);
Console.OutputEncoding = new UTF8Encoding(false);
string? Arg(string key) { int i = Array.IndexOf(args, key); return i >= 0 && i + 1 < args.Length ? args[i + 1] : null; }
string app = Path.GetFullPath(Arg("--app") ?? Path.Combine(AppContext.BaseDirectory, "RoutePcb.exe"));
string pipe = Arg("--pipe") ?? Bridge.PipeNameFor(Path.GetDirectoryName(app)!);
bool initialized = false;
string[] versions = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"];

bool ApplicationRunning()
{
    if (!Mutex.TryOpenExisting("Local\\" + pipe, out var instance)) return false;
    instance.Dispose();
    return true;
}

async Task EnsureApplication()
{
    // An existing window can be busy rendering a snapshot or processing a large
    // board. A 500 ms health-check timeout is not evidence that it needs a restart.
    if (ApplicationRunning()) return;
    try { await Bridge.CallAsync("pcb_get_board", new { }, pipe, 500); return; }
    catch (OperationCanceledException) { }
    if (ApplicationRunning()) return;
    if (!File.Exists(app)) throw new FileNotFoundException("RoutePcb.exe не найден. Соберите build.ps1 или укажите --app <путь>.", app);
    // Shell launch detaches the GUI from the MCP stdio handles. Otherwise a living
    // viewer can keep a client's stdout pipe open after the MCP process exits.
    var start = new ProcessStartInfo(app) { UseShellExecute = true, WorkingDirectory = Path.GetDirectoryName(app)! };
    start.ArgumentList.Add("--pipe"); start.ArgumentList.Add(pipe);
    Process.Start(start);
    for (int i = 0; i < 60; i++)
    {
        try { await Bridge.CallAsync("pcb_get_board", new { }, pipe, 500); return; }
        catch (OperationCanceledException) { await Task.Delay(100); }
    }
    throw new TimeoutException("Не удалось подключиться к окну Route PCB.");
}

async Task<object> Handle(string method, JsonElement p)
{
    if (method == "initialize")
    {
        string requested = p.TryGetProperty("protocolVersion", out var v) ? v.GetString() ?? "" : "";
        initialized = true;
        return new
        {
            protocolVersion = versions.Contains(requested) ? requested : versions[0],
            capabilities = new { tools = new { }, resources = new { } },
            serverInfo = new { name = "route-pcb", version = "0.7.0", title = "Route PCB" },
            instructions = """
                Native Windows PCB application. Geometry is in millimetres. pcb_open loads DSN and DO and restores a stage-2 routing report when requested. Use pcb_get_board for current state, pcb_export_png for a local snapshot, and pcb_close with routingReportPath to checkpoint before exiting.
                pcb_start_routing stage 1 estimates the missing connections independently and sorts nets by added length. Restarting stage 1 clears stage-2 copper. Stage 2 connects remaining copper groups in order. Both stages can retain a checked complete route when the improvement search hits a limit. Poll pcb_routing_status and read attempt details with pcb_get_routing_order. Configure the retry policy with pcb_update_rules or pcb_open_rules_editor and pcb_rules_* draft tools.
                requiresHelp=true is a pause for assistance. Use pcb_manual_begin, pcb_manual_context, pcb_get_preview and pcb_manual_status to inspect the board and draft. Edit with pcb_manual_edit or pcb_manual_switch_layer, or run pcb_manual_autocomplete and poll for its result. Check validation before committing and continue polling. pcb_manual_finish parks the draft and stops the queue. When editing a committed net, finishing recovers the preceding route.
                pcb_list_objects and pcb_edit_* expose the whole-board editor. Use sessionId and expectedRevision for editor changes. Clearance errors block commit. allowUnrouted explicitly permits broken connections and returns affected nets to pending. Preserve the user's routing rules and report pending and unresolved nets.
                pcb_check_contacts finds tangencies, weak overlaps, off-center entries and narrow same-net gaps. Use pcb_preview_contact_repair with the current revision, then pcb_edit_apply and pcb_edit_commit to apply a checked repair to a draft.
                pcb_export_ses saves applied copper and placement in the source DSN's units. The routing report saves working geometry and drafts for recovery.
                """
        };
    }
    if (method == "ping") return new { };
    if (!initialized) throw new RpcException(-32002, "Initialize the MCP session first.");
    if (method == "tools/list") return new { tools = ToolCatalog.All };
    if (method == "resources/list") return new { resources = new[] { new { uri = "pcb://current/summary", name = "Current board", mimeType = "application/json", description = "Current native viewer state and board summary" } } };
    if (method == "resources/templates/list") return new { resourceTemplates = Array.Empty<object>() };
    if (method == "resources/read")
    {
        if (p.GetProperty("uri").GetString() != "pcb://current/summary") throw new RpcException(-32002, "Resource not found.");
        await EnsureApplication(); var response = await Bridge.CallAsync("pcb_get_board", new { }, pipe);
        if (!response.GetProperty("ok").GetBoolean()) throw new RpcException(-32603, response.GetProperty("error").GetString() ?? "Application error");
        return new { contents = new[] { new { uri = "pcb://current/summary", mimeType = "application/json", text = response.GetProperty("result").GetRawText() } } };
    }
    if (method == "tools/call")
    {
        string name = p.GetProperty("name").GetString() ?? "";
        if (!ToolCatalog.Contains(name)) throw new RpcException(-32602, "Unknown tool: " + name);
        try
        {
            var arguments = p.TryGetProperty("arguments", out var a) ? a : JsonSerializer.SerializeToElement(new { });
            if (arguments.ValueKind != JsonValueKind.Object) throw new ArgumentException("arguments must be an object");
            JsonElement result;
            if (name == "pcb_close" && !ApplicationRunning())
                result = JsonSerializer.SerializeToElement(new { closing = false, alreadyClosed = true }, Bridge.Json);
            else
            {
                if (name != "pcb_close") await EnsureApplication();
                var response = await Bridge.CallAsync(name, arguments, pipe, 60000);
                if (!response.GetProperty("ok").GetBoolean()) throw new InvalidOperationException(response.GetProperty("error").GetString());
                result = response.GetProperty("result");
            }
            if (name == "pcb_get_preview") return new { content = new[] { new { type = "image", data = result.GetProperty("data").GetString(), mimeType = "image/png" } }, isError = false };
            return new { content = new[] { new { type = "text", text = result.GetRawText() } }, structuredContent = result.ValueKind == JsonValueKind.Object ? result : JsonSerializer.SerializeToElement(new { items = result }), isError = false };
        }
        catch (Exception ex) { return new { content = new[] { new { type = "text", text = ex.Message } }, isError = true }; }
    }
    throw new RpcException(-32601, "Method not found: " + method);
}

while (await Console.In.ReadLineAsync() is { } line)
{
    if (string.IsNullOrWhiteSpace(line)) continue;
    JsonElement? id = null;
    try
    {
        if (line.Length > 1024 * 1024) throw new RpcException(-32600, "Request exceeds 1 MB.");
        using var document = JsonDocument.Parse(line); var message = document.RootElement;
        if (message.ValueKind != JsonValueKind.Object || !message.TryGetProperty("jsonrpc", out var rpc) || rpc.GetString() != "2.0") throw new RpcException(-32600, "Invalid JSON-RPC request.");
        if (message.TryGetProperty("id", out var requestId)) id = requestId.Clone();
        if (!message.TryGetProperty("method", out var methodValue)) throw new RpcException(-32600, "Missing method.");
        string method = methodValue.GetString() ?? "";
        if (id == null) continue; // Notifications require no response (including initialized/cancelled).
        var parameters = message.TryGetProperty("params", out var p) ? p : JsonSerializer.SerializeToElement(new { });
        var result = await Handle(method, parameters);
        Console.WriteLine(Bridge.Encode(new { jsonrpc = "2.0", id, result }));
    }
    catch (Exception e)
    {
        int code = e is RpcException r ? r.Code : e is JsonException ? -32700 : e is KeyNotFoundException or InvalidOperationException ? -32602 : -32603;
        Console.WriteLine(Bridge.Encode(new { jsonrpc = "2.0", id, error = new { code, message = e.Message } }));
    }
}

sealed class RpcException(int code, string message) : Exception(message) { public int Code { get; } = code; }
