using System.IO;
using System.IO.Pipes;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Windows;

namespace BrawserGpt;

public partial class App : Application
{
    private readonly CancellationTokenSource _shutdown = new();
    private Mutex? _instance;

    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        string? Option(string name)
        {
            int index = Array.IndexOf(e.Args, name);
            return index >= 0 && index + 1 < e.Args.Length ? e.Args[index + 1] : null;
        }

        string data = Path.GetFullPath(Option("--data") ??
            Path.Combine(AppContext.BaseDirectory, @"..\..\..\..\..\.runtime\brawsergpt"));
        string digest = Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(data.ToLowerInvariant())));
        string pipe = "NeuroBoardGpt.Brawser." + digest[..24];
        _instance = new Mutex(true, @"Local\" + pipe, out bool first);
        if (!first)
        {
            Shutdown();
            return;
        }
        var window = new BrowserWindow(data, Option("--fixtures"));
        MainWindow = window;
        window.Show();
        _ = ListenAsync(window, pipe, _shutdown.Token);
    }

    private static async Task ListenAsync(BrowserWindow window, string name, CancellationToken token)
    {
        try
        {
            while (!token.IsCancellationRequested)
            {
                var pipe = new NamedPipeServerStream(name, PipeDirection.InOut, NamedPipeServerStream.MaxAllowedServerInstances,
                    PipeTransmissionMode.Byte, PipeOptions.Asynchronous | PipeOptions.CurrentUserOnly);
                try { await pipe.WaitForConnectionAsync(token).ConfigureAwait(false); }
                catch
                {
                    pipe.Dispose();
                    throw;
                }
                _ = ServeAsync(window, pipe, token);
            }
        }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { }
        catch (IOException)
        {
            if (!token.IsCancellationRequested)
                await window.Dispatcher.InvokeAsync(() => window.ReportConnectionError());
        }
    }

    private static async Task ServeAsync(BrowserWindow window, NamedPipeServerStream pipe, CancellationToken token)
    {
        using (pipe)
        using (var reader = new StreamReader(pipe, Encoding.UTF8, leaveOpen: true))
        await using (var writer = new StreamWriter(pipe, new UTF8Encoding(false), leaveOpen: true) { AutoFlush = true })
        {
            try
            {
                string? line = await reader.ReadLineAsync(token).ConfigureAwait(false);
                if (line is null || line.Length > 16_384) return;
                using var request = JsonDocument.Parse(line);
                var root = request.RootElement;
                string method = root.GetProperty("method").GetString() ?? "";
                var args = root.GetProperty("args");
                var work = await window.Dispatcher.InvokeAsync(() => window.InvokeAsync(method, args));
                object result = await work.ConfigureAwait(false);
                var response = JsonSerializer.SerializeToElement(result, BrowserWindow.Wire);
                await writer.WriteLineAsync(response.GetRawText()).ConfigureAwait(false);
                if (method == "browser_close" && response.GetProperty("ok").GetBoolean())
                    await window.Dispatcher.InvokeAsync(window.Close);
            }
            catch (Exception error) when (error is IOException or JsonException or KeyNotFoundException or OperationCanceledException or InvalidOperationException) { }
        }
    }

    protected override void OnExit(ExitEventArgs e)
    {
        _shutdown.Cancel();
        _instance?.Dispose();
        _shutdown.Dispose();
        base.OnExit(e);
    }
}
